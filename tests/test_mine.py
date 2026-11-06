import copy
from datetime import UTC, datetime

import pytest

from patchwork.dataset.mine import (
    build_issue,
    derive_category,
    is_source_path,
    is_test_path,
    mine_repo,
    select_pr,
    split_diff,
)
from patchwork.repo import RepoCache

SRC_CHUNK = """diff --git a/src/pkg/core.py b/src/pkg/core.py
index 111..222 100644
--- a/src/pkg/core.py
+++ b/src/pkg/core.py
@@ -1 +1 @@
-x = 1
+x = 2
"""
TEST_CHUNK = """diff --git a/tests/test_core.py b/tests/test_core.py
index 333..444 100644
--- a/tests/test_core.py
+++ b/tests/test_core.py
@@ -1 +1,2 @@
 import pkg
+assert pkg.core.x == 2
"""
CHANGES_CHUNK = """diff --git a/CHANGES.rst b/CHANGES.rst
--- a/CHANGES.rst
+++ b/CHANGES.rst
@@ -1 +1,2 @@
+- fixed x
"""


def pr_node(files, merged=True, repo="acme/widgets", number=11):
    return {
        "number": number,
        "merged": merged,
        "repository": {"nameWithOwner": repo},
        "mergeCommit": {"oid": "f" * 40} if merged else None,
        "files": {"nodes": [{"path": p} for p in files]},
    }


def issue_node(prs, state_reason="COMPLETED", labels=("bug",)):
    return {
        "number": 10,
        "title": "x is wrong",
        "body": None,
        "createdAt": "2025-03-01T00:00:00Z",
        "stateReason": state_reason,
        "issueType": None,
        "labels": {"nodes": [{"name": n} for n in labels]},
        "closedByPullRequestsReferences": {"nodes": prs},
    }


@pytest.mark.parametrize(
    ("path", "is_test"),
    [
        ("tests/test_core.py", True),
        ("src/pkg/tests/helpers.py", True),
        ("test_thing.py", True),
        ("pkg/thing_test.py", True),
        ("conftest.py", True),
        ("src/pkg/core.py", False),
        ("src/pkg/testing.py", False),
    ],
)
def test_is_test_path(path, is_test):
    assert is_test_path(path) is is_test


@pytest.mark.parametrize(
    ("path", "is_src"),
    [
        ("src/pkg/core.py", True),
        ("pkg/__init__.py", True),
        ("docs/conf.py", False),
        ("setup.py", False),
        ("tests/test_core.py", False),
        ("CHANGES.rst", False),
    ],
)
def test_is_source_path(path, is_src):
    assert is_source_path(path) is is_src


def test_split_diff_keys_by_path():
    chunks = split_diff(SRC_CHUNK + TEST_CHUNK)
    assert list(chunks) == ["src/pkg/core.py", "tests/test_core.py"]
    assert chunks["tests/test_core.py"] == TEST_CHUNK


@pytest.mark.parametrize(
    ("labels", "issue_type", "expected"),
    [
        (["Bug"], None, "bug"),
        (["type: enhancement"], None, "feature"),
        (["duplicate", "bug"], None, "duplicate"),
        ([], "Feature", "feature"),
        (["help wanted"], None, None),
    ],
)
def test_derive_category(labels, issue_type, expected):
    assert derive_category(labels, issue_type) == expected


def test_select_pr_accepts_single_merged_pr():
    pr = pr_node(["src/pkg/core.py"])
    unmerged = pr_node([], merged=False, number=12)
    assert select_pr(issue_node([pr, unmerged]), "acme/widgets") == (pr, None)


@pytest.mark.parametrize(
    ("node", "reason"),
    [
        (issue_node([pr_node([])], state_reason="NOT_PLANNED"), "not_completed"),
        (issue_node([]), "no_merged_pr"),
        (issue_node([pr_node([], repo="someone/fork")]), "no_merged_pr"),
        (issue_node([pr_node([]), pr_node([], number=12)]), "multiple_prs"),
    ],
)
def test_select_pr_rejections(node, reason):
    assert select_pr(node, "acme/widgets") == (None, reason)


def test_build_issue_splits_patch_and_records_ground_truth():
    diff = SRC_CHUNK + CHANGES_CHUNK + TEST_CHUNK
    pr = pr_node(["src/pkg/core.py", "CHANGES.rst", "tests/test_core.py"])
    issue, reason = build_issue(issue_node([pr]), pr, "acme/widgets", "b" * 40, diff)
    assert reason is None
    assert issue.id == "acme__widgets-10"
    assert issue.body == ""
    assert issue.category == "bug"
    assert issue.src_files_changed == ["src/pkg/core.py"]
    assert issue.test_files_changed == ["tests/test_core.py"]
    assert issue.test_patch == TEST_CHUNK
    assert issue.fix_patch == SRC_CHUNK + CHANGES_CHUNK
    assert issue.base_commit == "b" * 40
    assert issue.fix_commit == "f" * 40


@pytest.mark.parametrize(
    ("diff", "reason"),
    [
        (TEST_CHUNK + CHANGES_CHUNK, "no_source_change"),
        (SRC_CHUNK, "no_test_change"),
        (SRC_CHUNK + TEST_CHUNK.replace("import pkg", "requests.get(url)"), "needs_network"),
    ],
)
def test_build_issue_rejections(diff, reason):
    pr = pr_node(list(split_diff(diff)))
    assert build_issue(issue_node([pr]), pr, "acme/widgets", "b" * 40, diff) == (None, reason)


def test_build_issue_rejects_diff_that_does_not_match_pr_files():
    pr = pr_node(["src/pkg/core.py", "tests/test_core.py", "src/pkg/other.py"])
    diff = SRC_CHUNK + TEST_CHUNK
    assert build_issue(issue_node([pr]), pr, "acme/widgets", "b", diff) == (None, "diff_mismatch")


class FakeGitHub:
    def __init__(self, pages):
        self.pages = pages
        self.calls = 0

    def graphql(self, query, variables):
        page = self.pages[self.calls]
        self.calls += 1
        return {"repository": {"issues": page}}


def test_mine_repo_end_to_end_against_local_git(local_remote, tmp_path):
    root, base, fix = local_remote
    pr = pr_node(["src/widgets/parser.py", "tests/test_parser.py"])
    pr["mergeCommit"]["oid"] = fix
    old = copy.deepcopy(issue_node([pr]))
    old["createdAt"] = "2020-01-01T00:00:00Z"
    pages = [
        {
            "pageInfo": {"hasNextPage": True, "endCursor": "c1"},
            "nodes": [issue_node([pr]), issue_node([], state_reason="NOT_PLANNED")],
        },
        {"pageInfo": {"hasNextPage": True, "endCursor": "c2"}, "nodes": [old]},
    ]
    client = FakeGitHub(pages)
    cache = RepoCache(tmp_path / "cache", remote_template=str(root / "{repo}"))

    report = mine_repo(client, cache, "acme/widgets", datetime(2024, 1, 1, tzinfo=UTC))

    assert client.calls == 2  # stops paging once issues are older than `since`
    assert report.rejected == {"not_completed": 1}
    [issue] = report.kept
    assert issue.base_commit == base
    assert issue.src_files_changed == ["src/widgets/parser.py"]
    assert "split('=', 1)" in issue.fix_patch


@pytest.mark.slow
def test_mine_real_github(tmp_path):
    """Hits the real (free, read-only) GitHub API and clones click."""
    from patchwork.dataset.github import GitHubClient

    client = GitHubClient()
    try:
        report = mine_repo(
            client, RepoCache(tmp_path), "pallets/click", datetime(2025, 6, 1, tzinfo=UTC)
        )
    finally:
        client.close()
    assert report.kept
    assert all(i.src_files_changed and i.test_files_changed for i in report.kept)
