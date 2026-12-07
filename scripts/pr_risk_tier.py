#!/usr/bin/env python3
"""Risk tier of a pull request, decided by code from the changed paths (card 6.3).

"The change sets the tier, not the author." The AI review never decides a tier; it can only
raise one (raise_tier), and nothing here lowers one.

  high    anything that can change a check, a permission, money or the AI agent's reach
  medium  other code, SQL and config
  low     docs only

Observe mode (until branch protection in card 8.3): the tier is a label and a comment on the PR.
It approves and blocks nothing; the owner reviews and merges every PR. High-tier PRs also need
the local cluster evidence (make security-test, make reconcile) pasted in the PR.

Usage: pr_risk_tier.py FILE...        (or one path per line on stdin)
       pr_risk_tier.py --json FILE... (tier and reasons as JSON, for the workflow)
"""

import fnmatch
import json
import sys

TIERS = ("low", "medium", "high")

# Paths that can change what judges a change, who can see what, the money, or the AI's reach.
HIGH = {
    "CI, review rules and commit hooks": [
        ".github/*",
        "REVIEW.md",
        "prek.toml",
        ".gitleaks.toml",
        "scripts/check_*.py",
        "scripts/pr_risk_tier.py",
    ],
    "Claude Code config (runs on the developer's machine)": [
        ".claude/*",
        "CLAUDE.md",
        ".mcp.json",
        "tests/test_claude_config.py",
    ],
    "users, grants, secure views, audit, limits": [
        "sql/08_security.sql",
        "sql/09_audit.sql",
        "sql/12_resource_groups.sql",
        "scripts/create_users.py",
        "scripts/audit_setup.sh",
        "scripts/sql_blacklist.sh",
        "scripts/lockdown.sh",
        "scripts/sr_sql.sh",
        "scripts/with_files_allowed.sh",
        "scripts/test_row_access.py",
        "scripts/test_audit.py",
    ],
    "money math (source of truth for every report)": [
        "sql/07_money_mvs.sql",
        "generator/money.py",
        "docs/money-rules.md",
    ],
    "database server and container config": ["config/starrocks/*", "compose.yaml"],
    "dependencies": ["pyproject.toml", "uv.lock"],
    # The eval and its graders pick the model and prove the tools: a change could fake a 100%.
    "the AI agent's tools, prompt and eval": ["mcp_server/*", "evals/*", "scripts/tools_check.py"],
    # The attack set renames merchants in the live database for its run (card 4.3).
    "the attack set and its planted data": [
        "scripts/plant_attack_data.py",
        "docs/security/injection-results.md",
    ],
    # The call log is the evidence of who the AI acted for (card 4.2): a change could hide a call.
    "the AI call log and its checks": [
        "sql/13_ai_log.sql",
        "sql/14_ai_tool_calls_routine_load.sql",
        "sql/15_ai_answers_routine_load.sql",
        "sql/reports/ai_acted_for.sql",
        "scripts/ai_log_start.sh",
        "scripts/ai_log_check.py",
        "scripts/ai_demo.py",
        "scripts/recheck_number_check.py",
    ],
    # Decides what is an attack and what the analyst reads (card 6.1): a change could hide one.
    "the security watcher, its rules and the explanation check": [
        "watcher/*",
        "sql/watcher/*",
        "sql/16_watcher.sql",
        "scripts/watch_test.py",
        "scripts/watch_demo.py",
        "scripts/watch_scenarios.py",
    ],
    # Reads the account weekly with its own grants, judges privileges against a baseline (card 7.1).
    "the health check, its user and its privilege baseline": [
        "health/*",
        "sql/17_health.sql",
        "sql/health/*",
        "scripts/health_test.py",
    ],
    # Superset runs every query as the person (card 9.3): a change could show one person's rows,
    # cache or export to another, or widen what the BI login can become.
    "the Superset dashboards, their login and roles": [
        "superset/*",
        "sql/18_bi.sql",
        "scripts/superset_setup.py",
        "scripts/superset_api.py",
        "scripts/superset_secrets.py",
        "scripts/bi_check.py",
        "scripts/bi_screens.py",
    ],
    # Decides what leaves the customer's cluster for support (card 7.2): a change could leak data.
    "the support evidence pack and its redaction": [
        "scripts/evidence_pack.py",
        "docs/support/evidence/*",
    ],
    "threat model and data classification": [
        "docs/threat-model.md",
        "docs/data-classification.md",
        "docs/data-classification.yaml",
        "docs/adr/*",
    ],
}

DOCS = ["*.md", "docs/*", "LICENSE", "slides/*"]


def matches(path: str, patterns: list[str]) -> bool:
    return any(fnmatch.fnmatch(path, p) for p in patterns)


def classify(paths: list[str]) -> tuple[str, list[str]]:
    """Tier and the reasons (one line per rule that fired)."""
    paths = sorted({p.strip() for p in paths if p.strip()})
    if not paths:
        return "low", ["no files changed"]
    high = []
    for reason, patterns in HIGH.items():
        hit = [p for p in paths if matches(p, patterns)]
        if hit:
            high.append(f"{reason}: {', '.join(hit[:5])}{' ...' if len(hit) > 5 else ''}")
    if high:
        return "high", high
    code = [p for p in paths if not matches(p, DOCS)]
    if code:
        return "medium", [f"code or config: {', '.join(code[:5])}{' ...' if len(code) > 5 else ''}"]
    return "low", ["docs only"]


def raise_tier(tier: str, important_findings: int) -> str:
    """The AI review can move a tier up (an Important finding makes low medium), never down."""
    if important_findings > 0 and tier == "low":
        return "medium"
    return tier


def main(argv: list[str]) -> int:
    as_json = "--json" in argv
    paths = [a for a in argv if a != "--json"] or sys.stdin.read().splitlines()
    tier, reasons = classify(paths)
    if as_json:
        print(json.dumps({"tier": tier, "reasons": reasons}))
    else:
        print(tier)
        for r in reasons:
            print(f"- {r}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
