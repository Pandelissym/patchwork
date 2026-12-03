# 0019. The write-up reports only measured numbers and states its limits up front

- **Status:** Accepted
- **Date:** 2026-12-03

## Context

The proposal's deliverables include a write-up whose first element is a results table, and a CV
line with a measured claim ("resolving N% of real bugs at $X per issue, escalation precision Y%").
Several known weaknesses affect how those numbers should be read: possible training-data
contamination, an escalation precision that is only an upper bound
([ADR 0011](0011-escalation-rules-and-precision.md)), a junit report an agent could in principle
forge, and a small dataset with wide confidence intervals. The temptation in a portfolio project is
to round these away.

## Decision

1. **No number appears in the write-up, README or video script unless a committed run produced it.**
   Until then the table cells read `TBD - run patchwork compare`. A number is cited together with
   the run id it came from, the split, the model, the commit of the code and the dollar cost of the
   run.
2. **Every results table states n.** With about 111 issues (about 79 dev and 32 test), a
   difference of a few percentage points is noise; the write-up shows counts next to rates and
   says so. Variants are compared on identical issues, with at least two runs each, and the spread
   between runs is reported.
3. **Limitations come before the conclusions, not after.** The write-up has a Limitations section
   whose minimum content is: contamination (open: issues from 2024 onward limit but do not remove
   it, and the dataset has no way to prove a fix was not memorised); escalation precision is an
   upper bound; the junit-based evaluator can be forged by a sufficiently adversarial agent, which
   is mitigated by running the evaluator outside the agent's sandbox, not eliminated; the dataset
   is small, three repositories, pure-Python, with simple test suites; one model family; and the
   demo shows hand-picked issues.
4. **Failures are reported with the same prominence as successes.** The failure taxonomy section
   counts every failed or escalated run in the headline run, hand-tagged, including the categories
   with zero. Annotated examples include at least as many failures as successes.
5. **"Resolved" means what ADR 0013 says**, not "looks plausible". A patch a human merged in the
   real project is not evidence of anything about our run, and the demo's draft PRs are explicitly
   not counted as results; only the evaluated runs are.
6. **The demo is labelled as a demo.** The video and the README say that demo issues were chosen
   after seeing the results, the app runs on a fork, and a person reviews every draft PR.
7. **If a result contradicts the hypothesis, it is published.** A baseline that matches the agent,
   or a cheap variant that is as good, is a finding.

## Alternatives considered

- **Headline the best configuration only.** Standard marketing; undermines the point of the
  project, which is a measured comparison.
- **Leave limitations to a footnote.** Rejected: the escalation-precision bound in particular
  changes how the headline metric should be read.

## Consequences

- The skeleton ships with placeholders, and `docs/writeup.md` cannot be "finished" by editing prose
  alone: it needs the runs from the experiments phase.
- Reviewers can check any claim against a run id. The cost of this is that the CV line has to wait
  for the final run.
