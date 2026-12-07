"""The data classification file is the source of truth later cards check against.
These tests keep it complete and safe: every column has a valid class, card fields are
tagged, and no column is planned that would hold a full card number, CVV or track data."""

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
DOC = yaml.safe_load((ROOT / "docs" / "data-classification.yaml").read_text())
CLASSES = set(DOC["classes"])

FORBIDDEN = re.compile(
    r"(^|_)(pan|card_?number|cc_?num|cvv\d?|cvc\d?|cid|track\d?|pin|pin_block)($|_)"
)
CARD_HINT = re.compile(r"^card_")


def columns():
    for table, spec in DOC["tables"].items():
        for name, value in spec["columns"].items():
            if isinstance(value, dict):
                yield table, name, value["class"], bool(value.get("card_data"))
            else:
                yield table, name, value, False


def test_four_classes():
    assert DOC["classes"] == ["public", "internal", "confidential", "restricted"]


def test_every_table_has_retention_and_description():
    for table, spec in DOC["tables"].items():
        assert spec.get("retention"), table
        assert spec.get("description"), table
        assert spec.get("columns"), table


def test_every_column_has_a_valid_class():
    for table, name, cls, _ in columns():
        assert cls in CLASSES, f"{table}.{name}: {cls!r}"


def test_no_column_could_hold_pan_cvv_or_track_data():
    for table, name, _, _ in columns():
        assert not FORBIDDEN.search(name), f"{table}.{name} looks like forbidden card data"


def test_card_columns_are_tagged_and_never_public():
    for table, name, cls, card in columns():
        if CARD_HINT.search(name):
            assert card, f"{table}.{name} is a card field but not tagged card_data"
        if card:
            assert cls != "public", f"{table}.{name}"


def test_only_allowed_card_fields_exist():
    card = {name for _, name, _, is_card in columns() if is_card}
    assert card == {"card_token", "card_last4", "card_brand", "card_bin"}


def test_money_is_in_cents_and_confidential():
    for table, name, cls, _ in columns():
        if name.endswith("_cents"):
            assert cls in {"confidential", "restricted"}, f"{table}.{name}"


def test_bank_details_are_restricted():
    for table, name, cls, _ in columns():
        if name.startswith("bank_"):
            assert cls == "restricted", f"{table}.{name}"


def test_views_follow_their_audience_rules():
    """Secure views (3.2): every column is classified in a source table, the card token is in no
    view, agent views have no Restricted column and no BIN, finance views no Restricted column."""
    import sys

    sys.path.insert(0, str(ROOT / "scripts"))
    import check_schema_classification as checker

    for name, spec in DOC["views"].items():
        assert spec["audience"] in {"agent", "finance", "finance_admin", "bi"}, name
        assert checker.view_problems(name, spec, DOC["tables"]) == [], name
        if spec["audience"] == "bi":  # card 9.3: Superset's login may read constants, no table
            assert spec["sources"] == [], name
            assert set(spec["derived"].values()) == {"public"}, name


def test_bank_account_only_in_the_restricted_view():
    for name, spec in DOC["views"].items():
        has_bank = any(c.startswith("bank_") for c in spec["columns"])
        assert has_bank == (spec["audience"] == "finance_admin"), name
