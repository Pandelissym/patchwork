# 0017. The demo app is a stdlib webhook service that only acts on an allowlisted fork

- **Status:** Accepted
- **Date:** 2026-12-03

## Context

The proposal's live demo is a GitHub App on a forked repository, where re-opened historical issues
produce draft PRs and escalations. Its guardrails are that agent output never reaches a real
project, that nothing merges, and that the sandbox holds no credentials. The app is the only part
of patchwork that writes to GitHub, and its input (issue text, webhook payloads) comes from the
internet, so it has to be small enough to audit and conservative by default.

## Decision

**A small service in `patchwork.app`, standard library HTTP.** `http.server.ThreadingHTTPServer`
exposes `POST /webhook` and `GET /healthz` and nothing else. A web framework would add a large
dependency tree and an ASGI server to a service that handles one event type at a few requests an
hour. The server binds to `127.0.0.1` and is meant to sit behind a TLS-terminating tunnel or
reverse proxy. Requests are parsed in `Service.handle_webhook`, which has no HTTP types, so it is
tested directly.

**Order of checks.** Body size cap, then the `X-Hub-Signature-256` HMAC-SHA256 check with
`hmac.compare_digest` over the exact raw bytes, then event type, then JSON parsing, then the
**repository allowlist**, then the trigger rules, then idempotency, and only then any work.
Nothing in the payload is trusted before the signature passes.

**Hard allowlist.** `PATCHWORK_ALLOWED_REPOS` is required and non-empty. A delivery for any other
repository gets a 403 and no further processing, and no GitHub call is made. Configuration refuses
to start if the allowlist names one of the dataset's upstream repositories
(`pallets/click`, `python-attrs/attrs`, `more-itertools/more-itertools`), so a typo cannot point
the app at a real project. The installation token is additionally scoped to the one repository
([ADR 0018](0018-github-client-and-app-authentication.md)).

**Trigger.** The `patchwork` label added to an open issue (`labeled`), or an issue opened with it
(`opened`). Only people with write access can label, so the label doubles as authorization. An
optional `PATCHWORK_ALLOWED_SENDERS` narrows this further. A `base:<branch>` label picks the
branch to work from (used for replayed issues, whose code must be the pre-fix commit); it is
validated against a strict pattern, and otherwise the fork's default branch is used.

**Two outcomes, no others.** The orchestrator returns an `Outcome`
([ADR 0011](0011-escalation-rules-and-precision.md)). A patch becomes a branch
`patchwork/issue-N` with one commit and a **draft** PR; an escalation becomes an issue comment with
the reason code, the summary and an evidence summary. The client protocol has no merge, close,
delete or force-push operation, and the PR body says "Refs #N" rather than "Fixes #N" so merging
it would not even close the issue. If the runner raises, the service posts a `stage_error`
escalation that names only the exception type.

**The sandbox is unchanged.** The runner uses the same Docker sandbox as evaluation
([ADR 0006](0006-docker-sandbox-and-environment-images.md)): no network, no forwarded environment.
The Anthropic key and the GitHub App key exist only in the app process.

**Patch hygiene.** The agent's diff is applied to a scratch copy of the snapshot and the resulting
file contents are what get pushed. Paths under `.git` or `.github`, absolute or `..` paths,
symlinks, binary and non-UTF-8 files, oversize files and diffs over 50 files are refused and
turned into an escalation. Workflow files are the main reason: a PR that edits one could run with
the repository's secrets. The changed set is found by comparing the file trees after applying the
diff, not by parsing diff headers, and files that are executable are refused because the push API
would drop their mode. Even so, a pushed branch fires `push` and `pull_request` workflows, and a
changed `conftest.py` or `pyproject.toml` would run there: the demo fork must have **GitHub Actions
disabled and no repository secrets**.

**Untrusted text on the way out.** Everything echoed to GitHub that derives from the issue or the
model is passed through `sanitize_text`: `@mentions` and `#123` references get a zero-width space
(no pings, no cross-links, no auto-closing), HTML comments, images and raw tags are removed,
control and bidi characters are dropped, and length is capped. Evidence is placed in code fences
whose fence is longer than any backtick run inside.

**Idempotency.** `X-GitHub-Delivery` ids are claimed with an atomic `O_EXCL` file create, and so is
each `repo#issue`, so a redelivery or a repeated label does not run the agent twice. A delivery is
claimed before the work starts, so a crash mid-run is not retried automatically; delete the file
under the state directory to run an issue again. Work is queued to a single worker thread (one
Docker run at a time) with a small queue limit that answers 429.

**Dry-run is the default.** Unless `PATCHWORK_DRY_RUN=0` is set exactly, the would-be PR and
comment are written under `<state>/dry-run/` and no write call is made. Reads (branch sha) still
happen.

**Replaying history.** `patchwork replay-issue` plans, by default only prints, the creation of a
branch at the issue's `base_commit` on the fork and a labelled issue with the sanitised upstream
text. It copies no fix, test patch or fix commit, refuses non-allowlisted and upstream
repositories, and needs `--apply` and a separate `PATCHWORK_REPLAY_TOKEN` to write. It is never
run by the test suite or by CI.

## Alternatives considered

- **FastAPI or Flask.** Better ergonomics, but new dependencies and an ASGI server for two routes.
  Rejected; the handler logic is framework-free, so this is easy to revisit.
- **A GitHub Actions workflow instead of a service.** Would run agent code on GitHub-hosted
  runners and put the API key in Actions secrets; the sandbox model in ADR 0006 assumes our own
  Docker daemon. Rejected.
- **Trust the label only, skip the sender list.** That is the default; the sender list is optional
  because a fork usually has one collaborator.
- **Run on any repository the App is installed on.** Rejected: the proposal's guardrail is that
  output never reaches a real project, which an allowlist enforces and an installation setting
  does not.

## Consequences

- Safe by default: no allowlist, secret or key means no start; dry-run unless explicitly disabled.
- One run at a time, with no persistent queue: a restart drops queued jobs, and the claimed issue
  must be un-claimed by hand. Acceptable for a demo, wrong for production.
- The live path (real GitHub, real model, Docker) is not covered by automated tests; the logic
  above it is covered with a fake GitHub and a stub runner.
