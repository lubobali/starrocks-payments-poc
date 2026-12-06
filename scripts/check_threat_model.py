"""Fail when the threat model claims more than the repo shows (card 1.4).

Reused from MissionCopilot-AI's guard, with cards (#NN) instead of phases.

Every threat row (T01 security, P01 privacy, A01 AI) needs a known status:
- built     names at least one file that exists (the test, script or config that enforces it);
- planned   names the card that builds it (#NN);
- accepted  gives a reason (a known limit).
Every file a row names must exist, so a renamed test cannot hide behind another one.
Coverage: every OWASP LLM (LLM01-LLM10) and Agentic (ASI01-ASI10) item, every STRIDE letter and
every LINDDUN category must be named by at least one row.

    uv run python scripts/check_threat_model.py                  # offline: files and coverage
    uv run python scripts/check_threat_model.py --check-issues   # also: planned cards are open
    (--check-issues uses the gh CLI; in CI with GH_TOKEN)
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODEL = ROOT / "docs" / "threat-model.md"
REPO = "lubobali/starrocks-payments-poc"
ROW = re.compile(r"^\|\s*([TPA]\d{2})\s*\|")
ISSUE = re.compile(r"#(\d+)")
PATH = re.compile(r"`([^`\s]+)`")
STATUSES = {"built", "planned", "accepted"}
CELLS = 6  # ID | category | threat | control | status | test, file or card
COVERAGE = {
    "OWASP LLM Top 10": [f"LLM{n:02d}" for n in range(1, 11)],
    "OWASP Agentic Top 10": [f"ASI{n:02d}" for n in range(1, 11)],
    "STRIDE": ["S", "T", "R", "I", "D", "E"],
    "LINDDUN": [
        "Linking",
        "Identifying",
        "Non-repudiation",
        "Detecting",
        "Data disclosure",
        "Unawareness",
        "Non-compliance",
    ],  # fmt: skip
}


@dataclass(frozen=True)
class Row:
    id: str
    cells: list[str]


def parse_rows(text: str) -> list[Row]:
    rows = []
    for line in text.splitlines():
        m = ROW.match(line)
        if m:
            rows.append(Row(m.group(1), [c.strip() for c in line.strip().strip("|").split("|")]))
    return rows


def _is_repo_path(text: str) -> bool:
    """`scripts/x.py` or `compose.yaml` is a file; `pp_loader`, `#12` or `/etc` are not."""
    return not text.startswith("/") and (
        "/" in text or re.search(r"\.[a-z]{2,4}$", text) is not None
    )


def check_claim(row_id: str, status: str, where: str, root: Path) -> list[str]:
    if status not in STATUSES:
        return [f"{row_id}: unknown status '{status}'"]
    named = [p for p in PATH.findall(where) if _is_repo_path(p)]
    missing = [p for p in named if not (root / p).exists()]
    if missing:
        return [f"{row_id}: names a file that does not exist: {', '.join(missing)}"]
    if status == "built" and not named:
        return [f"{row_id}: built, but no existing file is named (got: {where})"]
    if status == "planned" and not ISSUE.search(where):
        return [f"{row_id}: planned, but no card (#NN) is named"]
    if status == "accepted" and len(where) < 20:
        return [f"{row_id}: accepted, but no reason given"]
    return []


def problems(rows: list[Row], text: str, root: Path) -> list[str]:
    if not rows:
        return ["no threat rows found"]
    found, seen = [], set()
    for row in rows:
        if row.id in seen:
            found.append(f"{row.id}: duplicate id")
            continue
        seen.add(row.id)
        if len(row.cells) != CELLS:
            found.append(f"{row.id}: expected {CELLS} cells, found {len(row.cells)}")
            continue
        found.extend(check_claim(row.id, row.cells[4], row.cells[5], root))
    categories = " ".join(r.cells[1] for r in rows if len(r.cells) == CELLS)
    for framework, items in COVERAGE.items():
        missing = [i for i in items if not re.search(rf"(?<![A-Za-z]){re.escape(i)}(?![a-z])",
                                                     categories)]  # fmt: skip
        if missing:
            found.append(f"coverage: {framework} item(s) named by no row: {', '.join(missing)}")
    return found


def planned_cards(rows: list[Row]) -> dict[int, list[str]]:
    cards: dict[int, list[str]] = {}
    for r in rows:
        if len(r.cells) == CELLS and r.cells[4] == "planned":
            for n in ISSUE.findall(r.cells[5]):
                cards.setdefault(int(n), []).append(r.id)
    return cards


def closed_cards(numbers: list[int]) -> set[int]:
    """Issue numbers that are closed on GitHub (gh CLI; uses GH_TOKEN when set, as in CI)."""
    out = subprocess.run(
        [shutil.which("gh") or "gh", "issue", "list",
         "--repo", os.environ.get("GITHUB_REPOSITORY", REPO),
         "--state", "closed", "--limit", "500", "--json", "number"],
        capture_output=True, text=True, check=True,
    ).stdout  # fmt: skip
    closed = {i["number"] for i in json.loads(out)}
    return {n for n in numbers if n in closed}


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--check-issues", action="store_true", help="planned cards must be open")
    a = p.parse_args()
    text = MODEL.read_text(encoding="utf-8")
    rows = parse_rows(text)
    found = problems(rows, text, ROOT)
    if a.check_issues:
        cards = planned_cards(rows)
        for n in sorted(closed_cards(list(cards))):
            found.append(f"{', '.join(cards[n])}: planned in #{n}, but #{n} is closed: "
                         "mark it built (with its file) or name the open card")  # fmt: skip
    for problem in found:
        print(f"THREAT MODEL: {problem}")
    if not found:
        n = {k: sum(r.id[0] == k for r in rows) for k in "TPA"}
        print(f"OK: {len(rows)} threats ({n['T']} security, {n['P']} privacy, {n['A']} AI), every "
              "claim points at a file, card or reason; all framework items covered"
              + ("; planned cards open" if a.check_issues else ""))  # fmt: skip
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
