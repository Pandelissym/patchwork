"""Evaluation dataset record."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

Category = Literal["bug", "feature", "question", "duplicate"]
Split = Literal["dev", "test"]


class Issue(BaseModel):
    """A closed GitHub issue fixed by a single merged PR, with its ground truth."""

    id: str  # "<owner>__<repo>-<number>"
    repo: str  # "<owner>/<repo>"
    number: int
    title: str
    body: str
    labels: list[str]
    category: Category | None  # derived from maintainer labels / issue type; None if unknown
    created_at: datetime
    base_commit: str  # the commit right before the fix
    fix_pr: int
    fix_commit: str
    src_files_changed: list[str]  # non-test .py files touched by the fix (localization truth)
    test_files_changed: list[str]
    fix_patch: str  # non-test part of the diff
    test_patch: str  # test part of the diff
    split: Split

    @staticmethod
    def make_id(repo: str, number: int) -> str:
        return f"{repo.replace('/', '__')}-{number}"


def read_issues(path: Path) -> list[Issue]:
    with path.open(encoding="utf-8") as fh:
        return [Issue.model_validate_json(line) for line in fh if line.strip()]


def load_issues(data_dir: Path) -> list[Issue]:
    """All issues from every ``*.jsonl`` file in ``data_dir``."""
    return [issue for path in sorted(data_dir.glob("*.jsonl")) for issue in read_issues(path)]


def write_issues(path: Path, issues: list[Issue]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as fh:
        for issue in sorted(issues, key=lambda i: i.number):
            fh.write(issue.model_dump_json() + "\n")
