"""The webhook handler: verify, filter, run the orchestrator, publish a draft PR or a comment.

The order of checks is deliberate: signature first (nothing is parsed before it passes), then
the repository allowlist, then idempotency, and only then any work. See ADR 0017.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from threading import Lock
from typing import Any, Protocol

from patchwork.app.config import AppConfig
from patchwork.app.github import (
    GitHubClient,
    PatchRejected,
    check_branch,
    check_sha,
    patch_to_files,
)
from patchwork.app.render import branch_name, render_escalation, render_pr
from patchwork.app.security import sanitize_text, verify_signature
from patchwork.app.store import DeliveryStore
from patchwork.escalation import Escalation, Evidence, Outcome
from patchwork.eval.solver import Task

log = logging.getLogger("patchwork.app")

MAX_TITLE = 300
MAX_BODY = 20_000
_BASE_LABEL = re.compile(r"^base:([A-Za-z0-9][A-Za-z0-9._/-]{0,99})$")


@dataclass(frozen=True)
class Reply:
    status: int
    message: str


class Runner(Protocol):
    """Runs the orchestrator on a snapshot. Should return an outcome; the service guards anyway."""

    def run(
        self, task: Task, snapshot: Path, commit: str, run_dir: Path, run_id: str
    ) -> Outcome: ...


@dataclass(frozen=True)
class Job:
    repo: str
    number: int
    title: str
    body: str
    installation: int
    base_ref: str
    delivery: str


class Service:
    def __init__(
        self,
        config: AppConfig,
        *,
        client_factory: Callable[[int, str], GitHubClient],
        runner: Runner,
        snapshots: Callable[[str, str], Path],
        submit: Callable[[Callable[[], None]], Any],
    ) -> None:
        self.config = config
        self.client_factory = client_factory
        self.runner = runner
        self.snapshots = snapshots
        self.submit = submit
        self.store = DeliveryStore(config.state_dir)
        self._queued = 0
        self._lock = Lock()

    def shutdown(self) -> None:
        shut = getattr(self.submit, "__self__", None)
        if hasattr(shut, "shutdown"):
            shut.shutdown(wait=False, cancel_futures=True)

    # --- request path (fast; GitHub gives a webhook about ten seconds) ---------------------

    def handle_webhook(self, headers: Mapping[str, str], body: bytes) -> Reply:
        h = {k.lower(): v for k, v in headers.items()}
        if len(body) > self.config.max_body_bytes:
            return Reply(413, "payload too large")
        if not verify_signature(self.config.webhook_secret, body, h.get("x-hub-signature-256")):
            return Reply(401, "bad signature")
        event = h.get("x-github-event", "")
        if event == "ping":
            return Reply(200, "pong")
        if event != "issues":
            return Reply(202, f"ignored event {event[:30]!r}")
        try:
            payload = json.loads(body)
            job = self._to_job(payload, h.get("x-github-delivery", ""))
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            return Reply(400, f"unusable payload ({type(exc).__name__})")
        if isinstance(job, Reply):
            return job
        with self._lock:
            if self._queued >= self.config.max_queued:
                return Reply(429, "busy; try again later")
            if not self.store.claim_delivery(job.delivery):
                return Reply(200, "duplicate or malformed delivery id")
            if not self.store.claim_issue(job.repo, job.number):
                return Reply(200, "issue already handled")
            self._queued += 1
        try:
            self.submit(lambda: self._guarded(job))
        except Exception as exc:  # e.g. the worker pool was shut down
            with self._lock:
                self._queued -= 1
            self.store.finish_issue(job.repo, job.number, status="error", error=type(exc).__name__)
            return Reply(503, "could not queue the job")
        return Reply(202, "accepted")

    def _to_job(self, payload: dict[str, Any], delivery: str) -> Job | Reply:
        repo = str(payload["repository"]["full_name"]).lower()
        if repo not in self.config.allowed_repos:
            return Reply(403, "repository is not on the allowlist")
        action = payload.get("action")
        issue = payload["issue"]
        if "pull_request" in issue or issue.get("state") != "open":
            return Reply(202, "not an open issue")
        labels = [str(label["name"]) for label in issue.get("labels", [])]
        trigger = self.config.trigger_label
        if action == "labeled":
            if payload["label"]["name"] != trigger:
                return Reply(202, "not the trigger label")
        elif action != "opened" or trigger not in labels:
            return Reply(202, f"ignored action {str(action)[:30]!r}")
        sender = str(payload["sender"]["login"]).lower()
        if self.config.allowed_senders and sender not in self.config.allowed_senders:
            return Reply(403, "sender is not allowed")
        # Only collaborators can label issues, so a ``base:<branch>`` label is trusted input.
        base = next((m.group(1) for n in labels if (m := _BASE_LABEL.match(n))), "")
        return Job(
            repo=repo,
            number=int(issue["number"]),
            title=str(issue["title"])[:MAX_TITLE],
            body=str(issue.get("body") or "")[:MAX_BODY],
            installation=int(payload["installation"]["id"]),
            base_ref=base or self.config.base_ref,
            delivery=delivery,
        )

    # --- background path -----------------------------------------------------------------

    def _guarded(self, job: Job) -> None:
        try:
            self.process(job)
        except Exception as exc:  # nothing may escape the worker; never log request headers
            log.error("job %s#%s failed: %s", job.repo, job.number, type(exc).__name__)
            self.store.finish_issue(job.repo, job.number, status="error", error=type(exc).__name__)
        finally:
            with self._lock:
                self._queued -= 1

    def process(self, job: Job) -> str:
        """Run one issue end to end. Returns ``patch`` or ``escalation`` (what was published)."""
        client = self.client_factory(job.installation, job.repo)
        ref = check_branch(job.base_ref or client.default_branch(job.repo))
        sha = check_sha(client.branch_sha(job.repo, ref))
        task = Task(
            id=f"{job.repo.replace('/', '__')}-{job.number}",
            repo=job.repo,
            number=job.number,
            title=job.title,
            body=job.body,
        )
        snapshot = self.snapshots(job.repo, sha)
        run_dir = self.config.state_dir / "runs"
        try:
            outcome = self.runner.run(task, snapshot, sha, run_dir, job.delivery or task.id)
        except Exception as exc:  # defence in depth: the orchestrators already catch
            outcome = _error_outcome(f"The run raised {type(exc).__name__}.")
        outcome = self._publish(client, job, outcome, snapshot, ref, sha)
        self.store.finish_issue(job.repo, job.number, status=outcome.kind, base_sha=sha)
        return outcome.kind

    def _publish(
        self, client: GitHubClient, job: Job, outcome: Outcome, snapshot: Path, ref: str, sha: str
    ) -> Outcome:
        if outcome.kind == "patch":
            if outcome.patch is None:
                raise ValueError("patch outcome without a patch")
            try:
                files = patch_to_files(snapshot, outcome.patch.diff, outcome.patch.test_files)
            except PatchRejected as exc:
                outcome = _error_outcome(f"The patch was refused by the safety policy: {exc}.")
            else:
                title, body = render_pr(outcome, issue_number=job.number, title=job.title)
                branch = branch_name(job.number)
                if self.config.dry_run:
                    meta = {"title": title, "head": branch, "base": ref, "files": sorted(files)}
                    self._dump(job, "pr", meta, body)
                else:
                    client.commit_files(
                        job.repo,
                        base_sha=sha,
                        files=files,
                        message=f"patchwork: draft fix for #{job.number}",
                        branch=branch,
                    )
                    client.open_draft_pr(job.repo, title=title, body=body, head=branch, base=ref)
                return outcome
        if outcome.escalation is None:
            raise ValueError("escalation outcome without an escalation")
        text = render_escalation(outcome.escalation)
        if self.config.dry_run:
            self._dump(job, "comment", {"issue": job.number}, text)
        else:
            client.comment(job.repo, job.number, text)
        return outcome

    def _dump(self, job: Job, kind: str, meta: dict[str, Any], markdown: str) -> None:
        out = self.config.state_dir / "dry-run" / f"{job.repo.replace('/', '__')}-{job.number}"
        out.mkdir(parents=True, exist_ok=True)
        (out / f"{kind}.json").write_text(json.dumps(meta, indent=2))
        (out / f"{kind}.md").write_text(markdown)


def _error_outcome(detail: str) -> Outcome:
    esc = Escalation(
        reason="stage_error",
        summary="A stage failed with an unexpected error. " + sanitize_text(detail, 300),
        evidence=Evidence(stage="app"),
    )
    return Outcome(kind="escalation", escalation=esc, orchestrator="app", mode="")
