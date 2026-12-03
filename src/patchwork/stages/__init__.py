"""Pipeline stages. Each takes a ``Task`` plus a sandbox and records its steps in the trace."""

from patchwork.stages.reproduce import ReproductionResult, is_reproduction_path, reproduce

__all__ = ["ReproductionResult", "is_reproduction_path", "reproduce"]
