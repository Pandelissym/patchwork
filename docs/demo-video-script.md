# Demo video script (3 to 5 minutes)

Record after the final run, so the demo issues and the numbers on screen come from real runs. Say
that the issues were hand-picked. Do not show a number that is not in the write-up.

Before recording: the fork has Actions disabled and no secrets; the app is running in live mode;
you have one issue that produced a draft PR and one that escalated (pick them from a finished
run, then replay them with `patchwork replay-issue ... --apply`); the trace viewer pages for both
runs are generated (`patchwork view runs/<run-id>`).

| Time | On screen | Say |
| --- | --- | --- |
| 0:00 | Repository README | "Patchwork takes a GitHub bug report and either proposes a verified fix as a draft PR, or hands it to a person with the reason and what it tried. It is measured on historical issues whose real fixes are known." |
| 0:20 | Mermaid diagram from the write-up | "A webhook on one allowlisted fork starts the orchestrator. It works on a snapshot with no git history, inside a Docker sandbox with no network and no credentials. Its only outputs are a draft PR or a comment." |
| 0:50 | Fork issues list; open the success issue | "This is a re-opened historical issue from `<repo>`. I add the `patchwork` label." |
| 1:10 | Label it; terminal with app log | "The app checks the signature and the repository allowlist, then runs." |
| 1:30 | The draft PR | "A draft PR. It says 'Refs', not 'Fixes', and never merges. The agent added a test that fails before the change and passes after." Open the diff. |
| 2:10 | Trace viewer for that run | "Every step is logged: stage, tool call, tokens, cost. Here is the reproduction, the fix, and the independent verification in a fresh sandbox." |
| 2:50 | Escalation issue and its comment | "This one it could not fix. The comment gives the reason code, what it tried, and the last test output." |
| 3:30 | Trace viewer for the escalation | "The trace shows where it stopped. This goes into the failure taxonomy." |
| 4:00 | Write-up results table | "Across `<n>` dev issues the numbers are in the write-up, with run ids, the limits of the evaluation, and an honest list of what this does not show." |
| 4:30 | End card | "A person reviews every draft PR. The code, dataset and write-up are in the repository." |

Checklist: no API keys or tokens on screen (use a clean terminal, hide `.env`, blur the GitHub
App settings page); no real people's handles in the issue text (the replay command removes
@mentions); say "demo" whenever you show a PR.
