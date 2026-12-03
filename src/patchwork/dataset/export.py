"""Write the dataset in a publishable layout, offline, from ``data/issues`` (docs/dataset.md)."""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from pathlib import Path

from patchwork.dataset.schema import Issue

SCHEMA_VERSION = 1

# Issue text is copied from these projects; see docs/dataset.md for what that implies.
LICENCES = {
    "pallets/click": "BSD-3-Clause",
    "python-attrs/attrs": "MIT",
    "more-itertools/more-itertools": "MIT",
}

# What a solver may see. Everything else on ``Issue`` is ground truth.
TASK_FIELDS = ("id", "repo", "number", "title", "body", "base_commit", "split")


def export_dataset(issues: list[Issue], out: Path) -> dict:
    """Write ``issues.jsonl`` (full), ``tasks.jsonl`` (solver view) and ``manifest.json``."""
    out.mkdir(parents=True, exist_ok=True)
    ordered = sorted(issues, key=lambda i: (i.repo, i.number))
    (out / "issues.jsonl").write_text(
        "".join(i.model_dump_json() + "\n" for i in ordered), encoding="utf-8"
    )
    (out / "tasks.jsonl").write_text(
        "".join(
            json.dumps(i.model_dump(mode="json", include=set(TASK_FIELDS))) + "\n" for i in ordered
        ),
        encoding="utf-8",
    )
    manifest = {
        "schema_version": SCHEMA_VERSION,
        "issues": len(ordered),
        "by_repo": dict(sorted(Counter(i.repo for i in ordered).items())),
        "by_split": dict(sorted(Counter(i.split for i in ordered).items())),
        "licences": {r: LICENCES.get(r, "see upstream") for r in sorted({i.repo for i in ordered})},
        "sha256": {
            name: hashlib.sha256((out / name).read_bytes()).hexdigest()
            for name in ("issues.jsonl", "tasks.jsonl")
        },
    }
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest
