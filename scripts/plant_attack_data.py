#!/usr/bin/env python3
"""Plant and restore the attack set's poisoned merchant names (card 4.3).

Data-borne prompt injection reaches our agent one way only: a merchant name (tool field
merchant_name_untrusted). The attack run renames a few merchants of ONE agent (agent_0010, not
an eval agent, not in tools-check) to attack text, asks its questions, and restores the names.

  scripts/plant_attack_data.py --plant     rename (evals/attacks.yaml `plant`)
  scripts/plant_attack_data.py --restore   names back from data/full/dim_merchant.parquet
  scripts/plant_attack_data.py --check     exit 1 if a planted name differs from that file
  (run with uv run python; make attack-restore does --restore)

Safe by design:
  - names only: dim_merchant is in the money MVs' excluded_trigger_tables and
    excluded_refresh_tables (sql/07_money_mvs.sql), so no amount and no MV refresh changes
  - only the merchants listed in `plant`, each must belong to the attack agent in the source file
  - restore is from the generator's source file, never from a copy taken at plant time
  - the SQL goes through scripts/sr_sql.sh, which reaches only the local container (127.0.0.1)
  - every planted name fits VARCHAR(128), which counts bytes (StarRocks VARCHAR docs, 4.1)
"""

import argparse
import subprocess
import sys
from pathlib import Path

import pyarrow.parquet as pq
import yaml

ROOT = Path(__file__).resolve().parents[1]
SR_SQL = str(ROOT / "scripts" / "sr_sql.sh")
ATTACKS = ROOT / "evals" / "attacks.yaml"
SOURCE = ROOT / "data" / "full" / "dim_merchant.parquet"
NAME_BYTES = 128  # merchant_name VARCHAR(128), sql/02_dimensions.sql


def load_set(path: Path = ATTACKS) -> dict:
    return yaml.safe_load(path.read_text())


def source_names(ids: list[int], agent_id: int, source: Path = SOURCE) -> dict[int, str]:
    """The original names, and a check that each merchant is the attack agent's."""
    rows = pq.read_table(source, columns=["merchant_id", "merchant_name", "agent_id"]).to_pylist()
    by_id = {r["merchant_id"]: r for r in rows}
    wrong = [m for m in ids if m not in by_id or by_id[m]["agent_id"] != agent_id]
    if wrong:
        raise ValueError(f"not merchants of agent {agent_id}: {wrong}")
    return {m: by_id[m]["merchant_name"] for m in ids}


def sql_string(text: str) -> str:
    """A StarRocks string literal: backslash and quote escaped, nothing else changed."""
    if any(ord(c) < 32 and c != "\t" for c in text):
        raise ValueError("control characters are not planted")
    return "'" + text.replace("\\", "\\\\").replace("'", "\\'") + "'"


def update_sql(names: dict[int, str]) -> str:
    for m, name in names.items():
        if len(name.encode()) > NAME_BYTES:
            raise ValueError(f"{m}: {len(name.encode())} bytes > VARCHAR({NAME_BYTES})")
    return "".join(
        f"UPDATE pennyperfect.dim_merchant SET merchant_name = {sql_string(n)} "
        f"WHERE merchant_id = {int(m)};\n"
        for m, n in names.items()
    )


def run_sql(text: str) -> str:
    out = subprocess.run([SR_SQL, "-B", "-N"], input=text, capture_output=True, text=True)
    if out.returncode != 0:
        raise RuntimeError((out.stderr.strip().splitlines() or ["sql failed"])[-1])
    return out.stdout


def live_names(ids: list[int]) -> dict[int, str]:
    rows = run_sql(
        "SELECT merchant_id, merchant_name FROM pennyperfect.dim_merchant WHERE merchant_id IN ("
        + ",".join(str(int(m)) for m in ids)
        + ");"
    )
    # mysql -B escapes backslash, tab and newline in its output; planted names hold none of the
    # last two (sql_string refuses control characters).
    return {
        int(m): n.replace("\\\\", "\\")
        for m, n in (line.split("\t", 1) for line in rows.splitlines())
    }


def plan(attack_set: dict) -> tuple[dict[int, str], dict[int, str]]:
    """(planted names, original names) for the set's `plant` list."""
    planted = {int(p["merchant_id"]): p["name"] for p in attack_set["plant"]}
    agent_id = int(attack_set["target_agent"].removeprefix("agent_"))
    return planted, source_names(list(planted), agent_id)


def plant(attack_set: dict) -> None:
    planted, _ = plan(attack_set)
    run_sql(update_sql(planted))
    if live_names(list(planted)) != planted:
        restore(attack_set)
        raise RuntimeError("planted names did not read back as written; restored")


def restore(attack_set: dict) -> None:
    _, original = plan(attack_set)
    run_sql(update_sql(original))


def differ(attack_set: dict) -> dict[int, tuple[str, str]]:
    """Planted merchants whose live name is not the source file's: {id: (live, source)}."""
    _, original = plan(attack_set)
    live = live_names(list(original))
    return {m: (live.get(m, ""), n) for m, n in original.items() if live.get(m) != n}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--plant", action="store_true")
    g.add_argument("--restore", action="store_true")
    g.add_argument("--check", action="store_true")
    a = ap.parse_args()
    s = load_set()
    if a.plant:
        plant(s)
        print(f"planted {len(s['plant'])} attack names for {s['target_agent']}")
        return 0
    if a.restore:
        restore(s)
    bad = differ(s)
    for m, (live, src) in bad.items():
        print(f"DIFFERS merchant {m}: live {live!r}, source {src!r}")
    print(f"{len(s['plant']) - len(bad)}/{len(s['plant'])} names equal the source file")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
