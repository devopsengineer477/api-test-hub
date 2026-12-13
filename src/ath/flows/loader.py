from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, Optional

import yaml


class FlowLoadError(ValueError):
    pass


def _load_yaml(path: str) -> Dict[str, Any]:
    p = Path(path)
    if not p.is_file():
        raise FlowLoadError(f"File not found: {path}")
    try:
        data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    except Exception as e:
        raise FlowLoadError(f"Failed to parse YAML '{path}': {e}") from e
    if not isinstance(data, dict):
        raise FlowLoadError(f"YAML root must be a mapping: {path}")
    return data


def load_flow(path: str) -> Dict[str, Any]:
    """Load a flow definition from YAML."""
    data = _load_yaml(path)
    if not data.get("name"):
        # Default to filename
        data["name"] = Path(path).stem
    if "steps" not in data or not isinstance(data.get("steps"), list):
        raise FlowLoadError(f"Flow '{path}' must contain a 'steps' list")
    data.setdefault("variables", {})
    data.setdefault("cleanup", [])
    data.setdefault("defaults", {})
    data["_source_path"] = str(path)
    return data


def load_settings(path: str) -> Dict[str, Any]:
    """Load settings.yaml (environments, services, reporting)."""
    data = _load_yaml(path)
    data.setdefault("environments", {})
    data.setdefault("reporting", {})
    data["_source_path"] = str(path)
    return data


def resolve_base_url(settings: Dict[str, Any], env: str, service: str) -> str:
    """Resolve the base URL for a service in an environment."""
    envs = settings.get("environments") or {}
    env_cfg = envs.get(env)
    if env_cfg is None:
        known = ", ".join(sorted(envs.keys())) or "<none>"
        raise FlowLoadError(
            f"Environment '{env}' not found in settings. Known environments: {known}"
        )
    services = (env_cfg or {}).get("services") or {}
    if service not in services:
        known = ", ".join(sorted(services.keys())) or "<none>"
        raise FlowLoadError(
            f"Service '{service}' not found in environment '{env}'. Known services: {known}"
        )
    return str(services[service]).rstrip("/")


def merge_defaults(step: Dict[str, Any], flow_defaults: Dict[str, Any]) -> Dict[str, Any]:
    """Apply flow-level defaults to a step (step values win)."""
    merged = dict(step)
    # timeout
    if "timeout_seconds" not in merged and "timeout_seconds" in flow_defaults:
        merged["timeout_seconds"] = flow_defaults["timeout_seconds"]
    # retry
    if "retry" not in merged and "retry" in flow_defaults:
        merged["retry"] = flow_defaults["retry"]
    return merged
