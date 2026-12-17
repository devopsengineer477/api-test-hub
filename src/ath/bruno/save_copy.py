"""Save an edited Bruno collection as a new copy, preserving the original layout.

Strategy (fidelity mode):
  1. Copy the whole source collection tree (folder.yml/folder.bru, bruno.json,
     docs, unchanged requests and environments are kept byte-for-byte).
  2. For each request whose effective (inherited) config was edited in the
     draft, rewrite only that file, in its original format (.bru -> .bru,
     .yml -> .yml). Only the fields that changed are written, on top of the
     request's own file contents, so folder-level defaults are not copied
     into the request.
  3. Rewrite only environments whose variables/secrets changed.
  4. Requests missing from the draft are removed from the copy.
  5. Rename the collection in bruno.json / opencollection.yml.

Masked values from the UI ("***") never overwrite a real value: the original
value is kept.
"""
from __future__ import annotations

import copy
import json
import re
import shutil
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import yaml

from .bru_writer import environment_to_bru, request_to_bru
from .parser import (
    _normalize_request,
    load_collection,
    parse_bru_file,
    parse_yaml_request_file,
)
from .writer import environment_to_yaml, request_to_yaml

MASKED = {"***", "***REDACTED***"}
SCALAR_FIELDS = ["name", "seq", "method", "url", "body_mode", "body_type", "body", "body_graphql_vars", "auth_mode", "docs", "tests"]
DICT_FIELDS = ["headers", "params", "path_params", "vars", "vars_post_response", "body_form"]
WHOLE_FIELDS = ["auth", "scripts", "assertions"]


def _safe_filename(name: str, default: str = "request") -> str:
    s = re.sub(r'[\\/:*?"<>|]+', "-", (name or "").strip()).strip().strip(".")
    s = re.sub(r"\s+", "-", s)[:80]
    return s or default


def _unmask_dict(new: Dict[str, Any], old: Dict[str, Any]) -> Dict[str, Any]:
    out = dict(new or {})
    for k, v in out.items():
        if isinstance(v, str) and v in MASKED and k in (old or {}):
            out[k] = old[k]
    return out


def _own_normalized(path: Path, root: Path) -> Dict[str, Any]:
    if path.suffix.lower() == ".bru":
        raw = parse_bru_file(path)
    else:
        raw = parse_yaml_request_file(path)
    return _normalize_request(raw, root)


def _canon(v: Any) -> Any:
    """Treat None and '' as equal, and drop empty entries from dicts (so {} == {'a': ''})."""
    if v is None:
        return ""
    if isinstance(v, dict):
        return {k: _canon(x) for k, x in v.items() if _canon(x) not in ("", {}, [])}
    if isinstance(v, list):
        return [_canon(x) for x in v]
    return v


def _apply_request_draft(own: Dict[str, Any], orig: Dict[str, Any], draft: Dict[str, Any]) -> Tuple[Dict[str, Any], List[str], List[str]]:
    """Return (updated_own, changed_fields, warnings). `own` is not mutated.

    Only fields present in the draft are compared, so a payload that omits a field
    can never erase it from the saved copy.
    """
    out = copy.deepcopy(own)
    changed: List[str] = []
    warnings: List[str] = []

    for f in SCALAR_FIELDS:
        if f not in draft:
            continue
        d = draft.get(f)
        if _canon(d) == _canon(orig.get(f)):
            continue
        if f == "name":
            out["name"] = d
        else:
            out[f] = d
        changed.append(f)

    for f in DICT_FIELDS:
        if f not in draft:
            continue
        d = _unmask_dict(draft.get(f) or {}, orig.get(f) or {})
        o = orig.get(f) or {}
        if _canon(d) == _canon(o):
            continue
        base = dict(out.get(f) or {})
        for k, v in d.items():
            if k not in o or o[k] != v:
                base[k] = v
        for k in o:
            if k not in d:
                if k in base:
                    del base[k]
                else:
                    warnings.append(f"{f}.{k} is inherited from a folder/collection default and cannot be removed at request level")
        out[f] = base
        changed.append(f)

    for f in WHOLE_FIELDS:
        if f not in draft:
            continue
        d = draft.get(f)
        if isinstance(d, dict):
            d = _unmask_dict(d, orig.get(f) or {})
        if _canon(d) == _canon(orig.get(f)):
            continue
        out[f] = d
        changed.append(f)

    return out, changed, warnings


def _env_changed(draft_env: Dict[str, Any], orig_env: Dict[str, Any]) -> Tuple[Dict[str, Any], bool]:
    ov = dict(orig_env.get("variables") or {})
    dv = _unmask_dict(draft_env.get("variables") or {}, ov)
    ds = sorted(set(draft_env.get("secrets") or []))
    os_ = sorted(set(orig_env.get("secrets") or []))
    new_env = {"name": orig_env.get("name"), "variables": dv, "secrets": ds}
    changed = dv != ov or ds != os_
    return new_env, changed


def _rewrite_collection_name(dest: Path, name: str) -> None:
    bj = dest / "bruno.json"
    if bj.is_file():
        try:
            data = json.loads(bj.read_text(encoding="utf-8"))
            data["name"] = name
            bj.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        except Exception:
            pass
    for fname in ("opencollection.yml", "opencollection.yaml"):
        oc = dest / fname
        if oc.is_file():
            try:
                data = yaml.safe_load(oc.read_text(encoding="utf-8")) or {}
                info = data.get("info")
                if not isinstance(info, dict):
                    info = {}
                    data["info"] = info
                info["name"] = name
                oc.write_text(yaml.safe_dump(data, sort_keys=False, allow_unicode=True), encoding="utf-8")
            except Exception:
                pass


def save_collection_copy(
    source_path: str | Path,
    draft: Dict[str, Any],
    dest: str | Path,
    new_name: str,
) -> Dict[str, Any]:
    """Write an edited copy of the collection at `source_path` into `dest` (must not exist).

    `draft` is the UI collection payload: {"requests": [...], "environments": [...]}.
    Returns a summary dict.
    """
    dest = Path(dest)
    if dest.exists():
        raise FileExistsError(f"destination already exists: {dest}")

    source = load_collection(source_path)
    root = Path(source["root"])
    orig_reqs = {r.get("rel_path"): r for r in source.get("requests") or []}
    orig_envs = {e.get("name"): e for e in source.get("environments") or []}

    draft_reqs = [r for r in (draft.get("requests") or []) if isinstance(r, dict)]
    draft_envs = [e for e in (draft.get("environments") or []) if isinstance(e, dict)]
    draft_by_rel = {(r.get("rel_path") or ""): r for r in draft_reqs if r.get("rel_path")}
    draft_env_by_name = {e.get("name"): e for e in draft_envs}

    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(root, dest)

    summary: Dict[str, Any] = {
        "rewritten_requests": [],
        "unchanged_requests": 0,
        "removed_requests": [],
        "new_requests": [],
        "rewritten_environments": [],
        "unchanged_environments": 0,
        "new_environments": [],
        "warnings": list(source.get("warnings") or []),
    }

    # --- requests ---
    for rel, orig in orig_reqs.items():
        if not rel:
            continue
        src_file = root / rel
        dst_file = dest / rel
        if not draft_reqs:
            # never delete everything because the UI sent an empty list
            summary["unchanged_requests"] += 1
            continue
        d = draft_by_rel.get(rel)
        if d is None:
            if dst_file.is_file():
                dst_file.unlink()
            summary["removed_requests"].append(rel)
            continue
        if not src_file.is_file():
            continue
        own = _own_normalized(src_file, root)
        updated, changed, warns = _apply_request_draft(own, orig, d)
        summary["warnings"].extend(f"{rel}: {w}" for w in warns)
        if not changed:
            summary["unchanged_requests"] += 1
            continue
        if src_file.suffix.lower() == ".bru":
            text = request_to_bru(updated)
        else:
            text = request_to_yaml(updated)
        dst_file.write_text(text, encoding="utf-8")
        summary["rewritten_requests"].append({"rel_path": rel, "changed": changed})

    # new requests (in draft but not in source)
    if draft_reqs:
        for rel, d in draft_by_rel.items():
            if rel in orig_reqs:
                continue
            target = dest / (_safe_filename(d.get("name") or "request") + ".yml")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(request_to_yaml(d), encoding="utf-8")
            summary["new_requests"].append(str(target.relative_to(dest)).replace("\\", "/"))

    # --- environments ---
    for name, orig_env in orig_envs.items():
        if not name:
            continue
        src_path = Path(orig_env.get("path") or "")
        if not src_path.is_file():
            continue
        dst_path = dest / src_path.relative_to(root)
        d_env = draft_env_by_name.get(name)
        if d_env is None:
            if draft_envs:
                if dst_path.is_file():
                    dst_path.unlink()
            continue
        new_env, changed = _env_changed(d_env, orig_env)
        if not changed:
            summary["unchanged_environments"] += 1
            continue
        if src_path.suffix.lower() == ".bru":
            dst_path.write_text(environment_to_bru(new_env), encoding="utf-8")
        else:
            dst_path.write_text(environment_to_yaml(new_env), encoding="utf-8")
        summary["rewritten_environments"].append(name)

    for env in draft_envs:
        name = env.get("name")
        if not name or name in orig_envs:
            continue
        target = dest / "environments" / (_safe_filename(name, "environment") + ".yml")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(environment_to_yaml({"name": name, "variables": env.get("variables") or {}, "secrets": env.get("secrets") or []}), encoding="utf-8")
        summary["new_environments"].append(name)

    _rewrite_collection_name(dest, new_name)
    return summary
