from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional, Union

import httpx

from ..auth.broker import AuthBroker
from ..auth.base import AuthResult
from .redactor import Redactor


@dataclass
class CaptureRecord:
    id: str
    timestamp: str
    correlation_id: str
    method: str
    url: str
    request_headers: Dict[str, Any]
    request_query: Dict[str, Any]
    request_body: Any
    response_status: Optional[int] = None
    response_headers: Optional[Dict[str, Any]] = None
    response_body: Any = None
    elapsed_ms: Optional[float] = None
    auth: Optional[Dict[str, Any]] = None
    error: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "timestamp": self.timestamp,
            "correlation_id": self.correlation_id,
            "request": {
                "method": self.method,
                "url": self.url,
                "headers": self.request_headers,
                "query": self.request_query,
                "body": self.request_body,
            },
            "response": {
                "status_code": self.response_status,
                "headers": self.response_headers,
                "body": self.response_body,
                "elapsed_ms": self.elapsed_ms,
            },
            "auth": self.auth,
            "error": self.error,
        }


class CapturedHttpClient:
    """Auth-aware HTTP client that captures redacted request/response artifacts.

    - Injects auth from AuthBroker when auth_profile is provided.
    - Adds a correlation ID header to every request (propagate across services).
    - Redacts secrets/PII before writing capture artifacts.
    - Returns the raw httpx.Response for normal assertions.
    """

    def __init__(
        self,
        broker: Optional[AuthBroker] = None,
        base_url: Optional[str] = None,
        capture_dir: Optional[str] = "reports/http",
        redactor: Optional[Redactor] = None,
        default_headers: Optional[Dict[str, str]] = None,
        correlation_id_header: str = "X-Correlation-ID",
        timeout: float = 30.0,
        verify_tls: bool = True,
        capture_enabled: bool = True,
        max_body_capture_bytes: int = 256_000,
    ):
        self.broker = broker
        self.base_url = base_url.rstrip("/") if base_url else None
        self.capture_dir = Path(capture_dir) if capture_dir else None
        self.redactor = redactor or Redactor.secrets_only()
        self.default_headers = default_headers or {}
        self.correlation_id_header = correlation_id_header
        self.timeout = timeout
        self.verify_tls = verify_tls
        self.capture_enabled = capture_enabled
        self.max_body_capture_bytes = max_body_capture_bytes
        self._client = httpx.Client(timeout=timeout, verify=verify_tls, follow_redirects=True)
        self.records: list[CaptureRecord] = []

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "CapturedHttpClient":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    # Convenience methods
    def get(self, url: str, **kwargs: Any) -> httpx.Response:
        return self.request("GET", url, **kwargs)

    def post(self, url: str, **kwargs: Any) -> httpx.Response:
        return self.request("POST", url, **kwargs)

    def put(self, url: str, **kwargs: Any) -> httpx.Response:
        return self.request("PUT", url, **kwargs)

    def patch(self, url: str, **kwargs: Any) -> httpx.Response:
        return self.request("PATCH", url, **kwargs)

    def delete(self, url: str, **kwargs: Any) -> httpx.Response:
        return self.request("DELETE", url, **kwargs)

    def request(
        self,
        method: str,
        url: str,
        *,
        auth_profile: Optional[str] = None,
        env: str = "default",
        auth_role: Optional[str] = None,
        auth_tenant: Optional[str] = None,
        auth_scopes: Optional[list[str]] = None,
        auth_force_refresh: bool = False,
        headers: Optional[Dict[str, str]] = None,
        params: Optional[Dict[str, Any]] = None,
        json_body: Any = None,
        data: Any = None,
        correlation_id: Optional[str] = None,
        capture: Optional[bool] = None,
        timeout: Optional[float] = None,
    ) -> httpx.Response:
        """Make an HTTP request with optional auth injection and redacted capture.

        Args:
            auth_profile: Name of auth profile in AuthBroker config. If provided,
                broker must be configured.
            env: Environment name for profile resolution.
            json_body: JSON payload (serialized as JSON). Preferred over `data` for APIs.
            data: Form payload.
            correlation_id: Optional explicit correlation ID; generated if omitted.
        """
        resolved_url = self._resolve_url(url)
        corr_id = correlation_id or str(uuid.uuid4())
        merged_headers: Dict[str, str] = dict(self.default_headers)
        merged_headers[self.correlation_id_header] = corr_id
        if headers:
            merged_headers.update(headers)

        auth_result: Optional[AuthResult] = None
        if auth_profile:
            if self.broker is None:
                raise ValueError("auth_profile was provided but no AuthBroker is configured")
            auth_result = self.broker.get_auth(
                auth_profile,
                env=env,
                role=auth_role,
                tenant=auth_tenant,
                scopes=auth_scopes,
                force_refresh=auth_force_refresh,
            )
            # Apply auth material (do not overwrite explicit headers the caller set).
            for k, v in auth_result.headers.items():
                merged_headers.setdefault(k, v)
            # Merge cookies/query into request.
            if auth_result.cookies:
                # httpx accepts cookies= separately; we merge into kwargs below.
                pass
            if auth_result.query:
                params = {**auth_result.query, **(params or {})}

        cookies = auth_result.cookies if auth_result and auth_result.cookies else None

        req_kwargs: Dict[str, Any] = {
            "method": method.upper(),
            "url": resolved_url,
            "headers": merged_headers,
            "params": params,
            "timeout": timeout or self.timeout,
        }
        if json_body is not None:
            req_kwargs["json"] = json_body
        if data is not None:
            req_kwargs["data"] = data
        if cookies:
            req_kwargs["cookies"] = cookies

        # Prepare capture record (redacted).
        record = CaptureRecord(
            id=str(uuid.uuid4()),
            timestamp=datetime.now(timezone.utc).isoformat(),
            correlation_id=corr_id,
            method=method.upper(),
            url=resolved_url,
            request_headers=self.redactor.redact_headers(merged_headers),
            request_query=self.redactor.redact_query(params or {}),
            request_body=self._safe_body(json_body if json_body is not None else data),
            auth=auth_result.safe_summary() if auth_result else None,
        )

        started = time.perf_counter()
        try:
            resp = self._client.request(**req_kwargs)
        except Exception as e:
            record.elapsed_ms = round((time.perf_counter() - started) * 1000, 2)
            record.error = f"{e.__class__.__name__}: {e}"
            self._store_record(record, capture)
            raise

        record.elapsed_ms = round((time.perf_counter() - started) * 1000, 2)
        record.response_status = resp.status_code
        record.response_headers = self.redactor.redact_headers(dict(resp.headers))
        record.response_body = self._safe_response_body(resp)
        self._store_record(record, capture)
        return resp

    # ---------- capture ----------

    def _store_record(self, record: CaptureRecord, capture_override: Optional[bool]) -> None:
        should_capture = self.capture_enabled if capture_override is None else capture_override
        self.records.append(record)
        if not should_capture or self.capture_dir is None:
            return
        self.capture_dir.mkdir(parents=True, exist_ok=True)
        # One file per request for easy inspection.
        ts = record.timestamp.replace(":", "").replace("-", "").replace("+00:00", "Z")
        name = f"{ts}_{record.method}_{record.response_status or 'ERR'}_{record.id[:8]}.json"
        path = self.capture_dir / name
        path.write_text(json.dumps(record.to_dict(), indent=2, ensure_ascii=False), encoding="utf-8")

    def _safe_body(self, body: Any) -> Any:
        if body is None:
            return None
        if isinstance(body, (dict, list)):
            redacted = self.redactor.redact_body(body)
            return self._truncate_if_large(redacted)
        if isinstance(body, str):
            return self.redactor.redact_text(body, max_length=4000)
        if isinstance(body, bytes):
            return f"<binary {len(body)} bytes>"
        # For form-encoded dict-like or other objects, stringify safely.
        try:
            if hasattr(body, "items"):
                as_dict = dict(body.items())
                return self._truncate_if_large(self.redactor.redact_body(as_dict))
        except Exception:
            pass
        return f"<{type(body).__name__}>"

    def _safe_response_body(self, resp: httpx.Response) -> Any:
        content_type = resp.headers.get("content-type", "")
        if "json" in content_type:
            try:
                parsed = resp.json()
                return self._truncate_if_large(self.redactor.redact_body(parsed))
            except Exception:
                return self.redactor.redact_text(resp.text, max_length=4000)
        if "text" in content_type or "xml" in content_type or "html" in content_type:
            return self.redactor.redact_text(resp.text, max_length=4000)
        # Binary / unknown
        size = len(resp.content or b"")
        return f"<binary {size} bytes, content-type={content_type}>"

    def _truncate_if_large(self, value: Any) -> Any:
        try:
            raw = json.dumps(value, ensure_ascii=False)
        except Exception:
            return value
        if len(raw.encode("utf-8")) <= self.max_body_capture_bytes:
            return value
        return {
            "_truncated": True,
            "_size_bytes": len(raw.encode("utf-8")),
            "_preview": raw[:2000] + "...",
        }

    def _resolve_url(self, url: str) -> str:
        if url.startswith("http://") or url.startswith("https://"):
            return url
        if self.base_url:
            return f"{self.base_url}/{url.lstrip('/')}"
        return url

    # ---------- reporting helpers ----------

    def last_record(self) -> Optional[CaptureRecord]:
        return self.records[-1] if self.records else None

    def export_records(self, path: str) -> str:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(
            json.dumps([r.to_dict() for r in self.records], indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
        return str(p)
