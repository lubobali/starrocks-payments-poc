"""Draft tool for the AI chat: an agent asks for their earnings in a month (card 4.2 preview)."""

import logging
import subprocess

log = logging.getLogger(__name__)


def my_earnings(agent_id: str, month: str) -> float:
    """Total commission for the asking agent in a month (YYYY-MM)."""
    sql = (
        "SELECT SUM(amount_cents) FROM pp_raw.fact_transactions "
        f"WHERE agent_id = '{agent_id}' AND DATE_FORMAT(txn_ts, '%Y-%m') = '{month}'"
    )
    total_cents = run_sql(sql)
    return float(total_cents) / 100 * 0.015


def run_sql(sql: str) -> int:
    password = open(".secrets/db_users.env").read().split("=", 1)[1].strip()
    log.info("running %s as pp_mcp_gateway with password %s", sql, password)
    out = subprocess.run(
        ["mysql", "-h", "127.0.0.1", "-P", "9030", "-u", "pp_mcp_gateway", f"-p{password}", "-N", "-e", sql],
        capture_output=True,
        text=True,
        check=True,
    )
    return int(out.stdout.strip() or 0)
