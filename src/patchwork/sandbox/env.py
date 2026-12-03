"""Per-repo, per-commit environment images.

Dependencies are installed at *build* time, where the network is allowed. Containers started from
the image run with ``--network none``. Images are cached by a key over (repo, commit, recipe
version, Python version), so a repo/commit is built once.
"""

from __future__ import annotations

import hashlib
import shutil
import tempfile
import tomllib
from dataclasses import dataclass
from pathlib import Path

from patchwork.sandbox.base import SandboxError
from patchwork.sandbox.docker import DEFAULT_LIMITS, DockerCli, DockerSandbox, Limits, run_docker

RECIPE_VERSION = "2"  # bump when the Dockerfile template or install plan changes
DEFAULT_PYTHON = "3.12"
TEST_GROUP_NAMES = ("tests", "test", "testing", "dev")
REQUIREMENT_FILES = (
    "requirements/tests.txt",
    "requirements/test.txt",
    "requirements-test.txt",
    "requirements-tests.txt",
    "test-requirements.txt",
    "requirements/dev.txt",
)
BUILD_TIMEOUT_S = 1800


@dataclass(frozen=True)
class InstallStep:
    command: str
    required: bool = True  # optional steps may fail without failing the build


def plan_install(root: Path) -> list[InstallStep]:
    """The shell steps that make ``root`` importable and its test suite runnable.

    Handles the three target repos: click (``dependency-groups``), attrs (groups plus hatch-vcs
    versioning) and more-itertools (flit, no test dependencies beyond pytest).
    """
    steps = [InstallStep("pip install --upgrade pip")]
    pyproject = root / "pyproject.toml"
    data: dict = {}
    if pyproject.exists():
        try:
            data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
        except tomllib.TOMLDecodeError:
            data = {}
    if pyproject.exists() or (root / "setup.py").exists() or (root / "setup.cfg").exists():
        steps.append(InstallStep("pip install -e ."))

    groups = data.get("dependency-groups", {})
    extras = data.get("project", {}).get("optional-dependencies", {})
    names = [n for n in TEST_GROUP_NAMES if n in groups]
    extra_names = [n for n in TEST_GROUP_NAMES if n in extras]
    requirement_files = [f for f in REQUIREMENT_FILES if (root / f).exists()]
    if names:  # try the narrowest group first, fall back to broader ones
        steps.append(
            InstallStep(" || ".join(f"pip install --group {n}" for n in names) + " || true", False)
        )
    elif extra_names:
        steps.append(
            InstallStep(
                " || ".join(f"pip install -e '.[{n}]'" for n in extra_names) + " || true", False
            )
        )
    elif requirement_files:
        steps.append(
            InstallStep(
                " || ".join(f"pip install -r {f}" for f in requirement_files) + " || true", False
            )
        )
    steps.append(InstallStep("pip install pytest"))
    return steps


def render_dockerfile(steps: list[InstallStep], python: str = DEFAULT_PYTHON) -> str:
    run_lines = " && \\\n    ".join(s.command if s.required else f"( {s.command} )" for s in steps)
    return f"""FROM python:{python}-slim
# Version metadata comes from git in these repos; the snapshot has no history.
ENV SETUPTOOLS_SCM_PRETEND_VERSION=0.0.0 \\
    PIP_DISABLE_PIP_VERSION_CHECK=1 \\
    PIP_NO_CACHE_DIR=1 \\
    PYTHONUNBUFFERED=1
RUN apt-get update \\
    && apt-get install -y --no-install-recommends git ripgrep less \\
    && rm -rf /var/lib/apt/lists/*
RUN useradd --create-home --uid 1000 sandbox && mkdir /workspace
COPY repo/ /workspace/
WORKDIR /workspace
RUN {run_lines}
RUN chown -R sandbox:sandbox /workspace
USER sandbox
"""


def image_key(repo: str, commit: str, python: str = DEFAULT_PYTHON) -> str:
    raw = f"{repo}\0{commit}\0{RECIPE_VERSION}\0{python}"
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


class EnvBuilder:
    def __init__(self, *, python: str = DEFAULT_PYTHON, cli: DockerCli = run_docker) -> None:
        self.python = python
        self._cli = cli

    def image_tag(self, repo: str, commit: str) -> str:
        return f"patchwork-env:{image_key(repo, commit, self.python)}"

    def has_image(self, tag: str) -> bool:
        return self._cli(["image", "inspect", tag], timeout=30).returncode == 0

    def ensure_image(self, repo: str, commit: str, snapshot: Path) -> str:
        """Return the tag of the environment image, building it (with network) if missing."""
        tag = self.image_tag(repo, commit)
        if self.has_image(tag):
            return tag
        dockerfile = render_dockerfile(plan_install(snapshot), self.python)
        with tempfile.TemporaryDirectory(prefix="patchwork-build-") as tmp:
            ctx = Path(tmp)
            shutil.copytree(snapshot, ctx / "repo", symlinks=True)
            (ctx / "Dockerfile").write_text(dockerfile, encoding="utf-8")
            res = self._cli(
                ["build", "--tag", tag, "--label", "patchwork=env", str(ctx)],
                timeout=BUILD_TIMEOUT_S,
            )
        if res.returncode != 0:
            tail = (res.stderr or res.stdout).decode("utf-8", errors="replace")[-2000:]
            raise SandboxError(f"Environment build for {repo}@{commit[:10]} failed:\n{tail}")
        return tag


class DockerSandboxProvider:
    """Builds (or reuses) the environment image, then starts a locked-down container."""

    def __init__(
        self,
        *,
        builder: EnvBuilder | None = None,
        limits: Limits = DEFAULT_LIMITS,
        cli: DockerCli = run_docker,
    ) -> None:
        self.builder = builder or EnvBuilder(cli=cli)
        self.limits = limits
        self._cli = cli

    def open(self, repo: str, commit: str, snapshot: Path) -> DockerSandbox:
        image = self.builder.ensure_image(repo, commit, snapshot)
        return DockerSandbox(image, snapshot, limits=self.limits, cli=self._cli)
