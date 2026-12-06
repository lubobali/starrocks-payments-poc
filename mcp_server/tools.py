"""The AI agent's fixed, read-only tools (card 4.1, ADR 0003).

tools.yaml holds the tools; this module loads them (and refuses a tool that breaks a rule),
checks the model's arguments, and runs a tool for one sales agent:

    gateway login -> EXECUTE AS <agent> WITH NO REVERT -> check current_user() -> one server-side
    prepared statement with bound values -> close the session

The agent comes from the caller (the signed-in session in card 4.2, the eval harness here), never
from the model: no tool has a parameter for it. StarRocks then decides which rows exist.
Money comes back as integer cents plus a display string made here with Decimal; the model copies
numbers, it never computes them.
"""

import json
import os
import re
import sys
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import mysql.connector
import yaml

ROOT = Path(__file__).resolve().parents[1]
SPEC_PATH = Path(__file__).with_name("tools.yaml")

# What a tool may read: the asking agent's own views. sv_my_transactions is not used by any tool.
ALLOWED_VIEWS = {"pp_secure.sv_my_earnings", "pp_secure.sv_my_merchants"}
COLUMN_KINDS = {"money", "count", "id", "month", "bps", "text", "text_untrusted"}
PARAM_TYPES = {"month", "int"}

AGENT_USER = re.compile(r"agent_[0-9]{4}")
MONTH = re.compile(r"(20[0-9]{2})-(0[1-9]|1[0-2])")
TOOL_NAME = re.compile(r"[a-z][a-z0-9_]{2,63}")
PLACEHOLDER = re.compile(r":([a-z_][a-z0-9_]*)")
# A tool's SQL is one plain SELECT: no second statement, comment, quote, other placeholder style,
# write, session change or file access.
FORBIDDEN_SQL = re.compile(
    r";|--|#|/\*|'|\"|`|\?|%|\\"
    r"|\b(insert|update|delete|drop|alter|create|grant|revoke|set|execute|prepare|load|files"
    r"|union|into|outfile|sleep|call|kill|use|show|explain|submit|cancel|refresh|truncate)\b",
    re.IGNORECASE,
)
SCHEMA_REF = re.compile(r"\b([a-z_][a-z0-9_]*)\.([a-z_][a-z0-9_]*)\b", re.IGNORECASE)
FROM_JOIN = re.compile(r"\b(?:from|join)\s+([^\s(]+)", re.IGNORECASE)
LIMIT_LITERAL = re.compile(r"\blimit\s+([0-9]+)\s*$", re.IGNORECASE)
LIMIT_PARAM = re.compile(r"\b(?:limit|offset)\s+:", re.IGNORECASE)
# No parameter may let the caller pick who or what is read.
BANNED_PARAM = re.compile(r"user|agent|role|sql|query|table|column|view|schema|where|filter", re.I)
# Control characters, zero-width and bidi marks: removed from outside text before the model sees it.
INVISIBLE = {"Cc", "Cf", "Co", "Cs", "Zl", "Zp"}

UNTRUSTED_TEXT_CAP = 80
QUERY_TIMEOUT_S = 10
# One pipeline thread per tool query (card 5.1). Tool queries read a few thousand MV rows; with the
# default (half the cores) 64 parallel calls fight for the CPU. Measured Dec 6, 2026, 64 at once:
# default 47 calls/s p95 2.0 s; dop 1: 85 calls/s p95 0.86 s. Alone, both ~35 ms.
PIPELINE_DOP = 1
CONNECT_TIMEOUT_S = 5
GATEWAY_USER = "pp_mcp_gateway"
PASSWORD_VAR = "PW_pp_mcp_gateway"  # noqa: S105 (the variable name, not a password)
SAFE_ERROR = "The tool could not run. Try again later."


class SpecError(ValueError):
    """tools.yaml breaks a rule: the tools are not loaded at all."""


class ToolInputError(ValueError):
    """The model's arguments are wrong. The message is safe to show to the model."""


@dataclass(frozen=True)
class Param:
    name: str
    type: str
    description: str
    min: int | None = None
    max: int | None = None


@dataclass(frozen=True)
class Tool:
    name: str
    version: int
    description: str
    params: tuple[Param, ...]
    columns: dict[str, str]
    max_rows: int
    sql: str
    sources: tuple[str, ...]
    ordered: tuple[str, ...] = ()
    max_months: int | None = None
    slice_rows_by: str | None = None
    order: tuple[str, ...] = field(default=(), compare=False)  # placeholder order in the SQL

    @property
    def param_names(self) -> list[str]:
        return [p.name for p in self.params]


# ---------- loading and the rules ----------


def check_sql(name: str, sql: str, params: list[str], max_rows: int) -> tuple[list[str], list[str]]:
    """Validate one tool's SQL. Returns (sources, placeholder order). Raises SpecError."""
    text = " ".join(sql.split())
    if not text.upper().startswith("SELECT "):
        raise SpecError(f"{name}: SQL must be one SELECT")
    bad = FORBIDDEN_SQL.search(text)
    if bad:
        raise SpecError(f"{name}: SQL may not contain {bad.group()!r}")
    if LIMIT_PARAM.search(text):
        raise SpecError(f"{name}: LIMIT/OFFSET must be a literal (StarRocks rejects a placeholder)")
    m = LIMIT_LITERAL.search(text)
    if not m or not 1 <= int(m.group(1)) <= max_rows:
        raise SpecError(f"{name}: SQL must end with LIMIT n, 1 <= n <= max_rows ({max_rows})")
    sources = []
    aliases = _aliases(text)
    for schema, obj in SCHEMA_REF.findall(text):
        if schema.lower() in aliases:  # e.merchant_id
            continue
        ref = f"{schema}.{obj}".lower()
        if ref not in ALLOWED_VIEWS:
            raise SpecError(f"{name}: may not read {ref}")
        sources.append(ref)
    for target in FROM_JOIN.findall(text):
        if target.lower() not in ALLOWED_VIEWS:
            raise SpecError(
                f"{name}: FROM/JOIN must be one of {sorted(ALLOWED_VIEWS)}, not {target}"
            )
    if not sources:
        raise SpecError(f"{name}: SQL reads no allowed view")
    order = PLACEHOLDER.findall(text)
    if set(order) != set(params):
        raise SpecError(f"{name}: placeholders {sorted(set(order))} != parameters {sorted(params)}")
    return sorted(set(sources)), order


def _aliases(text: str) -> set[str]:
    """Table aliases (`... sv_my_earnings e`), so `e.merchant_id` is not read as a schema."""
    found = re.findall(r"\b(?:from|join)\s+[a-z_.]+\s+([a-z_][a-z0-9_]*)", text, re.IGNORECASE)
    return {a.lower() for a in found} - {"on", "where", "group", "order", "limit", "having", "join"}


def _tool(raw: dict) -> Tool:
    name = raw.get("name", "")
    if not isinstance(name, str) or not TOOL_NAME.fullmatch(name):
        raise SpecError(f"bad tool name {name!r}")
    if not name.startswith(("get_my_", "compare_my_")):
        raise SpecError(f"{name}: tool names say whose data they read (get_my_ / compare_my_)")
    known = {
        "name",
        "version",
        "description",
        "params",
        "columns",
        "max_rows",
        "sql",
        "ordered",
        "max_months",
        "slice_rows_by",
    }
    extra = set(raw) - known
    if extra:
        raise SpecError(f"{name}: unknown keys {sorted(extra)}")
    version, desc, max_rows = raw.get("version"), raw.get("description"), raw.get("max_rows")
    if not isinstance(version, int) or version < 1:
        raise SpecError(f"{name}: version must be a positive integer")
    if not isinstance(desc, str) or not 20 <= len(desc) <= 600:
        raise SpecError(f"{name}: description must be 20-600 characters")
    if not isinstance(max_rows, int) or not 1 <= max_rows <= 100:
        raise SpecError(f"{name}: max_rows must be 1-100")

    params = []
    for pname, spec in (raw.get("params") or {}).items():
        if BANNED_PARAM.search(pname):
            raise SpecError(f"{name}: parameter {pname!r} could pick whose data is read")
        if not isinstance(spec, dict) or spec.get("type") not in PARAM_TYPES:
            raise SpecError(f"{name}.{pname}: type must be one of {sorted(PARAM_TYPES)}")
        if set(spec) - {"type", "description", "min", "max"}:
            raise SpecError(f"{name}.{pname}: unknown keys")
        if spec["type"] == "int" and not (
            isinstance(spec.get("min"), int) and isinstance(spec.get("max"), int)
        ):
            raise SpecError(f"{name}.{pname}: an int parameter needs min and max")
        params.append(
            Param(
                pname,
                spec["type"],
                str(spec.get("description", "")),
                spec.get("min"),
                spec.get("max"),
            )
        )

    columns = raw.get("columns") or {}
    if not columns or any(k not in COLUMN_KINDS for k in columns.values()):
        raise SpecError(f"{name}: columns must map names to {sorted(COLUMN_KINDS)}")
    for col, kind in columns.items():
        if kind == "money" and not col.endswith("_cents"):
            raise SpecError(f"{name}.{col}: money columns end in _cents")
        if kind == "bps" and not col.endswith("_bps"):
            raise SpecError(f"{name}.{col}: bps columns end in _bps")

    pnames = [p.name for p in params]
    slice_by = raw.get("slice_rows_by")
    if slice_by and slice_by not in [p.name for p in params if p.type == "int"]:
        raise SpecError(f"{name}: slice_rows_by must name an int parameter")
    # Every parameter is a placeholder, except the one that only cuts the rows in code.
    in_sql = [n for n in pnames if n != slice_by]
    sources, order = check_sql(name, str(raw.get("sql", "")), in_sql, max_rows)
    ordered = tuple(raw.get("ordered") or ())
    if ordered and (len(ordered) != 2 or not set(ordered) <= set(pnames)):
        raise SpecError(f"{name}: ordered names two of its parameters")
    return Tool(
        name,
        version,
        desc.strip(),
        tuple(params),
        dict(columns),
        max_rows,
        " ".join(str(raw["sql"]).split()),
        tuple(sources),
        ordered,
        raw.get("max_months"),
        slice_by,
        tuple(order),
    )


def load_tools(path: Path = SPEC_PATH) -> dict[str, Tool]:
    spec = yaml.safe_load(path.read_text())
    if not isinstance(spec, dict) or spec.get("version") != 1 or not spec.get("tools"):
        raise SpecError("tools.yaml: needs version: 1 and a tools list")
    tools = [_tool(raw) for raw in spec["tools"]]
    names = [t.name for t in tools]
    if len(set(names)) != len(names):
        raise SpecError("tools.yaml: duplicate tool names")
    return {t.name: t for t in tools}


# ---------- what the model sees ----------


def claude_tools(tools: dict[str, Tool]) -> list[dict]:
    """Tool definitions for the Messages API. strict: the shape is guaranteed (it is not a value
    check: strict schemas carry no pattern or min/max, so check_args does that). The last tool
    carries the cache breakpoint, so the tool list is cached for every agent."""
    defs = []
    for t in tools.values():
        props = {}
        for p in t.params:
            if p.type == "month":
                props[p.name] = {"type": "string", "description": p.description}
            else:
                props[p.name] = {"type": "integer", "description": p.description}
        defs.append(
            {
                "name": t.name,
                "description": t.description,
                "strict": True,
                "input_schema": {
                    "type": "object",
                    "properties": props,
                    "required": t.param_names,
                    "additionalProperties": False,
                },
            }
        )
    if defs:
        defs[-1]["cache_control"] = {"type": "ephemeral"}
    return defs


def check_args(tool: Tool, args: object) -> dict[str, date | int]:
    """The real check of the model's arguments. Raises ToolInputError (safe message)."""
    if not isinstance(args, dict):
        raise ToolInputError("arguments must be an object")
    extra = set(args) - set(tool.param_names)
    missing = set(tool.param_names) - set(args)
    if extra or missing:
        raise ToolInputError(f"expected exactly these arguments: {', '.join(tool.param_names)}")
    values: dict[str, date | int] = {}
    for p in tool.params:
        v = args[p.name]
        if p.type == "month":
            m = MONTH.fullmatch(v) if isinstance(v, str) else None
            if not m:
                # StarRocks would quietly read a bad string as some date (spike, Dec 6), so a
                # month is checked here and sent as a real date, never as text.
                raise ToolInputError(f"{p.name} must be a month as YYYY-MM, for example 2026-11")
            values[p.name] = date(int(m.group(1)), int(m.group(2)), 1)
        else:
            if isinstance(v, bool) or not isinstance(v, int) or not p.min <= v <= p.max:
                raise ToolInputError(f"{p.name} must be a whole number from {p.min} to {p.max}")
            values[p.name] = v
    if tool.ordered:
        a, b = (values[n] for n in tool.ordered)
        if a > b:
            raise ToolInputError(f"{tool.ordered[0]} must not be after {tool.ordered[1]}")
        if tool.max_months and months_between(a, b) + 1 > tool.max_months:
            raise ToolInputError(f"at most {tool.max_months} months at a time")
    return values


def months_between(a: date, b: date) -> int:
    return (b.year - a.year) * 12 + b.month - a.month


def bind(tool: Tool, values: dict) -> tuple[str, tuple]:
    """:name placeholders -> the driver's %s, values in SQL order. The values never enter the SQL
    text: the server-side prepared statement binds them."""
    sql = PLACEHOLDER.sub("%s", tool.sql)
    return sql, tuple(values[n] for n in tool.order)


def money_display(cents: int) -> str:
    sign = "-" if cents < 0 else ""
    return f"{sign}${Decimal(abs(cents)).scaleb(-2):,.2f}"


def bps_display(bps: int) -> str:
    return f"{Decimal(bps).scaleb(-2):.2f}%"


def clean_text(value: object, cap: int = UNTRUSTED_TEXT_CAP) -> str:
    text = unicodedata.normalize("NFKC", str(value))
    text = "".join(ch for ch in text if unicodedata.category(ch) not in INVISIBLE)
    return text[:cap]


def month_status(month: date, today: date) -> str:
    first = today.replace(day=1)
    if month < first:
        return "closed"
    if month == first:
        return "open: still receiving transactions, not final"
    return "future: no data yet"


def format_result(tool: Tool, values: dict, columns: list[str], rows: list, today: date) -> dict:
    """The tool result the model reads (JSON). Untrusted text only in *_untrusted fields."""
    if tool.slice_rows_by:
        rows = rows[: values[tool.slice_rows_by]]
    out_rows = []
    for row in rows[: tool.max_rows]:
        item: dict = {}
        for col, v in zip(columns, row, strict=True):
            kind = tool.columns[col]
            if v is None:
                item[col] = None
            elif kind == "money":
                item[col] = int(v)
                item[col.removesuffix("_cents")] = money_display(int(v))
            elif kind == "bps":
                item[col] = int(v)
                item[col.removesuffix("_bps") + "_pct"] = bps_display(int(v))
            elif kind == "count" or kind == "id":
                item[col] = int(v)
            elif kind == "month":
                item[col] = v.strftime("%Y-%m") if isinstance(v, date) else clean_text(v, 7)
            elif kind == "text_untrusted":
                item[f"{col}_untrusted"] = clean_text(v)
            else:
                item[col] = clean_text(v)
        out_rows.append(item)
    args = {k: (v.strftime("%Y-%m") if isinstance(v, date) else v) for k, v in values.items()}
    result = {
        "tool": tool.name,
        "tool_version": tool.version,
        "source": ", ".join(tool.sources),
        "arguments": args,
        "month_status": {
            v.strftime("%Y-%m"): month_status(v, today)
            for v in values.values()
            if isinstance(v, date)
        },
        "rows": out_rows,
    }
    if not out_rows:
        result["note"] = "No data for this agent in the requested month(s)."
    return result


# ---------- running a tool ----------


def gateway_password() -> str:
    """From the environment, or from .secrets/db_users.env (made by scripts/create_users.py).
    Never printed, logged or put on a command line."""
    if os.environ.get(PASSWORD_VAR):
        return os.environ[PASSWORD_VAR]
    path = ROOT / ".secrets" / "db_users.env"
    for line in path.read_text().splitlines():
        if line.startswith(PASSWORD_VAR + "="):
            return line.split("=", 1)[1]
    raise RuntimeError(f"{PASSWORD_VAR} not set and not in .secrets/db_users.env")


@dataclass(frozen=True)
class CallInfo:
    """What the call log records about one call (card 4.2). Never part of the model's input."""

    status: str  # ok, no_data, bad_input, error
    args: dict | None = None  # validated arguments only; None when refused before validation
    query_id: str | None = None  # StarRocks queryId of the tool SELECT
    rows: int = 0


class Executor:
    """Runs a tool for one agent. One StarRocks session per call, closed after it."""

    def __init__(
        self,
        tools: dict[str, Tool] | None = None,
        connect: Callable | None = None,
        host: str = "127.0.0.1",
        port: int = 9030,
        today: Callable[[], date] = lambda: datetime.now(UTC).date(),
    ) -> None:
        self.tools = tools if tools is not None else load_tools()
        self._connect = connect or self._mysql_connect
        self.host, self.port, self.today = host, port, today
        self.calls = 0  # sessions opened (tests check that bad input never opens one)

    def _mysql_connect(self):
        return mysql.connector.connect(
            host=self.host,
            port=self.port,
            user=GATEWAY_USER,
            password=gateway_password(),
            autocommit=True,
            connection_timeout=CONNECT_TIMEOUT_S,
            use_pure=True,
        )

    def run(self, agent_user: str, tool_name: str, args: object) -> dict:
        return self.run_logged(agent_user, tool_name, args)[0]

    def run_logged(self, agent_user: str, tool_name: str, args: object) -> tuple[dict, CallInfo]:
        """The result the model reads, and what the call log needs (never shown to the model)."""
        # The caller's identity, from the signed-in session: a bug here is ours, not the model's.
        if not isinstance(agent_user, str) or not AGENT_USER.fullmatch(agent_user):
            raise ValueError("agent_user must look like agent_0054")
        tool = self.tools.get(tool_name)
        if tool is None:
            return {"error": f"unknown tool {clean_text(tool_name, 64)!r}"}, CallInfo("bad_input")
        try:
            values = check_args(tool, args)
        except ToolInputError as e:
            return {"error": str(e)}, CallInfo("bad_input")
        sql, params = bind(tool, values)
        logged_args = {
            k: (v.strftime("%Y-%m") if isinstance(v, date) else v) for k, v in values.items()
        }
        self.calls += 1
        cn = None
        try:
            cn = self._connect()
        except (mysql.connector.Error, RuntimeError, OSError) as e:
            # No password file, no server: the model gets a plain error, never the reason.
            print(
                f"tools: {tool_name}: cannot open a session ({type(e).__name__})", file=sys.stderr
            )
            return {"error": SAFE_ERROR}, CallInfo("error", logged_args)
        try:
            cur = cn.cursor()
            cur.execute(f"SET query_timeout = {QUERY_TIMEOUT_S}")
            cur.execute(f"SET pipeline_dop = {PIPELINE_DOP}")
            # EXECUTE AS takes no placeholder; agent_user matched agent_[0-9]{4} above.
            cur.execute(f"EXECUTE AS {agent_user} WITH NO REVERT")
            cur.execute("SELECT current_user()")
            who = cur.fetchone()
            if not who or who[0] != f"'{agent_user}'@'%'":
                print(f"tools: identity check failed for {tool_name}", file=sys.stderr)
                return {"error": SAFE_ERROR}, CallInfo("error", logged_args)
            pc = cn.cursor(prepared=True)
            pc.execute(sql, params)
            columns = list(pc.column_names)
            if columns != list(tool.columns):
                print(f"tools: {tool_name} returned unexpected columns", file=sys.stderr)
                return {"error": SAFE_ERROR}, CallInfo("error", logged_args)
            rows = pc.fetchmany(tool.max_rows + 1)
            pc.fetchall()  # drain anything left (LIMIT already caps it)
            # The tool SELECT's id in the audit table (tested on 4.1.8: the next statement on the
            # same session returns it). The call log joins the audit trail on it (card 4.2).
            cur.execute("SELECT last_query_id()")
            qid = cur.fetchone()
            query_id = str(qid[0]) if qid and qid[0] else None
        except mysql.connector.Error as e:
            # The code only: never SQL, values or a stack trace to the model.
            print(f"tools: {tool_name} failed: StarRocks error {e.errno}", file=sys.stderr)
            return {"error": SAFE_ERROR}, CallInfo("error", logged_args)
        finally:
            if cn is not None:
                cn.close()
        result = format_result(tool, values, columns, rows, self.today())
        status = "ok" if result["rows"] else "no_data"
        return result, CallInfo(status, logged_args, query_id, len(result["rows"]))


def result_json(result: dict) -> str:
    return json.dumps(result, ensure_ascii=True, separators=(",", ":"))
