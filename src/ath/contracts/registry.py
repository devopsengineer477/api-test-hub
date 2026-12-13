from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

from .openapi import load_spec, spec_info


@dataclass
class ContractEntry:
    service: str
    version: Optional[str]
    path: str
    info: Dict[str, Any]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "service": self.service,
            "version": self.version,
            "path": self.path,
            "info": self.info,
        }


class ContractRegistry:
    """File-based registry for API contracts (OpenAPI specs).

    Layout (flexible):
      <root>/
        <service>/
          openapi.yaml              # default/latest
          openapi.json
          v1/
            openapi.yaml
          2024-01-01/
            openapi.yaml

    The registry can also be pointed at explicit spec files via register().
    """

    def __init__(self, root: str = "contracts"):
        self.root = Path(root)
        self._explicit: Dict[str, str] = {}  # service -> path
        self._cache: Dict[str, Dict[str, Any]] = {}

    def register(self, service: str, spec_path: str) -> ContractEntry:
        p = Path(spec_path)
        if not p.is_file():
            raise FileNotFoundError(f"Spec file not found: {spec_path}")
        self._explicit[service] = str(p)
        spec = self.load(service, use_cache=False)
        return ContractEntry(
            service=service,
            version=(spec.get("info") or {}).get("version"),
            path=str(p),
            info=spec_info(spec),
        )

    def load(self, service: str, version: Optional[str] = None, use_cache: bool = True) -> Dict[str, Any]:
        key = f"{service}::{version or '__latest__'}"
        if use_cache and key in self._cache:
            return self._cache[key]
        path = self._resolve_path(service, version)
        spec = load_spec(path)
        spec.setdefault("_registry_service", service)
        spec.setdefault("_registry_version", version)
        self._cache[key] = spec
        return spec

    def get_entry(self, service: str, version: Optional[str] = None) -> ContractEntry:
        path = self._resolve_path(service, version)
        spec = self.load(service, version=version)
        return ContractEntry(
            service=service,
            version=version or (spec.get("info") or {}).get("version"),
            path=path,
            info=spec_info(spec),
        )

    def list_services(self) -> List[str]:
        services = set(self._explicit.keys())
        if self.root.is_dir():
            for child in self.root.iterdir():
                if child.is_dir():
                    services.add(child.name)
        return sorted(services)

    def list_versions(self, service: str) -> List[str]:
        svc_dir = self.root / service
        if not svc_dir.is_dir():
            return []
        versions = []
        for child in sorted(svc_dir.iterdir()):
            if child.is_dir() and self._has_spec(child):
                versions.append(child.name)
        return versions

    def list_entries(self) -> List[Dict[str, Any]]:
        entries: List[Dict[str, Any]] = []
        for svc in self.list_services():
            try:
                entry = self.get_entry(svc)
                e = entry.to_dict()
                e["versions"] = self.list_versions(svc)
                entries.append(e)
            except Exception as ex:
                entries.append({"service": svc, "error": str(ex)})
        return entries

    def _resolve_path(self, service: str, version: Optional[str] = None) -> str:
        if version is None and service in self._explicit:
            return self._explicit[service]

        svc_dir = self.root / service
        if version:
            candidate_dir = svc_dir / version
            if candidate_dir.is_dir():
                found = self._find_spec_file(candidate_dir)
                if found:
                    return str(found)
            # Maybe version is a filename
            for ext in (".yaml", ".yml", ".json"):
                p = svc_dir / f"{version}{ext}"
                if p.is_file():
                    return str(p)
            raise FileNotFoundError(
                f"Contract spec not found for service '{service}' version '{version}' under {svc_dir}"
            )

        # Latest/default: look in service dir
        if svc_dir.is_dir():
            found = self._find_spec_file(svc_dir)
            if found:
                return str(found)

        # Also try root-level <service>.yaml
        for ext in (".yaml", ".yml", ".json"):
            p = self.root / f"{service}{ext}"
            if p.is_file():
                return str(p)

        raise FileNotFoundError(
            f"No contract spec found for service '{service}'. "
            f"Register it or place openapi.yaml under {svc_dir}/"
        )

    def _find_spec_file(self, directory: Path) -> Optional[Path]:
        for name in ("openapi.yaml", "openapi.yml", "openapi.json", "spec.yaml", "spec.yml", "spec.json"):
            p = directory / name
            if p.is_file():
                return p
        # fallback: any yaml/json file
        for p in sorted(directory.iterdir()):
            if p.is_file() and p.suffix.lower() in (".yaml", ".yml", ".json"):
                return p
        return None

    def _has_spec(self, directory: Path) -> bool:
        return self._find_spec_file(directory) is not None
