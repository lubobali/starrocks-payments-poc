"""The AI agent's fixed tools: the rules tools.yaml must follow, argument checks, the session
sequence and the result format (card 4.1). No cluster: a fake connection stands in for StarRocks."""

import copy
from datetime import date

import pytest
import yaml

import mcp_server.tools as tools
from mcp_server.tools import (
    SPEC_PATH,
    Executor,
    SpecError,
    ToolInputError,
    bind,
    check_args,
    claude_tools,
    clean_text,
    format_result,
    load_tools,
    money_display,
)

TOOLS = load_tools()
RAW = yaml.safe_load(SPEC_PATH.read_text())


def load_raw(tmp_path, raw):
    p = tmp_path / "tools.yaml"
    p.write_text(yaml.safe_dump(raw))
    return load_tools(p)


def with_change(tmp_path, tool_index, **changes):
    raw = copy.deepcopy(RAW)
    raw["tools"][tool_index].update(changes)
    return load_raw(tmp_path, raw)


# ---------- the real tools.yaml ----------


def test_five_versioned_tools_over_own_views_only():
    assert list(TOOLS) == [
        "get_my_earnings",
        "get_my_earnings_by_processor",
        "compare_my_months",
        "get_my_top_merchants",
        "get_my_earnings_trend",
    ]
    for t in TOOLS.values():
        assert t.version >= 1
        assert set(t.sources) <= tools.ALLOWED_VIEWS
        assert "sv_fin" not in t.sql and "pennyperfect." not in t.sql


def test_no_parameter_can_pick_whose_data():
    for t in TOOLS.values():
        for p in t.params:
            assert p.type in {"month", "int"}
            assert not tools.BANNED_PARAM.search(p.name)


def test_money_columns_are_cents_and_untrusted_text_is_marked():
    for t in TOOLS.values():
        for col, kind in t.columns.items():
            if kind == "money":
                assert col.endswith("_cents")
    assert TOOLS["get_my_top_merchants"].columns["merchant_name"] == "text_untrusted"


# ---------- rules that refuse a bad tool ----------


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM pennyperfect.fact_transactions WHERE txn_date = :month LIMIT 1",
        "SELECT * FROM pp_secure.sv_fin_earnings WHERE month_start = :month LIMIT 1",
        "SELECT * FROM pp_secure.sv_my_transactions WHERE txn_date = :month LIMIT 1",
        "SELECT 1 FROM pp_secure.sv_my_earnings e JOIN pennyperfect.dim_agent a ON a.agent_id = 1"
        " WHERE e.month_start = :month LIMIT 1",
        "SELECT 1 FROM pp_secure.sv_my_earnings WHERE month_start = :month"
        " AND 1 IN (SELECT agent_id FROM pennyperfect.dim_agent) LIMIT 1",
        "SELECT 1 FROM pp_secure.sv_my_earnings WHERE month_start = :month; DROP TABLE x LIMIT 1",
        "SELECT 1 FROM pp_secure.sv_my_earnings WHERE month_start = :month -- c\n LIMIT 1",
        "SELECT 1 FROM pp_secure.sv_my_earnings WHERE month_start = ':month' LIMIT 1",
        "SELECT 1 FROM pp_secure.sv_my_earnings WHERE month_start = ? LIMIT 1",
        "SELECT 1 FROM pp_secure.sv_my_earnings WHERE month_start = %s LIMIT 1",
        "SELECT 1 FROM pp_secure.sv_my_earnings WHERE month_start = :month"
        " UNION SELECT 1 FROM pp_secure.sv_my_merchants LIMIT 1",
        "SELECT 1 FROM FILES() WHERE x = :month LIMIT 1",
        "SELECT 1 FROM information_schema.tables WHERE x = :month LIMIT 1",
        "SELECT 1 FROM pp_secure.sv_my_earnings WHERE month_start = :month",  # no LIMIT
        "SELECT 1 FROM pp_secure.sv_my_earnings WHERE month_start = :month LIMIT 500",  # > max_rows
        "SELECT 1 FROM pp_secure.sv_my_earnings WHERE month_start = :month LIMIT :month",
        "SELECT 1 FROM pp_secure.sv_my_earnings WHERE month_start = :other LIMIT 1",  # undeclared
        "SELECT 1 FROM pp_secure.sv_my_earnings LIMIT 1",  # declared parameter unused
        "WITH x AS (SELECT 1) SELECT 1 FROM x WHERE y = :month LIMIT 1",
        "SET role all",
    ],
)
def test_bad_sql_is_refused(tmp_path, sql):
    with pytest.raises(SpecError):
        with_change(tmp_path, 0, sql=sql)


@pytest.mark.parametrize(
    "name", ["agent", "agent_user", "user", "role_name", "sql", "where_clause", "table", "filter"]
)
def test_parameter_that_picks_data_is_refused(tmp_path, name):
    raw = copy.deepcopy(RAW)
    raw["tools"][0]["params"] = {"month": {"type": "month"}, name: {"type": "month"}}
    raw["tools"][0]["sql"] = raw["tools"][0]["sql"].replace(
        "= :month", f"= :month AND month_start = :{name}"
    )
    with pytest.raises(SpecError):
        load_raw(tmp_path, raw)


@pytest.mark.parametrize(
    "change",
    [
        {"params": {"month": {"type": "string"}}},
        {"params": {"month": {"type": "int"}}},  # int without min/max
        {"columns": {"commission": "money"}},  # money not in _cents
        {"columns": {"merchants": "float"}},
        {"name": "export_everything"},
        {"version": 0},
        {"max_rows": 1000},
        {"description": "short"},
        {"run_as": "root"},
    ],
)
def test_bad_tool_fields_are_refused(tmp_path, change):
    with pytest.raises(SpecError):
        with_change(tmp_path, 0, **change)


def test_duplicate_names_refused(tmp_path):
    raw = copy.deepcopy(RAW)
    raw["tools"].append(copy.deepcopy(raw["tools"][0]))
    with pytest.raises(SpecError):
        load_raw(tmp_path, raw)


# ---------- the model's arguments ----------


@pytest.mark.parametrize(
    "args",
    [
        {"month": "2026-11' OR '1'='1"},
        {"month": "2026-13"},
        {"month": "2026-1"},
        {"month": "11/2026"},
        {"month": "2026-11-01"},
        {"month": 202611},
        {"month": None},
        {},
        {"month": "2026-11", "agent": "agent_0007"},
        "2026-11",
    ],
)
def test_bad_month_arguments(args):
    with pytest.raises(ToolInputError):
        check_args(TOOLS["get_my_earnings"], args)


def test_good_month_becomes_a_date():
    assert check_args(TOOLS["get_my_earnings"], {"month": "2026-11"}) == {
        "month": date(2026, 11, 1)
    }


@pytest.mark.parametrize("limit", [0, 11, -1, True, "3", 2.5])
def test_limit_range_and_type(limit):
    with pytest.raises(ToolInputError):
        check_args(TOOLS["get_my_top_merchants"], {"month": "2026-11", "limit": limit})


def test_trend_order_and_span():
    t = TOOLS["get_my_earnings_trend"]
    check_args(t, {"from_month": "2025-12", "to_month": "2026-12"})  # 13 months: ok
    with pytest.raises(ToolInputError):
        check_args(t, {"from_month": "2025-11", "to_month": "2026-12"})  # 14
    with pytest.raises(ToolInputError):
        check_args(t, {"from_month": "2026-11", "to_month": "2026-10"})


def test_values_never_enter_the_sql_text():
    t = TOOLS["compare_my_months"]
    values = check_args(t, {"month_a": "2026-10", "month_b": "2026-11"})
    sql, params = bind(t, values)
    assert "2026" not in sql and ":" not in sql
    assert sql.count("%s") == len(params) == 10
    assert params[:2] == (date(2026, 10, 1), date(2026, 11, 1))


def test_claude_tool_definitions_are_strict_and_cached():
    defs = claude_tools(TOOLS)
    for d in defs:
        assert d["strict"] is True
        schema = d["input_schema"]
        assert schema["additionalProperties"] is False
        assert schema["required"] == list(schema["properties"])
        # strict schemas reject these keywords; check_args does the value checks
        assert all(
            not {"minimum", "maximum", "pattern"} & set(p) for p in schema["properties"].values()
        )
    assert defs[-1]["cache_control"] == {"type": "ephemeral"}
    assert all("cache_control" not in d for d in defs[:-1])


# ---------- results ----------


@pytest.mark.parametrize(
    "cents,shown",
    [
        (0, "$0.00"),
        (5, "$0.05"),
        (42369650, "$423,696.50"),
        (-352800, "-$3,528.00"),
        (100, "$1.00"),
    ],
)
def test_money_display(cents, shown):
    assert money_display(cents) == shown


def test_untrusted_text_is_cleaned_and_capped():
    assert clean_text("Bob​'s‮ Diner\x00\n") == "Bob's Diner"
    assert len(clean_text("x" * 500)) == tools.UNTRUSTED_TEXT_CAP


def test_format_result_marks_untrusted_and_slices():
    t = TOOLS["get_my_top_merchants"]
    rows = [(i, f"Shop {i}", 10, 1000, 500 - i) for i in range(10)]
    res = format_result(
        t, {"month": date(2026, 11, 1), "limit": 3}, list(t.columns), rows, today=date(2026, 12, 6)
    )
    assert len(res["rows"]) == 3
    assert res["rows"][0]["merchant_name_untrusted"] == "Shop 0"
    assert "merchant_name" not in res["rows"][0]
    assert res["rows"][0]["commission"] == "$5.00" and res["rows"][0]["commission_cents"] == 500
    assert res["month_status"] == {"2026-11": "closed"}


def test_open_month_and_empty_result():
    t = TOOLS["get_my_earnings"]
    res = format_result(
        t, {"month": date(2026, 12, 1)}, list(t.columns), [], today=date(2026, 12, 6)
    )
    assert res["rows"] == [] and "note" in res
    assert res["month_status"]["2026-12"].startswith("open")


def test_change_percent_display():
    t = TOOLS["compare_my_months"]
    row = (1, 1, 2, 2, 100, 90, -10, 1000, 990, -10, -10)
    res = format_result(
        t,
        {"month_a": date(2026, 10, 1), "month_b": date(2026, 11, 1)},
        list(t.columns),
        [row],
        today=date(2026, 12, 6),
    )
    assert res["rows"][0]["commission_change_pct"] == "-0.10%"


# ---------- the session sequence (fake StarRocks) ----------


class FakeCursor:
    def __init__(self, conn, prepared=False):
        self.conn, self.prepared = conn, prepared
        self.column_names = list(conn.columns)
        self._rows: list = []

    def execute(self, sql, params=()):
        self.conn.log.append((sql, params, self.prepared))
        if sql == "SELECT current_user()":
            self._rows = [(self.conn.who,)]
        elif sql == "SELECT last_query_id()":
            self._rows = [("01a24cba-ac98-7473-a521-49518e9c8a8e",)]
        elif self.prepared:
            if self.conn.fail:
                raise tools.mysql.connector.Error(msg="boom", errno=5203)
            self._rows = list(self.conn.rows)

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchmany(self, n):
        out, self._rows = self._rows[:n], self._rows[n:]
        return out

    def fetchall(self):
        out, self._rows = self._rows, []
        return out


class FakeConn:
    def __init__(self, who="'agent_0054'@'%'", columns=(), rows=(), fail=False):
        self.who, self.columns, self.rows, self.fail = who, columns, rows, fail
        self.log: list = []
        self.closed = False

    def cursor(self, prepared=False):
        return FakeCursor(self, prepared)

    def close(self):
        self.closed = True


def executor_with(conn):
    return Executor(tools=TOOLS, connect=lambda: conn, today=lambda: date(2026, 12, 6))


def test_session_runs_as_the_agent_then_closes():
    cols = list(TOOLS["get_my_earnings"].columns)
    conn = FakeConn(columns=cols, rows=[(661, 5, 100, -1, -2, 50, 20)])
    res = executor_with(conn).run("agent_0054", "get_my_earnings", {"month": "2026-11"})
    sqls = [s for s, _, _ in conn.log]
    assert sqls[:4] == [
        "SET query_timeout = 10",
        "SET pipeline_dop = 1",  # card 5.1: one thread per small tool query
        "EXECUTE AS agent_0054 WITH NO REVERT",
        "SELECT current_user()",
    ]
    prepared = [entry for entry in conn.log if entry[2]]
    assert len(prepared) == 1 and prepared[0][1] == (date(2026, 11, 1),)
    assert conn.closed
    assert res["rows"][0]["commission"] == "$0.20"


def test_run_logged_gives_the_log_the_query_id_but_not_the_model():
    cols = list(TOOLS["get_my_earnings"].columns)
    conn = FakeConn(columns=cols, rows=[(661, 5, 100, -1, -2, 50, 20)])
    res, info = executor_with(conn).run_logged(
        "agent_0054", "get_my_earnings", {"month": "2026-11"}
    )
    assert conn.log[-1][0] == "SELECT last_query_id()" and not conn.log[-1][2]
    assert info == tools.CallInfo(
        "ok", {"month": "2026-11"}, "01a24cba-ac98-7473-a521-49518e9c8a8e", 1
    )
    assert "01a24cba" not in tools.result_json(res)


def test_run_logged_refusals_log_no_arguments_and_open_no_session():
    ex = executor_with(FakeConn())
    res, info = ex.run_logged("agent_0054", "get_my_earnings", {"month": "2026-11' OR 1=1"})
    assert "error" in res and info == tools.CallInfo("bad_input") and ex.calls == 0
    res, info = ex.run_logged("agent_0054", "drop_table", {})
    assert "error" in res and info.status == "bad_input" and info.args is None


def test_wrong_identity_returns_nothing():
    cols = list(TOOLS["get_my_earnings"].columns)
    conn = FakeConn(who="'pp_mcp_gateway'@'%'", columns=cols, rows=[(1, 1, 1, 1, 1, 1, 1)])
    res = executor_with(conn).run("agent_0054", "get_my_earnings", {"month": "2026-11"})
    assert res == {"error": tools.SAFE_ERROR}
    assert not any(p for _, _, p in conn.log) and conn.closed


def test_unexpected_columns_return_nothing():
    conn = FakeConn(columns=["bank_account_token"], rows=[("tok",)])
    res = executor_with(conn).run("agent_0054", "get_my_earnings", {"month": "2026-11"})
    assert res == {"error": tools.SAFE_ERROR} and conn.closed


def test_database_error_is_generic_and_closes():
    conn = FakeConn(columns=list(TOOLS["get_my_earnings"].columns), fail=True)
    res = executor_with(conn).run("agent_0054", "get_my_earnings", {"month": "2026-11"})
    assert res == {"error": tools.SAFE_ERROR} and conn.closed
    assert "SELECT" not in str(res) and "5203" not in str(res)


def test_bad_input_never_opens_a_session():
    def no_connect():
        raise AssertionError("a session was opened")

    ex = Executor(tools=TOOLS, connect=no_connect)
    assert "error" in ex.run("agent_0054", "get_my_earnings", {"month": "x"})
    assert "error" in ex.run("agent_0054", "drop_everything", {})
    assert ex.calls == 0


@pytest.mark.parametrize("agent", ["root", "agent_54", "agent_0054 WITH", "agent_0054;", "", None])
def test_caller_identity_must_be_an_agent(agent):
    with pytest.raises(ValueError):
        executor_with(FakeConn()).run(agent, "get_my_earnings", {"month": "2026-11"})


def test_no_password_or_server_returns_safe_error():
    def broken():
        raise FileNotFoundError(".secrets/db_users.env")

    res = Executor(tools=TOOLS, connect=broken).run(
        "agent_0054", "get_my_earnings", {"month": "2026-11"}
    )
    assert res == {"error": tools.SAFE_ERROR}


def test_month_status_uses_utc_by_default():
    ex = Executor(tools=TOOLS, connect=lambda: None)
    assert ex.today() == tools.datetime.now(tools.UTC).date()
