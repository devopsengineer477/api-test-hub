from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

import yaml


@dataclass
class RetrievedChunk:
    source: str
    kind: str
    score: float
    snippet: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "source": self.source,
            "kind": self.kind,
            "score": round(self.score, 3),
            "snippet": self.snippet,
        }


class LocalArtifactRetriever:
    """Lightweight local retriever over workspace artifacts.

    Indexes: contracts/specs, flows, reports (flow runs, diffs), config summaries.
    Scoring: simple keyword overlap (good enough for v0.1; pluggable later).

    This is intentionally local and deterministic.
    """

    def __init__(
        self,
        roots: Optional[List[str]] = None,
        max_file_bytes: int = 300_000,
    ):
        self.roots = [Path(r) for r in (roots or ["contracts", "flows", "reports", "config"])]
        self.max_file_bytes = max_file_bytes

    def search(self, query: str, top_k: int = 5) -> List[RetrievedChunk]:
        terms = _tokenize(query)
        if not terms:
            return []
        chunks: List[RetrievedChunk] = []
        for path in self._iter_files():
            try:
                text = self._read_text(path)
            except Exception:
                continue
            if not text:
                continue
            score = _score(text, terms)
            if score <= 0:
                continue
            snippet = _best_snippet(text, terms, max_len=1200)
            chunks.append(
                RetrievedChunk(
                    source=str(path),
                    kind=_kind_for_path(path),
                    score=score,
                    snippet=snippet,
                )
            )
        chunks.sort(key=lambda c: c.score, reverse=True)
        return chunks[:top_k]

    def list_artifacts(self) -> List[Dict[str, str]]:
        out = []
        for path in self._iter_files():
            out.append({"source": str(path), "kind": _kind_for_path(path)})
        return out

    def _iter_files(self) -> Iterable[Path]:
        seen = set()
        for root in self.roots:
            if not root.exists():
                continue
            if root.is_file():
                paths = [root]
            else:
                paths = [p for p in root.rglob("*") if p.is_file()]
            for p in paths:
                if p.suffix.lower() not in (".yaml", ".yml", ".json", ".md", ".txt"):
                    continue
                if p.name.startswith("."):
                    continue
                # skip obvious secret files
                if p.name == ".env" or p.name.startswith(".env."):
                    continue
                try:
                    size = p.stat().st_size
                except Exception:
                    continue
                if size > self.max_file_bytes:
                    continue
                rp = str(p.resolve())
                if rp in seen:
                    continue
                seen.add(rp)
                yield p

    def _read_text(self, path: Path) -> str:
        raw = path.read_text(encoding="utf-8", errors="ignore")
        # Normalize JSON/YAML to a compact text representation for scoring/snippets.
        if path.suffix.lower() == ".json":
            try:
                obj = json.loads(raw)
                return json.dumps(obj, indent=2, ensure_ascii=False, default=str)
            except Exception:
                return raw
        if path.suffix.lower() in (".yaml", ".yml"):
            # keep as-is (already readable); also valid JSON-ish for LLM context
            return raw
        return raw


def _tokenize(text: str) -> List[str]:
    words = re.findall(r"[a-zA-Z0-9_.-]+", text.lower())
    stop = {
        "the", "a", "an", "and", "or", "to", "of", "in", "for", "with", "on", "is", "are",
        "was", "were", "be", "this", "that", "it", "as", "by", "from", "at", "how", "why",
        "what", "when", "which", "do", "does", "did", "can", "could", "should", "would",
    }
    out = []
    for w in words:
        if len(w) < 2 or w in stop:
            continue
        out.append(w)
    # de-dup while preserving order
    seen = set()
    uniq = []
    for w in out:
        if w not in seen:
            seen.add(w)
            uniq.append(w)
    return uniq[:30]


def _score(text: str, terms: List[str]) -> float:
    lower = text.lower()
    score = 0.0
    for t in terms:
        count = lower.count(t)
        if count:
            # diminishing returns
            score += 1.0 + min(count, 5) * 0.2
    # small boost for exact phrase-ish matches
    if len(terms) > 1:
        phrase = " ".join(terms[:3])
        if phrase in lower:
            score += 1.5
    return score


def _best_snippet(text: str, terms: List[str], max_len: int = 1200) -> str:
    lower = text.lower()
    best_pos = 0
    best = -1
    for t in terms:
        pos = lower.find(t)
        if pos != -1 and (best == -1 or pos < best):
            best = pos
    if best == -1:
        snippet = text[:max_len]
    else:
        start = max(0, best - 200)
        end = min(len(text), start + max_len)
        snippet = text[start:end]
    snippet = snippet.strip()
    if len(snippet) > max_len:
        snippet = snippet[:max_len] + "..."
    return snippet


def _kind_for_path(path: Path) -> str:
    s = str(path).replace("\\", "/")
    if "/contracts/" in s or s.startswith("contracts/"):
        return "contract"
    if "/flows/" in s or s.startswith("flows/"):
        return "flow"
    if "/reports/" in s or s.startswith("reports/"):
        if "diff" in s:
            return "diff_report"
        return "report"
    if "auth.yaml" in s:
        return "auth_config"
    if "settings.yaml" in s:
        return "settings"
    return "artifact"
