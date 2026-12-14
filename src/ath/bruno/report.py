from __future__ import annotations

import html
import json
from typing import Any, Dict, List
from xml.etree.ElementTree import Element, SubElement, tostring


def _status_str(r: Dict[str, Any]) -> str:
    return str(r.get("status") or "unknown")


def to_markdown(report: Dict[str, Any]) -> str:
    coll = report.get("collection") or {}
    name = coll.get("name") if isinstance(coll, dict) else str(coll)
    counts = report.get("counts") or {}
    lines: List[str] = []
    lines.append(f"# Bruno Run Report — {name}")
    lines.append("")
    lines.append(f"- **Status:** {'PASS' if report.get('ok') else 'FAIL'}")
    env = report.get("environment")
    env_name = env.get("name") if isinstance(env, dict) else env
    lines.append(f"- **Environment:** {env_name or 'default'}")
    lines.append(f"- **Started:** {report.get('started_at') or ''}")
    lines.append(f"- **Duration:** {round(float(report.get('duration_ms') or 0), 2)} ms")
    lines.append(f"- **Requests:** {counts.get('passed',0)}/{counts.get('total',0)} passed, {counts.get('failed',0)} failed, {counts.get('error',0)} errors, {counts.get('skipped',0)} skipped")
    lines.append("")
    lines.append("## Results")
    lines.append("")
    lines.append("| # | Request | Method | Status | HTTP | Duration (ms) | Auth | Notes |")
    lines.append("|---|---|---|---:|---:|---:|---|---|")
    for i, r in enumerate(report.get("results") or [], 1):
        auth = r.get("auth_source") or "bruno"
        if r.get("auth_profile"):
            auth = f"{auth}:{r['auth_profile']}"
        notes = "; ".join((r.get("notes") or [])[:2]).replace("|", "\\|").replace("\n", " ")
        lines.append(
            f"| {i} | {(r.get('name') or '').replace('|','\\|')} | {r.get('method') or ''} | {_status_str(r)} | {r.get('http_status') or ''} | {round(float(r.get('duration_ms') or 0),2)} | {auth} | {notes} |"
        )
    lines.append("")

    # details for failures/errors
    bad = [r for r in (report.get("results") or []) if r.get("status") in ("failed", "error")]
    if bad:
        lines.append("## Failures / Errors")
        lines.append("")
        for r in bad:
            lines.append(f"### {r.get('name') or r.get('rel_path') or 'request'}")
            lines.append("")
            lines.append(f"- Method: `{r.get('method') or ''}`")
            lines.append(f"- URL: `{r.get('url') or ''}`")
            lines.append(f"- Status: **{_status_str(r)}** (HTTP {r.get('http_status') or 'n/a'})")
            if r.get("error"):
                lines.append(f"- Error: `{r.get('error')}`")
            assertions = r.get("assertions") or []
            failed_asserts = [a for a in assertions if not a.get("passed")]
            if failed_asserts:
                lines.append("- Failed assertions:")
                for a in failed_asserts:
                    msg = a.get("message") or ""
                    lines.append(f"  - `{a.get('expression')}` {a.get('operator') or ''} — {msg}")
            lines.append("")

    return "\n".join(lines)


def to_junit_xml(report: Dict[str, Any]) -> str:
    coll = report.get("collection") or {}
    suite_name = coll.get("name") if isinstance(coll, dict) else str(coll or "bruno-collection")
    results = report.get("results") or []
    counts = report.get("counts") or {}

    testsuite = Element("testsuite")
    testsuite.set("name", str(suite_name))
    testsuite.set("tests", str(counts.get("total", len(results))))
    testsuite.set("failures", str(counts.get("failed", 0)))
    testsuite.set("errors", str(counts.get("error", 0)))
    testsuite.set("skipped", str(counts.get("skipped", 0)))
    testsuite.set("time", str(round(float(report.get("duration_ms") or 0) / 1000.0, 3)))

    for r in results:
        case = SubElement(testsuite, "testcase")
        case_name = r.get("name") or r.get("rel_path") or "request"
        classname = suite_name
        case.set("name", str(case_name))
        case.set("classname", str(classname))
        case.set("time", str(round(float(r.get("duration_ms") or 0) / 1000.0, 3)))
        status = _status_str(r)

        # properties
        props = SubElement(case, "properties")
        for k, v in (("method", r.get("method")), ("url", r.get("url")), ("http_status", r.get("http_status")), ("auth_source", r.get("auth_source"))):
            if v is None or v == "":
                continue
            p = SubElement(props, "property")
            p.set("name", str(k))
            p.set("value", str(v))

        if status == "skipped":
            sk = SubElement(case, "skipped")
            sk.set("message", str(r.get("reason") or "skipped"))
        elif status == "failed":
            failed_asserts = [a for a in (r.get("assertions") or []) if not a.get("passed")]
            msg = r.get("error") or (failed_asserts[0].get("message") if failed_asserts else "assertion failed")
            failure = SubElement(case, "failure")
            failure.set("message", str(msg)[:500])
            failure.set("type", "AssertionFailure")
            body_lines = []
            if r.get("error"):
                body_lines.append(f"Error: {r['error']}")
            for a in failed_asserts:
                body_lines.append(f"{a.get('expression')} {a.get('operator') or ''} :: {a.get('message') or 'failed'} (actual={a.get('actual')!r})")
            if not body_lines:
                body_lines.append("Request failed")
            failure.text = "\n".join(body_lines)
        elif status == "error":
            err = SubElement(case, "error")
            err.set("message", str(r.get("error") or "error")[:500])
            err.set("type", "RequestError")
            err.text = str(r.get("error") or "error")

        # system-out with small safe summary
        so = SubElement(case, "system-out")
        summary = {
            "method": r.get("method"),
            "url": r.get("url"),
            "http_status": r.get("http_status"),
            "status": status,
            "notes": (r.get("notes") or [])[:5],
        }
        so.text = json.dumps(summary, ensure_ascii=False)

    xml = tostring(testsuite, encoding="unicode")
    return '<?xml version="1.0" encoding="UTF-8"?>\n' + xml + "\n"


def to_html(report: Dict[str, Any]) -> str:
    coll = report.get("collection") or {}
    name = coll.get("name") if isinstance(coll, dict) else str(coll or "Bruno run")
    counts = report.get("counts") or {}
    env = report.get("environment")
    env_name = env.get("name") if isinstance(env, dict) else env
    title = f"Bruno Run Report — {name}"

    rows = []
    for i, r in enumerate(report.get("results") or [], 1):
        status = _status_str(r)
        cls = "pass" if status == "passed" else ("skip" if status == "skipped" else "fail")
        auth = r.get("auth_source") or "bruno"
        if r.get("auth_profile"):
            auth = f"{auth}:{r['auth_profile']}"
        notes = html.escape("; ".join((r.get("notes") or [])[:2]))
        rows.append(
            "<tr class='{cls}'>"
            "<td>{i}</td><td>{name}</td><td><code>{method}</code></td><td>{status}</td>"
            "<td>{http}</td><td>{dur}</td><td>{auth}</td><td class='notes'>{notes}</td>"
            "</tr>".format(
                cls=cls,
                i=i,
                name=html.escape(str(r.get("name") or "")),
                method=html.escape(str(r.get("method") or "")),
                status=html.escape(status),
                http=html.escape(str(r.get("http_status") or "")),
                dur=round(float(r.get("duration_ms") or 0), 2),
                auth=html.escape(auth),
                notes=notes,
            )
        )

    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>{html.escape(title)}</title>
  <style>
    body {{ font-family: system-ui, -apple-system, Segoe UI, Roboto, sans-serif; margin: 24px; color: #1f2937; background: #f8fafc; }}
    .card {{ background: white; border: 1px solid #e5e7eb; border-radius: 12px; padding: 20px; margin-bottom: 16px; }}
    h1 {{ margin: 0 0 8px; font-size: 24px; }}
    .meta {{ color: #6b7280; margin-bottom: 16px; }}
    .stats {{ display: flex; gap: 12px; flex-wrap: wrap; margin: 12px 0; }}
    .stat {{ padding: 8px 12px; border-radius: 999px; background: #f3f4f6; font-size: 14px; }}
    .pass {{ color: #166534; }}
    .fail {{ color: #991b1b; }}
    .skip {{ color: #6b7280; }}
    table {{ width: 100%; border-collapse: collapse; font-size: 14px; }}
    th, td {{ padding: 10px 8px; border-bottom: 1px solid #e5e7eb; text-align: left; vertical-align: top; }}
    th {{ background: #f9fafb; }}
    code {{ background: #f3f4f6; padding: 1px 5px; border-radius: 4px; }}
    .notes {{ color: #6b7280; font-size: 12px; }}
  </style>
</head>
<body>
  <div class="card">
    <h1>{html.escape(title)}</h1>
    <div class="meta">Environment: {html.escape(str(env_name or 'default'))} · Started: {html.escape(str(report.get('started_at') or ''))} · Duration: {round(float(report.get('duration_ms') or 0), 2)} ms</div>
    <div class="stats">
      <div class="stat"><strong>Status:</strong> {'PASS' if report.get('ok') else 'FAIL'}</div>
      <div class="stat"><strong>Total:</strong> {counts.get('total', 0)}</div>
      <div class="stat pass"><strong>Passed:</strong> {counts.get('passed', 0)}</div>
      <div class="stat fail"><strong>Failed:</strong> {counts.get('failed', 0)}</div>
      <div class="stat fail"><strong>Errors:</strong> {counts.get('error', 0)}</div>
      <div class="stat skip"><strong>Skipped:</strong> {counts.get('skipped', 0)}</div>
    </div>
  </div>
  <div class="card">
    <table>
      <thead><tr><th>#</th><th>Request</th><th>Method</th><th>Status</th><th>HTTP</th><th>Duration (ms)</th><th>Auth</th><th>Notes</th></tr></thead>
      <tbody>
        {''.join(rows)}
      </tbody>
    </table>
  </div>
</body>
</html>
"""
