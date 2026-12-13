from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

from .providers import LLMProvider, NullProvider, LLMProviderError
from .redaction import AIRedactionGate
from .retriever import LocalArtifactRetriever
from .triage import triage_flow_report, load_report, TriageResult
from .coverage import suggest_coverage, CoverageReport
from ..contracts.openapi import load_spec
from ..contracts.diff import diff_openapi
from ..contracts.generator import generate_flow_from_openapi


SYSTEM_PROMPT = """You are an API test engineering copilot.
Use ONLY the evidence provided. Do not invent IDs, endpoints, or root causes.
If evidence is insufficient, say what is missing.
Never request or expose secrets/PII. All sensitive values are redacted.
Return practical, reviewable suggestions (not auto-applied changes)."""


@dataclass
class CopilotAnswer:
    question: str
    mode: str  # deterministic | llm | hybrid
    answer: str
    citations: List[Dict[str, Any]] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "question": self.question,
            "mode": self.mode,
            "answer": self.answer,
            "citations": self.citations,
            "warnings": self.warnings,
        }


class AICopilot:
    """Grounded AI copilot for API test engineering.

    - Deterministic analysis is the default.
    - LLM enrichment is optional and always goes through redaction gate.
    - Outputs are suggestions/drafts for human review.
    """

    def __init__(
        self,
        provider: Optional[LLMProvider] = None,
        retriever: Optional[LocalArtifactRetriever] = None,
        redaction_gate: Optional[AIRedactionGate] = None,
        roots: Optional[List[str]] = None,
    ):
        self.provider = provider or NullProvider()
        self.retriever = retriever or LocalArtifactRetriever(roots=roots)
        self.gate = redaction_gate or AIRedactionGate()

    # ---------- triage ----------

    def triage_report(self, report_path: str, enrich_with_llm: bool = False) -> Dict[str, Any]:
        report = load_report(report_path)
        triage = triage_flow_report(report)
        out = triage.to_dict()
        out["mode"] = "deterministic"
        out["llm_summary"] = None

        if enrich_with_llm and self.provider.is_available():
            try:
                out["llm_summary"] = self._llm_enrich_triage(report, triage)
                out["mode"] = "hybrid"
            except LLMProviderError as e:
                out["warnings"] = [f"LLM enrichment unavailable: {e}"]
        return out

    def triage_report_markdown(self, report_path: str, enrich_with_llm: bool = False) -> str:
        data = self.triage_report(report_path, enrich_with_llm=enrich_with_llm)
        md = _triage_dict_to_markdown(data)
        return md

    def _llm_enrich_triage(self, report: Dict[str, Any], triage: TriageResult) -> str:
        safe_report = self.gate.scrub_flow_report(report)
        evidence = {
            "triage_findings": triage.to_dict(),
            "flow_report": safe_report,
        }
        prompt = (
            "You are given a redacted API flow failure report and deterministic triage findings.\n"
            "Produce a short, grounded summary for a senior test engineer.\n"
            "Include: probable root cause, impacted component, confidence, and 3 next actions.\n"
            "Do not invent facts.\n\n"
            f"EVIDENCE (redacted):\n{json.dumps(evidence, indent=2, ensure_ascii=False, default=str)}"
        )
        prompt = self.gate.scrub_text(prompt)
        return self.provider.generate(prompt, system=SYSTEM_PROMPT, temperature=0.1)

    # ---------- coverage ----------

    def coverage_from_spec(
        self,
        spec_path: str,
        *,
        service_name: Optional[str] = None,
        flow_paths: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        spec = load_spec(spec_path)
        flows = []
        for p in (flow_paths or []):
            try:
                import yaml
                flows.append(yaml.safe_load(Path(p).read_text(encoding="utf-8")) or {})
            except Exception:
                continue
        name = service_name or (spec.get("info") or {}).get("title") or Path(spec_path).stem
        report = suggest_coverage(spec, service_name=name, existing_flows=flows)
        return report.to_dict()

    # ---------- drafting ----------

    def draft_flow_from_spec(
        self,
        spec_path: str,
        *,
        service_name: str,
        auth_profile: str = "default",
        env: str = "staging",
        out_path: Optional[str] = None,
    ) -> Dict[str, Any]:
        spec = load_spec(spec_path)
        flow = generate_flow_from_openapi(
            spec,
            service_name=service_name,
            auth_profile=auth_profile,
            env=env,
        )
        # Add review metadata
        flow["_draft"] = {
            "status": "draft",
            "generated_by": "ath.ai.copilot",
            "source_spec": spec_path,
            "review_required": True,
            "notes": [
                "Review all assertions and payloads before use.",
                "Replace placeholder values with valid test data.",
                "Add cross-component steps and cleanup as needed.",
            ],
        }
        if out_path:
            import yaml
            Path(out_path).parent.mkdir(parents=True, exist_ok=True)
            Path(out_path).write_text(yaml.safe_dump(flow, sort_keys=False, allow_unicode=True), encoding="utf-8")
        return flow

    def draft_tests_from_diff(
        self,
        old_spec_path: str,
        new_spec_path: str,
        *,
        out_path: Optional[str] = None,
    ) -> Dict[str, Any]:
        old = load_spec(old_spec_path)
        new = load_spec(new_spec_path)
        diff = diff_openapi(old, new)
        suggestions: List[Dict[str, Any]] = []

        for ch in diff.breaking:
            suggestions.append({
                "priority": "high",
                "kind": "breaking_change_test",
                "location": ch.location,
                "change": ch.message,
                "test_idea": _test_idea_for_change(ch.location, ch.message, "breaking"),
            })
        for ch in diff.non_breaking:
            suggestions.append({
                "priority": "medium",
                "kind": "non_breaking_change_test",
                "location": ch.location,
                "change": ch.message,
                "test_idea": _test_idea_for_change(ch.location, ch.message, "non_breaking"),
            })

        result = {
            "status": "draft",
            "review_required": True,
            "old_spec": old_spec_path,
            "new_spec": new_spec_path,
            "diff_summary": diff.to_dict()["summary"],
            "suggested_tests": suggestions,
            "notes": [
                "These are draft suggestions grounded in the contract diff.",
                "Prioritize breaking changes: add/update contract tests and consumer flows before release.",
                "Do not auto-apply; review with the owning service team.",
            ],
        }
        if out_path:
            Path(out_path).parent.mkdir(parents=True, exist_ok=True)
            Path(out_path).write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
        return result

    # ---------- ask (grounded Q&A) ----------

    def ask(self, question: str, top_k: int = 5, use_llm: bool = False) -> CopilotAnswer:
        chunks = self.retriever.search(question, top_k=top_k)
        citations = [{"source": c.source, "kind": c.kind, "score": c.score} for c in chunks]
        warnings: List[str] = []

        if not chunks:
            return CopilotAnswer(
                question=question,
                mode="deterministic",
                answer="No relevant local artifacts found. Add specs/flows/reports to the workspace or refine the question.",
                citations=[],
                warnings=["No matching artifacts retrieved."],
            )

        # Deterministic grounded answer: return the most relevant evidence.
        lines = []
        lines.append("Grounded answer (deterministic, based on retrieved local artifacts):")
        lines.append("")
        lines.append(f"Question: {question}")
        lines.append("")
        lines.append("Relevant evidence:")
        for c in chunks:
            lines.append(f"- [{c.kind}] {c.source} (score={c.score:.2f})")
            # include a small scrubbed snippet
            snippet = self.gate.scrub_text(c.snippet)
            # indent snippet lines
            for sl in snippet.splitlines()[:12]:
                lines.append(f"  {sl}")
        lines.append("")
        lines.append("Note: This answer is grounded in retrieved artifacts. For a richer natural-language synthesis, configure an LLM provider.")
        deterministic = "\n".join(lines)

        if use_llm and self.provider.is_available():
            try:
                context = [{"source": c.source, "kind": c.kind, "snippet": self.gate.scrub_text(c.snippet)} for c in chunks]
                prompt = (
                    f"Question: {question}\n\n"
                    f"Retrieved evidence (redacted):\n{json.dumps(context, indent=2, ensure_ascii=False)}\n\n"
                    "Answer the question using only the evidence. Cite source paths."
                )
                prompt = self.gate.scrub_text(prompt)
                llm_answer = self.provider.generate(prompt, system=SYSTEM_PROMPT, temperature=0.1)
                return CopilotAnswer(
                    question=question,
                    mode="hybrid",
                    answer=llm_answer + "\n\n---\nDeterministic evidence:\n" + deterministic,
                    citations=citations,
                    warnings=warnings,
                )
            except LLMProviderError as e:
                warnings.append(f"LLM unavailable: {e}")

        return CopilotAnswer(
            question=question,
            mode="deterministic",
            answer=deterministic,
            citations=citations,
            warnings=warnings,
        )


def _test_idea_for_change(location: str, message: str, kind: str) -> str:
    m = message.lower()
    loc = location.lower()
    if "removed" in m and "operation" in m:
        return "Confirm no consumer still depends on this operation; add a deprecation/removal check and update dependent flows."
    if "required" in m and "request" in m:
        return "Add a negative test that omits the new required field and expects a stable 4xx validation error; update happy-path payloads."
    if "enum values removed" in m:
        return "Add/adjust tests to ensure removed enum values are rejected or migrated; verify consumers no longer send them."
    if "enum values added" in m:
        return "Add tests covering new enum values and verify strict consumers tolerate/handle them."
    if "property removed from response" in m:
        return "Add contract assertion ensuring consumers do not rely on removed field; update extraction/assertions in flows."
    if "type changed" in m:
        return "Add schema validation test for the new type and verify consumers parse it correctly."
    if "parameter" in loc and "required" in m:
        return "Add test for missing/invalid parameter and update clients to send it."
    return "Add/update contract and flow assertions around this change; verify both happy path and negative behavior."


def _triage_dict_to_markdown(data: Dict[str, Any]) -> str:
    lines = []
    lines.append(f"# Failure Triage: {data.get('flow_name')}")
    lines.append("")
    lines.append(f"- Status: **{data.get('flow_status')}**")
    lines.append(f"- Failed step: `{data.get('failed_step') or 'none'}`")
    lines.append(f"- Correlation ID: `{data.get('correlation_id') or 'n/a'}`")
    if data.get("report_source"):
        lines.append(f"- Report: `{data.get('report_source')}`")
    lines.append(f"- Mode: `{data.get('mode')}`")
    lines.append("")
    findings = data.get("findings") or []
    if not findings:
        lines.append("No failure findings. Flow passed.")
    for i, f in enumerate(findings, 1):
        lines.append(f"## Finding {i}: {f.get('category')} ({f.get('confidence')} confidence)")
        lines.append("")
        lines.append(f.get("summary", ""))
        lines.append("")
        if f.get("evidence"):
            lines.append("**Evidence**")
            for e in f["evidence"]:
                lines.append(f"- {e}")
            lines.append("")
        if f.get("next_actions"):
            lines.append("**Next actions**")
            for a in f["next_actions"]:
                lines.append(f"- {a}")
            lines.append("")
    if data.get("llm_summary"):
        lines.append("## LLM summary (redacted input)")
        lines.append("")
        lines.append(str(data["llm_summary"]))
        lines.append("")
    return "\n".join(lines)
