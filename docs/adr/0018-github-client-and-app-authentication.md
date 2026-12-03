# 0018. GitHub access is a narrow protocol; auth is an App JWT exchanged for a one-repo token

- **Status:** Accepted
- **Date:** 2026-12-03

## Context

The demo app needs to read a branch, push a branch with the agent's change, open a draft PR and
post a comment. The way it authenticates and the surface it can touch decide what a bug or a
prompt-injection could do. Tests must run without network access.

## Decision

**`GitHubClient` is a `typing.Protocol` with five methods:** `default_branch`, `branch_sha`,
`commit_files`, `open_draft_pr` and `comment`. There is no merge, close, delete-branch, force-push
or review-approval method, so no caller can do those things. `open_draft_pr` always sends
`draft: true` and `maintainer_can_modify: false`. `commit_files` creates a *new* branch (it fails if
the name exists) from the given base sha, so existing branches are never rewritten.

**Two implementations.** `HttpxGitHub` calls the REST API with `httpx` (already a dependency for the
Anthropic adapter). It pushes through the Git Data API (blobs, tree, commit, ref), because a
checkout with history is exactly what agents never have
([ADR 0002](0002-history-free-repo-snapshots.md)); the app computes final file contents from the
snapshot and does not need `git push`. `FakeGitHub` records every call and can be told to fail; the
offline tests use it, and `httpx.MockTransport` covers the real client's request shapes.

**Authentication is GitHub App, not a personal token.** A JWT (RS256, `iat` 60 seconds back, 9
minutes lifetime) is exchanged for an installation access token, requested with
`repositories: [<the fork>]` and only the `contents`, `pull_requests` and `issues` write
permissions. The token is cached for 55 minutes and never logged; error messages carry the HTTP
status and the operation name, not response bodies or headers. Every repository and branch name is
validated against a strict pattern before it is placed in a URL path.

**RS256 signing shells out to `openssl`.** The standard library cannot sign RS256, and adding
`cryptography` or `PyJWT` for one signature per hour would pull a native dependency into every
install of a research package. `openssl dgst -sha256 -sign <keyfile>` is available on macOS and
Linux, receives the key as a file path (never its content on a command line), and the signer is
injectable. A test generates a key and verifies the signature with `openssl` itself. The server
refuses to start if the key file is readable by group or others.

**`patchwork replay-issue` uses a separate personal token** (`PATCHWORK_REPLAY_TOKEN`) because
creating a branch and an issue as a human on the fork is a setup step, not something the app does.
Keeping it separate means the app's installation token never needs to be able to create issues
that trigger itself.

## Alternatives considered

- **`PyJWT` + `cryptography`.** Cleaner, but a native extension dependency for one call. Revisit if
  `openssl` availability becomes a problem (it is a one-function change).
- **A personal access token for everything.** Broader scope, long-lived, tied to a person. Rejected.
- **`gh` CLI or `git push`.** Needs a checkout with history and a credential helper on disk;
  harder to fake in tests.
- **PyGithub / githubkit.** Large surface (merge, delete) that we would then have to wrap anyway.

## Consequences

- The blast radius of a bug in the app is "can create a branch, a draft PR and a comment on the
  fork", for at most one hour per token.
- File modes are not preserved: every pushed file is mode 100644, so patches that touch an
  executable file are refused and escalated instead of silently losing the bit.
- The live GitHub path has only been exercised against a mock transport. The first real run
  should be in dry-run mode, then live on a throwaway issue.
