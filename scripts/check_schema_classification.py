#!/usr/bin/env python3
"""Check the live StarRocks schema against docs/data-classification.yaml.

- Every table in the pennyperfect database (and the audit table, the pp_ai call log and the
  pp_watch alerts) must be in the classification,
  every live column must be classified, and no column may look like a full card number, CVV or
  track data.
- Every view in pp_secure must be listed under `views` with exactly its columns, and must follow its
  audience's rules: no card token in any view; no Restricted column and no BIN in an agent view;
  no Restricted column in a finance view (card 3.2).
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


def live_columns(schema: str) -> dict[str, list[str]]:
    out = subprocess.run(
        [
            str(ROOT / "scripts" / "sr_sql.sh"),
            "-B",
            "-N",
            "-e",
            "SELECT table_name, column_name FROM information_schema.columns "
            f"WHERE table_schema = '{schema}' ORDER BY table_name, ordinal_position",
        ],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    live: dict[str, list[str]] = {}
    for line in out.splitlines():
        table, column = line.split("\t")
        live.setdefault(table, []).append(column)
    return live


def class_of(tables: dict, spec: dict, column: str) -> str | None:
    if column in spec.get("derived", {}):  # computed in the view, classified in the view entry
        return spec["derived"][column]
    for source in spec["sources"]:
        value = tables[source]["columns"].get(column)
        if value is not None:
            return value["class"] if isinstance(value, dict) else value
    return None


def view_problems(name: str, spec: dict, tables: dict) -> list[str]:
    problems = []
    for column in spec["columns"]:
        cls = class_of(tables, spec, column)
        if cls is None:
            problems.append(f"view {name}.{column}: not in any source table")
        if column == "card_token":
            problems.append(f"view {name}.{column}: the card token is in no view")
        if spec["audience"] in ("agent", "finance") and cls == "restricted":
            problems.append(f"view {name}.{column}: restricted column in a {spec['audience']} view")
        if spec["audience"] == "agent" and column == "card_bin":
            problems.append(f"view {name}.{column}: BIN is for finance only")
    return problems


def main() -> int:
    doc = yaml.safe_load((ROOT / "docs" / "data-classification.yaml").read_text())
    tables, views = doc["tables"], doc.get("views", {})
    live = live_columns("pennyperfect")
    live |= {t: c for t, c in live_columns("starrocks_audit_db__").items()}
    live |= {t: c for t, c in live_columns("pp_ai").items()}  # AI call log (card 4.2)
    live |= {t: c for t, c in live_columns("pp_watch").items()}  # watcher alerts (card 6.1)

    problems = []
    for table, columns in live.items():
        for column in columns:
            if FORBIDDEN.search(column):
                problems.append(f"{table}.{column}: looks like forbidden card data")
        if table not in tables:
            problems.append(f"{table}: table not in data-classification.yaml")
            continue
        missing = [c for c in columns if c not in tables[table]["columns"]]
        problems += [f"{table}.{c}: column not classified" for c in missing]

    live_views = live_columns("pp_secure")
    for name in sorted(set(live_views) | set(views)):
        if name not in views:
            problems.append(f"view {name}: not in data-classification.yaml")
        elif name not in live_views:
            problems.append(f"view {name}: classified but not in pp_secure")
        elif live_views[name] != views[name]["columns"]:
            problems.append(f"view {name}: live columns differ from the classification")
        if name in views:
            problems += view_problems(name, views[name], tables)

    for p in problems:
        print("FAIL", p)
    n = sum(len(c) for c in live.values())
    print(
        f"{len(live)} tables, {n} columns, {len(live_views)} views checked: "
        + (
            "all classified, no card-number columns, view rules hold"
            if not problems
            else f"{len(problems)} problems"
        )
    )
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
