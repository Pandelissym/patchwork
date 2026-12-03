# 0006. Run agent code in a locked-down Docker sandbox built per repo and commit

- **Status:** Accepted
- **Date:** 2026-12-03

## Context

The reproduce stage (and later the fix stage) runs code the model wrote against code from the
internet, driven by issue text that may carry prompt injection. Nothing it runs may reach the
network, credentials, the host filesystem, or the git history that holds the real fix
([ADR 0002](0002-history-free-repo-snapshots.md)). The three target repos need their dependencies
installed to run tests at all, and that install needs the network.

## Decision

`patchwork.sandbox` defines a `Sandbox` protocol (exec an argv list with a timeout, read, write
and list files, apply a patch, destroy) and a `SandboxProvider` that opens a fresh sandbox for a
repo, commit and snapshot.

- **Environment image, built with network, cached by key.** `EnvBuilder` turns a snapshot into
  `patchwork-env:<key>`, where the key hashes repo, commit, recipe version and Python version. The
  install plan is scripted from the snapshot's `pyproject.toml`: an editable install, then the
  first of the `tests`, `test`, `testing` or `dev` dependency groups (falling back to extras, then
  requirements files), then `pytest`. Group installs are best-effort, so a heavy `dev` group
  cannot break the build. `SETUPTOOLS_SCM_PRETEND_VERSION` is set because attrs derives its
  version from git, which the snapshot lacks. The build is the only step with network access.
- **Container per run, no network.** `DockerSandbox` starts one container from the image with
  `--network none`, a non-root user (uid 1000), `--cap-drop ALL`, `no-new-privileges`, CPU, memory
  (swap equal to memory) and pid limits, a tmpfs `/tmp`, and a self-destruct `sleep` so a leaked
  container stops by itself. No host environment variable is forwarded and nothing is
  bind-mounted. Each command runs under `timeout -s KILL`. The container is removed when the
  sandbox is destroyed, which the runner does after each stage.
- **Snapshot streamed in as a tar.** The export from `RepoCache.export()` is written into
  `/workspace` through `docker exec tar -x` running as the sandbox user, so files are owned by it
  without needing root or `CHOWN`. The image's own `/workspace` copy exists only so editable
  installs resolve; the tar overwrites it with the same commit.
- **`LocalSandbox` for offline tests only.** A temp-directory subprocess sandbox lets the whole
  loop be unit-tested without Docker. It is explicitly not secure (host network, host user) and
  the CLI cannot select it.
- **Path escapes are refused twice.** Tools and sandboxes both normalise paths lexically and
  reject anything outside `/workspace`; `LocalSandbox` also resolves symlinks.

## Alternatives considered

- **Bind-mount the snapshot.** Faster, but ownership and write permissions differ between Linux
  and Docker Desktop, and a mount is a host path the container can touch. Streaming a tar avoids
  both.
- **A read-only root filesystem.** Tighter, but `docker cp`/tar into tmpfs mounts is unreliable
  and editable installs write metadata. The container is destroyed after each run, which gives
  most of the benefit.
- **One image per dataset repo instead of per commit.** Much faster, but dependency versions and
  the project's own build config drift across commits, which would make "fails on base" depend on
  the wrong environment. Per-commit images share their base layers, so the cost is mostly the
  final install layers.
- **gVisor or a VM.** A stronger boundary than a container. Worth revisiting before the demo app
  runs untrusted issues from outside the project; unnecessary for a local evaluation.

## Consequences

- The first run of an issue builds an image (a minute or two); later runs reuse it. Images are not
  garbage collected yet; `docker image prune --filter label=patchwork=env` clears them.
- Agent tests that need network (against the spec's own rules) fail inside the sandbox. That is
  intended; the miner already drops issues whose fix tests need network.
- Docker behaviour is covered by `docker`-marked tests the user runs; command construction (flags,
  tar contents, caching) is covered offline with a fake Docker CLI.
