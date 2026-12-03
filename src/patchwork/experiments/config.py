"""Declarative experiment configs (``experiments/<name>.toml``) and the pre-flight estimate."""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, field_validator, model_validator

NAME = re.compile(r"[a-z0-9][a-z0-9_-]*")


class ExperimentError(Exception):
    """The experiment cannot run as asked; the message says what to change."""


class Budget(BaseModel):
    model_config = ConfigDict(extra="forbid")

    steps: int = 40
    usd: float = 2.0
    tokens: int = 2_000_000
    seconds: float = 900.0


class Arm(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    solver: Literal["agent-fsm", "agent-loop"]
    mode: Literal["reproduce-first", "fix-directly"] = "reproduce-first"
    model: str  # a role from ``models`` or a model id; used for fixing (and everything else)
    reproduce_model: str | None = None  # agent-fsm only: another model for the reproduce stage
    repro_attempts: int = 3
    budget: Budget | None = None  # overrides the experiment's
    # "<experiment>/<arm>": do not run this arm; reuse that finished arm's runs. Only valid when
    # both arms have the same settings and ran on the same issues (checked before any spending).
    reuse: str | None = None

    @field_validator("name")
    @classmethod
    def _safe_name(cls, v: str) -> str:
        if not NAME.fullmatch(v):
            raise ValueError("an arm name is lowercase letters, digits, '-' or '_'")
        return v

    @field_validator("reuse")
    @classmethod
    def _reuse_shape(cls, v: str | None) -> str | None:
        if v is not None and len(v.split("/")) != 2:
            raise ValueError("reuse is '<experiment>/<arm>'")
        return v

    @model_validator(mode="after")
    def _routing_needs_the_state_machine(self) -> Arm:
        if self.reproduce_model and (self.solver != "agent-fsm" or self.mode != "reproduce-first"):
            raise ValueError(
                "reproduce_model only applies to agent-fsm in reproduce-first mode; the loop is "
                "one agent and fix-directly has no reproduce stage"
            )
        return self


class Experiment(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    question: str = ""
    split: Literal["dev", "test"] = "dev"
    repeats: int = 2
    limit: int | None = None
    models: dict[str, str] = {}  # role -> model id, e.g. strong = "claude-sonnet-4-5"
    budget: Budget = Budget()
    arms: list[Arm]

    @field_validator("name")
    @classmethod
    def _safe_name(cls, v: str) -> str:
        if not NAME.fullmatch(v):
            raise ValueError("an experiment name is lowercase letters, digits, '-' or '_'")
        return v

    @model_validator(mode="after")
    def _checks(self) -> Experiment:
        names = [a.name for a in self.arms]
        if not names:
            raise ValueError("an experiment needs at least one [[arm]]")
        if len(set(names)) != len(names):
            raise ValueError("arm names must be unique")
        if self.repeats < 1:
            raise ValueError("repeats must be at least 1")
        return self

    def arm_budget(self, arm: Arm) -> Budget:
        return arm.budget or self.budget

    def resolve(self, model: str) -> str:
        return self.models.get(model, model)

    def concrete_models(self) -> set[str]:
        used = {m for a in self.arms if not a.reuse for m in (a.model, a.reproduce_model) if m}
        return {self.resolve(m) for m in used}


def load_experiment(path: Path) -> Experiment:
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ExperimentError(f"Cannot read {path}: {exc.strerror or exc}") from exc
    except tomllib.TOMLDecodeError as exc:
        raise ExperimentError(f"{path} is not valid TOML: {exc}") from exc
    data["arms"] = data.pop("arm", [])
    data.setdefault("name", path.stem)
    try:
        return Experiment.model_validate(data)
    except ValueError as exc:
        raise ExperimentError(f"{path}: {exc}") from exc


@dataclass(frozen=True)
class Plan:
    """What a run would do and the most it could bill (every issue spending its full cap)."""

    n_issues: int
    repeats: int
    arms: dict[str, float]  # arm name -> per-issue dollar cap
    worst_case_usd: float

    @property
    def n_runs(self) -> int:
        return self.n_issues * self.repeats * len(self.arms)


def plan(exp: Experiment, n_issues: int, repeats: int) -> Plan:
    caps = {a.name: exp.arm_budget(a).usd for a in exp.arms}
    caps = {a.name: cap for a, cap in zip(exp.arms, caps.values(), strict=True) if not a.reuse}
    return Plan(n_issues, repeats, caps, n_issues * repeats * sum(caps.values()))


def render_plan(p: Plan, *, spent_usd: float = 0.0, max_total_usd: float | None = None) -> str:
    lines = [
        f"{p.n_issues} issues x {len(p.arms)} arms x {p.repeats} repeats = {p.n_runs} issue runs",
    ]
    for name, cap in p.arms.items():
        worst = cap * p.n_issues * p.repeats
        lines.append(f"  {name}: up to ${cap:.2f} per issue -> ${worst:,.2f} worst case")
    lines.append(f"Worst case if every run spends its whole cap: ${p.worst_case_usd:,.2f}")
    lines.append(
        "Real spend is usually far lower (a run stops when it resolves or escalates); the cap is "
        "a bound, not a forecast."
    )
    if spent_usd:
        lines.append(f"Already billed for this experiment: ${spent_usd:,.2f}")
    if max_total_usd is not None:
        lines.append(
            f"Spending guard: stops cleanly before total spend would pass ${max_total_usd:,.2f}"
        )
    return "\n".join(lines)
