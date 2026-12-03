"""Demo app configuration. Everything comes from the environment; nothing has a secret default."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

REPO_RE = re.compile(r"^[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}$")

# The upstream projects the dataset is mined from. The app must never act on these, even if a
# misconfiguration lists them: it is meant for a fork you own.
PROTECTED_REPOS = frozenset(
    {"pallets/click", "python-attrs/attrs", "more-itertools/more-itertools"}
)


class ConfigError(ValueError):
    """The configuration is unsafe or incomplete; the message says what to fix."""


@dataclass(frozen=True)
class AppConfig:
    allowed_repos: frozenset[str]  # lower-case "owner/name"; anything else is refused
    webhook_secret: bytes = field(repr=False)
    app_id: str = ""
    private_key_path: Path | None = None
    dry_run: bool = True  # default: write would-be PRs and comments to disk only
    state_dir: Path = Path(".patchwork-app")
    trigger_label: str = "patchwork"
    base_ref: str = ""  # "" means the fork's default branch
    allowed_senders: frozenset[str] = frozenset()  # empty: anyone who can label issues
    model: str = "claude-sonnet-4-5"
    host: str = "127.0.0.1"
    port: int = 8080
    max_body_bytes: int = 1_000_000
    max_queued: int = 5

    def __post_init__(self) -> None:
        if not self.allowed_repos:
            raise ConfigError("PATCHWORK_ALLOWED_REPOS must list the demo fork(s)")
        for repo in self.allowed_repos:
            if not REPO_RE.match(repo) or any(p in (".", "..") for p in repo.split("/")):
                raise ConfigError(f"not an owner/name repository: {repo!r}")
            if repo != repo.lower():
                raise ConfigError(f"allowlist entries must be lower-case: {repo!r}")
            if repo in PROTECTED_REPOS:
                raise ConfigError(f"{repo} is an upstream dataset repo; the app only runs on forks")
        if len(self.webhook_secret) < 16:
            raise ConfigError("PATCHWORK_WEBHOOK_SECRET must be at least 16 characters")
        if self.private_key_path is None or not self.app_id:
            raise ConfigError("PATCHWORK_APP_ID and PATCHWORK_PRIVATE_KEY_PATH are required")
        if not self.dry_run and not self.allowed_senders:
            raise ConfigError(
                "live mode needs PATCHWORK_ALLOWED_SENDERS (who may trigger paid runs)"
            )

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> AppConfig:
        def items(name: str) -> frozenset[str]:
            return frozenset(p.strip().lower() for p in env.get(name, "").split(",") if p.strip())

        key = env.get("PATCHWORK_PRIVATE_KEY_PATH", "")
        try:
            port = int(env.get("PATCHWORK_PORT", "8080"))
        except ValueError as exc:
            raise ConfigError("PATCHWORK_PORT must be an integer") from exc
        return cls(
            allowed_repos=items("PATCHWORK_ALLOWED_REPOS"),
            webhook_secret=env.get("PATCHWORK_WEBHOOK_SECRET", "").encode(),
            app_id=env.get("PATCHWORK_APP_ID", ""),
            private_key_path=Path(key) if key else None,
            dry_run=env.get("PATCHWORK_DRY_RUN", "1") != "0",  # only an explicit "0" goes live
            state_dir=Path(env.get("PATCHWORK_STATE_DIR", ".patchwork-app")),
            trigger_label=env.get("PATCHWORK_TRIGGER_LABEL", "patchwork"),
            base_ref=env.get("PATCHWORK_BASE_REF", ""),
            allowed_senders=items("PATCHWORK_ALLOWED_SENDERS"),
            model=env.get("PATCHWORK_MODEL", "claude-sonnet-4-5"),
            host=env.get("PATCHWORK_HOST", "127.0.0.1"),
            port=port,
        )


def allowlist_from_env(env: Mapping[str, str]) -> frozenset[str]:
    """Just the repository allowlist, for commands that do not serve webhooks."""
    repos = frozenset(
        p.strip().lower() for p in env.get("PATCHWORK_ALLOWED_REPOS", "").split(",") if p.strip()
    )
    if not repos:
        raise ConfigError("PATCHWORK_ALLOWED_REPOS must list the demo fork(s)")
    for repo in repos:
        if not REPO_RE.match(repo) or any(p in (".", "..") for p in repo.split("/")):
            raise ConfigError(f"not an owner/name repository: {repo!r}")
    return repos
