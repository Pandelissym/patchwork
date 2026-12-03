"""The production ``Runner``: the state-machine orchestrator in a Docker sandbox."""

from __future__ import annotations

from pathlib import Path

from patchwork.escalation import Outcome
from patchwork.eval.solver import RunContext, Task
from patchwork.trace import TraceWriter


class OrchestratorRunner:
    """Calls the Anthropic API (costs money) and runs agent code in the locked-down sandbox.

    The API key lives only in this process. ``DockerSandbox`` forwards no host environment into
    the container (ADR 0006), so the model's code never sees it.
    """

    def __init__(self, model: str) -> None:
        from patchwork.eval import FsmSolver
        from patchwork.llm import AnthropicClient
        from patchwork.sandbox import DockerSandboxProvider, docker_available

        if not docker_available():
            raise RuntimeError("the Docker daemon is not reachable")
        self.solver = FsmSolver(AnthropicClient.from_env(), model=model)
        self.sandboxes = DockerSandboxProvider()

    def run(self, task: Task, snapshot: Path, commit: str, run_dir: Path, run_id: str) -> Outcome:
        with TraceWriter(run_dir, run_id, task.id) as trace:
            ctx = RunContext(trace=trace)
            with self.sandboxes.open(task.repo, commit, snapshot) as sandbox:
                return self.solver.solve(
                    task,
                    sandbox,
                    lambda: self.sandboxes.open(task.repo, commit, snapshot),
                    ctx,
                    self.solver.make_budget(),
                )
