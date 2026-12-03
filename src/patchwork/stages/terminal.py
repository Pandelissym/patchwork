"""Terminal tools: calls that end a stage rather than inspect or change the repo."""

from __future__ import annotations

from typing import Any

from patchwork.tools import ToolError, validate_schema


def escalate_spec(reasons: dict[str, str]) -> dict[str, Any]:
    """``escalate`` tool definition; ``reasons`` maps each allowed reason code to its meaning."""
    listing = "; ".join(f"{code}: {meaning}" for code, meaning in reasons.items())
    return {
        "name": "escalate",
        "description": (
            "Stop and hand the issue to a human instead of guessing. Use it when you should not "
            f"continue. Reasons: {listing}."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "reason": {"type": "string", "enum": list(reasons)},
                "summary": {
                    "type": "string",
                    "description": "What is unclear or blocking, for a human reader.",
                },
            },
            "required": ["reason", "summary"],
            "additionalProperties": False,
        },
    }


AMBIGUOUS = {
    "ambiguous_issue": "the issue does not say what the correct behaviour should be, or it is "
    "not a bug in this repository"
}
FIX_REASONS = {
    **AMBIGUOUS,
    "cannot_fix": "you investigated and cannot find a fix that works",
}


def handle_escalate(
    args: dict[str, Any], reasons: dict[str, str]
) -> tuple[str, tuple[str, str] | None]:
    """Validate an ``escalate`` call. Returns (reply for the model, (reason, summary) or None)."""
    try:
        validate_schema("escalate", escalate_spec(reasons)["parameters"], args)
    except ToolError as exc:
        return str(exc), None
    if not args["summary"].strip():
        return "escalate needs a non-empty summary for the human reader.", None
    return "Escalation recorded. A human will take over.", (args["reason"], args["summary"].strip())
