import io
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

from patchwork.sandbox import (
    DockerSandbox,
    EnvBuilder,
    LocalSandbox,
    PathEscapeError,
    SandboxError,
    normalize_path,
)
from patchwork.sandbox.docker import snapshot_tar
from patchwork.sandbox.env import DockerSandboxProvider, image_key, plan_install, render_dockerfile


@pytest.fixture
def snapshot(tmp_path: Path) -> Path:
    root = tmp_path / "snap"
    (root / "pkg").mkdir(parents=True)
    (root / "pkg" / "__init__.py").write_text("VALUE = 1\n")
    (root / "notes.txt").write_text("hello\n")
    return root


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("a/b.py", "a/b.py"),
        ("./a//b.py", "a/b.py"),
        ("a/../b.py", "b.py"),
        ("/workspace/a.py", "a.py"),
        (".", "."),
        ("/workspace", "."),
    ],
)
def test_normalize_path_accepts(raw, expected):
    assert normalize_path(raw) == expected


@pytest.mark.parametrize("raw", ["../x", "a/../../x", "/etc/passwd", "/workspacex/a", "", "a\x00b"])
def test_normalize_path_rejects_escapes(raw):
    with pytest.raises(PathEscapeError):
        normalize_path(raw)


def test_local_sandbox_is_a_copy_and_is_destroyed(snapshot):
    sb = LocalSandbox(snapshot)
    sb.write_file("pkg/new.py", "x = 1\n")
    sb.write_file("pkg/__init__.py", "VALUE = 2\n")
    assert sb.read_file("pkg/new.py") == "x = 1\n"
    assert sb.list_dir(".") == ["notes.txt", "pkg/"]
    assert (snapshot / "pkg" / "__init__.py").read_text() == "VALUE = 1\n"  # snapshot untouched
    assert not (snapshot / "pkg" / "new.py").exists()
    root = sb.root
    sb.destroy()
    assert not root.exists()


def test_local_sandbox_exec_timeout_and_env(snapshot, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-secret")
    with LocalSandbox(snapshot) as sb:
        res = sb.exec(
            [sys.executable, "-c", "import os; print(os.environ.get('ANTHROPIC_API_KEY'))"]
        )
        assert res.ok
        assert res.stdout.strip() == "None"  # no credentials leak in
        slow = sb.exec([sys.executable, "-c", "import time; time.sleep(30)"], timeout=0.5)
        assert slow.timed_out
        assert not slow.ok
        assert sb.exec(["definitely-not-a-binary"]).exit_code == 127


def test_local_sandbox_blocks_path_escape_and_symlinks(snapshot, tmp_path):
    outside = tmp_path / "secret.txt"
    outside.write_text("top secret")
    (snapshot / "link.txt").symlink_to(outside)
    with LocalSandbox(snapshot) as sb:
        for bad in ("../secret.txt", "/etc/passwd"):
            with pytest.raises(PathEscapeError):
                sb.read_file(bad)
            with pytest.raises(PathEscapeError):
                sb.write_file(bad, "x")
        with pytest.raises(PathEscapeError):
            sb.read_file("link.txt")  # symlink pointing out of the workspace


def test_local_sandbox_apply_patch(snapshot):
    patch = "--- a/pkg/__init__.py\n+++ b/pkg/__init__.py\n@@ -1 +1 @@\n-VALUE = 1\n+VALUE = 42\n"
    with LocalSandbox(snapshot) as sb:
        sb.apply_patch(patch)
        assert sb.read_file("pkg/__init__.py") == "VALUE = 42\n"
        with pytest.raises(SandboxError, match="did not apply"):
            sb.apply_patch(patch)  # already applied


def test_local_sandbox_apply_patch_cannot_escape(snapshot, tmp_path):
    patch = "--- a/../../evil.txt\n+++ b/../../evil.txt\n@@ -0,0 +1 @@\n+pwned\n"
    with LocalSandbox(snapshot) as sb, pytest.raises(SandboxError):
        sb.apply_patch(patch)
    assert not (tmp_path / "evil.txt").exists()


# --- Docker: command construction, with a fake CLI so no daemon is needed -----------------------


class FakeCli:
    def __init__(self, returncode: int = 0, stdout: bytes = b""):
        self.calls: list[tuple[list[str], bytes | None]] = []
        self.returncode, self.stdout = returncode, stdout

    def __call__(self, args, *, input=None, timeout=None):
        self.calls.append((list(args), input))
        return subprocess.CompletedProcess(args, self.returncode, self.stdout, b"")


def test_docker_run_is_locked_down(snapshot):
    cli = FakeCli()
    sb = DockerSandbox("patchwork-env:abc", snapshot, cli=cli)
    run = cli.calls[0][0]
    assert run[0] == "run"
    assert run[run.index("--network") + 1] == "none"
    assert run[run.index("--user") + 1] == "1000:1000"
    assert run[run.index("--cap-drop") + 1] == "ALL"
    assert "no-new-privileges" in run
    for flag in ("--cpus", "--memory", "--memory-swap", "--pids-limit"):
        assert flag in run
    assert "-v" not in run
    assert "--volume" not in run
    assert "--env-file" not in run
    assert "--privileged" not in run
    assert run[-3] == "patchwork-env:abc"
    # The snapshot is streamed in as a tar, with no .git directory to leak history.
    load_args, payload = cli.calls[1]
    assert load_args[:3] == ["exec", "-i", sb.name]
    with tarfile.open(fileobj=io.BytesIO(payload)) as tar:
        names = tar.getnames()
    assert "pkg/__init__.py" in names
    sb.destroy()
    sb.destroy()  # idempotent
    assert [c[0][0] for c in cli.calls].count("rm") == 1


def test_docker_exec_wraps_with_timeout_and_destroys_on_failed_load(snapshot):
    cli = FakeCli()
    sb = DockerSandbox("img", snapshot, cli=cli)
    sb.exec(["python", "-m", "pytest", "-q"], timeout=30)
    args = cli.calls[-1][0]
    assert args == ["exec", sb.name, "timeout", "-s", "KILL", "30", "python", "-m", "pytest", "-q"]

    class FailsOnExec(FakeCli):
        def __call__(self, args, *, input=None, timeout=None):
            res = super().__call__(args, input=input, timeout=timeout)
            if args[0] == "exec":
                return subprocess.CompletedProcess(args, 1, b"", b"tar: boom")
            return res

    failing = FailsOnExec()
    with pytest.raises(SandboxError, match="snapshot"):
        DockerSandbox("img", snapshot, cli=failing)
    assert failing.calls[-1][0][0] == "rm"


def test_docker_paths_are_validated_before_reaching_docker(snapshot):
    cli = FakeCli()
    sb = DockerSandbox("img", snapshot, cli=cli)
    n = len(cli.calls)
    with pytest.raises(PathEscapeError):
        sb.read_file("../../etc/passwd")
    with pytest.raises(PathEscapeError):
        sb.write_file("/etc/cron.d/x", "x")
    assert len(cli.calls) == n


def test_snapshot_tar_sets_sandbox_owner(snapshot):
    with tarfile.open(fileobj=io.BytesIO(snapshot_tar(snapshot))) as tar:
        assert {m.uid for m in tar.getmembers()} == {1000}


# --- Environment images ---------------------------------------------------------------------------


def _project(tmp_path: Path, pyproject: str, **files: str) -> Path:
    root = tmp_path / "proj"
    root.mkdir()
    (root / "pyproject.toml").write_text(pyproject)
    for name, content in files.items():
        path = root / name.replace("__", "/")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
    return root


def test_plan_install_prefers_dependency_groups(tmp_path):
    root = _project(
        tmp_path, '[project]\nname="x"\n[dependency-groups]\ndev = ["tox"]\ntests = ["pytest"]\n'
    )
    cmds = [s.command for s in plan_install(root)]
    assert cmds[1] == "pip install -e ."
    assert cmds[2] == "pip install --group tests || pip install --group dev || true"
    assert cmds[-1] == "pip install pytest"


def test_plan_install_falls_back_to_extras_then_requirements(tmp_path):
    extras = _project(
        tmp_path, '[project]\nname="x"\n[project.optional-dependencies]\ntests = ["pytest"]\n'
    )
    assert "pip install -e '.[tests]' || true" in [s.command for s in plan_install(extras)]
    reqs = tmp_path / "reqs"
    reqs.mkdir()
    (reqs / "requirements").mkdir()
    (reqs / "requirements" / "tests.txt").write_text("pytest\n")
    (reqs / "setup.py").write_text("")
    cmds = [s.command for s in plan_install(reqs)]
    assert "pip install -r requirements/tests.txt || true" in cmds


def test_plan_install_tolerates_missing_or_broken_pyproject(tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    assert [s.command for s in plan_install(empty)] == [
        "pip install --upgrade pip",
        "pip install pytest",
    ]
    broken = _project(tmp_path, "this is [not toml")
    assert plan_install(broken)[-1].command == "pip install pytest"


def test_dockerfile_installs_with_network_and_runs_as_sandbox_user():
    text = render_dockerfile(plan_install(Path("/nonexistent")), "3.12")
    assert text.startswith("FROM python:3.12-slim")
    assert "SETUPTOOLS_SCM_PRETEND_VERSION" in text  # attrs' hatch-vcs needs a version
    assert text.rstrip().endswith("USER sandbox")
    assert "chown -R sandbox:sandbox /workspace" in text


def test_image_key_is_stable_and_specific():
    assert image_key("a/b", "c1") == image_key("a/b", "c1")
    assert len({image_key("a/b", "c1"), image_key("a/b", "c2"), image_key("a/c", "c1")}) == 3


def test_env_builder_caches_by_key(tmp_path, snapshot):
    class Cli(FakeCli):
        def __init__(self):
            super().__init__()
            self.built: set[str] = set()

        def __call__(self, args, *, input=None, timeout=None):
            self.calls.append((list(args), input))
            if args[:2] == ["image", "inspect"]:
                return subprocess.CompletedProcess(
                    args, 0 if args[2] in self.built else 1, b"", b""
                )
            if args[0] == "build":
                ctx = Path(args[-1])
                assert (ctx / "Dockerfile").exists()
                assert (ctx / "repo" / "pkg" / "__init__.py").exists()
                self.built.add(args[args.index("--tag") + 1])
            return subprocess.CompletedProcess(args, 0, b"", b"")

    cli = Cli()
    builder = EnvBuilder(cli=cli)
    tag = builder.ensure_image("acme/widgets", "abc123", snapshot)
    assert builder.ensure_image("acme/widgets", "abc123", snapshot) == tag
    assert [c[0][0] for c in cli.calls].count("build") == 1
    provider = DockerSandboxProvider(builder=builder, cli=cli)
    sb = provider.open("acme/widgets", "abc123", snapshot)
    assert [c[0][0] for c in cli.calls].count("build") == 1
    sb.destroy()


def test_env_builder_reports_build_failure(snapshot):
    class Cli(FakeCli):
        def __call__(self, args, *, input=None, timeout=None):
            if args[0] == "build":
                return subprocess.CompletedProcess(args, 1, b"", b"ERROR: no matching distribution")
            return subprocess.CompletedProcess(args, 1, b"", b"")

    with pytest.raises(SandboxError, match="no matching distribution"):
        EnvBuilder(cli=Cli()).ensure_image("acme/widgets", "abc", snapshot)


def test_docker_pytest_ignores_repo_warning_filters_and_image_has_less(snapshot):
    sb = DockerSandbox("img", snapshot, cli=FakeCli())
    assert sb.pytest_command[-2:] == ["-p", "no:warnings"]
    assert " less" in render_dockerfile(plan_install(Path("/nonexistent")), "3.12")
