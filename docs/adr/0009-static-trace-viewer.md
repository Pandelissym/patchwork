# 0009. Render traces with a static, self-contained HTML viewer

- **Status:** Accepted
- **Date:** 2026-12-03

## Context

The proposal calls for a small web page over the JSON trace logs, showing a run as a timeline with
code diffs and test output. Later phases (sandbox tools, reproduce, fix, escalate) will add event
kinds and fields we cannot predict yet. Issue text and model output are untrusted, so the page must
not be an injection vector. The project has no frontend toolchain and should not grow one.

## Decision

`patchwork view runs/<run-id>` writes one `viewer.html` into the run directory. It embeds
`results.json` and all traces as JSON in a `<script type="application/json">` element and renders
them with vanilla JS. There is no server, CDN, build step or dependency, and it works from
`file://`.

- **Raw events.** The loader reads trace lines as plain JSON, not through `TraceEvent`, so unknown
  kinds and extra fields reach the page. `TraceEvent` stays the single schema; the viewer is
  deliberately more lenient than it. Bad lines become warnings, not failures.
- **Generic rendering.** Known fields (`prompt`, `response`, `args`, `result`, `settings`) get a
  fixed order; any other field is rendered too. Values are walked recursively. A string that looks
  like a unified diff gets add/remove colouring and one that looks like pytest output gets a test
  block, wherever it appears (for example `args.patch` or `result.stdout`).
- **Safe embedding.** The JSON is written with all non-ASCII escaped and `<`, `>` and `&` replaced
  by `\uXXXX` escapes, so content cannot close the script element or open a comment. The page is
  built only with `createElement` and `textContent`, never `innerHTML`; a test enforces that.
  Issue ids are not allowed to resolve outside `traces/`.
- **Accessibility.** Native `<details>` for events, sortable table headers as buttons with
  `aria-sort`, labelled controls, visible focus, a skip link, light and dark via
  `prefers-color-scheme`, and no meaning carried by colour alone (diff `+`/`-` prefixes and outcome
  icons stay in the text).

## Alternatives considered

- **A local server (FastAPI or similar).** Adds a dependency and a process to run; a static file
  can be attached to a PR or opened later without the repo.
- **A JS framework with a build step.** More capable, but a toolchain for one page. Vanilla JS is
  enough at this size.
- **Loading traces with `fetch` at view time.** Fails on `file://` in most browsers, and the viewer
  would not be a single shareable file.
- **Validating events with `TraceEvent` in the loader.** Would drop unknown fields, which is
  exactly what the viewer must not do.

## Consequences

- A viewer is a snapshot: rerun `patchwork view` after a run changes.
- Very large runs make a large HTML file; long strings are truncated in the display with a
  "show all" button, but the whole text is still embedded.
- Diff and test-output detection are heuristics; a miss falls back to a plain preformatted block.
- New event kinds need no viewer change, but a purpose-built view for one would be new JS.
