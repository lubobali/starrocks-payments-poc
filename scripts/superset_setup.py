#!/usr/bin/env python3
"""Build the Superset dashboards as code (card 9.3). Safe to re-run: it replaces what it made.

    make bi-setup      (after make bi-up; needs make security for pp_bi and pp_bi_admin)

1. The database connection: StarRocks as pp_bi (IMPERSONATE only), "impersonate logged in user"
   on, so each query runs as the person looking; no DML, not in SQL Lab, no uploads; per-user cache.
2. Datasets: all SQL (virtual) datasets, because Superset reads table metadata as pp_bi itself,
   which sees no view. They select from the finance views, run the card 7.2 agent tiles
   (sql/dashboards/agent_home/) as they are, and reuse sql/reports/statement_reconciliation.sql.
3. Charts (money as DECIMAL in SQL, never float math) and two dashboards:
   "Month-end close" (role PP Finance) and "My home" (role PP Agent).
4. Roles: Gamma's permissions minus editing, CSV export, "view query", SQL Lab; plus the datasets.
5. Users: Superset username = StarRocks user (finance_demo, agent_0054, agent_0121).
6. Export of the dashboards to superset/export/ for review (no passwords in it).
"""

import io
import json
import re
import subprocess
import sys
import urllib.parse
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.superset_api import APIError, Superset, logins  # noqa: E402

DB_NAME = "PennyPerfect StarRocks"
SR_URI = (
    "starrocks://pp_bi:{pw}@starrocks:9030/default_catalog"  # no schema: pp_bi reads nothing alone
)
EXPORT = ROOT / "superset" / "export"
SR_SQL = str(ROOT / "scripts" / "sr_sql.sh")
FIN, AGENT = "PP Finance", "PP Agent"
# Superset permissions a viewer must not have (superset/security/manager.py, 6.1.0).
DENY = re.compile(
    r"^(can_write|can_csv|can_export|can_import|can_view_query|can_upload|"
    r"can_execute_sql_query|can_estimate_query_cost|can_format_sql|can_tag)"
)
DENY_MENUS = {
    "SQL Lab",
    "SQL Editor",
    "Saved Queries",
    "Query Search",
    "Upload a CSV",
    "Charts",
    "Datasets",
}  # viewers see the Dashboards menu only (no empty chart editor)
# Charts renamed since an earlier run: deleted on setup so no orphan stays behind.
RETIRED_CHARTS = ("Commission by agent, last closed month (top 20)",
                  "Top 10 merchants by residual, last closed month")  # fmt: skip


def usd(col: str, label: str) -> dict:
    """A money metric: integer cents summed, then DECIMAL dollars (docs/money-rules.md)."""
    return {
        "expressionType": "SQL",
        "label": label,
        "sqlExpression": f"CAST(SUM({col}) AS DECIMAL(38, 2)) / 100",
    }


def count(col: str, label: str) -> dict:
    return {"expressionType": "SQL", "label": label, "sqlExpression": f"SUM({col})"}


LAST_CLOSED = "month_start = date_trunc('month', CURRENT_DATE()) - INTERVAL 1 MONTH"
THIS_MONTH = "month_start = date_trunc('month', CURRENT_DATE())"
# The last 12 closed months: the same window as sql/reports/residual_12m_finance.sql in Dec 2026.
LAST_12 = (
    "month_start >= date_trunc('month', CURRENT_DATE()) - INTERVAL 12 MONTH "
    "AND month_start < date_trunc('month', CURRENT_DATE())"
)
TILES = ROOT / "sql" / "dashboards" / "agent_home"


def sql_file(path: Path) -> str:
    lines = [x for x in path.read_text().splitlines() if not x.lstrip().startswith("--")]
    return "\n".join(lines).strip().rstrip(";")


def statement_sql() -> str:
    report = sql_file(ROOT / "sql" / "reports" / "statement_reconciliation.sql")
    report = re.sub(r"\s*ORDER BY[^;]*$", "", report, flags=re.S)  # Superset sorts
    return f"SELECT * FROM (\n{report}\n) statement_exceptions"


DATASETS = {
    # key: (table name or virtual name, SQL or None)
    # All SQL datasets: Superset reads table metadata as pp_bi itself (no impersonation on that
    # path, found Dec 7), and pp_bi can't see the views. SQL datasets run as the person.
    "fin_earnings": ("fin_earnings", "SELECT * FROM pp_secure.sv_fin_earnings"),
    "fin_statements": ("statement_exceptions", statement_sql()),
    "fin_today": (
        "fin_today",
        "SELECT txn_type, COUNT(*) AS transactions, SUM(amount_cents) "
        "AS amount_cents, MAX(txn_ts) AS latest_txn_ts\nFROM pp_secure.sv_fin_transactions"
        "\nWHERE txn_date = CURRENT_DATE()\nGROUP BY txn_type",
    ),
    "my_today": ("my_today_so_far", sql_file(TILES / "01_today_so_far.sql")),
    "my_week": ("my_this_week_by_day", sql_file(TILES / "02_this_week_by_day.sql")),
    "my_commission": ("my_commission_2m", sql_file(TILES / "03_month_to_date_commission.sql")),
    "my_refunds": ("my_refunds_chargebacks_7d", sql_file(TILES / "04_refunds_chargebacks_7d.sql")),
}

# Each chart: one spec drives both the saved chart and the query bi_check runs through the API.
CHARTS = {
    "Month-end close": [
        [
            dict(
                name="Residual, last closed month",
                viz="big_number_total",
                ds="fin_earnings",
                metrics=[usd("residual_cents", "Residual ($)")],
                where=LAST_CLOSED,
                width=3,
            ),
            dict(
                name="Commission owed to agents, last closed month",
                viz="big_number_total",
                ds="fin_earnings",
                metrics=[usd("commission_cents", "Commission ($)")],
                where=LAST_CLOSED,
                width=3,
            ),
            dict(
                name="Residual this month so far (not final)",
                viz="big_number_total",
                ds="fin_earnings",
                metrics=[usd("residual_cents", "Residual ($)")],
                where=THIS_MONTH,
                width=3,
            ),
            dict(
                name="Sales today (live)",
                viz="big_number_total",
                ds="fin_today",
                metrics=[usd("amount_cents", "Sales today ($)")],
                where="txn_type = 'sale'",
                width=3,
            ),
        ],
        [
            dict(
                name="Residual by month and processor (last 12 closed months)",
                viz="bar",
                ds="fin_earnings",
                x="month_start",
                groupby=["processor_name"],
                metrics=[usd("residual_cents", "Residual ($)")],
                where=LAST_12,
                width=8,
            ),
            dict(
                name="Latest transaction loaded",
                viz="table",
                ds="fin_today",
                groupby=[],
                metrics=[
                    {
                        "expressionType": "SQL",
                        "label": "Latest transaction (UTC)",
                        "sqlExpression": "MAX(latest_txn_ts)",
                    },
                    count("transactions", "Transactions today"),
                ],
                width=4,
            ),
        ],
        [
            dict(
                name="Statement exceptions: what processors owe us",
                viz="table",
                ds="fin_statements",
                groupby=["month_start", "processor_name"],
                metrics=[
                    count("exceptions", "Exceptions"),
                    usd("owed_to_us_cents", "Owed to us ($)"),
                    usd("over_paid_cents", "Over-paid ($)"),
                    usd("unknown_cents", "Unknown ($)"),
                ],
                order=("month_start", False),
                row_limit=100,
                width=6,
            ),
            dict(
                name="Commission owed by agent, last closed month",
                viz="table",
                ds="fin_earnings",
                groupby=["agent_id", "agent_name"],  # names repeat: 3 agents are
                # called "Sofia Okafor" (found Dec 7); grouping by name alone added them up
                metrics=[usd("commission_cents", "Commission ($)")],
                where=LAST_CLOSED,
                order=(0, False),
                row_limit=1000,  # all 300 agents: finance pays every one, not a top 20
                page_length=20,
                search=True,
                width=6,
            ),
        ],
        [
            dict(
                name="Refunds and chargebacks, % of sales, by processor (last 12 closed months)",
                viz="table",
                ds="fin_earnings",
                groupby=["processor_name"],
                metrics=[
                    usd("sales_cents", "Sales ($)"),
                    usd("refunds_cents", "Refunds ($)"),
                    usd("chargebacks_cents", "Chargebacks ($)"),
                    {
                        "expressionType": "SQL",
                        "label": "Refunds + chargebacks (%)",
                        "sqlExpression": "CAST(-SUM(refunds_cents + chargebacks_cents) AS "
                        "DECIMAL(38, 4)) * 100 / SUM(sales_cents)",
                    },
                ],
                where=LAST_12,
                order=(0, False),
                width=7,
            ),
            dict(
                name="Merchants by residual, last closed month",
                viz="table",
                ds="fin_earnings",
                groupby=["merchant_id", "merchant_name", "processor_name"],
                metrics=[usd("residual_cents", "Residual ($)")],
                where=LAST_CLOSED,
                order=(0, False),
                row_limit=10000,  # all 5,000 merchants (Superset's ROW_LIMIT); biggest first
                page_length=20,
                search=True,
                width=5,
            ),
        ],
    ],
    "My home": [
        [
            dict(
                name="Today so far ($)",
                viz="big_number_total",
                ds="my_today",
                metrics=[usd("amount_cents", "Today ($)")],
                width=4,
            ),
            dict(
                name="Transactions today",
                viz="big_number_total",
                ds="my_today",
                metrics=[count("transactions", "Transactions")],
                width=4,
            ),
            dict(
                name="My commission, this month and last",
                viz="table",
                ds="my_commission",
                groupby=["month_start"],
                metrics=[usd("commission_cents", "Commission ($)")],
                order=("month_start", False),
                width=4,
            ),
        ],
        [
            dict(
                name="My sales this week, by day",
                viz="bar",
                ds="my_week",
                x="txn_date",
                groupby=[],
                metrics=[usd("amount_cents", "Sales ($)")],
                width=8,
                grain="P1D",
            ),
            dict(
                name="My refunds and chargebacks, last 7 days",
                viz="table",
                ds="my_refunds",
                groupby=["txn_type"],
                metrics=[count("transactions", "Count"), usd("amount_cents", "Amount ($)")],
                width=4,
            ),
        ],
    ],
}
DASHBOARD_ROLES = {"Month-end close": FIN, "My home": AGENT}
DASHBOARD_SLUGS = {"Month-end close": "month-end-close", "My home": "my-home"}


def number_format(label: str) -> str:
    if "($)" in label:
        return "$,.2f"
    if "(%)" in label:
        return ".2f"
    return ",d" if "UTC" not in label else "SMART_NUMBER"


def form_and_query(spec: dict, ds_id: int) -> tuple[dict, dict]:
    """The chart's saved params and the matching chart-data query (what the browser sends)."""
    filters = (
        [{"expressionType": "SQL", "clause": "WHERE", "sqlExpression": spec["where"]}]
        if spec.get("where")
        else []
    )
    form = {
        "datasource": f"{ds_id}__table",
        "viz_type": spec["viz"],
        "adhoc_filters": filters,
        "row_limit": spec.get("row_limit", 1000),
    }
    query = {
        "filters": [],
        "extras": {"where": spec.get("where", ""), "having": ""},
        "row_limit": spec.get("row_limit", 1000),
        "metrics": spec["metrics"],
    }
    if spec["viz"] == "big_number_total":
        form.update(
            metric=spec["metrics"][0],
            y_axis_format="$,.2f",
            header_font_size=0.3,
            subheader_font_size=0.125,
        )
        if "Transactions" in spec["metrics"][0]["label"]:
            form["y_axis_format"] = ",d"
        query.update(columns=[])
    elif spec["viz"] == "bar":
        form.update(
            viz_type="echarts_timeseries_bar",
            x_axis=spec["x"],
            time_grain_sqla=spec.get("grain", "P1M"),
            metrics=spec["metrics"],
            groupby=spec["groupby"],
            stack="Stack",
            y_axis_format="$,.0f",
            show_legend=True,
            rich_tooltip=True,
            x_axis_time_format="%b %Y" if spec.get("grain", "P1M") == "P1M" else "%a %d %b",
            xAxisLabelRotation=45,
        )
        query.update(
            columns=[
                {
                    "timeGrain": spec.get("grain", "P1M"),
                    "columnType": "BASE_AXIS",
                    "sqlExpression": spec["x"],
                    "label": spec["x"],
                    "expressionType": "SQL",
                }
            ]
            + spec["groupby"],
            orderby=[[spec["metrics"][0], False]],
        )
    else:
        order_col, asc = spec.get("order", (0, False))
        order_by = spec["metrics"][order_col] if isinstance(order_col, int) else order_col
        form.update(
            query_mode="aggregate",
            groupby=spec["groupby"],
            metrics=spec["metrics"],
            timeseries_limit_metric=spec["metrics"][0],
            order_desc=not asc,
            table_timestamp_format="%Y-%m-%d",
            allow_render_html=False,
            include_search=spec.get("search", False),
            page_length=spec.get("page_length", 0),
            show_cell_bars=False,
            column_config={
                m["label"]: {"d3NumberFormat": number_format(m["label"])} for m in spec["metrics"]
            },
        )
        query.update(columns=spec["groupby"], orderby=[[order_by, asc]])
    ctx = {
        "datasource": {"id": ds_id, "type": "table"},
        "force": False,
        "queries": [query],
        "form_data": form,
        "result_format": "json",
        "result_type": "full",
    }
    return form, ctx


def delete_ours(api: Superset) -> None:
    for title in CHARTS:
        for d in api.find("dashboard", "dashboard_title", title):
            api.call("DELETE", f"/api/v1/dashboard/{d['id']}")
    names = [s["name"] for rows in CHARTS.values() for row in rows for s in row]
    for name in (*names, *RETIRED_CHARTS):
        for c in api.find("chart", "slice_name", name):
            api.call("DELETE", f"/api/v1/chart/{c['id']}")
    for table, _ in DATASETS.values():
        for d in api.find("dataset", "table_name", table):
            api.call("DELETE", f"/api/v1/dataset/{d['id']}")


def database(api: Superset) -> int:
    pw = dict(x.split("=", 1) for x in (ROOT / ".secrets" / "db_users.env").read_text().split())
    body = {
        "database_name": DB_NAME,
        "sqlalchemy_uri": SR_URI.format(pw=urllib.parse.quote(pw["PW_pp_bi"], safe="")),
        "impersonate_user": True,  # EXECUTE AS "<username>" WITH NO REVERT before every query
        "expose_in_sqllab": False,
        "allow_dml": False,
        "allow_file_upload": False,
        "allow_run_async": False,
        "allow_ctas": False,
        "allow_cvas": False,
        "cache_timeout": 300,
        "extra": json.dumps({"per_user_caching": True, "allows_virtual_table_explore": False}),
    }
    found = api.find("database", "database_name", DB_NAME)
    if found:
        api.call("PUT", f"/api/v1/database/{found[0]['id']}", body)
        return found[0]["id"]
    return api.call("POST", "/api/v1/database/", body)["id"]


def datasets(api: Superset, db_id: int) -> dict[str, int]:
    ids = {}
    for key, (table, sql) in DATASETS.items():
        body = {"database": db_id, "schema": "pp_secure", "table_name": table}
        if sql:
            body["sql"] = sql
        ids[key] = api.call("POST", "/api/v1/dataset/", body)["id"]
    return ids


def layout(title: str, rows: list[list[tuple[int, dict]]]) -> dict:
    pos = {
        "DASHBOARD_VERSION_KEY": "v2",
        "ROOT_ID": {"type": "ROOT", "id": "ROOT_ID", "children": ["GRID_ID"]},
        "GRID_ID": {"type": "GRID", "id": "GRID_ID", "children": [], "parents": ["ROOT_ID"]},
        "HEADER_ID": {"id": "HEADER_ID", "type": "HEADER", "meta": {"text": title}},
    }
    for r, row in enumerate(rows):
        rid = f"ROW-{r}"
        pos["GRID_ID"]["children"].append(rid)
        pos[rid] = {
            "type": "ROW",
            "id": rid,
            "children": [],
            "parents": ["ROOT_ID", "GRID_ID"],
            "meta": {"background": "BACKGROUND_TRANSPARENT"},
        }
        for chart_id, spec in row:
            cid = f"CHART-{chart_id}"
            pos[rid]["children"].append(cid)
            height = 30 if spec["viz"] == "big_number_total" else 60
            pos[cid] = {
                "type": "CHART",
                "id": cid,
                "children": [],
                "parents": ["ROOT_ID", "GRID_ID", rid],
                "meta": {
                    "chartId": chart_id,
                    "width": spec["width"],
                    "height": height,
                    "sliceName": spec["name"],
                },
            }
    return pos


# Dashboard filters: (id, label, dataset, column, which charts). A chart with a fixed month (the
# last closed month, this month, today) is left out of the month filter on purpose.
FILTERS = [
    (
        "NATIVE_FILTER-processor",
        "Processor",
        "fin_earnings",
        "processor_name",
        lambda spec: spec["ds"] in ("fin_earnings", "fin_statements"),
    ),
    (
        "NATIVE_FILTER-month",
        "Month",
        "fin_earnings",
        "month_start",
        lambda spec: (
            spec["ds"] in ("fin_earnings", "fin_statements")
            and spec.get("where") in (None, LAST_12)
        ),
    ),
]


def native_filters(placed: list[list[tuple[int, dict]]], ds: dict[str, int]) -> list[dict]:
    charts = [(cid, spec) for row in placed for cid, spec in row]
    if not any(spec["ds"].startswith("fin_") for _, spec in charts):
        return []
    out = []
    for fid, label, dataset, column, applies in FILTERS:
        out.append(
            {
                "id": fid,
                "name": label,
                "filterType": "filter_select",
                "type": "NATIVE_FILTER",
                "targets": [{"datasetId": ds[dataset], "column": {"name": column}}],
                "controlValues": {
                    "multiSelect": True,
                    "enableEmptyFilter": False,
                    "defaultToFirstItem": False,
                    "inverseSelection": False,
                    "searchAllOptions": False,
                    "sortAscending": column != "month_start",
                },
                "defaultDataMask": {"extraFormData": {}, "filterState": {}, "ownState": {}},
                "cascadeParentIds": [],
                "description": "",
                "scope": {
                    "rootPath": ["ROOT_ID"],
                    "excluded": [cid for cid, spec in charts if not applies(spec)],
                },
                "chartsInScope": [cid for cid, spec in charts if applies(spec)],
            }
        )
    return out


def charts_and_dashboards(api: Superset, ds: dict[str, int], roles: dict[str, int]) -> list[int]:
    dash_ids = []
    for title, rows in CHARTS.items():
        dash = api.call(
            "POST",
            "/api/v1/dashboard/",
            {
                "dashboard_title": title,
                "slug": DASHBOARD_SLUGS[title],
                "published": True,
                "roles": [roles[DASHBOARD_ROLES[title]]],
            },
        )["id"]
        placed = []
        for row in rows:
            placed_row = []
            for spec in row:
                form, ctx = form_and_query(spec, ds[spec["ds"]])
                chart = api.call(
                    "POST",
                    "/api/v1/chart/",
                    {
                        "slice_name": spec["name"],
                        "viz_type": form["viz_type"],
                        "datasource_id": ds[spec["ds"]],
                        "datasource_type": "table",
                        "params": json.dumps(form),
                        "query_context": json.dumps(ctx),
                        "query_context_generation": True,
                        "dashboards": [dash],
                    },
                )["id"]
                placed_row.append((chart, spec))
            placed.append(placed_row)
        meta = {
            "color_scheme": "supersetColors",
            "refresh_frequency": 300,
            "native_filter_configuration": native_filters(placed, ds),
            "cross_filters_enabled": False,
        }
        api.call(
            "PUT",
            f"/api/v1/dashboard/{dash}",
            {"position_json": json.dumps(layout(title, placed)), "json_metadata": json.dumps(meta)},
        )
        dash_ids.append(dash)
    return dash_ids


def roles(api: Superset) -> dict[str, int]:
    out = {}
    for name in (FIN, AGENT):
        found = [
            r
            for r in api.call("GET", "/api/v1/security/roles/?q=(page_size:100)")["result"]
            if r["name"] == name
        ]
        out[name] = (
            found[0]["id"]
            if found
            else api.call("POST", "/api/v1/security/roles/", {"name": name})["id"]
        )
    return out


def permissions(api: Superset, role_ids: dict[str, int], ds: dict[str, int]) -> dict[str, list]:
    gamma = next(
        r["id"]
        for r in api.call("GET", "/api/v1/security/roles/?q=(page_size:100)")["result"]
        if r["name"] == "Gamma"
    )
    base = []
    for p in api.call("GET", f"/api/v1/security/roles/{gamma}/permissions/")["result"]:
        if DENY.match(p["permission_name"]) or p["view_menu_name"] in DENY_MENUS:
            continue
        if p["permission_name"] == "menu_access" and p["view_menu_name"].startswith("SQL"):
            continue
        base.append(p)
    allpv, page = [], 0
    while True:
        q = urllib.parse.quote(f"(page:{page},page_size:100)")
        res = api.call("GET", f"/api/v1/security/permissions-resources/?q={q}")["result"]
        allpv += res
        if len(res) < 100:
            break
        page += 1
    granted = {}
    for role, keys in ((FIN, ("fin_",)), (AGENT, ("my_",))):
        wanted = {DATASETS[k][0] for k in ds if k.startswith(keys)}
        access = [
            pv
            for pv in allpv
            if pv["permission"]["name"] == "datasource_access"
            and re.search(r"\]\.\[([^\]]+)\]\(id:", pv["view_menu"]["name"])
            and re.search(r"\]\.\[([^\]]+)\]\(id:", pv["view_menu"]["name"]).group(1) in wanted
        ]
        ids = [p["id"] for p in base] + [pv["id"] for pv in access]
        api.call(
            "POST",
            f"/api/v1/security/roles/{role_ids[role]}/permissions",
            {"permission_view_menu_ids": ids},
        )
        granted[role] = sorted(
            {p["permission_name"] + " on " + p["view_menu_name"] for p in base}
            | {pv["view_menu"]["name"] for pv in access}
        )
        if len(access) != len(wanted):
            raise SystemExit(f"{role}: {len(access)} dataset permissions for {len(wanted)} sets")
    return granted


def agent_names(users: list[str]) -> dict[str, str]:
    q = ", ".join(f"'{u}'" for u in users)
    out = subprocess.run(  # noqa: S603 (our script; fixed SQL)
        [
            SR_SQL,
            "-B",
            "-N",
            "-e",
            f"SELECT db_user, agent_name FROM pennyperfect.dim_agent WHERE db_user IN ({q})",
        ],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return dict(x.split("\t", 1) for x in out.splitlines() if "\t" in x)


def users(api: Superset, role_ids: dict[str, int]) -> None:
    pw = logins()
    people = {"finance_demo": ("Finance", "Demo", FIN)}
    for user, name in agent_names(["agent_0054", "agent_0121"]).items():
        first, _, last = name.partition(" ")
        people[user] = (first, last or "-", AGENT)
    existing = {
        u["username"]: u["id"]
        for u in api.call("GET", "/api/v1/security/users/?q=(page_size:100)")["result"]
    }
    for username, (first, last, role) in people.items():
        body = {
            "first_name": first,
            "last_name": last,
            "active": True,
            "email": f"{username}@pennyperfect.invalid",
            "roles": [role_ids[role]],
            "password": pw[username],
        }
        if username in existing:
            api.call("PUT", f"/api/v1/security/users/{existing[username]}", body)
        else:
            api.call("POST", "/api/v1/security/users/", {"username": username, **body})


def export(api: Superset, dash_ids: list[int]) -> int:
    q = urllib.parse.quote("!(" + ",".join(map(str, dash_ids)) + ")")
    status, raw = api.raw("GET", f"/api/v1/dashboard/export/?q={q}")
    if status != 200:
        raise APIError(status, "GET", "/api/v1/dashboard/export/", raw.decode(errors="replace"))
    for old in EXPORT.rglob("*.yaml"):
        old.unlink()
    n = 0
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        for name in z.namelist():
            rel = Path(*Path(name).parts[1:])  # drop the dated top folder
            if rel.suffix != ".yaml":
                continue
            text = z.read(name).decode()
            text = re.sub(r"(sqlalchemy_uri: starrocks://pp_bi):[^@]*@", r"\1:XXXXXXXXXX@", text)
            rel = rel.with_name(re.sub(r"_\d+\.yaml$", ".yaml", rel.name))  # ids change per run
            out = EXPORT / rel
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(text)
            n += 1
    return n


def main() -> int:
    api = Superset("pp_bi_admin")
    delete_ours(api)
    db_id = database(api)
    ds = datasets(api, db_id)
    role_ids = roles(api)
    granted = permissions(api, role_ids, ds)
    dash_ids = charts_and_dashboards(api, ds, role_ids)
    users(api, role_ids)
    files = export(api, dash_ids)
    n_charts = sum(len(row) for rows in CHARTS.values() for row in rows)
    print(
        f"Superset: database {db_id} (impersonation on), {len(ds)} datasets, {n_charts} charts, "
        f"dashboards {dash_ids}, roles {sorted(role_ids)}; {files} files in superset/export/"
    )
    for role, perms in granted.items():
        print(f"  {role}: {len(perms)} permissions, no write, CSV, view-query or SQL Lab")
    print("Open http://127.0.0.1:8089 (logins in .secrets/superset_logins.env)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
