import subprocess
from datetime import UTC, datetime
from pathlib import Path

import pytest

from patchwork.dataset.schema import Issue
from patchwork.dataset.split import assign_split


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout.strip()


@pytest.fixture
def local_remote(tmp_path: Path) -> tuple[Path, str, str]:
    """A local git repo standing in for GitHub, with one 'bug' commit and one fix commit.

    Returns (remote root, base sha, fix sha); the repo is reachable as ``acme/widgets``.
    """
    root = tmp_path / "remotes"
    repo = root / "acme" / "widgets"
    (repo / "src" / "widgets").mkdir(parents=True)
    (repo / "tests").mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "t")
    (repo / "src" / "widgets" / "__init__.py").write_text("")
    (repo / "src" / "widgets" / "parser.py").write_text(
        "def parse_option(raw):\n    # tokenize command line option flags\n"
        "    return raw.split('=')\n"
    )
    (repo / "src" / "widgets" / "colors.py").write_text(
        "def rgb_to_hex(r, g, b):\n    return f'#{r:02x}{g:02x}{b:02x}'\n"
    )
    (repo / "tests" / "test_parser.py").write_text("def test_ok():\n    assert True\n")
    (repo / "tests" / "test_existing.py").write_text(
        "from widgets.parser import parse_option\n\n\n"
        "def test_plain_pair():\n    assert parse_option('a=b') == ['a', 'b']\n"
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "base")
    base = _git(repo, "rev-parse", "HEAD")
    (repo / "src" / "widgets" / "parser.py").write_text(
        "def parse_option(raw):\n    return raw.split('=', 1)\n"
    )
    (repo / "tests" / "test_parser.py").write_text(
        "from widgets.parser import parse_option\n\n\ndef test_eq():\n"
        "    assert parse_option('a=b=c') == ['a', 'b=c']\n"
    )
    _git(repo, "commit", "-qam", "fix")
    fix = _git(repo, "rev-parse", "HEAD")
    return root, base, fix


def _make_issue(number: int, base: str, fix: str, **overrides) -> Issue:
    issue_id = Issue.make_id("acme/widgets", number)
    fields = {
        "id": issue_id,
        "repo": "acme/widgets",
        "number": number,
        "title": "parse_option splits option values containing '='",
        "body": "Passing `--opt a=b=c` to the command line parser drops `=c`.",
        "labels": ["bug"],
        "created_at": datetime(2025, 1, 1, tzinfo=UTC),
        "base_commit": base,
        "fix_pr": number + 1,
        "fix_commit": fix,
        "src_files_changed": ["src/widgets/parser.py"],
        "test_files_changed": ["tests/test_parser.py"],
        "fix_patch": "",
        "test_patch": "",
        "split": assign_split(issue_id),
    }
    return Issue(**(fields | overrides))


@pytest.fixture
def make_issue():
    """Factory for ``acme/widgets`` issues: ``make_issue(number, base, fix, **overrides)``."""
    return _make_issue


@pytest.fixture
def real_issue(local_remote, make_issue):
    """An ``acme/widgets`` issue carrying the real fix and test patches from the remote."""
    root, base, fix = local_remote
    repo = root / "acme" / "widgets"

    def build(number: int = 1, **overrides) -> Issue:
        fix_patch = _git(repo, "diff", base, fix, "--", "src") + "\n"
        test_patch = _git(repo, "diff", base, fix, "--", "tests") + "\n"
        fields = {"split": "dev", "fix_patch": fix_patch, "test_patch": test_patch} | overrides
        return make_issue(number, base, fix, **fields)

    return build
