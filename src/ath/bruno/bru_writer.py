"""Serialize Bruno `.bru` request and environment files.

Writes the same normalized request/environment shape that the parser produces
(see `_normalize_request` / `load_environment`), so a parse -> write -> parse
round trip is stable. Text blocks are indented two spaces, as Bruno does.
"""
from __future__ import annotations

from typing import Any, Dict, List


def _val(v: Any) -> str:
    if v is None:
        return ""
    s = str(v)
    # a single line per key/value in .bru dict blocks
    return s.replace("\r\n", " ").replace("\n", " ").replace("\r", " ").strip()


def _dict_block(name: str, d: Dict[str, Any]) -> List[str]:
    lines = [f"{name} {{"]
    for k, v in d.items():
        if str(k).strip() == "":
            continue
        lines.append(f"  {k}: {_val(v)}")
    lines.append("}")
    return lines


def _text_block(name: str, text: Any) -> List[str]:
    body = "" if text is None else str(text)
    out = [f"{name} {{"]
    for ln in body.replace("\r\n", "\n").split("\n"):
        out.append(f"  {ln}" if ln.strip() else "")
    out.append("}")
    return out


def _assert_block(assertions: List[Dict[str, Any]]) -> List[str]:
    lines = ["assert {"]
    for a in assertions or []:
        expr = _val(a.get("expression"))
        op = _val(a.get("operator"))
        if not expr:
            continue
        lines.append(f"  {expr}: {op}" if op else f"  {expr}: ")
    lines.append("}")
    return lines


def request_to_bru(req: Dict[str, Any]) -> str:
    """Render a normalized request dict as a `.bru` file."""
    meta = req.get("meta") or {}
    name = req.get("name") or meta.get("name") or "request"
    seq = req.get("seq", meta.get("seq"))
    method = str(req.get("method") or "GET").lower()
    body_type = req.get("body_type")
    body_mode = req.get("body_mode") or body_type or "none"
    auth = dict(req.get("auth") or {})
    auth_type = auth.pop("type", None)
    auth_mode = req.get("auth_mode") or auth_type or "inherit"

    blocks: List[List[str]] = []
    meta_lines = ["meta {", f"  name: {_val(name)}", "  type: http"]
    if seq is not None:
        meta_lines.append(f"  seq: {_val(seq)}")
    meta_lines.append("}")
    blocks.append(meta_lines)

    blocks.append([
        f"{method} {{",
        f"  url: {_val(req.get('url'))}",
        f"  body: {_val(body_mode)}",
        f"  auth: {_val(auth_mode)}",
        "}",
    ])

    if req.get("headers"):
        blocks.append(_dict_block("headers", req["headers"]))
    if req.get("params"):
        blocks.append(_dict_block("params:query", req["params"]))
    if req.get("path_params"):
        blocks.append(_dict_block("params:path", req["path_params"]))

    # body
    if body_type in ("form-urlencoded", "multipart-form"):
        if req.get("body_form"):
            blocks.append(_dict_block(f"body:{body_type}", req["body_form"]))
    elif body_type == "graphql":
        blocks.append(_text_block("body:graphql", req.get("body")))
        if req.get("body_graphql_vars"):
            blocks.append(_text_block("body:graphql:vars", req.get("body_graphql_vars")))
    elif body_type or req.get("body"):
        if req.get("body") not in (None, ""):
            blocks.append(_text_block(f"body:{body_type or 'text'}", req.get("body")))

    # auth
    if auth_type and auth_type not in ("none", "inherit"):
        blocks.append(_dict_block(f"auth:{auth_type}", auth))

    if req.get("vars"):
        blocks.append(_dict_block("vars:pre-request", req["vars"]))
    if req.get("vars_post_response"):
        blocks.append(_dict_block("vars:post-response", req["vars_post_response"]))

    scripts = req.get("scripts") or {}
    if scripts.get("pre_request"):
        blocks.append(_text_block("script:pre-request", scripts["pre_request"]))
    if scripts.get("post_response"):
        blocks.append(_text_block("script:post-response", scripts["post_response"]))

    if req.get("assertions"):
        blocks.append(_assert_block(req["assertions"]))
    if req.get("tests"):
        blocks.append(_text_block("tests", req["tests"]))
    if req.get("docs"):
        blocks.append(_text_block("docs", req["docs"]))

    return "\n\n".join("\n".join(b) for b in blocks) + "\n"


def environment_to_bru(env: Dict[str, Any]) -> str:
    """Render an environment dict ({name, variables, secrets}) as a `.bru` file."""
    variables = dict(env.get("variables") or {})
    secrets = [s for s in (env.get("secrets") or []) if s]
    lines = ["vars {"]
    for k, v in variables.items():
        lines.append(f"  {k}: {_val(v)}")
    lines.append("}")
    if secrets:
        lines.append("")
        lines.append("vars:secret [")
        for s in secrets:
            lines.append(f"  {s}")
        lines.append("]")
    return "\n".join(lines) + "\n"
