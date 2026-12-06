"""The threat-model guard must catch every kind of false claim (card 1.4)."""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import check_threat_model as g  # noqa: E402


def row(rid, status, where, cat="S"):
    return g.Row(rid, [rid, cat, "threat", "control", status, where])


def test_built_needs_an_existing_file(tmp_path):
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "ok.py").write_text("")
    assert g.check_claim("T01", "built", "`scripts/ok.py`", tmp_path) == []
    assert "no existing file" in g.check_claim("T01", "built", "the views", tmp_path)[0]
    assert "does not exist" in g.check_claim("T01", "built", "`scripts/gone.py`", tmp_path)[0]


def test_every_named_file_must_exist_not_just_one(tmp_path):
    (tmp_path / "a.py").write_text("")
    out = g.check_claim("T01", "built", "`a.py`, `tests/renamed.py`", tmp_path)
    assert out and "tests/renamed.py" in out[0]


def test_names_that_are_not_files_are_ignored(tmp_path):
    (tmp_path / "a.py").write_text("")
    assert g.check_claim("T01", "built", "`a.py` as `pp_loader`, `/etc/passwd`", tmp_path) == []


def test_planned_needs_a_card_and_accepted_a_reason(tmp_path):
    assert g.check_claim("T02", "planned", "card 4.2 (#14)", tmp_path) == []
    assert "no card" in g.check_claim("T02", "planned", "later", tmp_path)[0]
    assert "no reason" in g.check_claim("T03", "accepted", "ok", tmp_path)[0]
    assert g.check_claim("T03", "accepted", "local Mac only; TLS in production", tmp_path) == []


def test_unknown_status_and_duplicates_and_cell_count(tmp_path):
    assert "unknown status" in g.check_claim("T04", "done", "x", tmp_path)[0]
    rows = [row("T01", "planned", "#14"), row("T01", "planned", "#14"),
            g.Row("T02", ["T02", "S", "too few"])]  # fmt: skip
    out = g.problems(rows, "", tmp_path)
    assert any("duplicate" in p for p in out) and any("expected 6 cells" in p for p in out)


def test_coverage_finds_missing_framework_items(tmp_path):
    rows = [row("T01", "planned", "#14", cat="S, LLM01")]
    out = " ".join(g.problems(rows, "", tmp_path))
    assert "LLM02" in out and "ASI01" in out and "LINDDUN" in out
    assert "LLM01," not in out.split("OWASP LLM Top 10 item(s) named by no row:")[1].split("\n")[0]


def test_planned_cards_are_collected_for_the_open_check():
    rows = [row("T01", "planned", "#14, #27"), row("A01", "planned", "#14"),
            row("T02", "built", "`a.py` (#12)")]  # fmt: skip
    assert g.planned_cards(rows) == {14: ["T01", "A01"], 27: ["T01"]}


def test_the_real_threat_model_passes():
    text = g.MODEL.read_text(encoding="utf-8")
    assert g.problems(g.parse_rows(text), text, ROOT) == []
