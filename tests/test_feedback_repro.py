"""The product-feedback repro (card 8.1) touches only its scratch database and drops it."""

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import repro_mv_staleness as r  # noqa: E402

TEXT = r.SQL.read_text()
STEPS = r.steps(TEXT)
SCRATCH = "pp_feedback_repro"


def sql_only(text: str) -> str:
    return "\n".join(line for line in text.splitlines() if not line.strip().startswith("--"))


def test_steps_in_order_and_cleanup_last():
    assert list(STEPS) == [
        "setup", "new_rows", "counts", "metadata", "debug_function", "columns", "cleanup",
    ]  # fmt: skip
    assert STEPS["cleanup"] == f"DROP DATABASE IF EXISTS {SCRATCH} FORCE;"


def test_every_write_targets_the_scratch_database():
    body = sql_only(TEXT)
    writes = re.findall(
        r"\b(?:INSERT INTO|CREATE TABLE|CREATE MATERIALIZED VIEW|REFRESH MATERIALIZED VIEW|"
        r"DROP DATABASE IF EXISTS|CREATE DATABASE)\s+(\w+)",
        body,
        flags=re.I,
    )
    assert writes and all(w == SCRATCH for w in writes), writes
    for bad in ("DELETE", "UPDATE ", "TRUNCATE", "ALTER ", "GRANT", "DROP TABLE"):
        assert bad not in body.upper(), bad


def test_no_other_database_is_named():
    names = set(re.findall(r"\b(\w+)\.\w+", sql_only(TEXT)))
    assert names <= {SCRATCH, "information_schema"}, names
    assert "pennyperfect" not in TEXT


def test_verdict():
    cols = ["IS_ACTIVE", "LAST_REFRESH_STATE"]
    assert r.verdict(3, 1, "SUCCESS", "VALID", cols).startswith("still reproduces")
    assert r.verdict(3, 3, "SUCCESS", "VALID", cols).startswith("did not reproduce")
    assert r.verdict(3, 1, "SUCCESS", "VALID", [*cols, "IS_BEHIND_BASE"]).startswith("fixed")
