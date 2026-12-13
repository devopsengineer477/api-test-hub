from __future__ import annotations

import html
import json
from typing import Any, Dict, List


def _esc(v: Any) -> str:
    return html.escape(str(v) if v is not None else "")


def render_dashboard_markdown(summary: Dict[str, Any], impact: Dict[str, Any] | None = None) -> str:
    t = summary.get("totals", {})
    lines: List[str] = []
    lines.append("# API Test Quality Dashboard")
    lines.append("")
    lines.append(f"Generated: `{summary.get('generated_at')}`")
    lines.append(f"Reports source: `{summary.get('reports_dir')}`")
    lines.append("")
    lines.append("## Summary")
    lines.append("")
    lines.append(f"- Runs: **{t.get('runs', 0)}** (passed: {t.get('passed', 0)}, failed: {t.get('failed', 0)}, errored: {t.get('errored', 0)})")
    lines.append(f"- Pass rate: **{t.get('pass_rate', 0)}%**")
    lines.append(f"- Unique flows: {t.get('unique_flows', 0)}")
    lines.append(f"- Flaky flows: {t.get('flaky_flows', 0)} ({t.get('flake_rate', 0)}%)")
    lines.append(f"- Avg MTTR (proxy): {t.get('avg_mttr_seconds', 'n/a')} seconds")
    lines.append(f"- Contract violations: {t.get('contract_violations', 0)}")
    lines.append("")

    lines.append("## Flows")
    lines.append("")
    lines.append("| Flow | Runs | Pass | Fail | Pass rate | Flaky | Avg duration (ms) | Contract violations | Last status |")
    lines.append("|---|---:|---:|---:|---:|:---:|---:|---:|---|")
    for f in summary.get("flows", []):
        lines.append(
            f"| {f.get('flow_name')} | {f.get('runs')} | {f.get('passed')} | {f.get('failed')} | {f.get('pass_rate')}% | "
            f"{'yes' if f.get('is_flaky') else 'no'} | {f.get('avg_duration_ms')} | {f.get('contract_violations', 0)} | {f.get('last_status')} |"
        )
    if not summary.get("flows"):
        lines.append("| _(no flow runs found)_ | 0 | 0 | 0 | 0% | no | 0 | 0 | - |")
    lines.append("")

    lines.append("## Recent failures")
    lines.append("")
    failures = summary.get("recent_failures") or []
    if not failures:
        lines.append("- None")
    else:
        for fail in failures:
            lines.append(
                f"- `{fail.get('started_at')}` **{fail.get('flow_name')}** failed at step `{fail.get('failed_step')}` "
                f"(correlation: `{fail.get('correlation_id')}`, report: `{fail.get('report')}`)"
            )
    lines.append("")

    lines.append("## Contracts")
    lines.append("")
    contracts = summary.get("contracts", {})
    lines.append(f"- Contract specs found: {contracts.get('count', 0)}")
    vbs = contracts.get("violations_by_service") or {}
    if vbs:
        lines.append("- Violations by service:")
        for svc, count in sorted(vbs.items()):
            lines.append(f"  - {svc}: {count}")
    else:
        lines.append("- Violations by service: none")
    lines.append("")

    if impact:
        lines.append("## PR / Change Impact")
        lines.append("")
        if "services" in impact:
            lines.append("### Service → Flows map")
            for svc, flows in (impact.get("services") or {}).items():
                lines.append(f"- **{svc}**: {', '.join(flows) if flows else '(none)'}")
            lines.append("")
        if "impacted_flows" in impact and "changed_services" in impact:
            lines.append(f"### Impacted by changed services: {', '.join(impact.get('changed_services') or [])}")
            for item in impact.get("impacted_flows") or []:
                lines.append(f"- **{item.get('flow')}** (`{item.get('path')}`) — {item.get('reason')}")
            if not impact.get("impacted_flows"):
                lines.append("- No impacted flows found.")
            lines.append("")

    return "\n".join(lines)


def render_dashboard_html(summary: Dict[str, Any], impact: Dict[str, Any] | None = None) -> str:
    t = summary.get("totals", {})
    pass_rate = t.get("pass_rate", 0)
    runs = t.get("runs", 0)
    passed = t.get("passed", 0)
    failed = t.get("failed", 0)
    flaky = t.get("flaky_flows", 0)
    mttr = t.get("avg_mttr_seconds")
    contract_violations = t.get("contract_violations", 0)

    def metric_card(label: str, value: str, sub: str = "", color: str = "#1f6feb") -> str:
        return f"""
        <div class="card">
          <div class="card-label">{_esc(label)}</div>
          <div class="card-value" style="color:{color}">{_esc(value)}</div>
          <div class="card-sub">{_esc(sub)}</div>
        </div>"""

    cards = [
        metric_card("Pass rate", f"{pass_rate}%", f"{passed}/{runs} runs passed", "#1a7f37" if pass_rate >= 90 else ("#9a6700" if pass_rate >= 70 else "#cf222e")),
        metric_card("Total runs", str(runs), f"{t.get('unique_flows', 0)} unique flows", "#1f6feb"),
        metric_card("Failed runs", str(failed), "needs triage / fix", "#cf222e" if failed else "#1a7f37"),
        metric_card("Flaky flows", str(flaky), f"{t.get('flake_rate', 0)}% flake rate", "#9a6700" if flaky else "#1a7f37"),
        metric_card("Avg MTTR (proxy)", f"{mttr}s" if mttr is not None else "n/a", "failure -> next pass", "#8250df"),
        metric_card("Contract violations", str(contract_violations), "schema/contract assertion failures", "#cf222e" if contract_violations else "#1a7f37"),
    ]

    # Flow rows
    flow_rows = []
    for f in summary.get("flows", []):
        status = f.get("last_status", "")
        status_color = "#1a7f37" if status == "passed" else "#cf222e"
        flaky_badge = '<span class="badge badge-warn">flaky</span>' if f.get("is_flaky") else '<span class="badge badge-ok">stable</span>'
        flow_rows.append(f"""
          <tr>
            <td><strong>{_esc(f.get('flow_name'))}</strong></td>
            <td>{_esc(f.get('runs'))}</td>
            <td>{_esc(f.get('passed'))}</td>
            <td>{_esc(f.get('failed'))}</td>
            <td>{_esc(f.get('pass_rate'))}%</td>
            <td>{flaky_badge}</td>
            <td>{_esc(f.get('avg_duration_ms'))}</td>
            <td>{_esc(f.get('contract_violations', 0))}</td>
            <td style="color:{status_color}; font-weight:600">{_esc(status)}</td>
          </tr>""")
    if not flow_rows:
        flow_rows.append('<tr><td colspan="9" style="color:#57606a; padding:18px">No flow run reports found yet. Run a flow to populate the dashboard.</td></tr>')

    # Failures
    failure_rows = []
    for fail in (summary.get("recent_failures") or [])[:10]:
        failure_rows.append(f"""
          <tr>
            <td>{_esc(fail.get('started_at'))}</td>
            <td><strong>{_esc(fail.get('flow_name'))}</strong></td>
            <td>{_esc(fail.get('failed_step'))}</td>
            <td><code>{_esc(fail.get('correlation_id'))}</code></td>
            <td class="small">{_esc(fail.get('report'))}</td>
          </tr>""")
    if not failure_rows:
        failure_rows.append('<tr><td colspan="5" style="color:#57606a; padding:18px">No failures 🎉</td></tr>')

    # Contract violations by service
    vbs = (summary.get("contracts") or {}).get("violations_by_service") or {}
    vbs_rows = "".join(f"<tr><td>{_esc(s)}</td><td>{_esc(c)}</td></tr>" for s, c in sorted(vbs.items()))
    if not vbs_rows:
        vbs_rows = '<tr><td colspan="2" style="color:#57606a">No contract violations recorded</td></tr>'

    # Impact
    impact_html = ""
    if impact:
        service_map = impact.get("services") or {}
        map_rows = "".join(
            f"<tr><td><strong>{_esc(svc)}</strong></td><td>{_esc(', '.join(flows) if flows else '(none)')}</td></tr>"
            for svc, flows in service_map.items()
        ) or '<tr><td colspan="2" style="color:#57606a">No service mappings found</td></tr>'

        impacted_rows = ""
        for item in impact.get("impacted_flows") or []:
            impacted_rows += f"<tr><td><strong>{_esc(item.get('flow'))}</strong></td><td>{_esc(item.get('reason'))}</td><td class='small'>{_esc(item.get('path'))}</td></tr>"
        if not impacted_rows and impact.get("changed_services"):
            impacted_rows = '<tr><td colspan="3" style="color:#57606a">No impacted flows found for the selected change.</td></tr>'

        changed = impact.get("changed_services")
        changed_html = ""
        if changed:
            changed_html = f"""
            <h3>Impacted by changed services: {_esc(', '.join(changed))}</h3>
            <table><thead><tr><th>Flow</th><th>Reason</th><th>Path</th></tr></thead>
            <tbody>{impacted_rows}</tbody></table>"""

        impact_html = f"""
        <div class="section">
          <h2>PR / Change Impact</h2>
          <p class="muted">Use this to pick the smallest safe test set for a change.</p>
          <h3>Service → Flows map</h3>
          <table><thead><tr><th>Service</th><th>Flows</th></tr></thead><tbody>{map_rows}</tbody></table>
          {changed_html}
        </div>"""

    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>API Test Quality Dashboard</title>
  <style>
    :root {{
      --bg: #f6f8fa; --panel: #ffffff; --border: #d0d7de; --text: #1f2328; --muted: #57606a;
      --green: #1a7f37; --red: #cf222e; --amber: #9a6700; --blue: #1f6feb; --purple: #8250df;
    }}
    * {{ box-sizing: border-box; }}
    body {{ margin: 0; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Helvetica, Arial, sans-serif; background: var(--bg); color: var(--text); line-height: 1.4; }}
    .wrap {{ max-width: 1280px; margin: 0 auto; padding: 24px; }}
    h1 {{ margin: 0 0 6px 0; font-size: 28px; }}
    h2 {{ margin: 0 0 14px 0; font-size: 20px; }}
    h3 {{ margin: 18px 0 10px 0; font-size: 15px; color: var(--muted); }}
    .muted {{ color: var(--muted); margin-top: 0; }}
    .meta {{ color: var(--muted); font-size: 13px; margin-bottom: 20px; }}
    .cards {{ display: grid; grid-template-columns: repeat(6, minmax(0, 1fr)); gap: 14px; margin: 20px 0; }}
    .card {{ background: var(--panel); border: 1px solid var(--border); border-radius: 10px; padding: 16px; }}
    .card-label {{ font-size: 12px; color: var(--muted); text-transform: uppercase; letter-spacing: .04em; }}
    .card-value {{ font-size: 30px; font-weight: 700; margin: 6px 0; }}
    .card-sub {{ font-size: 12px; color: var(--muted); }}
    .section {{ background: var(--panel); border: 1px solid var(--border); border-radius: 10px; padding: 18px; margin-bottom: 18px; }}
    table {{ width: 100%; border-collapse: collapse; font-size: 13px; }}
    th, td {{ padding: 10px 10px; border-bottom: 1px solid #e8eaed; text-align: left; vertical-align: top; }}
    th {{ color: var(--muted); font-weight: 600; font-size: 12px; }}
    tr:last-child td {{ border-bottom: none; }}
    .badge {{ display: inline-block; padding: 2px 8px; border-radius: 999px; font-size: 11px; font-weight: 600; }}
    .badge-ok {{ background: #dafbe1; color: #116329; }}
    .badge-warn {{ background: #fff8c5; color: #7a5c00; }}
    code {{ background: #f6f8fa; padding: 1px 5px; border-radius: 4px; font-size: 12px; }}
    .small {{ font-size: 12px; color: var(--muted); word-break: break-word; }}
    .footer {{ color: var(--muted); font-size: 12px; margin-top: 18px; }}
    @media (max-width: 1100px) {{ .cards {{ grid-template-columns: repeat(3, minmax(0, 1fr)); }} }}
    @media (max-width: 700px) {{ .cards {{ grid-template-columns: repeat(2, minmax(0, 1fr)); }} .wrap {{ padding: 14px; }} }}
  </style>
</head>
<body>
  <div class="wrap">
    <h1>API Test Quality Dashboard</h1>
    <div class="meta">Generated: {_esc(summary.get('generated_at'))} &nbsp;|&nbsp; Source: {_esc(summary.get('reports_dir'))}</div>

    <div class="cards">
      {''.join(cards)}
    </div>

    <div class="section">
      <h2>Flow health</h2>
      <p class="muted">Per-flow execution health across captured run reports.</p>
      <table>
        <thead><tr>
          <th>Flow</th><th>Runs</th><th>Pass</th><th>Fail</th><th>Pass rate</th><th>Stability</th><th>Avg duration (ms)</th><th>Contract violations</th><th>Last status</th>
        </tr></thead>
        <tbody>{''.join(flow_rows)}</tbody>
      </table>
    </div>

    <div class="section">
      <h2>Recent failures</h2>
      <p class="muted">Triage these first. Use the correlation ID to find logs/traces and run <code>ath ai triage --report &lt;report&gt;</code>.</p>
      <table>
        <thead><tr><th>Time</th><th>Flow</th><th>Failed step</th><th>Correlation ID</th><th>Report</th></tr></thead>
        <tbody>{''.join(failure_rows)}</tbody>
      </table>
    </div>

    <div class="section">
      <h2>Contract violations by service</h2>
      <p class="muted">Runtime response-vs-contract failures detected by Module 3 checks.</p>
      <table>
        <thead><tr><th>Service</th><th>Violations</th></tr></thead>
        <tbody>{vbs_rows}</tbody>
      </table>
    </div>

    {impact_html}

    <div class="footer">
      Built by API Test Intelligence Hub (ath). Metrics are computed from local flow/contract artifacts. Treat this as an operational signal, not a substitute for investigation.
    </div>
  </div>
</body>
</html>"""
