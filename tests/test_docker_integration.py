"""Needs a running Docker daemon and network access (image build installs pytest from PyPI).

Run with ``uv run pytest -m docker``. The first run builds an environment image, which takes a
minute or two; later runs reuse it.
"""

import subprocess
from pathlib import Path

import pytest

from patchwork.eval import check_reproduction
from patchwork.sandbox import DockerSandboxProvider, SandboxError
from patchwork.sandbox.docker import docker_available, run_docker
from patchwork.stages import ReproductionResult

pytestmark = pytest.mark.docker

if not docker_available():
    pytest.skip("Docker daemon is not reachable", allow_module_level=True)

PYPROJECT = """\
[build-system]
requires = ["setuptools>=68"]
build-backend = "setuptools.build_meta"

[project]
name = "widgets"
version = "0.1"

[tool.setuptools.packages.find]
where = ["src"]
"""
BUGGY = "def parse_option(raw):\n    return raw.split('=')\n"
FIXED = "def parse_option(raw):\n    return raw.split('=', 1)\n"
TEST = (
    "from widgets.parser import parse_option\n\n\n"
    "def test_value_with_equals():\n    assert parse_option('a=b=c') == ['a', 'b=c']\n"
)


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    ).stdout


@pytest.fixture(scope="module")
def project(tmp_path_factory):
    """(snapshot of the buggy project, the real fix as a diff)."""
    root = tmp_path_factory.mktemp("proj")
    (root / "src" / "widgets").mkdir(parents=True)
    (root / "pyproject.toml").write_text(PYPROJECT)
    (root / "src" / "widgets" / "__init__.py").write_text("")
    (root / "src" / "widgets" / "parser.py").write_text(BUGGY)
    _git(root, "init", "-q", "-b", "main")
    _git(root, "add", ".")
    _git(root, "commit", "-q", "-m", "base")
    (root / "src" / "widgets" / "parser.py").write_text(FIXED)
    patch = _git(root, "diff")
    _git(root, "checkout", "-q", "--", ".")
    snapshot = tmp_path_factory.mktemp("snap")
    for path in ("pyproject.toml", "src"):
        src = root / path
        if src.is_dir():
            subprocess.run(["cp", "-R", str(src), str(snapshot / path)], check=True)
        else:
            (snapshot / path).write_text(src.read_text())
    return snapshot, patch


@pytest.fixture(scope="module")
def provider():
    return DockerSandboxProvider()


@pytest.fixture
def sandbox(provider, project):
    snapshot, _ = project
    with provider.open("acme/widgets", "base0000", snapshot) as sb:
        yield sb


def _container_exists(name: str) -> bool:
    out = run_docker(["ps", "-a", "--filter", f"name={name}", "--format", "{{.Names}}"])
    return name in out.stdout.decode()


def test_runs_as_non_root_without_network_or_credentials(sandbox, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-should-not-leak")
    assert sandbox.exec(["id", "-u"]).stdout.strip() == "1000"
    env = sandbox.exec(["env"]).stdout
    assert "sk-should-not-leak" not in env
    assert "ANTHROPIC" not in env
    probe = "import socket; socket.create_connection(('1.1.1.1', 53), timeout=3)"
    res = sandbox.exec(["python", "-c", probe], timeout=20)
    assert res.exit_code != 0
    assert "Traceback" in res.stderr  # the connection attempt raised inside the sandbox


def test_snapshot_has_no_git_history_and_files_are_writable(sandbox):
    assert not sandbox.exec(["test", "-e", ".git"]).ok
    sandbox.write_file("tests/test_x.py", "def test_x():\n    assert True\n")
    assert sandbox.read_file("tests/test_x.py").startswith("def test_x")
    assert "pyproject.toml" in sandbox.list_dir(".")
    assert sandbox.exec([*sandbox.pytest_command, "-q", "tests/test_x.py"]).ok


def test_timeout_kills_the_command(sandbox):
    res = sandbox.exec(["sleep", "60"], timeout=2)
    assert res.timed_out


def test_container_is_destroyed(provider, project):
    snapshot, _ = project
    sb = provider.open("acme/widgets", "base0000", snapshot)
    name = sb.name
    assert _container_exists(name)
    sb.destroy()
    assert not _container_exists(name)


def test_apply_patch_and_path_protection(sandbox, project):
    _, patch = project
    sandbox.apply_patch(patch)
    assert "split('=', 1)" in sandbox.read_file("src/widgets/parser.py")
    assert not sandbox.exec(["sh", "-c", "ls /tmp/*.diff"]).ok  # no copy of the patch left
    with pytest.raises(SandboxError):
        sandbox.apply_patch(patch)  # already applied


def test_reproduction_check_end_to_end(provider, project):
    from patchwork.dataset.schema import Issue

    snapshot, patch = project
    issue = Issue.model_validate(
        {
            "id": "acme__widgets-1",
            "repo": "acme/widgets",
            "number": 1,
            "title": "t",
            "body": "b",
            "labels": [],
            "created_at": "2025-01-01T00:00:00Z",
            "base_commit": "base0000",
            "fix_pr": 2,
            "fix_commit": "fix00000",
            "src_files_changed": ["src/widgets/parser.py"],
            "test_files_changed": [],
            "fix_patch": patch,
            "test_patch": "",
            "split": "dev",
        }
    )
    repro = ReproductionResult(
        status="submitted",
        test_path="tests/test_repro.py",
        files={"tests/test_repro.py": TEST},
        pre_fix_outcome="failed",
    )
    result = check_reproduction(repro, issue, snapshot, provider)
    assert result.valid, result
