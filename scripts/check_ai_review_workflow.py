#!/usr/bin/env python3
"""Guard for the AI review workflow (card 6.3, ADR 0006): every safety rule stays in the file.

zizmor has no AI-specific audit, so this checks what makes an AI reviewer in CI safe:
  - triggered by pull_request only (never pull_request_target, comments or workflow_run)
  - no permissions at the top; jobs get at most contents: read and pull-requests: write; no id-token
  - every action pinned to a full commit SHA; checkouts keep no credentials
  - the risk tier runs the script from the base branch
  - the Claude step: our key and the job token, hooks off, no reads outside the checkout, no
    risky inputs, no PR text in the prompt, REVIEW.md as the system prompt file, a turn cap,
    read-only tools
Exit 1 with one line per broken rule.

Usage: check_ai_review_workflow.py [WORKFLOW]   (default .github/workflows/ai-review.yml)
"""

import json
import re
import shlex
import sys
from pathlib import Path

import yaml

DEFAULT = Path(".github/workflows/ai-review.yml")
ACTION = "anthropics/claude-code-action@"
PINNED = re.compile(r"^[\w.-]+/[\w./-]+@[0-9a-f]{40}$")
ALLOWED_PERMISSIONS = {"contents": "read", "pull-requests": "write"}
ALLOWED_TOOLS = {
    "Read",
    "Glob",
    "Grep",
    "Bash(gh pr diff:*)",
    "mcp__github_inline_comment__create_inline_comment",
}
MUST_DENY = {
    "Write",
    "Edit",
    "WebFetch",
    "WebSearch",
    "Bash(git push:*)",
    "Bash(gh pr review:*)",
    "Bash(gh pr merge:*)",
    "Bash(gh pr comment:*)",  # --body-file would post any file, e.g. the runner's environment
    "Bash(gh api:*)",
}
# Other spellings or flags that would widen tools or permissions past what this guard reads.
FORBIDDEN_FLAGS = (
    "--allowed-tools",
    "--disallowed-tools",
    "--tools",
    "--permission-mode",
    "--dangerously-skip-permissions",
    "--allow-dangerously-skip-permissions",
    "--settings",
    "--mcp-config",
    "--add-dir",
    "--setting-sources",
    "--plugin-dir",
)
RISKY_INPUTS = {
    "allowed_non_write_users",
    "allow_fork_prs",
    "allowed_bots",
    "show_full_output",
    "use_commit_signing",
    "additional_permissions",
    "claude_code_oauth_token",
}
# Text a PR author controls. None of it may reach a prompt or a shell.
PR_TEXT = re.compile(
    r"github\.event\.pull_request\.(title|body|head\.ref|head\.label)|github\.head_ref"
    r"|github\.event\.(comment|review|issue)\."
)


def triggers(wf: dict) -> set[str]:
    on = wf.get("on", wf.get(True))  # PyYAML reads a bare `on:` key as True
    if isinstance(on, str):
        return {on}
    return set(on or {})


def flag_values(args: str, flag: str) -> list[str]:
    words = shlex.split(args)
    return [words[i + 1] for i, w in enumerate(words[:-1]) if w == flag]


def check_claude_step(step: dict) -> list[str]:
    errors = []
    inputs = step.get("with") or {}
    for key in sorted(RISKY_INPUTS & set(inputs)):
        errors.append(f"Claude step sets risky input `{key}`")
    if inputs.get("anthropic_api_key") != "${{ secrets.ANTHROPIC_API_KEY }}":
        errors.append("Claude step must use the dedicated ANTHROPIC_API_KEY secret")
    if inputs.get("github_token") != "${{ github.token }}":
        errors.append("Claude step must pass github_token (job token, no Claude App, no OIDC)")
    try:
        settings = json.loads(inputs.get("settings") or "{}")
    except json.JSONDecodeError:
        settings = {}
    if settings.get("disableAllHooks") is not True:
        errors.append("Claude step must turn our hooks off: settings disableAllHooks true")
    if (settings.get("permissions") or {}).get("blockReadsOutsideWorkingDirectories") is not True:
        errors.append("Claude step must block file reads outside the checkout (runner env, /proc)")
    if PR_TEXT.search(str(inputs.get("prompt", ""))):
        errors.append("Claude prompt contains PR-controlled text")
    args = str(inputs.get("claude_args", ""))
    if flag_values(args, "--append-system-prompt-file") != ["REVIEW.md"]:
        errors.append("claude_args must load REVIEW.md with --append-system-prompt-file")
    words = shlex.split(args)
    for flag in FORBIDDEN_FLAGS:
        if any(w == flag or w.startswith(flag + "=") for w in words):
            errors.append(
                f"claude_args must not use {flag} (tools and permissions stay in one place)"
            )
    if not flag_values(args, "--model"):
        errors.append("claude_args must set --model (the one chosen by the eval)")
    schema = " ".join(flag_values(args, "--json-schema"))
    if "important_findings" not in schema or '"summary"' not in schema:
        errors.append(
            "claude_args must ask for important_findings and summary (--json-schema); later "
            "steps post the summary and raise the tier"
        )
    turns = flag_values(args, "--max-turns")
    if not turns or not turns[0].isdigit() or int(turns[0]) > 20:
        errors.append("claude_args needs --max-turns of at most 20")
    allowed = {t.strip() for v in flag_values(args, "--allowedTools") for t in v.split(",")}
    if not allowed:
        errors.append("claude_args needs an explicit --allowedTools list")
    for tool in sorted(allowed - ALLOWED_TOOLS):
        errors.append(f"tool not allowed for the reviewer: {tool}")
    denied = {t.strip() for v in flag_values(args, "--disallowedTools") for t in v.split(",")}
    for tool in sorted(MUST_DENY - denied):
        errors.append(f"--disallowedTools must include {tool}")
    return errors


def check(text: str) -> list[str]:
    wf = yaml.safe_load(text)
    errors = []
    if triggers(wf) != {"pull_request"}:
        errors.append(f"trigger must be pull_request only, found {sorted(triggers(wf))}")
    if wf.get("permissions") != {}:
        errors.append("top-level permissions must be {}")
    if PR_TEXT.search(text):
        errors.append("workflow uses PR-controlled text (title, body, branch name, comments)")
    claude_steps = 0
    for name, job in (wf.get("jobs") or {}).items():
        perms = job.get("permissions")
        if not isinstance(perms, dict):
            errors.append(f"job {name}: needs explicit permissions")
            perms = {}
        for key, value in perms.items():
            if ALLOWED_PERMISSIONS.get(key) != value:
                errors.append(f"job {name}: permission {key}: {value} not allowed")
        for step in job.get("steps") or []:
            uses = step.get("uses", "")
            if uses and not PINNED.match(uses):
                errors.append(f"job {name}: action not pinned to a commit SHA: {uses}")
            if uses.startswith("actions/checkout@"):
                if (step.get("with") or {}).get("persist-credentials") is not False:
                    errors.append(f"job {name}: checkout must set persist-credentials: false")
                if name == "risk-tier" and (step.get("with") or {}).get("ref") != (
                    "${{ github.event.pull_request.base.sha }}"
                ):
                    errors.append("job risk-tier: must check out the base branch")
            if uses.startswith(ACTION):
                claude_steps += 1
                errors += check_claude_step(step)
    if claude_steps != 1:
        errors.append(f"expected exactly one Claude step, found {claude_steps}")
    return errors


def main(argv: list[str]) -> int:
    path = Path(argv[0]) if argv else DEFAULT
    errors = check(path.read_text())
    for e in errors:
        print(f"{path}: {e}")
    if not errors:
        print(f"OK: {path} keeps every AI review safety rule")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
