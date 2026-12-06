#!/usr/bin/env python3
"""Claude Code Stop hook: when Python code changed, the fast checks must pass before "done".

Runs ruff (lint + format) and the unit tests (no cluster, a few seconds) only when a Python or
dependency file differs from HEAD, and only once per distinct state of those files (a passing
state is remembered in a git-ignored cache file).

On failure it sends Claude back once with the failing output. If the checks still fail on that
second stop (stop_hook_active), it lets Claude stop and tells the user, so a deliberate stop with
a failing test (test-first bug fix, or a question to the owner) is still possible.
"""

import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path

CODE = (".py", "pyproject.toml", "uv.lock")
CACHE = Path(".claude/stop_checks.cache")
CHECKS = (
    ["ruff", "check", "."],
    ["ruff", "format", "--check", "."],
    ["pytest", "-q", "-x", "-p", "no:cacheprovider"],
)
TAIL = 3000  # characters of failing output sent back to Claude


def git(root: Path, *args: str) -> str:
    exe = shutil.which("git") or "git"
    return subprocess.run(  # noqa: S603  fixed git arguments, no outside input
        [exe, *args], cwd=root, capture_output=True, text=True, check=False
    ).stdout


def changed_code(root: Path) -> list[str]:
    """Python or dependency files that differ from HEAD, tracked or not (rename shows new path)."""
    names = []
    for line in git(root, "status", "--porcelain", "--untracked-files=all").splitlines():
        name = line[3:].split(" -> ")[-1].strip('"')
        if name.endswith(CODE):
            names.append(name)
    return sorted(names)


def fingerprint(root: Path, names: list[str]) -> str:
    h = hashlib.sha256()
    for name in names:
        p = root / name
        h.update(name.encode())
        h.update(p.read_bytes() if p.is_file() else b"<deleted>")
    return h.hexdigest()


def run_checks(root: Path) -> tuple[bool, str]:
    uv = shutil.which("uv") or "uv"
    for cmd in CHECKS:
        r = subprocess.run(  # noqa: S603  fixed check commands from CHECKS
            [uv, "run", *cmd], cwd=root, capture_output=True, text=True, check=False
        )
        if r.returncode != 0:
            return False, f"$ uv run {' '.join(cmd)}\n{(r.stdout + r.stderr)[-TAIL:]}"
    return True, ""


def decide(event: dict, root: Path, runner=run_checks) -> dict | None:
    names = changed_code(root)
    if not names:
        return None
    fp = fingerprint(root, names)
    cache = root / CACHE
    if cache.is_file() and cache.read_text().strip() == fp:
        return None  # this exact state already passed
    ok, output = runner(root)
    if ok:
        cache.parent.mkdir(exist_ok=True)
        cache.write_text(fp + "\n")
        return None
    if event.get("stop_hook_active"):
        return {
            "systemMessage": "Fast checks still fail (ruff or unit tests). "
            "Claude stopped anyway; read its last message for why."
        }
    return {
        "decision": "block",
        "reason": "Code changed and the fast checks fail. Fix the code (not the test), or if the "
        "failure is deliberate, say so to the owner and stop.\n" + output,
    }


def main() -> int:
    event = json.load(sys.stdin)
    top = git(Path(event.get("cwd") or "."), "rev-parse", "--show-toplevel").strip()
    if not top:
        return 0
    decision = decide(event, Path(top))
    if decision:
        print(json.dumps(decision))
    return 0


if __name__ == "__main__":
    sys.exit(main())
