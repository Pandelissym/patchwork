# Running the demo app

The app is a webhook service ([ADR 0017](adr/0017-demo-app-design-and-safety-allowlist.md),
[ADR 0018](adr/0018-github-client-and-app-authentication.md)). It only acts on the forks you list
and starts in dry-run mode. Live mode spends Anthropic API money and writes to the fork; the
steps that need your accounts are marked **manual**.

## One-time setup (manual)

1. **Fork** an upstream project (for example `pallets/click`) to your account, as a public fork
   (the app clones it anonymously). **Disable GitHub Actions** on the fork and keep it free of
   repository secrets: a pushed branch would otherwise run the agent's changes in CI.
2. **Create a GitHub App** (Settings, Developer settings, GitHub Apps):
   - Webhook URL: your tunnel or server URL plus `/webhook`; webhook secret: a random string of
     at least 16 characters (`openssl rand -hex 32`).
   - Repository permissions: Contents read and write, Issues read and write, Pull requests read
     and write, Metadata read. Nothing else.
   - Subscribe to the **Issues** event.
   - Generate a private key, save it outside the repository, `chmod 600` it.
   - Install the app on the fork only, and note the App id.
3. **Create the `patchwork` label** on the fork.
4. **Docker** must be running, and the machine needs `openssl`, `git` and network access for the
   first image build.

## Configuration

All settings are environment variables; nothing is read from files in the repository.

| Variable | Meaning |
| --- | --- |
| `PATCHWORK_ALLOWED_REPOS` | Required. Comma-separated `owner/name` forks. Upstream dataset repos are refused. |
| `PATCHWORK_WEBHOOK_SECRET` | Required, at least 16 characters. |
| `PATCHWORK_APP_ID`, `PATCHWORK_PRIVATE_KEY_PATH` | Required. The key file must not be group- or world-readable. |
| `PATCHWORK_DRY_RUN` | Dry-run unless exactly `0`. |
| `PATCHWORK_ALLOWED_SENDERS` | Required in live mode: GitHub logins allowed to trigger runs. |
| `ANTHROPIC_API_KEY` | For the model. Stays in the app process; the sandbox gets no environment. |
| `PATCHWORK_STATE_DIR`, `PATCHWORK_PORT`, `PATCHWORK_HOST`, `PATCHWORK_MODEL`, `PATCHWORK_BASE_REF`, `PATCHWORK_TRIGGER_LABEL` | Optional. |

```sh
export PATCHWORK_ALLOWED_REPOS=you/click
export PATCHWORK_WEBHOOK_SECRET=...
export PATCHWORK_APP_ID=123456
export PATCHWORK_PRIVATE_KEY_PATH=$HOME/secrets/patchwork-app.pem
export ANTHROPIC_API_KEY=...
uv run patchwork serve          # dry-run: writes <state>/dry-run/<repo>-<n>/pr.md or comment.md
```

The server listens on `127.0.0.1` over plain HTTP. Expose it through a TLS tunnel or reverse
proxy. Add the `patchwork` label to an issue to trigger a run; a redelivered webhook or a repeated
label does not run it again (delete `<state>/issues/<repo>-<n>.json` to re-run).

First live run: keep dry-run on and read the output; then set `PATCHWORK_DRY_RUN=0` and
`PATCHWORK_ALLOWED_SENDERS=you`, and try a throwaway issue.

## Re-opening historical issues

```sh
export PATCHWORK_ALLOWED_REPOS=you/click
uv run patchwork replay-issue pallets__click-2672 --fork you/click            # prints the plan
PATCHWORK_REPLAY_TOKEN=... uv run patchwork replay-issue pallets__click-2672 --fork you/click --apply
```

`--apply` is the only step that writes to GitHub from this command. It creates the branch
`demo/<repo>-<n>` at the issue's `base_commit` on your fork, then an issue carrying the sanitised
upstream text and the labels `patchwork` and `base:demo/<repo>-<n>`, which triggers the app. It
copies no fix, test patch or fix commit. The token is a fine-grained personal access token limited
to your fork with Contents and Issues write. The commit must exist in the fork's network, which
holds for commits on upstream branches.

Automation that creates many issues is deliberately not provided; replay a handful by hand.
