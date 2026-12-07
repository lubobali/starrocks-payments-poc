"""Evidence pack (card 7.2): what leaves the customer's cluster. No cluster needed."""

import importlib.util
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("evidence_pack", ROOT / "scripts/evidence_pack.py")
ep = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ep)
PACKS = sorted((ROOT / "docs/support/evidence").glob("7.2-*"))
TILES = sorted((ROOT / "sql/dashboards/agent_home").glob("*.sql"))


def test_string_literals_become_a_question_mark_but_dates_stay():
    sql = "WHERE db_user = 'agent_0054' AND name = 'Joe''s Diner' AND d = '2026-12-06'"
    out = ep.redact_literals(sql)
    assert "agent_0054" not in out and "Diner" not in out
    assert "'2026-12-06'" in out and out.count("'?'") >= 2


def test_escaped_quotes_inside_a_literal_do_not_leak():
    explain = r"regexp_extract('\'agent_0054\'@\'%\'', '^x', 1)"
    assert ep.redact(explain) == "regexp_extract('?', '?', 1)"


def test_column_statistics_lose_min_and_max_only():
    line = "  * amount_cents-->[-212273.0, 416223.0, 0.0, 8.0, 114075.0] ESTIMATE"
    out = ep.redact_stats(line)
    assert "212273" not in out and "416223" not in out
    assert out.endswith("-->[?, ?, 0.0, 8.0, 114075.0] ESTIMATE")


def test_unescape_reads_mysql_batch_output():
    assert ep.unescape(r"a\nb") == "a\nb"
    assert ep.unescape(r"x\\y") == "x\\y"


def test_canaries_match_whole_values_only():
    pack = {"p.txt": "RowsRead: 1234567 merchant 'Blue Fern Cafe' amount 42369650"}
    assert ep.canary_hits(pack, {"Blue Fern Cafe"}) == ["p.txt: Blu..."]
    assert ep.canary_hits(pack, {"4236965"}) == []  # part of a larger number is not a hit
    assert ep.canary_hits(pack, {"42369650"}) == ["p.txt: 423..."]


def test_tiles_read_only_the_agents_own_views():
    assert len(TILES) == 4
    for f in TILES:
        tables = set(re.findall(r"\b(?:FROM|JOIN)\s+([\w.]+)", f.read_text()))
        assert tables and all(t.startswith("pp_secure.sv_my_") for t in tables), f.name


@pytest.mark.parametrize("pack", PACKS, ids=lambda p: p.name)
def test_committed_pack_carries_no_statistics_values_or_quoted_values(pack):
    assert {p.name for p in pack.iterdir()} >= {
        "profile_01_today_so_far.txt", "explain_costs_01_today_so_far.txt", "schema.sql",
        "table_sizes.txt", "settings.txt", "timings.json", "audit_summary.tsv",
    }  # fmt: skip
    for f in pack.iterdir():
        text = f.read_text()
        assert not re.search(r"-->\[\s*-?\d", text), f"{f.name}: column min/max not masked"
        if f.name == "schema.sql":
            continue  # DDL literals are schema logic; canary-checked when the pack is built
        for lit in re.findall(r"'(?:[^'\\]|\\.)*'", text):
            assert lit == "'?'" or re.fullmatch(r"'\d{4}-\d{2}-\d{2}( [\d:]{8})?'", lit), (
                f"{f.name}: quoted value left: {lit[:20]}"
            )


@pytest.mark.parametrize("pack", PACKS, ids=lambda p: p.name)
def test_committed_pack_has_no_merchant_or_agent_name(pack):
    """Needs the generated data (git-ignored): runs locally, skipped in CI. The pack builder
    itself also refuses to write when any merchant or agent name is found (live check)."""
    src = ROOT / "data/full/dim_merchant.parquet"
    if not src.exists():
        pytest.skip("no generated data here")
    import pyarrow.parquet as pq

    names = set(pq.read_table(src, columns=["merchant_name"]).column(0).to_pylist())
    agents = ROOT / "data/full/dim_agent.parquet"
    names |= set(pq.read_table(agents, columns=["agent_name"]).column(0).to_pylist())
    body = {f.name: f.read_text() for f in pack.iterdir()}
    assert ep.canary_hits(body, names) == []


def test_customer_fix_file_has_the_same_view_as_our_schema():
    """docs/support/fix-7.2.sql is what the customer runs; it must not drift from sql/08."""

    def view(text: str) -> str:
        start = text.index("sv_my_recent_transactions (")
        return " ".join(text[start : text.index(") own;", start)].split())

    ours = (ROOT / "sql/08_security.sql").read_text()
    theirs = (ROOT / "docs/support/fix-7.2.sql").read_text()
    assert view(ours) == view(theirs)
    assert "GRANT SELECT ON VIEW pp_secure.sv_my_recent_transactions TO ROLE pp_agent;" in theirs


def test_long_numbers_cannot_look_like_card_numbers():
    """A planner row estimate after a join (17 digits) once passed the Luhn check and tripped the
    PAN guard. Built at runtime: no such number is written in the repo (ADR 0001)."""
    estimate = str(2547892827860435 * 10 + 2)
    out = ep.redact_long_numbers(f"cardinality: {estimate}, rows 995138")
    assert out == "cardinality: 2.55E16, rows 995138"
    assert not re.search(r"\d{13,}", out)


@pytest.mark.parametrize("pack", PACKS, ids=lambda p: p.name)
def test_committed_pack_has_no_number_of_card_length(pack):
    for f in pack.iterdir():
        assert not re.search(r"(?<![\w.])\d{13,19}(?![\w.])", f.read_text()), f.name


def test_sql_statements_lose_double_quoted_strings_too():
    assert ep.redact_sql("WHERE name = \"Blue Fern\" AND d = '2026-12-06'") == (
        "WHERE name = \"?\" AND d = '2026-12-06'"
    )


def test_committed_pack_audit_holds_only_dashboard_statements():
    tiles = {" ".join(ep.redact_sql(ep.tile_sql(f.stem)).split()) for f in TILES}
    tiles |= {x.replace("sv_my_recent_transactions", "sv_my_transactions") for x in tiles}  # before
    for pack in PACKS:
        lines = (pack / "audit_summary.tsv").read_text().splitlines()[1:]
        stmts = [x.split("\t")[0] for x in lines if x and not x.startswith("#")]
        assert stmts and set(stmts) <= tiles, pack.name
