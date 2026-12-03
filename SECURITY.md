# Security policy

## Reporting a vulnerability

Please do not open a public issue. Use GitHub's private vulnerability reporting for this
repository (Security tab, "Report a vulnerability"). If that is unavailable, contact the
maintainer through the email on their GitHub profile. Expect an acknowledgement within a week;
this is a research project maintained in spare time, with no bounty.

## Threat model

Patchwork runs code written by a language model, steered by text written by strangers. The
design assumes both can be hostile.

| Asset | Threat | Control |
| --- | --- | --- |
| Host machine | Agent-written code or a malicious repository escapes the sandbox | Docker containers with `--network none`, all capabilities dropped, non-root user, CPU, memory, pid and time limits, destroyed after each stage ([ADR 0006](docs/adr/0006-docker-sandbox-and-environment-images.md)). The sandbox is the security boundary, not the prompt. |
| API keys and GitHub credentials | Exfiltration by agent code or by a prompt-injected issue | No host environment is forwarded into containers and there is no network. Keys exist only in the orchestrator or app process. |
| Real upstream projects | The demo acts on a project it should not | The app refuses any repository not in `PATCHWORK_ALLOWED_REPOS`, refuses to start if the list names a dataset upstream repo, and its installation token is scoped to one repository ([ADR 0017](docs/adr/0017-demo-app-design-and-safety-allowlist.md), [0018](docs/adr/0018-github-client-and-app-authentication.md)). |
| The fork | Merges, force-pushes, workflow tampering | The GitHub client has no merge, close or delete operation; PRs are drafts; patches touching `.git`, `.github`, symlinks or executables are refused. Disable Actions and keep secrets off the fork. |
| Webhook endpoint | Forged or replayed deliveries, oversize bodies, slow clients | HMAC-SHA256 check in constant time before any parsing, body size cap, per-read timeout, atomic delivery and issue claims. |
| People on GitHub | Hostile issue text turned into pings, auto-closing references or hidden content in PRs and comments | Everything echoed is sanitised: no `@mentions` or `#N` links, HTML comments, images and raw tags removed, length capped, evidence in code fences. |
| Evaluation integrity | Agent sees the real fix, or forges a passing test report | Agents get a `Task` (issue text only) and a history-free snapshot; the evaluator runs separately. A sufficiently adversarial agent could still forge a junit report; see the write-up's limitations. |

## Prompt injection

The issue text and the repository are untrusted data. They are fenced in the prompt and every
system prompt says to treat them as data ([ADR 0011](docs/adr/0011-escalation-rules-and-precision.md)),
which lowers the chance injected instructions are followed but guarantees nothing. What bounds the
damage is that the model's only outward actions are structured tools confined to `/workspace`,
that the sandbox has no network or credentials, and that the app can only create a draft PR or a
comment on an allowlisted fork where a person reviews it.

## Known gaps

- The live GitHub path was tested against mocks, not a real installation, before release.
- RS256 signing uses the `openssl` binary; a broken or malicious `openssl` on `PATH` would be
  trusted with the App key.
- The local test sandbox (`LocalSandbox`) is for tests only and is not secure.
- Docker is a shared-kernel boundary. Run the app on a machine you can afford to rebuild.
