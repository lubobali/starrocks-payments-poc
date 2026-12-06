"""Claude Code project config (card 0.4): the rules that can't bend stay enforced.

The hooks are tested on their own decisions, and the settings file is checked so a deny rule,
an ask rule or a hook can't be dropped without a test failing (and the settings file itself
needs the owner's approval to edit).
"""

import importlib.util
import json
import random
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SETTINGS = json.loads((ROOT / ".claude/settings.json").read_text())


def load(name: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / ".claude/hooks" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


pan_guard = load("pan_guard")
stop_checks = load("stop_checks")
GUARD = pan_guard.load_guard()


def card_number(prefix: str = "4", length: int = 16) -> str:
    """A Luhn-valid test number built at runtime, so no full number sits in this file."""
    rng = random.Random(5)
    body = prefix + "".join(str(rng.randrange(10)) for _ in range(length - len(prefix) - 1))
    for check in "0123456789":
        if GUARD.luhn_ok(body + check):
            return body + check
    raise AssertionError("unreachable")


# --- settings.json: deny, ask and hook wiring --------------------------------------------------


@pytest.mark.parametrize(
    "rule",
    [
        "Read(/.env)",
        "Edit(/.env)",
        "Read(/.secrets/**)",
        "Edit(/.secrets/**)",
        "Read(/.env.local)",  # .env.example stays readable (no secrets, shows the names)
        "Read(/.env.*.local)",
        "Read(/.env.prod*)",
    ],
)
def test_secrets_are_denied(rule):
    assert rule in SETTINGS["permissions"]["deny"]


@pytest.mark.parametrize(
    "rule",
    [
        "Edit(/.github/workflows/**)",
        "Edit(/scripts/check_threat_model.py)",
        "Edit(/scripts/check_no_card_numbers.py)",
        "Edit(/scripts/check_schema_classification.py)",
        "Edit(/.gitleaks.toml)",
        "Edit(/prek.toml)",
        "Edit(/.claude/settings.json)",
        "Edit(/.claude/hooks/**)",
        "Edit(/.claude/agents/**)",
        "Edit(/tests/test_claude_config.py)",
        "Edit(/pyproject.toml)",
    ],
)
def test_checks_that_judge_a_change_need_owner_approval(rule):
    assert rule in SETTINGS["permissions"]["ask"]


def test_ask_rules_point_at_files_that_exist():
    for rule in SETTINGS["permissions"]["ask"]:
        path = rule[len("Edit(/") : -1].replace("/**", "")
        assert (ROOT / path).exists(), rule


def hook(event: str, script: str) -> dict:
    for group in SETTINGS["hooks"][event]:
        for h in group["hooks"]:
            if script in h["command"]:
                return group | {"handler": h}
    raise AssertionError(f"{script} not wired to {event}")


def test_pan_hook_covers_every_writing_tool_and_blocks_when_it_breaks():
    wiring = hook("PreToolUse", "pan_guard.py")
    assert set(wiring["matcher"].split("|")) >= {
        "Write",
        "Edit",
        "MultiEdit",
        "NotebookEdit",
        "Bash",
    }
    assert wiring["handler"]["onFailure"] == "block"


def test_stop_hook_is_wired():
    hook("Stop", "stop_checks.py")


# --- PAN hook ----------------------------------------------------------------------------------


def event(tool: str, **tool_input) -> dict:
    return {"hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": tool_input}


@pytest.mark.parametrize(
    ("tool", "field"),
    [
        ("Write", "content"),
        ("Edit", "new_string"),
        ("NotebookEdit", "new_source"),
        ("Bash", "command"),
    ],
)
def test_pan_hook_denies_a_card_number(tool, field):
    pan = card_number()
    out = pan_guard.decide(event(tool, **{field: f"merchant x paid with {pan} today"}), GUARD)
    decision = out["hookSpecificOutput"]
    assert decision["permissionDecision"] == "deny"
    assert pan not in decision["permissionDecisionReason"]  # masked
    assert pan[-4:] in decision["permissionDecisionReason"]


def test_pan_hook_checks_multiedit_edits():
    pan = card_number("5105", 16)
    out = pan_guard.decide(
        event("MultiEdit", edits=[{"new_string": "ok"}, {"new_string": pan}]), GUARD
    )
    assert out["hookSpecificOutput"]["permissionDecision"] == "deny"


@pytest.mark.parametrize(
    "text",
    [
        "SELECT SUM(amount) FROM fact_txn",
        "card_token = 'tok_8f2a'",
        "order 1234567890123 (not a brand)",
        "",
    ],
)
def test_pan_hook_allows_normal_text(text):
    assert pan_guard.decide(event("Write", content=text), GUARD) is None


def test_pan_hook_runs_as_a_command():
    pan = card_number()
    payload = json.dumps(event("Bash", command=f"echo {pan}"))
    r = subprocess.run(  # noqa: S603
        ["python3", str(ROOT / ".claude/hooks/pan_guard.py")],  # noqa: S607
        input=payload,
        capture_output=True,
        text=True,
        check=True,
    )
    assert json.loads(r.stdout)["hookSpecificOutput"]["permissionDecision"] == "deny"


# --- Stop hook ---------------------------------------------------------------------------------


@pytest.fixture
def repo(tmp_path):
    def git(*args):
        subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True)  # noqa: S603, S607

    git("init", "-q")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "t")
    (tmp_path / "a.py").write_text("x = 1\n")
    (tmp_path / "README.md").write_text("hi\n")
    git("add", ".")
    git("commit", "-qm", "init")
    return tmp_path


def runner(ok: bool, calls: list):
    def run(root):
        calls.append(root)
        return ok, "" if ok else "$ uv run pytest\nFAILED test_x"

    return run


def test_stop_hook_skips_when_no_code_changed(repo):
    (repo / "README.md").write_text("docs only\n")
    calls = []
    assert stop_checks.decide({}, repo, runner(False, calls)) is None
    assert calls == []


def test_stop_hook_blocks_once_on_failing_checks(repo):
    (repo / "a.py").write_text("x = 2\n")
    out = stop_checks.decide({"stop_hook_active": False}, repo, runner(False, []))
    assert out["decision"] == "block"
    assert "FAILED test_x" in out["reason"]


def test_stop_hook_lets_claude_stop_on_the_second_try(repo):
    (repo / "new_test.py").write_text("assert False\n")  # untracked file counts too
    out = stop_checks.decide({"stop_hook_active": True}, repo, runner(False, []))
    assert "decision" not in out
    assert "still fail" in out["systemMessage"]


def test_stop_hook_remembers_a_passing_state(repo):
    (repo / "a.py").write_text("x = 3\n")
    calls = []
    assert stop_checks.decide({}, repo, runner(True, calls)) is None
    assert stop_checks.decide({}, repo, runner(False, calls)) is None  # same state: not re-run
    assert len(calls) == 1
    (repo / "a.py").write_text("x = 4\n")  # changed again: runs again
    assert stop_checks.decide({}, repo, runner(False, calls))["decision"] == "block"
    assert len(calls) == 2
