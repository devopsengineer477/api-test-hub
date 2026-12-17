from __future__ import annotations

import json
import os
import time
from datetime import datetime, timezone
import traceback
from pathlib import Path
from typing import Any, Dict, List, Optional

import yaml
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, model_validator

from ath.auth.broker import AuthBroker
from ath.auth.adapters import ADAPTER_REGISTRY
from ath.auth import adapters as _adapters  # noqa: F401 ensure registered
from ath.flows.loader import load_flow, load_settings
from ath.flows.runner import FlowRunner
from ath.contracts.registry import ContractRegistry
from ath.contracts.openapi import load_spec, list_operations
from ath.contracts.validator import validate_response as validate_contract_response
from ath.contracts.diff import diff_openapi
from ath.contracts.generator import generate_flow_from_openapi
from ath.data.factory import TestDataFactory
from ath.data.masking import PIIMasker
from ath.ai.copilot import AICopilot
from ath.ai.providers import NullProvider, MockProvider, provider_from_settings, describe_llm_settings, OpenAICompatibleProvider
from ath.bruno.parser import load_collection as load_bruno_collection
from ath.bruno.runner import BrunoRunner
from ath.reporting.aggregator import ReportAggregator
from ath.reporting.impact import ImpactAnalyzer
from ath.http.redactor import Redactor


def _project_root() -> Path:
    # Allow override, else use cwd
    return Path(os.environ.get("ATH_PROJECT_ROOT") or os.getcwd()).resolve()


def _settings() -> Dict[str, Any]:
    root = _project_root()
    p = root / "config" / "settings.yaml"
    if not p.exists():
        return {}
    try:
        data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _safe_path(root: Path, rel: str) -> Path:
    """Resolve a path and ensure it's inside root."""
    p = (root / rel).resolve()
    if not str(p).startswith(str(root)):
        raise HTTPException(status_code=400, detail="Invalid path")
    return p


def _read_text_file(root: Path, rel: str) -> str:
    p = _safe_path(root, rel)
    if not p.is_file():
        raise HTTPException(status_code=404, detail=f"File not found: {rel}")
    return p.read_text(encoding="utf-8")


def _write_text_file(root: Path, rel: str, content: str) -> None:
    p = _safe_path(root, rel)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content, encoding="utf-8")


def _list_yaml_files(root: Path, rel_dir: str) -> List[Dict[str, Any]]:
    d = _safe_path(root, rel_dir)
    if not d.exists():
        return []
    items = []
    for p in sorted(d.rglob("*.yaml")):
        items.append(_file_info(root, p))
    for p in sorted(d.rglob("*.yml")):
        items.append(_file_info(root, p))
    # de-dup
    seen = set()
    out = []
    for it in items:
        if it["path"] in seen:
            continue
        seen.add(it["path"])
        out.append(it)
    return out


def _file_info(root: Path, p: Path) -> Dict[str, Any]:
    rel = str(p.resolve().relative_to(root)).replace("\\", "/")
    stat = p.stat()
    return {
        "name": p.name,
        "path": rel,
        "size": stat.st_size,
        "modified": stat.st_mtime,
    }


def _load_yaml_text(text: str) -> Any:
    return yaml.safe_load(text)


app = FastAPI(title="API Test Intelligence Hub", version="0.1.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.exception_handler(Exception)
async def _unhandled(request: Request, exc: Exception):
    # Return JSON errors (useful for frontend)
    if isinstance(exc, HTTPException):
        return JSONResponse(status_code=exc.status_code, content={"ok": False, "error": exc.detail})
    return JSONResponse(
        status_code=500,
        content={"ok": False, "error": str(exc), "type": exc.__class__.__name__},
    )


# ---------- models ----------

class SaveFileRequest(BaseModel):
    path: str
    content: str


class AuthTestRequest(BaseModel):
    profile: str
    env: str = "default"
    config_path: str = "config/auth.yaml"


class FlowRunRequest(BaseModel):
    flow_path: str
    env: Optional[str] = None
    variables: Dict[str, Any] = Field(default_factory=dict)
    auth_config: str = "config/auth.yaml"
    settings_path: str = "config/settings.yaml"
    contracts_root: Optional[str] = "contracts"
    auto_validate_contracts: bool = False
    no_capture: bool = False


class FlowValidateRequest(BaseModel):
    flow_path: str
    env: Optional[str] = None
    settings_path: Optional[str] = "config/settings.yaml"


class ContractValidateRequest(BaseModel):
    spec_path: str
    status_code: int
    body: Any = None
    operation_id: Optional[str] = None
    method: Optional[str] = None
    path: Optional[str] = None
    allow_undocumented_status: bool = False


class ContractDiffRequest(BaseModel):
    old_spec_path: str = ""
    new_spec_path: str = ""
    # backward/compat aliases
    old_path: str = ""
    new_path: str = ""

    def resolved_old(self) -> str:
        return self.old_spec_path or self.old_path

    def resolved_new(self) -> str:
        return self.new_spec_path or self.new_path


class ContractGenerateRequest(BaseModel):
    spec_path: str
    service_name: str
    auth_profile: str = "default"
    env: str = "staging"
    max_operations: int = 20


class DataGenerateRequest(BaseModel):
    spec_path: Optional[str] = None
    operation_id: Optional[str] = None
    method: Optional[str] = None
    path: Optional[str] = None
    seed: int = 42
    overrides: Dict[str, Any] = Field(default_factory=dict)
    # Optional: generate from inline JSON schema (no spec file needed)
    json_schema: Optional[Dict[str, Any]] = None

    @model_validator(mode="before")
    @classmethod
    def _compat_schema_alias(cls, data):
        # Accept legacy 'schema' key (avoids BaseModel.schema attribute shadowing)
        if isinstance(data, dict) and "schema" in data and "json_schema" not in data:
            data = dict(data)
            data["json_schema"] = data.pop("schema")
        return data


class DataMaskRequest(BaseModel):
    data: Any
    mode: str = "anonymize"


class AITriageRequest(BaseModel):
    report_path: str
    llm: str = "none"  # none | mock


class AICoverageRequest(BaseModel):
    spec_path: str
    service_name: Optional[str] = None
    flow_paths: List[str] = Field(default_factory=list)


class AIAskRequest(BaseModel):
    question: str
    top_k: int = 5
    llm: str = "none"
    roots: Optional[List[str]] = None


class AIDraftFromDiffRequest(BaseModel):
    old_spec_path: str = ""
    new_spec_path: str = ""
    old_path: str = ""
    new_path: str = ""

    def resolved_old(self) -> str:
        return self.old_spec_path or self.old_path

    def resolved_new(self) -> str:
        return self.new_spec_path or self.new_path


class BrunoLoadRequest(BaseModel):
    path: str


from ath.bruno.js_sandbox import JsSandboxUnavailable, status as js_sandbox_status


class BrunoRunRequest(BaseModel):
    path: str
    environment: Optional[str] = None
    environment_vars: Dict[str, Any] = Field(default_factory=dict)
    selected: Optional[List[str]] = None
    folder: Optional[str] = None  # run only requests under this rel_path prefix
    stop_on_fail: bool = False
    timeout_seconds: float = 30.0
    dry_run: bool = False  # resolve/preview requests without sending HTTP
    # Optional Auth Broker mapping (MVP): override Bruno auth with hub auth profile(s)
    auth_profile: Optional[str] = None              # default profile for all requests
    auth_profile_env: str = "default"               # env for broker profile resolution
    auth_broker_config: str = "config/auth.yaml"   # broker config path
    request_auth_profiles: Dict[str, str] = Field(default_factory=dict)  # rel_path/name -> profile
    # Run Bruno pre-request/post-response/tests scripts in the isolated JS sandbox (opt-in, default off)
    execute_js: bool = False


# ---------- basic ----------

@app.get("/api/health")
def health():
    root = _project_root()
    return {"ok": True, "project_root": str(root), "version": "0.1.0"}


# ---------- config files ----------

@app.get("/api/config/auth")
def get_auth_config():
    root = _project_root()
    path = "config/auth.yaml"
    content = _read_text_file(root, path)
    return {"ok": True, "path": path, "content": content}


@app.put("/api/config/auth")
def put_auth_config(req: SaveFileRequest):
    root = _project_root()
    # only allow saving to config/auth.yaml
    if req.path not in ("config/auth.yaml", "config\\auth.yaml"):
        raise HTTPException(status_code=400, detail="Only config/auth.yaml can be saved via this endpoint")
    # validate YAML
    try:
        _load_yaml_text(req.content)
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Invalid YAML: {e}")
    _write_text_file(root, "config/auth.yaml", req.content)
    return {"ok": True, "path": "config/auth.yaml"}


@app.get("/api/config/settings")
def get_settings_config():
    root = _project_root()
    path = "config/settings.yaml"
    content = _read_text_file(root, path)
    settings = {}
    try:
        settings = _load_yaml_text(content) or {}
    except Exception:
        settings = {}
    return {"ok": True, "path": path, "content": content, "llm": describe_llm_settings(settings)}


@app.put("/api/config/settings")
def put_settings_config(req: SaveFileRequest):
    root = _project_root()
    if req.path not in ("config/settings.yaml", "config\\settings.yaml"):
        raise HTTPException(status_code=400, detail="Only config/settings.yaml can be saved via this endpoint")
    try:
        _load_yaml_text(req.content)
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Invalid YAML: {e}")
    _write_text_file(root, "config/settings.yaml", req.content)
    return {"ok": True, "path": "config/settings.yaml"}


# ---------- auth ----------

@app.get("/api/auth/adapters")
def list_adapters():
    items = []
    for name, cls in sorted(ADAPTER_REGISTRY.items()):
        items.append({"type": name, "class": f"{cls.__module__}.{cls.__name__}"})
    return {"ok": True, "adapters": items}


@app.get("/api/auth/profiles")
def list_profiles(config_path: str = "config/auth.yaml", env: str = "default"):
    root = _project_root()
    broker = AuthBroker.from_config(str(_safe_path(root, config_path)))
    profiles = []
    for name in broker.list_profiles():
        desc = broker.describe_profile(name, env=env)
        cfg = desc["config"]
        profiles.append({
            "profile": name,
            "type": cfg.get("type"),
            "env": env,
            "config": cfg,
        })
    return {"ok": True, "profiles": profiles, "count": len(profiles)}


@app.get("/api/auth/secrets/check")
def check_auth_secrets(config_path: str = "config/auth.yaml", env: str = "default", profile: Optional[str] = None):
    """Check presence of secret references (env/file/vault) per profile.

    Never returns secret values — only reference names/paths and presence status.
    """
    root = _project_root()
    broker = AuthBroker.from_config(str(_safe_path(root, config_path)))
    if profile:
        try:
            result = broker.check_profile_secrets(profile, env=env)
            return {"ok": True, "config_path": config_path, "env": env, "result": result}
        except Exception as e:
            raise HTTPException(status_code=400, detail=str(e))
    result = broker.check_all_secrets(env=env)
    return {"ok": True, "config_path": config_path, **result}


@app.post("/api/auth/test")
def test_auth(req: AuthTestRequest):
    root = _project_root()
    try:
        broker = AuthBroker.from_config(str(_safe_path(root, req.config_path)))
        result = broker.get_auth(req.profile, env=req.env, force_refresh=True)
        return {
            "ok": True,
            "result": result.safe_summary(),
            "header_names": list(result.headers.keys()),
            "cookie_names": list(result.cookies.keys()),
            "query_names": list(result.query.keys()),
        }
    except Exception as e:
        return {"ok": False, "error": str(e), "type": e.__class__.__name__}


# ---------- flows ----------

@app.get("/api/flows")
def list_flows():
    root = _project_root()
    files = _list_yaml_files(root, "flows")
    # enrich with flow metadata
    out = []
    for f in files:
        meta = {"name": f["name"], "path": f["path"], "size": f["size"], "modified": f["modified"]}
        try:
            data = yaml.safe_load(_read_text_file(root, f["path"])) or {}
            if isinstance(data, dict):
                meta["flow_name"] = data.get("name") or Path(f["name"]).stem
                meta["description"] = data.get("description")
                meta["steps_count"] = len(data.get("steps") or [])
                meta["env"] = data.get("env")
        except Exception:
            pass
        out.append(meta)
    return {"ok": True, "flows": out}


@app.get("/api/flows/content")
def get_flow_content(path: str = Query(...)):
    root = _project_root()
    # constrain to flows dir
    p = _safe_path(root, path)
    flows_dir = _safe_path(root, "flows")
    if not str(p).startswith(str(flows_dir)):
        raise HTTPException(status_code=400, detail="Flow path must be under flows/")
    content = p.read_text(encoding="utf-8")
    return {"ok": True, "path": path, "content": content}


@app.put("/api/flows/content")
def save_flow_content(req: SaveFileRequest):
    root = _project_root()
    p = _safe_path(root, req.path)
    flows_dir = _safe_path(root, "flows")
    if not str(p).startswith(str(flows_dir)):
        raise HTTPException(status_code=400, detail="Flow path must be under flows/")
    # validate yaml
    try:
        data = _load_yaml_text(req.content)
        if not isinstance(data, dict):
            raise ValueError("Flow must be a YAML mapping")
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Invalid YAML: {e}")
    _write_text_file(root, req.path, req.content)
    return {"ok": True, "path": req.path}


@app.post("/api/flows/validate")
def validate_flow(req: FlowValidateRequest):
    root = _project_root()
    from ath.flows.loader import load_flow as _load_flow, load_settings as _load_settings, resolve_base_url
    flow = _load_flow(str(_safe_path(root, req.flow_path)))
    errors = []
    warnings = []
    steps = flow.get("steps") or []
    if not steps:
        errors.append("Flow has no steps")
    seen = set()
    for i, step in enumerate(steps):
        name = step.get("name") or f"step_{i+1}"
        if name in seen:
            errors.append(f"Duplicate step name: '{name}'")
        seen.add(name)
        req_spec = step.get("request") or {}
        if not req_spec:
            errors.append(f"Step '{name}': missing 'request'")
        else:
            if not req_spec.get("url") and not req_spec.get("service") and not req_spec.get("path"):
                errors.append(f"Step '{name}': request must have 'url' or 'service'+'path'")
            if not req_spec.get("method"):
                warnings.append(f"Step '{name}': no method specified (defaults to GET)")
    env_used = None
    if req.settings_path:
        try:
            settings = _load_settings(str(_safe_path(root, req.settings_path)))
            envs = list((settings.get("environments") or {}).keys())
            env_used = req.env or flow.get("default_env") or flow.get("env") or ("local" if "local" in envs else (envs[0] if envs else "default"))
            for step in steps:
                svc = ((step.get("request") or {}).get("service"))
                if svc:
                    try:
                        resolve_base_url(settings, env_used, svc)
                    except Exception as e:
                        errors.append(str(e))
        except Exception as e:
            warnings.append(f"Could not load settings: {e}")

    return {
        "ok": True,
        "valid": len(errors) == 0,
        "flow": flow.get("name"),
        "source": flow.get("_source_path"),
        "steps": len(steps),
        "cleanup_steps": len(flow.get("cleanup") or []),
        "env_used": env_used,
        "errors": errors,
        "warnings": warnings,
    }


@app.post("/api/flows/run")
def run_flow(req: FlowRunRequest):
    root = _project_root()
    # run in project root so relative config/.env paths resolve
    old_cwd = os.getcwd()
    os.chdir(root)
    try:
        broker = AuthBroker.from_config(str(_safe_path(root, req.auth_config)))
        settings = load_settings(str(_safe_path(root, req.settings_path))) if req.settings_path else {}
        contract_registry = ContractRegistry(str(_safe_path(root, req.contracts_root))) if req.contracts_root else None
        runner = FlowRunner(
            broker=broker,
            settings=settings,
            redactor=Redactor.secrets_only(),
            report_dir="reports/flows",
            capture_http=not req.no_capture,
            contract_registry=contract_registry,
            auto_validate_contracts=bool(req.auto_validate_contracts),
        )
        result = runner.run_file(str(_safe_path(root, req.flow_path)), env=req.env, variables=req.variables)
        return {
            "ok": True,
            "result": result.to_dict(),
        }
    except Exception as e:
        return {"ok": False, "error": str(e), "type": e.__class__.__name__, "traceback": traceback.format_exc(limit=5)}
    finally:
        os.chdir(old_cwd)


# ---------- contracts ----------

@app.get("/api/contracts")
def list_contracts(root_dir: str = "contracts"):
    root = _project_root()
    reg = ContractRegistry(str(_safe_path(root, root_dir)))
    return {"ok": True, "root": root_dir, "services": reg.list_entries()}


@app.get("/api/contracts/spec")
def get_contract_spec(path: str):
    root = _project_root()
    p = _safe_path(root, path)
    content = p.read_text(encoding="utf-8")
    spec = load_spec(str(p))
    ops = list_operations(spec)
    return {
        "ok": True,
        "path": path,
        "content": content,
        "info": spec.get("info") or {},
        "operations": ops,
    }


@app.post("/api/contracts/validate")
def contract_validate(req: ContractValidateRequest):
    root = _project_root()
    spec = load_spec(str(_safe_path(root, req.spec_path)))
    result = validate_contract_response(
        spec,
        status_code=req.status_code,
        body=req.body,
        operation_id=req.operation_id,
        method=req.method,
        path=req.path,
        allow_undocumented_status=req.allow_undocumented_status,
    )
    return {"ok": True, "result": result.to_dict()}


@app.post("/api/contracts/diff")
def contract_diff(req: ContractDiffRequest):
    root = _project_root()
    old_path = req.resolved_old()
    new_path = req.resolved_new()
    if not old_path or not new_path:
        raise HTTPException(status_code=400, detail="Both old_spec_path and new_spec_path (or old_path/new_path) are required")
    old = load_spec(str(_safe_path(root, old_path)))
    new = load_spec(str(_safe_path(root, new_path)))
    report = diff_openapi(old, new)
    return {"ok": True, "report": report.to_dict(), "markdown": report.to_markdown()}


@app.post("/api/contracts/generate")
def contract_generate(req: ContractGenerateRequest):
    root = _project_root()
    spec = load_spec(str(_safe_path(root, req.spec_path)))
    flow = generate_flow_from_openapi(
        spec,
        service_name=req.service_name,
        auth_profile=req.auth_profile,
        env=req.env,
        max_operations=req.max_operations,
    )
    flow["_draft"] = {
        "status": "draft",
        "generated_by": "ath.ui",
        "source_spec": req.spec_path,
        "review_required": True,
    }
    return {"ok": True, "flow": flow, "yaml": yaml.safe_dump(flow, sort_keys=False, allow_unicode=True)}


# ---------- data ----------

@app.post("/api/data/generate")
def data_generate(req: DataGenerateRequest):
    root = _project_root()
    factory = TestDataFactory(seed=req.seed)
    if req.json_schema:
        payload = factory.from_schema(req.json_schema, overrides=req.overrides or None)
        return {"ok": True, "payload": payload, "source": "json_schema"}
    if req.spec_path:
        spec = load_spec(str(_safe_path(root, req.spec_path)))
        payload = factory.from_openapi_request(
            spec,
            operation_id=req.operation_id,
            method=req.method,
            path=req.path,
            overrides=req.overrides or None,
        )
        return {"ok": True, "payload": payload, "source": "openapi"}

    customer = factory.build_customer()
    order = factory.build_order()
    invoice = factory.build_invoice()
    payment = factory.build_payment()
    return {
        "ok": True,
        "payload": {"customer": customer, "order": order, "invoice": invoice, "payment": payment},
        "graph": factory.snapshot(),
        "source": "sample",
    }


@app.post("/api/data/mask")
def data_mask(req: DataMaskRequest):
    masker = PIIMasker(mode=req.mode)
    masked = masker.mask_record(req.data)
    return {"ok": True, "masked": masked, "mode": req.mode}


# ---------- LLM settings (optional) ----------

class LLMSettingsRequest(BaseModel):
    enabled: bool = False
    provider: str = "openai_compatible"
    base_url: str = ""
    model: str = ""
    api_key_env: str = "ATH_LLM_API_KEY"
    temperature: float = 0.2
    timeout_seconds: int = 30


@app.get("/api/config/llm")
def get_llm_settings():
    settings = _settings()
    return {"ok": True, "llm": describe_llm_settings(settings), "raw": (settings.get("llm") or {})}


@app.put("/api/config/llm")
def put_llm_settings(req: LLMSettingsRequest):
    root = _project_root()
    path = root / "config" / "settings.yaml"
    settings = {}
    if path.exists():
        try:
            settings = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        except Exception as e:
            raise HTTPException(status_code=400, detail=f"Could not parse settings.yaml: {e}")
    if not isinstance(settings, dict):
        settings = {}
    # Never store a raw api key; only store the env var name.
    settings["llm"] = {
        "enabled": bool(req.enabled),
        "provider": (req.provider or "openai_compatible").strip(),
        "base_url": (req.base_url or "").strip(),
        "model": (req.model or "").strip(),
        "api_key_env": (req.api_key_env or "ATH_LLM_API_KEY").strip(),
        "temperature": float(req.temperature),
        "timeout_seconds": int(req.timeout_seconds),
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(settings, sort_keys=False, allow_unicode=True), encoding="utf-8")
    return {"ok": True, "llm": describe_llm_settings(settings), "saved": "config/settings.yaml"}


@app.post("/api/ai/test-llm")
def test_llm():
    # Test the configured LLM provider with a tiny prompt. Never returns the API key.
    settings = _settings()
    provider = provider_from_settings(settings)
    desc = describe_llm_settings(settings)
    if not desc.get("enabled"):
        return {"ok": False, "provider": desc.get("provider"), "error": "LLM is disabled in settings. Enable it and save settings first.", "llm": desc}
    if not getattr(provider, "is_available", lambda: False)():
        return {"ok": False, "provider": getattr(provider, "name", "unknown"), "error": "LLM provider is not available (check base_url/model/api_key_env).", "llm": desc}
    try:
        # Minimal prompt; no user data.
        reply = provider.generate("Reply with exactly: ATH_LLM_OK", system="You are a healthcheck endpoint. Reply briefly.", temperature=0)
        # Only return a short preview (safe).
        preview = (reply or "").strip()[:200]
        return {"ok": True, "provider": getattr(provider, "name", "unknown"), "model": desc.get("model"), "reply_preview": preview, "llm": desc}
    except Exception as e:
        return {"ok": False, "provider": getattr(provider, "name", "unknown"), "error": str(e), "llm": desc}


# ---------- AI ----------

def _get_copilot(llm: str = "none", roots: Optional[List[str]] = None) -> AICopilot:
    llm = (llm or "none").strip().lower()
    if llm in ("mock", "test"):
        provider = MockProvider()
    elif llm in ("configured", "settings", "openai", "openai_compatible", "openai-compatible"):
        provider = provider_from_settings(_settings())
    else:
        provider = NullProvider()
    return AICopilot(provider=provider, roots=roots)


def _triage_markdown_from_result(result: Dict[str, Any]) -> str:
    lines = []
    lines.append(f"# Triage: {result.get('flow_name')}")
    lines.append("")
    status = result.get('status') or result.get('flow_status')
    report_path = result.get('report_path') or result.get('report_source')
    lines.append(f"- Status: **{status}**")
    lines.append(f"- Failed step: `{result.get('failed_step')}`")
    lines.append(f"- Correlation ID: `{result.get('correlation_id')}`")
    lines.append(f"- Report: `{report_path}`")
    lines.append(f"- Mode: `{result.get('mode')}`")
    lines.append("")
    for i, f in enumerate(result.get("findings") or [], 1):
        lines.append(f"## Finding {i}: {f.get('category')} ({f.get('confidence')} confidence)")
        lines.append("")
        lines.append(f.get("summary") or "")
        lines.append("")
        ev = f.get("evidence") or []
        if ev:
            lines.append("**Evidence**")
            for e in ev:
                lines.append(f"- {e}")
            lines.append("")
        actions = f.get("recommended_actions") or []
        if actions:
            lines.append("**Recommended actions**")
            for a in actions:
                lines.append(f"- {a}")
            lines.append("")
    llm = result.get("llm_summary")
    if llm:
        lines.append("## LLM summary (grounded, review required)")
        lines.append("")
        lines.append(str(llm))
        lines.append("")
    return "\n".join(lines)


@app.post("/api/ai/triage")
def ai_triage(req: AITriageRequest):
    root = _project_root()
    os.chdir(root)
    copilot = _get_copilot(req.llm)
    use_llm = (req.llm or "none").strip().lower() not in ("none", "null", "off", "disabled", "")
    # Only enrich when the provider is actually available.
    if use_llm and not getattr(copilot.provider, "is_available", lambda: False)():
        use_llm = False
    result = copilot.triage_report(str(_safe_path(root, req.report_path)), enrich_with_llm=use_llm)
    markdown = _triage_markdown_from_result(result)
    return {"ok": True, "result": result, "markdown": markdown, "provider": getattr(copilot.provider, "name", "unknown"), "llm_used": use_llm}


@app.post("/api/ai/coverage")
def ai_coverage(req: AICoverageRequest):
    root = _project_root()
    os.chdir(root)
    copilot = _get_copilot()
    flow_paths = [str(_safe_path(root, p)) for p in req.flow_paths]
    result = copilot.coverage_from_spec(str(_safe_path(root, req.spec_path)), service_name=req.service_name, flow_paths=flow_paths)
    return {"ok": True, "result": result}


@app.post("/api/ai/ask")
def ai_ask(req: AIAskRequest):
    root = _project_root()
    os.chdir(root)
    copilot = _get_copilot(req.llm, roots=req.roots)
    use_llm = (req.llm or "none").strip().lower() not in ("none", "null", "off", "disabled", "")
    if use_llm and not getattr(copilot.provider, "is_available", lambda: False)():
        use_llm = False
    ans = copilot.ask(req.question, top_k=req.top_k, use_llm=use_llm)
    return {"ok": True, "result": ans.to_dict(), "provider": getattr(copilot.provider, "name", "unknown"), "llm_used": use_llm}


@app.post("/api/ai/draft-from-diff")
def ai_draft_from_diff(req: AIDraftFromDiffRequest):
    root = _project_root()
    old_path = req.resolved_old()
    new_path = req.resolved_new()
    if not old_path or not new_path:
        raise HTTPException(status_code=400, detail="Both old_spec_path and new_spec_path (or old_path/new_path) are required")
    copilot = _get_copilot()
    result = copilot.draft_tests_from_diff(str(_safe_path(root, old_path)), str(_safe_path(root, new_path)))
    return {"ok": True, "result": result}


# ---------- reports / dashboard ----------

@app.get("/api/reports/runs")
def list_runs():
    root = _project_root()
    agg = ReportAggregator(reports_dir=str(root / "reports" / "flows"), contracts_dir=str(root / "contracts"), flows_dir=str(root / "flows"))
    runs = agg.load_flow_runs()
    # return summary list (not full bodies)
    items = []
    for r in reversed(runs):  # newest first
        items.append({
            "flow_name": r.get("flow_name"),
            "status": r.get("status"),
            "env": r.get("env"),
            "started_at": r.get("started_at"),
            "duration_ms": r.get("duration_ms"),
            "correlation_id": r.get("correlation_id"),
            "report_path": r.get("_source_path", "").replace(str(root).replace("\\", "/") + "/", "").replace(str(root) + "\\", "").replace(str(root) + "/", ""),
            "failed_step": next((s.get("name") for s in (r.get("steps") or []) if s.get("status") in ("failed", "error")), None),
            "steps_count": len(r.get("steps") or []),
        })
    # normalize report_path to relative
    for it in items:
        rp = it["report_path"]
        try:
            p = Path(rp)
            if p.is_absolute():
                it["report_path"] = str(p.relative_to(root)).replace("\\", "/")
        except Exception:
            pass
    return {"ok": True, "runs": items, "count": len(items)}


@app.get("/api/reports/run")
def get_run(path: str):
    root = _project_root()
    p = _safe_path(root, path)
    data = json.loads(p.read_text(encoding="utf-8"))
    return {"ok": True, "report": data, "path": path}


@app.get("/api/reports/dashboard")
def get_dashboard(changed_service: Optional[str] = None):
    root = _project_root()
    agg = ReportAggregator(reports_dir=str(root / "reports" / "flows"), contracts_dir=str(root / "contracts"), flows_dir=str(root / "flows"))
    summary = agg.build_summary()
    analyzer = ImpactAnalyzer(flows_dir=str(root / "flows"), contracts_dir=str(root / "contracts"))
    impact = analyzer.build_service_flow_map()
    if changed_service:
        services = [s.strip() for s in changed_service.split(",") if s.strip()]
        impact_detail = analyzer.impacted_by_services(services)
        impact["changed_services"] = services
        impact["impacted_flows"] = impact_detail.get("impacted_flows", [])
        impact["impacted_count"] = impact_detail.get("impacted_count", 0)
    return {"ok": True, "summary": summary, "impact": impact}


@app.get("/api/reports/impact")
def get_impact(service: Optional[str] = None, contract: Optional[str] = None):
    root = _project_root()
    analyzer = ImpactAnalyzer(flows_dir=str(root / "flows"), contracts_dir=str(root / "contracts"))
    if contract:
        return {"ok": True, "result": analyzer.impacted_by_contract(contract)}
    if service:
        services = [s.strip() for s in service.split(",") if s.strip()]
        return {"ok": True, "result": analyzer.impacted_by_services(services)}
    return {"ok": True, "result": analyzer.build_service_flow_map()}


# ---------- Bruno collections (MVP) ----------

def _resolve_user_path(raw: str) -> Path:
    # Resolve a user-supplied path. Allows absolute paths (local tool) and project-relative paths.
    if not raw or not str(raw).strip():
        raise HTTPException(status_code=400, detail="Path is required")
    p = Path(raw).expanduser()
    if not p.is_absolute():
        p = (_project_root() / p).resolve()
    else:
        p = p.resolve()
    return p


def _redact_collection_for_ui(collection: Dict[str, Any]) -> Dict[str, Any]:
    # Remove bulky/sensitive-ish internals before sending to UI.
    out = dict(collection)
    redactor = Redactor()
    defaults = dict(out.get("collection_defaults") or {})
    defaults.pop("scripts", None)
    defaults.pop("tests", None)
    # redact auth in defaults
    dauth = dict(defaults.get("auth") or {})
    for k in list(dauth.keys()):
        if k.lower() in ("token", "password", "value", "secret", "apikey", "api_key", "client_secret", "access_token", "refresh_token") or redactor._is_sensitive_name(k):
            dauth[k] = "***"
    if dauth:
        defaults["auth"] = dauth
    if defaults.get("headers"):
        defaults["headers"] = redactor.redact_headers(dict(defaults.get("headers") or {}))
    out["collection_defaults"] = defaults

    clean_reqs = []
    for r in (out.get("requests") or []):
        rr = dict(r)  # scripts/tests are sent so the Scripts/Tests editor can show and edit them
        auth = dict(rr.get("auth") or {})
        for k in list(auth.keys()):
            if k.lower() in ("token", "password", "value", "secret", "apikey", "api_key", "client_secret", "access_token", "refresh_token"):
                auth[k] = "***"
        rr["auth"] = auth
        clean_reqs.append(rr)
    out["requests"] = clean_reqs

    # Redact env variable values that look sensitive (names only are safe to show)
    redactor = Redactor()
    clean_envs = []
    for env in (out.get("environments") or []):
        e = dict(env)
        vars_in = dict(e.get("variables") or {})
        safe_vars = {}
        for k, v in vars_in.items():
            if redactor._is_sensitive_name(k):
                safe_vars[k] = "***"
            else:
                safe_vars[k] = v
        e["variables"] = safe_vars
        clean_envs.append(e)
    out["environments"] = clean_envs
    return out


def _bruno_mappings_path() -> Path:
    return _project_root() / "config" / "bruno_mappings.json"


def _load_bruno_mappings() -> Dict[str, Any]:
    p = _bruno_mappings_path()
    if not p.exists():
        return {"version": 1, "presets": {}}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return {"version": 1, "presets": {}}
        data.setdefault("version", 1)
        if not isinstance(data.get("presets"), dict):
            data["presets"] = {}
        return data
    except Exception:
        return {"version": 1, "presets": {}}


def _save_bruno_mappings(data: Dict[str, Any]) -> None:
    p = _bruno_mappings_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


def _sanitize_preset_name(name: str) -> str:
    name = (name or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="Preset name is required")
    if len(name) > 80:
        raise HTTPException(status_code=400, detail="Preset name too long (max 80 chars)")
    # allow letters/numbers/space/._-
    import re as _re
    if not _re.fullmatch(r"[A-Za-z0-9 _.\-]+", name):
        raise HTTPException(status_code=400, detail="Preset name may contain only letters, numbers, space, dot, underscore, and hyphen")
    return name


class BrunoMappingPresetRequest(BaseModel):
    name: str
    collection_path: Optional[str] = None
    environment: Optional[str] = None
    auth_profile: Optional[str] = None
    auth_profile_env: str = "default"
    request_auth_profiles: Dict[str, str] = Field(default_factory=dict)


@app.get("/api/bruno/mapping-presets")
def bruno_mapping_presets():
    data = _load_bruno_mappings()
    presets = []
    for name, p in (data.get("presets") or {}).items():
        if not isinstance(p, dict):
            continue
        presets.append({
            "name": name,
            "collection_path": p.get("collection_path"),
            "environment": p.get("environment"),
            "auth_profile": p.get("auth_profile"),
            "auth_profile_env": p.get("auth_profile_env", "default"),
            "request_auth_profiles": p.get("request_auth_profiles") or {},
            "updated_at": p.get("updated_at"),
        })
    presets.sort(key=lambda x: (x.get("name") or "").lower())
    return {"ok": True, "presets": presets, "count": len(presets)}


@app.post("/api/bruno/mapping-presets")
def bruno_save_mapping_preset(req: BrunoMappingPresetRequest):
    name = _sanitize_preset_name(req.name)
    data = _load_bruno_mappings()
    presets = data.setdefault("presets", {})
    # store only safe mapping metadata (no secrets)
    clean_map = {}
    for k, v in (req.request_auth_profiles or {}).items():
        if not k or not isinstance(k, str):
            continue
        if v is None:
            continue
        vs = str(v).strip()
        if not vs:
            continue
        clean_map[k] = vs
    presets[name] = {
        "name": name,
        "collection_path": (req.collection_path or "").strip() or None,
        "environment": (req.environment or "").strip() or None,
        "auth_profile": (req.auth_profile or "").strip() or None,
        "auth_profile_env": (req.auth_profile_env or "default").strip() or "default",
        "request_auth_profiles": clean_map,
        "updated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    _save_bruno_mappings(data)
    return {"ok": True, "preset": presets[name], "path": str(_bruno_mappings_path().relative_to(_project_root())).replace("\\", "/")}


@app.delete("/api/bruno/mapping-presets")
def bruno_delete_mapping_preset(name: str):
    name = _sanitize_preset_name(name)
    data = _load_bruno_mappings()
    presets = data.setdefault("presets", {})
    if name not in presets:
        raise HTTPException(status_code=404, detail=f"Preset not found: {name}")
    del presets[name]
    _save_bruno_mappings(data)
    return {"ok": True, "deleted": name}


@app.get("/api/bruno/mapping-preset")
def bruno_get_mapping_preset(name: str):
    name = _sanitize_preset_name(name)
    data = _load_bruno_mappings()
    preset = (data.get("presets") or {}).get(name)
    if not preset:
        raise HTTPException(status_code=404, detail=f"Preset not found: {name}")
    return {"ok": True, "preset": preset}


@app.get("/api/bruno/reports")
def bruno_reports(limit: int = 50):
    root = _project_root()
    reports_dir = root / "reports" / "bruno"
    items = []
    if reports_dir.exists():
        for p in sorted(reports_dir.glob("*.json"), key=lambda x: x.stat().st_mtime, reverse=True)[: max(0, min(limit, 200))]:
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
            except Exception:
                continue
            coll = data.get("collection")
            coll_name = (coll.get("name") if isinstance(coll, dict) else coll) or p.stem
            env = data.get("environment")
            env_name = (env.get("name") if isinstance(env, dict) else env)
            items.append({
                "name": coll_name,
                "path": str(p.relative_to(root)).replace("\\", "/"),
                "started_at": data.get("started_at"),
                "duration_ms": data.get("duration_ms"),
                "ok": data.get("ok"),
                "counts": data.get("counts") or {},
                "environment": env_name,
            })
    return {"ok": True, "reports": items, "count": len(items)}


@app.get("/api/bruno/report")
def bruno_report(path: str):
    root = _project_root()
    p = _safe_path(root, path)
    # constrain to reports/bruno for safety
    try:
        p.resolve().relative_to((root / "reports" / "bruno").resolve())
    except Exception:
        raise HTTPException(status_code=400, detail="Bruno report path must be under reports/bruno/")
    data = json.loads(p.read_text(encoding="utf-8"))
    return {"ok": True, "report": data, "path": path}


@app.get("/api/bruno/report/export")
def bruno_report_export(path: str, format: str = "html"):
    root = _project_root()
    p = _safe_path(root, path)
    try:
        p.resolve().relative_to((root / "reports" / "bruno").resolve())
    except Exception:
        raise HTTPException(status_code=400, detail="Bruno report path must be under reports/bruno/")
    report = json.loads(p.read_text(encoding="utf-8"))

    from ath.bruno.report import to_junit_xml, to_html, to_markdown
    fmt = (format or "html").lower().strip()
    if fmt in ("junit", "xml"):
        content = to_junit_xml(report)
        media_type = "application/xml"
        ext = "junit.xml"
    elif fmt in ("md", "markdown"):
        content = to_markdown(report)
        media_type = "text/markdown; charset=utf-8"
        ext = "md"
    elif fmt in ("html",):
        content = to_html(report)
        media_type = "text/html; charset=utf-8"
        ext = "html"
    else:
        raise HTTPException(status_code=400, detail="Unsupported format. Use junit, html, or md.")

    filename = p.stem + f".{ext}"
    return Response(
        content=content,
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


# ---------- recently loaded Bruno collections (re-run list) ----------
RECENT_BRUNO_MAX = 30


def _recent_file() -> Path:
    return _project_root() / "config" / "bruno_recent.json"


def _read_recent() -> List[Dict[str, Any]]:
    f = _recent_file()
    if not f.exists():
        return []
    try:
        data = json.loads(f.read_text(encoding="utf-8"))
    except Exception:
        return []
    return [d for d in data if isinstance(d, dict) and d.get("path")] if isinstance(data, list) else []


def _record_recent(path: Path, name: Optional[str] = None, env: Optional[str] = None) -> None:
    """Remember a collection (most recent first). Never raises: this is a convenience list."""
    try:
        key = str(path)
        items = _read_recent()
        prev = next((d for d in items if d.get("path") == key), {})
        entry = {
            "path": key,
            "name": name or prev.get("name") or path.stem,
            "last_used_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "last_env": env or prev.get("last_env"),
        }
        items = [entry] + [d for d in items if d.get("path") != key]
        f = _recent_file()
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps(items[:RECENT_BRUNO_MAX], indent=2), encoding="utf-8")
    except Exception:
        pass


@app.get("/api/bruno/recent")
def bruno_recent():
    items = []
    for d in _read_recent():
        items.append({**d, "exists": Path(d["path"]).exists()})
    return {"ok": True, "collections": items}


class BrunoRecentRemove(BaseModel):
    path: str


@app.post("/api/bruno/recent/remove")
def bruno_recent_remove(req: BrunoRecentRemove):
    items = [d for d in _read_recent() if d.get("path") != req.path]
    f = _recent_file()
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(items, indent=2), encoding="utf-8")
    return {"ok": True, "count": len(items)}


@app.post("/api/bruno/load")
def bruno_load(req: BrunoLoadRequest):
    p = _resolve_user_path(req.path)
    if not p.exists():
        raise HTTPException(status_code=404, detail=f"Path not found: {p}")
    try:
        collection = load_bruno_collection(p)
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Failed to load Bruno collection: {e}")
    _record_recent(p, name=(collection.get("name") if isinstance(collection, dict) else None))
    return {"ok": True, "collection": _redact_collection_for_ui(collection)}


@app.post("/api/bruno/preview")
def bruno_preview(req: BrunoRunRequest):
    # Force dry-run: resolve/preview requests without sending HTTP.
    req.dry_run = True
    return bruno_run(req)


@app.get("/api/bruno/js-sandbox")
def bruno_js_sandbox_status():
    return js_sandbox_status()


@app.post("/api/bruno/run")
def bruno_run(req: BrunoRunRequest):
    p = _resolve_user_path(req.path)
    if not p.exists():
        raise HTTPException(status_code=404, detail=f"Path not found: {p}")
    if not req.dry_run:
        _record_recent(p, env=req.environment)
    runner = BrunoRunner(redactor=Redactor(), timeout_seconds=req.timeout_seconds)

    # Optional Auth Broker (only when mapping is requested)
    broker = None
    if req.auth_profile or req.request_auth_profiles:
        try:
            broker = AuthBroker.from_config(str(_safe_path(_project_root(), req.auth_broker_config)))
        except Exception as e:
            return {"ok": False, "error": f"Failed to load Auth Broker config: {e}", "type": e.__class__.__name__}

    try:
        report = runner.run_collection(
            p,
            environment=req.environment,
            environment_vars=req.environment_vars or None,
            selected=req.selected or None,
            folder=req.folder or None,
            stop_on_fail=req.stop_on_fail,
            timeout_seconds=req.timeout_seconds,
            dry_run=bool(req.dry_run),
            auth_broker=broker,
            auth_profile_default=req.auth_profile,
            auth_profile_env=req.auth_profile_env or "default",
            request_auth_profiles=req.request_auth_profiles or None,
            execute_js=bool(req.execute_js),
        )
    except JsSandboxUnavailable as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        return {"ok": False, "error": str(e), "type": e.__class__.__name__, "traceback": traceback.format_exc(limit=5)}

    # Redact environment variable values in report (best-effort safety)
    try:
        redactor = Redactor()
        env_info = (report.get("environment") or {}).get("info") or {}
        secret_values = []
        if isinstance(env_info, dict) and isinstance(env_info.get("variables"), dict):
            for k, v in env_info["variables"].items():
                if redactor._is_sensitive_name(k) and isinstance(v, str) and len(v) >= 4:
                    secret_values.append(v)
            env_info["variables"] = {k: ("***" if redactor._is_sensitive_name(k) else v) for k, v in env_info["variables"].items()}
        if isinstance(report.get("variables"), dict):
            for k, v in report["variables"].items():
                if redactor._is_sensitive_name(k) and isinstance(v, str) and len(v) >= 4:
                    secret_values.append(v)
            report["variables"] = {k: ("***" if redactor._is_sensitive_name(k) else v) for k, v in report["variables"].items()}

        # also mask known secret values in the whole report (best-effort)
        if secret_values:
            def _mask_known(obj):
                if isinstance(obj, str):
                    out = obj
                    for sv in secret_values:
                        if sv and sv in out:
                            out = out.replace(sv, "***REDACTED***")
                    return out
                if isinstance(obj, list):
                    return [_mask_known(x) for x in obj]
                if isinstance(obj, dict):
                    return {k: _mask_known(v) for k, v in obj.items()}
                return obj
            report["results"] = _mask_known(report.get("results"))
    except Exception:
        pass

    # Save report to reports/bruno/ (skip dry-run previews to avoid polluting history)
    root = _project_root()
    if not req.dry_run:
        reports_dir = root / "reports" / "bruno"
        reports_dir.mkdir(parents=True, exist_ok=True)
        ts = time.strftime("%Y%m%dT%H%M%S", time.gmtime())
        safe_name = "".join(c if c.isalnum() or c in ("-", "_") else "_" for c in (report.get("collection", {}).get("name") or "collection"))[:60]
        report_path = reports_dir / f"{ts}_{safe_name}.json"
    if not req.dry_run:
        try:
            report_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
            report["report_path"] = str(report_path.relative_to(root)).replace("\\", "/")
        except Exception:
            report["report_path"] = None
    else:
        report["report_path"] = None
    return report


# ---------- Bruno save (editable copy) ----------

class BrunoSaveRequest(BaseModel):
    source_path: Optional[str] = None
    new_name: str
    save_dir: str = "collections"  # relative to project root
    collection: Dict[str, Any] = Field(default_factory=dict)


@app.post("/api/bruno/save")
def bruno_save(req: BrunoSaveRequest):
    root = _project_root()
    name = (req.new_name or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="new_name is required")
    # sanitize folder name
    import re as _re
    safe = _re.sub(r'[\\/:*?"<>|]+', '-', name).strip().strip('.')
    safe = _re.sub(r'\s+', '-', safe)[:80] or 'collection'
    save_dir = (req.save_dir or "collections").strip().strip('/')
    if not save_dir:
        save_dir = "collections"
    dest = _safe_path(root, save_dir) / safe
    # don't overwrite existing dir unexpectedly
    if dest.exists():
        # add suffix
        i = 2
        while ( _safe_path(root, save_dir) / f"{safe}-{i}" ).exists():
            i += 1
        dest = _safe_path(root, save_dir) / f"{safe}-{i}"
        safe = dest.name

    collection = req.collection or {}
    if not isinstance(collection, dict):
        raise HTTPException(status_code=400, detail="collection must be an object")

    # ensure minimal shape
    collection = dict(collection)
    collection['name'] = name

    # raw (unscrubbed) environments: fidelity mode keeps the original value for masked '***' entries
    raw_envs = [dict(e) for e in (collection.get('environments') or []) if isinstance(e, dict)]

    # scrub masked secret placeholders from environments before writing
    envs = []
    for env in (collection.get('environments') or []):
        if not isinstance(env, dict):
            continue
        e = dict(env)
        vars_in = dict(e.get('variables') or {})
        cleaned = {}
        for k, v in vars_in.items():
            if v == '***' or v == '***REDACTED***':
                # masked value - keep key but empty (secret remains in secrets list)
                cleaned[k] = ''
            else:
                cleaned[k] = v
        e['variables'] = cleaned
        envs.append(e)
    collection['environments'] = envs

    # Fidelity mode: copy the original folder/zip and rewrite only edited files
    src = Path(req.source_path).expanduser() if req.source_path else None
    if src is not None and (src.is_dir() or (src.is_file() and src.suffix.lower() == '.zip')):
        from ath.bruno.save_copy import save_collection_copy
        try:
            summary = save_collection_copy(src, {"requests": collection.get('requests') or [], "environments": raw_envs}, dest, name)
        except FileNotFoundError as e:
            raise HTTPException(status_code=404, detail=str(e))
        except Exception as e:
            raise HTTPException(status_code=400, detail=f"save failed: {e}")
        out = dest
        rel = str(out.resolve().relative_to(root)).replace('\\', '/')
        return {
            "ok": True,
            "mode": "fidelity",
            "name": name,
            "saved_path": rel,
            "absolute_path": str(out.resolve()),
            "requests_count": len(collection.get('requests') or []),
            "environments_count": len(collection.get('environments') or []),
            "summary": summary,
        }

    from ath.bruno.writer import write_collection_yaml
    out = write_collection_yaml(collection, dest, new_name=name)
    rel = str(out.resolve().relative_to(root)).replace('\\', '/')
    return {
        "ok": True,
        "mode": "yaml-copy",
        "name": name,
        "saved_path": rel,
        "absolute_path": str(out.resolve()),
        "requests_count": len(collection.get('requests') or []),
        "environments_count": len(collection.get('environments') or []),
    }


# ---------- static frontend (SPA) ----------

# Prefer the bundled static build (shipped in repo/snapshot) over the local vite dist.
_FRONTEND_CANDIDATES = [
    Path(__file__).resolve().parent / "static",          # bundled (not excluded from snapshots)
    Path(__file__).resolve().parent / "frontend" / "dist", # local vite build output
]


def _frontend_dist() -> Path:
    for p in _FRONTEND_CANDIDATES:
        if (p / "index.html").is_file():
            return p
    # default to bundled location (so the error message points somewhere stable)
    return _FRONTEND_CANDIDATES[0]


@app.get("/")
def serve_root():
    dist = _frontend_dist()
    index = dist / "index.html"
    if index.is_file():
        return FileResponse(str(index))
    return HTMLResponse(
        """<html><body style='font-family:system-ui;padding:40px;max-width:860px;margin:0 auto;line-height:1.5'>
        <h1>API Test Intelligence Hub</h1>
        <p>The API is running, but the frontend UI build was not found.</p>
        <p><a href='/api/health'>Health check (API is up)</a></p>
        <h3>Fix</h3>
        <ol>
          <li>If you have the prebuilt UI folder <code>src/ath/ui/static/</code> (index.html + assets), make sure it was copied with the project.</li>
          <li>Or build the frontend (requires Node.js/npm):<br>
            <pre style='background:#f6f6f6;padding:12px;border-radius:8px'>cd src/ath/ui/frontend
npm install
npm run build</pre>
            This outputs to <code>src/ath/ui/static/</code>.</li>
        </ol>
        <p>Then refresh this page.</p>
        </body></html>"""
    )


def _mount_frontend():
    dist = _frontend_dist()
    if dist.is_dir():
        assets = dist / "assets"
        if assets.is_dir():
            # avoid double-mount on reloads
            if not any(getattr(r, "name", None) == "assets" for r in app.routes):
                app.mount("/assets", StaticFiles(directory=str(assets)), name="assets")


_mount_frontend()


@app.get("/{full_path:path}")
def spa_fallback(full_path: str):
    # Don't intercept API routes
    if full_path.startswith("api/") or full_path == "api":
        raise HTTPException(status_code=404, detail="Not found")
    dist = _frontend_dist()
    # Serve actual file if it exists in dist
    candidate = (dist / full_path).resolve()
    if str(candidate).startswith(str(dist.resolve())) and candidate.is_file():
        return FileResponse(str(candidate))
    # SPA fallback
    index = dist / "index.html"
    if index.is_file():
        return FileResponse(str(index))
    raise HTTPException(status_code=404, detail="Not found")


def main():
    import uvicorn
    port = int(os.environ.get("PORT", "8000"))
    uvicorn.run("ath.ui.server:app", host="0.0.0.0", port=port, reload=False)


if __name__ == "__main__":
    main()
