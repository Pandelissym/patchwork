"""LLM-free baselines that every later stage has to beat."""

from __future__ import annotations

import math
import re
from collections import Counter
from pathlib import Path, PurePosixPath

from patchwork.dataset.mine import is_source_path
from patchwork.eval.solver import RunContext, Task, TriageResult
from patchwork.repo import list_source_files

_WORD = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_CAMEL = re.compile(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|\d+")
_PY_PATH = re.compile(r"[\w./\\-]+\.py\b")
STOPWORDS = frozenset(
    {
        "the",
        "a",
        "an",
        "and",
        "or",
        "of",
        "to",
        "in",
        "is",
        "it",
        "this",
        "that",
        "for",
        "on",
        "with",
        "as",
        "be",
        "are",
        "was",
        "not",
        "if",
        "when",
        "self",
        "def",
        "return",
        "import",
        "from",
        "none",
        "true",
        "false",
        "py",
    }
)


def tokenize(text: str) -> list[str]:
    """Identifiers plus their snake/camel-case parts, lowercased."""
    tokens = []
    for word in _WORD.findall(text):
        parts = [p for chunk in word.split("_") for p in _CAMEL.findall(chunk)]
        for tok in {word.lower(), *(p.lower() for p in parts)}:
            if len(tok) > 1 and tok not in STOPWORDS:
                tokens.append(tok)
    return tokens


class BM25:
    def __init__(self, docs: list[list[str]], k1: float = 1.5, b: float = 0.75) -> None:
        self.k1, self.b = k1, b
        self.tfs = [Counter(d) for d in docs]
        self.lens = [len(d) for d in docs]
        self.avg_len = sum(self.lens) / len(docs) if docs else 0.0
        df = Counter(tok for tf in self.tfs for tok in tf)
        n = len(docs)
        self.idf = {t: math.log(1 + (n - f + 0.5) / (f + 0.5)) for t, f in df.items()}

    def scores(self, query: list[str]) -> list[float]:
        q = Counter(query)
        out = []
        for tf, length in zip(self.tfs, self.lens, strict=True):
            norm = self.k1 * (1 - self.b + self.b * length / (self.avg_len or 1))
            out.append(
                sum(
                    self.idf.get(t, 0.0) * qf * tf[t] * (self.k1 + 1) / (tf[t] + norm)
                    for t, qf in q.items()
                    if t in tf
                )
            )
        return out


def mentioned_paths(text: str, candidates: list[str]) -> list[str]:
    """Candidate files the issue names explicitly (e.g. in a traceback), in order of mention."""
    found: list[str] = []
    for raw in _PY_PATH.findall(text.replace("\\", "/")):
        for cand in candidates:
            if cand not in found and (raw.endswith("/" + cand) or raw == cand):
                found.append(cand)
    return found


class BaselineSolver:
    """Majority-class triage plus BM25 file ranking over the issue text."""

    name = "baseline"
    PATH_WEIGHT = 3

    def triage(self, task: Task, ctx: RunContext) -> TriageResult:
        return TriageResult(category="bug", rationale="majority class")

    def localize(self, task: Task, repo_path: Path, ctx: RunContext) -> list[str]:
        files = [f for f in list_source_files(repo_path) if is_source_path(f)]
        if not files:
            return []
        docs = []
        for rel in files:
            content = (repo_path / rel).read_text(encoding="utf-8", errors="replace")
            path_tokens = tokenize(" ".join(PurePosixPath(rel).with_suffix("").parts))
            docs.append(tokenize(content) + path_tokens * self.PATH_WEIGHT)
        text = f"{task.title}\n{task.body}"
        scores = BM25(docs).scores(tokenize(text))
        ranked = [f for _, f in sorted(zip(scores, files, strict=True), key=lambda x: -x[0])]
        explicit = mentioned_paths(text, files)
        ranking = explicit + [f for f in ranked if f not in explicit]
        ctx.trace.emit(
            ctx.stage,
            "tool_call",
            tool="bm25",
            args={"n_files": len(files), "explicit_mentions": explicit},
            result=ranking[:10],
        )
        return ranking
