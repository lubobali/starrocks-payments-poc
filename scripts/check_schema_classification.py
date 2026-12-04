#!/usr/bin/env python3
"""Check the live StarRocks schema against docs/data-classification.yaml.

Every table in the pennyperfect database must be in the classification, every live column must
be classified, and no column may look like a full card number, CVV or track data.
Usage: uv run python scripts/check_schema_classification.py      (exit 1 on any problem)
"""

import re
import subprocess
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
FORBIDDEN = re.compile(
    r"(^|_)(pan|card_?number|cc_?num|cvv\d?|cvc\d?|cid|track\d?|pin|pin_block)($|_)"
)


def main() -> int:
    doc = yaml.safe_load((ROOT / "docs" / "data-classification.yaml").read_text())["tables"]
    out = subprocess.run(
        [
            str(ROOT / "scripts" / "sr_sql.sh"),
            "-B",
            "-N",
            "-e",
            "SELECT table_name, column_name FROM information_schema.columns "
            "WHERE table_schema = 'pennyperfect' ORDER BY table_name, ordinal_position",
        ],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    live: dict[str, list[str]] = {}
    for line in out.splitlines():
        table, column = line.split("\t")
        live.setdefault(table, []).append(column)

    problems = []
    for table, columns in live.items():
        for column in columns:
            if FORBIDDEN.search(column):
                problems.append(f"{table}.{column}: looks like forbidden card data")
        if table not in doc:
            problems.append(f"{table}: table not in data-classification.yaml")
            continue
        missing = [c for c in columns if c not in doc[table]["columns"]]
        problems += [f"{table}.{c}: column not classified" for c in missing]

    for p in problems:
        print("FAIL", p)
    n = sum(len(c) for c in live.values())
    print(
        f"{len(live)} tables, {n} columns checked: "
        + (
            "all classified, no card-number columns"
            if not problems
            else f"{len(problems)} problems"
        )
    )
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
