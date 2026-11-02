# Project Proposal: Autonomous Bug-Resolution Agent

Nov 2, 2026 · @Pandelis

## Summary

This project builds an AI agent that takes a real GitHub bug report and turns it into either a verified fix or a well-documented escalation to a human. It runs a staged pipeline (triage, localize, reproduce, fix, report) inside a locked-down sandbox, and is measured against 50–100 historical issues from open-source repositories whose real fixes are known.

The headline result is a set of numbers, not a demo: resolution rate, cost per issue, and how reliably the agent knows when to give up. The project runs over about 12 weeks on a budget of roughly $50–$300 in API costs, and ends with a public repo, a live demo on a forked repository, and a technical write-up.

## Motivation

Agents that write code are easy to demo and hard to make reliable. Teams adopting them struggle with the same problems: agents loop, misread tasks, burn budget, and rarely say when they are out of their depth.

Bug maintenance is a good testbed because it is a large share of real engineering work and success is checkable. A fix either passes the tests or it does not.

The project is also designed as a portfolio piece for AI engineer roles. It shows the skills those roles ask for: evaluation design, agent orchestration, sandboxing and security, cost control, and production-style observability. It builds on three years of software engineering experience rather than replacing it.

## Objectives and success criteria

The project succeeds if every pipeline stage has a measured result on a held-out test set, and the agent escalates rather than ships when it fails. The targets below are starting points; they get revised once a baseline run shows what is realistic.

| Stage | Metric | How it is measured | Initial target |
| --- | --- | --- | --- |
| Triage | Label accuracy | Agent labels vs. maintainer labels | ≥ 80% |
| Localize | File recall@5 | Share of issues where a file changed by the real fix is in the agent's top 5 | ≥ 60% |
| Reproduce | Valid reproduction rate | Agent's test fails before the real fix and passes after it | ≥ 35% |
| Fix | Resolution rate | Patch passes the agent's test, the maintainers' test and the existing suite | ≥ 20% |
| Escalate | Escalation precision | Share of escalations where the agent truly could not have succeeded | ≥ 70% |
| Whole run | Cost and time per issue | Tokens, dollars and wall-clock time from the trace log | ≤ $1.50, ≤ 15 min |

A modest fix rate with honest escalation counts as success. A high fix rate with silent failures does not.

## Scope

The agent handles bug reports in Python repositories, one issue at a time, and never acts on a live project. Each stage ships and is evaluated on its own, so a weak later stage does not sink the project.

1. **Triage:** classify the issue (bug, feature, question, duplicate), apply labels, flag likely duplicates.
2. **Localize:** rank the files and functions most likely responsible.
3. **Reproduce:** write a failing test that shows the bug, run in the sandbox.
4. **Fix:** propose a patch that makes the new test pass without breaking the existing suite.
5. **Report:** open a draft PR on the demo fork, or escalate with a summary of what was tried and why it stopped.

**In scope:** two or three mid-sized Python repos with good test suites; bug reports with a clear expected behavior; a demo GitHub App on a fork the author controls.

**Out of scope:** feature requests beyond triage, multi-repo changes, other languages, merging anything, and posting to real projects' issue trackers.

## Evaluation dataset and method

The evaluation set is 50–100 closed bug issues, each fixed by a linked pull request, mined from the chosen repos. Every issue comes with free ground truth: the maintainers' labels, the files the fix changed, and usually a test added with the fix.

**Selection rules.** Keep issues closed by a single merged PR that touches source code and adds or changes a test. Prefer issues opened after the models' training cutoffs, so the agent cannot have memorized the fix. Drop issues that need network access, special hardware or manual setup.

**Per-issue environment.** For each issue, pin the repo to the commit before the fix and build a Docker image with its dependencies. The agent sees only the issue text and that codebase.

**Splits.** Hold out about 30% as a test set that is run only at milestones. Tune prompts and design on the rest, so reported results are not overfit.

**Reproduction check.** An agent-written test counts as a valid reproduction only if it fails on the pre-fix commit and passes once the maintainers' real fix is applied. This makes the hardest stage automatically checkable.

**Related work.** SWE-bench uses the same idea at a larger scale. Building a smaller, newer set from chosen repos avoids its contamination problem and keeps costs low; SWE-bench Lite can serve as an optional external comparison.

**Optional synthetic bugs.** Injected bugs (flipped conditions, off-by-one errors, removed checks) can stress-test specific failure modes. They are reported separately from real issues.

## System architecture

The orchestrator is the only component that talks to the models, and all code runs inside a disposable sandbox. Its only outward action is a draft PR or an escalation on the demo fork.

&#91;embedded content: system architecture · orchestrator, models, sandbox tools, output, trace log\]

The orchestrator comes in two versions for the orchestration experiment: a fixed state machine and a free-form tool-calling loop. Both share the same tools, budgets and trace format, so results are directly comparable.

**Suggested stack:** Python; Docker for per-issue environments; an LLM API with tool use; ripgrep plus a tree-sitter symbol index for code search; JSON-lines trace logs with a small static viewer; a GitHub App for the demo.

## Guardrails, safety and failure handling

Every run ends in one of two states: a draft PR, or an escalation that explains what was tried. The agent never fails silently and can never merge.

- **Budgets.** Hard limits per issue on steps (e.g. 40), tokens and dollars (e.g. $2). Hitting a limit triggers an escalation, not a crash.
- **Loop detection.** Stop on repeated identical tool calls, edits that undo each other, or no progress across a set number of steps.
- **Tool errors.** Retry transient failures with backoff; validate every structured output against a schema; return clear error messages to the model.
- **Escalation rules.** Examples: no valid reproduction after three attempts; fix passes the new test but breaks existing ones; issue is ambiguous about expected behavior. Each escalation records the reason and the evidence.
- **Prompt injection.** Issue text is untrusted and may contain instructions aimed at the agent. The sandbox holds no credentials and has no network access, and the agent's only outward actions are a draft PR or a comment on the demo fork.
- **Sandbox limits.** Containers run as non-root with CPU, memory and time limits, and are destroyed after each run.
- **Human in the loop.** A person reviews every draft PR. The write-up states plainly that the system assists maintainers rather than replacing review.

## Observability and failure analysis

Every step of every run is logged as a structured trace, so any result can be replayed and explained. Each trace event records the stage, the prompt, the model and its settings, the tool call and its result, tokens, cost and duration.

A small trace viewer (a simple web page over the JSON logs) shows a run as a timeline, with diffs of each code change and the test output at each step.

Failed runs are tagged by hand into a failure taxonomy, refined as patterns emerge. Starting categories:

- Misread the issue or the expected behavior
- Localized the wrong file or function
- Reproduction test passed for the wrong reason
- Fix too narrow (passes the new test, misses the real cause)
- Fix broke existing behavior
- Flaky or slow test suite misled the agent
- Budget exhausted while making progress

The count per category is a core result of the write-up, and it decides what to improve next.

## Experiments

Four controlled comparisons turn the project from a build into a study. Each runs on the same issues and reports resolution rate, cost per issue and the failure mix.

| Experiment | Compares | Question it answers |
| --- | --- | --- |
| Orchestration | Fixed state machine vs. free-form agent loop | Does structure beat autonomy on reliability and cost? |
| Model routing | One strong model everywhere vs. a cheap model for triage and localization | How much cost can be cut without losing fixes? |
| Localization | Keyword search vs. symbol index vs. embeddings vs. a combination | Which retrieval finds the right file most often? |
| Reproduce-first | Fixing directly vs. writing a failing test first | Does reproduction raise the fix rate enough to justify its cost? |

Each configuration runs at least twice on the test set to show run-to-run variance, since agent results are noisy.

## Timeline and milestones

The plan runs 12 weeks and builds the evaluation harness before any agent logic, so every later stage is measured from the first day it exists.

&#91;embedded content: 12-week timeline · 6 phases, 1 gate\]

Each phase ends with a check before the next one starts:

1. **Dataset and eval harness:** one command runs a baseline on 10 dev issues end to end and writes a results file.
2. **Triage and localization:** label accuracy and file recall@5 reported on the dev set.
3. **Sandbox and reproduction:** the reproduction check runs automatically; first valid reproductions logged.
4. **Fixing and escalation:** every run ends in a draft PR or an escalation with a reason, never a silent failure.
5. **Experiments and full eval:** the four comparisons run, then one full test-set run; scope is frozen after it.
6. **Demo, write-up and video:** all deliverables published.

The schedule assumes part-time work alongside the master's. If thesis deadlines collide, phase 6 can slip without affecting the results.

Task checklist for phases 1–3: Phase 1–3 checklist

## Budget and cost controls

The expected total is about $50–$300, almost all of it LLM API calls. Figures are approximate estimates; check current API pricing before starting.

| Item | Approximate cost | Notes |
| --- | --- | --- |
| LLM API calls | $50–$300 | Driven by evaluation runs: issues × configurations × reruns |
| Compute for sandboxes and tests | $0 | Local Docker on a laptop |
| GitHub repos, API and Actions | $0 | Public repos, within free limits |
| Open-source tooling | $0 | Search, agent frameworks, Docker |
| Local open-weight models (optional) | $0 | Ollama for triage or summaries, slower |

**Controls:**

- Develop on 5–10 issues; run the full set only at milestones.
- Cache model responses and tool results so unchanged steps are not re-billed; use provider prompt caching and batch discounts where available.
- Route triage and localization to a cheaper model.
- Enforce the per-issue budget in the agent and a monthly spending cap on the API account.
- Apply for student or research credits from the university and AI providers.

## Risks and mitigations

The biggest risk is spending too long on environment setup, so the dataset is kept small and setup-friendly from the start.

| Risk | Mitigation |
| --- | --- |
| Building per-issue environments takes too long | Pick repos with simple dependency setups; cap the set at what builds reliably; script image builds |
| Low fix rate | Report each stage separately; earlier stages and honest escalation still carry the project |
| Flaky tests corrupt results | Run each repo's suite several times up front and exclude flaky tests |
| API costs overrun | Per-issue budgets, caching, account spending cap, small dev subset |
| Model memorized fixes | Prefer issues opened after training cutoffs; note the risk in the write-up |
| Scope creep toward a "software factory" | Extensions start only after the Week 10 milestone |
| Agent output reaches a real project | Demo runs only on a fork; no credentials in the sandbox |

## Deliverables

The project ships five things, each aimed at what a hiring manager will actually open.

- [ ] **Public repository** with tests, CI, a one-command evaluation run and a clear README
- [ ] **Evaluation dataset** (issue list, commits, Docker setup) published so others can rerun it
- [ ] **Live demo:** a GitHub App on a forked repo, with a few re-opened historical issues showing draft PRs and escalations
- [ ] **Technical write-up** (blog post): results table first, then architecture, experiments, the failure taxonomy, annotated successes and failures, and what to change next
- [ ] **Short demo video** (3–5 minutes) walking through one success, one escalation and the trace viewer

On a CV, the project is described by its measured claim, e.g. "Agent resolving N% of real bugs at $X per issue, with escalation precision of Y%," with numbers filled in from the final run.

## Future extensions

Once the core pipeline is measured, it can grow into a small multi-agent software pipeline, one station at a time. Each new agent must show a measured gain over the cost it adds.

- **Reviewer agent:** critiques the fixer's patch before the draft PR opens; measure whether it catches bad fixes without blocking good ones.
- **Test-writer agent:** improves coverage in weakly tested modules, which also makes later reproductions easier.
- **Planner agent:** splits a feature request into small issues the fixer can take on.
- **Coordination study:** how context passes between agents, how errors spread from one stage to the next, and where human approval belongs.

These stay out of the core timeline and are presented as direction, not as finished work.
