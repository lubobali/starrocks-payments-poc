#!/usr/bin/env python3
"""Claude Code PreToolUse hook: no full card number (PAN) in what Claude is about to write or run.

Same detection as the commit guard (scripts/check_no_card_numbers.py: brand range + Luhn), but it
runs before the text reaches disk or a shell, so a card number never lands even in an
uncommitted file. Rule with zero exceptions (ADR 0001), so settings.json sets onFailure: block.

Input: the hook JSON on stdin. Output: a deny decision with masked numbers, or nothing (allow).
"""

import importlib.util
import json
import sys
from pathlib import Path

GUARD = Path(__file__).resolve().parents[2] / "scripts" / "check_no_card_numbers.py"


def load_guard():
    spec = importlib.util.spec_from_file_location("check_no_card_numbers", GUARD)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def texts(tool_input: dict) -> list[str]:
    """Every field of a Write, Edit, MultiEdit, NotebookEdit or Bash call that carries new text."""
    out = [tool_input.get(k) for k in ("content", "new_string", "new_source", "command")]
    out += [e.get("new_string") for e in tool_input.get("edits") or [] if isinstance(e, dict)]
    return [t for t in out if isinstance(t, str) and t]


def decide(event: dict, guard) -> dict | None:
    hits = [d for t in texts(event.get("tool_input") or {}) for d in guard.find(t)]
    if not hits:
        return None
    masked = ", ".join(sorted({guard.mask(d) for d in hits}))
    return {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": (
                f"Blocked: possible full card number ({masked}, Luhn valid). Card numbers never go "
                "in files or commands (ADR 0001). Use a token, or build test numbers at runtime "
                "like tests/test_check_no_card_numbers.py."
            ),
        }
    }


def main() -> int:
    decision = decide(json.load(sys.stdin), load_guard())
    if decision:
        print(json.dumps(decision))
    return 0


if __name__ == "__main__":
    sys.exit(main())
