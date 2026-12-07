"""Superset dashboards (card 9.3): the decisions that keep them safe, checked without a cluster."""

import ast
import os
import re
import stat
from pathlib import Path

import pytest
import yaml

from scripts import superset_secrets
from scripts import superset_setup as setup

ROOT = Path(__file__).resolve().parents[1]
CHARTS = [spec for rows in setup.CHARTS.values() for row in rows for spec in row]


def config() -> dict:
    """superset/superset_config.py's literal settings (parsed, not imported: no pymysql here)."""
    tree = ast.parse((ROOT / "superset" / "superset_config.py").read_text())
    out = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name):
            try:
                out[node.targets[0].id] = ast.literal_eval(node.value)
            except ValueError:
                out[node.targets[0].id] = ast.unparse(node.value)
    return out


def test_money_is_decimal_never_float_division():
    for spec in CHARTS:
        for m in spec["metrics"]:
            sql = m["sqlExpression"]
            if "($)" in m["label"]:
                assert re.fullmatch(r"CAST\(SUM\(\w+\) AS DECIMAL\(38, 2\)\) / 100", sql), sql
            assert "100.0" not in sql and "DOUBLE" not in sql.upper() and "FLOAT" not in sql.upper()


def test_every_dataset_is_sql_run_as_the_person():
    # Superset reads table metadata as pp_bi itself (no impersonation there); SQL datasets run as
    # the person. A physical dataset would fail or need pp_bi to see the views.
    for key, (_name, sql) in setup.DATASETS.items():
        assert sql and sql.lstrip().upper().startswith("SELECT"), key
        assert ";" not in sql, key
    for n, key in enumerate(("my_today", "my_week", "my_commission", "my_refunds"), start=1):
        tile = next((ROOT / "sql" / "dashboards" / "agent_home").glob(f"0{n}_*.sql"))
        assert setup.DATASETS[key][1] == setup.sql_file(tile)  # the card 7.2 SQL, unchanged


def test_statement_dataset_reuses_the_reconciled_report():
    sql = setup.DATASETS["fin_statements"][1]
    assert "FROM pp_secure.sv_fin_reconciliation" in sql and "ORDER BY" not in sql
    assert "HAVING exceptions > 0" in sql


def test_agents_and_merchants_are_grouped_by_id():
    # Three agents are named "Sofia Okafor": grouping by name alone added their commission up.
    for spec in CHARTS:
        g = spec.get("groupby", [])
        if "agent_name" in g:
            assert "agent_id" in g, spec["name"]
        if "merchant_name" in g:
            assert "merchant_id" in g, spec["name"]


def test_tables_never_render_html_and_money_is_formatted():
    for spec in CHARTS:
        form, ctx = setup.form_and_query(spec, 7)
        assert ctx["datasource"] == {"id": 7, "type": "table"} and ctx["queries"][0]["metrics"]
        if spec["viz"] == "table":
            assert form["allow_render_html"] is False
            for m in spec["metrics"]:
                if "($)" in m["label"]:
                    assert form["column_config"][m["label"]]["d3NumberFormat"] == "$,.2f"


def test_viewer_roles_lose_write_export_and_sql():
    for perm in (
        "can_write",
        "can_csv",
        "can_export",
        "can_view_query",
        "can_execute_sql_query",
        "can_import",
        "can_upload",
        "can_estimate_query_cost",
        "can_format_sql",
    ):
        assert setup.DENY.match(perm), perm
    for perm in ("can_read", "can_explore_json", "can_dashboard"):
        assert not setup.DENY.match(perm), perm
    assert {"SQL Lab", "SQL Editor", "Saved Queries", "Charts", "Datasets"} <= setup.DENY_MENUS
    assert setup.DASHBOARD_ROLES == {"Month-end close": "PP Finance", "My home": "PP Agent"}


def test_superset_config_keeps_the_safety_settings():
    c = config()
    flags = c["FEATURE_FLAGS"]
    assert flags["CACHE_IMPERSONATION"] and flags["CACHE_QUERY_BY_USER"]  # no shared cache
    assert flags["ALERT_REPORTS"] is False and flags["EMBEDDED_SUPERSET"] is False
    assert flags["ENABLE_TEMPLATE_PROCESSING"] is False and flags["DASHBOARD_RBAC"] is True
    assert c["TALISMAN_ENABLED"] is True and c["HTML_SANITIZATION"] is True
    assert c["WTF_CSRF_ENABLED"] is True and c["SESSION_COOKIE_HTTPONLY"] is True
    assert c["PUBLIC_ROLE_LIKE"] is None
    assert "os.environ" in c["SECRET_KEY"]  # from the environment, never in the file
    assert c["DATA_CACHE_CONFIG"]["CACHE_DEFAULT_TIMEOUT"] == 300


def test_database_connection_is_impersonating_and_read_only():
    src = (ROOT / "scripts" / "superset_setup.py").read_text()
    for setting in (
        '"impersonate_user": True',
        '"expose_in_sqllab": False',
        '"allow_dml": False',
        '"allow_file_upload": False',
        '"per_user_caching": True',
    ):
        assert setting in src, setting
    assert setup.SR_URI.startswith("starrocks://pp_bi:{pw}@starrocks:9030/default_catalog")


def test_compose_and_image_are_pinned_and_local():
    svc = yaml.safe_load((ROOT / "compose.yaml").read_text())["services"]["superset"]
    assert svc["profiles"] == ["bi"]
    assert svc["env_file"] == [{"path": ".secrets/superset.env", "required": False}]
    assert svc["ports"] == ["127.0.0.1:8089:8088"]
    assert "environment" not in svc or not any(
        "SECRET" in k or "PASSWORD" in k for k in svc["environment"]
    )
    docker = (ROOT / "superset" / "Dockerfile").read_text()
    assert re.search(r"FROM apache/superset:6\.1\.0@sha256:[0-9a-f]{64}", docker)
    assert '"starrocks==1.3.5"' in docker and "scarf.sh" not in docker  # not the Scarf gateway


def test_export_has_no_password_and_impersonates():
    db = yaml.safe_load(
        (ROOT / "superset" / "export" / "databases" / "PennyPerfect_StarRocks.yaml").read_text()
    )
    assert db["sqlalchemy_uri"] == "starrocks://pp_bi:XXXXXXXXXX@starrocks:9030/default_catalog"
    assert db["impersonate_user"] is True and db["allow_dml"] is False
    for f in (ROOT / "superset" / "export").rglob("*.yaml"):
        text = f.read_text()
        assert "password" not in text.lower() or f.name == "PennyPerfect_StarRocks.yaml", f
        assert not re.search(r"starrocks://pp_bi:(?!XXXXXXXXXX@)", text), f


def test_bi_login_has_no_role(monkeypatch):
    from scripts import create_users

    assert create_users.STAFF["pp_bi"] is None
    assert create_users.STAFF["pp_bi_admin"] == "pp_bi_modeler"
    assert set(create_users.BI_TARGETS) == {"finance_demo", "pp_bi_admin"}  # no bank-details user


def test_secrets_are_private_and_never_printed(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(superset_secrets, "SECRETS", tmp_path)
    monkeypatch.setattr(superset_secrets, "ENV", tmp_path / "superset.env")
    monkeypatch.setattr(superset_secrets, "LOGINS", tmp_path / "superset_logins.env")
    assert superset_secrets.main() == 0
    env = superset_secrets.read(tmp_path / "superset.env")
    logins = superset_secrets.read(tmp_path / "superset_logins.env")
    out = capsys.readouterr().out
    for value in [*env.values(), *logins.values()]:
        if value != "False":
            assert value not in out
    for f in ("superset.env", "superset_logins.env"):
        assert stat.S_IMODE(os.stat(tmp_path / f).st_mode) == 0o600
    assert env["SCARF_ANALYTICS"] == "False"
    assert env["SUPERSET_ADMIN_PASSWORD"] == logins["PP_BI_ADMIN"]
    first = dict(env)
    superset_secrets.main()  # re-run keeps the secret key (sessions and stored passwords)
    assert (
        superset_secrets.read(tmp_path / "superset.env")["SUPERSET_SECRET_KEY"]
        == first["SUPERSET_SECRET_KEY"]
    )


@pytest.mark.parametrize(
    "label,fmt",
    [("Residual ($)", "$,.2f"), ("Refunds + chargebacks (%)", ".2f"), ("Exceptions", ",d")],
)
def test_number_formats(label, fmt):
    assert setup.number_format(label) == fmt
