"""Audit trail tests (card 3.2). Exit 1 on any failure. Takes up to ~2 minutes (AuditLoader sends
events in batches every 60 s).

    uv run python scripts/test_audit.py

Makes a few events, then checks that each one is in the audit log file (FE, fe-log volume) and in
the audit table (starrocks_audit_db__.starrocks_audit_tbl__, loaded by AuditLoader):
1. a wrong-password login as an agent -> connection, state ERR
2. an agent reading a table it has no grant on -> query, state ERR, with the user
3. the MCP gateway acting for an agent -> user = pp_mcp_gateway, authorizedUser = the agent
4. a new user created, password changed -> the password is in neither the file nor the table
"""

import os
import secrets
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_row_access as t  # noqa: E402  (same login helpers)

AGENT = "agent_0054"
AUDIT = "starrocks_audit_db__.starrocks_audit_tbl__"
LOG = "/data/deploy/starrocks/fe/log/fe.audit.log"


def file_has(text: str) -> bool:
    p = subprocess.run([t.DOCKER, "exec", t.CONTAINER, "grep", "-c", "-F", text, LOG],
                       capture_output=True, text=True)  # fmt: skip
    return p.returncode == 0 and int(p.stdout.strip() or 0) > 0


def main() -> int:
    t.load_passwords()
    tag = secrets.token_hex(6)
    since = t.val("root", "SELECT date_sub(now(), INTERVAL 5 SECOND)")

    # 1. wrong password (sent by variable name, like every password)
    subprocess.run(
        [t.DOCKER, "exec", "-e", "MYSQL_PWD", t.CONTAINER, "mysql", "-h", "127.0.0.1", "-P", "9030",
         "-u", AGENT, "-e", "SELECT 1"],
        capture_output=True, env={**os.environ, "MYSQL_PWD": "wrong-" + tag},
    )  # fmt: skip
    # 2. denied read
    t.run(
        AGENT,
        f"SELECT count(*) FROM pennyperfect.fact_transactions WHERE txn_id = 0 OR '{tag}' = ''",
    )
    # 3. the gateway acting for the agent
    ok, out = t.run("pp_mcp_gateway", f"EXECUTE AS {AGENT} WITH NO REVERT; SELECT 'gw-{tag}'")
    # 4. a password that must not be logged
    pw = secrets.token_hex(16)
    t.run("root", f"CREATE USER 'audit_pw_test'@'%' IDENTIFIED BY '{pw}'")
    t.run("root", f"ALTER USER 'audit_pw_test'@'%' IDENTIFIED BY '{pw}x'")
    t.run("root", "DROP USER 'audit_pw_test'@'%'")

    checks = {
        "failed login": f"queryType = 'connection' AND state = 'ERR' AND user = '{AGENT}'",
        "denied read": f"queryType = 'query' AND state = 'ERR' AND user = '{AGENT}' "
                       f"AND stmt LIKE '%{tag}%'",
        "gateway for agent": f"user = 'pp_mcp_gateway' AND authorizedUser = '''{AGENT}''@''%''' "
                             f"AND stmt LIKE '%gw-{tag}%'",
    }  # fmt: skip
    found: dict[str, bool] = {}
    t0 = time.time()
    while time.time() - t0 < 150 and len(found) < len(checks):
        for label, cond in checks.items():
            if label not in found:
                n = t.val(
                    "root", f"SELECT count(*) FROM {AUDIT} WHERE timestamp >= '{since}' AND {cond}"
                )
                if int(n) > 0:
                    found[label] = True
        if len(found) < len(checks):
            time.sleep(10)
    for label in checks:
        t.check(label in found, f"audit table has the {label}", f"after {time.time() - t0:.0f} s")
    t.check(file_has(f"gw-{tag}") and file_has(tag), "audit log file has the same events")
    t.check(not file_has(pw), "password not in the audit log file")
    n = t.val("root", f"SELECT count(*) FROM {AUDIT} WHERE stmt LIKE '%{pw}%'")
    t.check(n == "0", "password not in the audit table")
    vol = subprocess.run([t.DOCKER, "inspect", t.CONTAINER, "-f",
                          "{{range .Mounts}}{{.Name}}={{.Destination}} {{end}}"],
                         capture_output=True, text=True).stdout  # fmt: skip
    t.check("fe-log=/data/deploy/starrocks/fe/log" in vol, "audit log folder is a named volume")
    t.check(
        "fe-plugins=/data/deploy/starrocks/fe/plugins" in vol, "plugin folder is a named volume"
    )
    failed = [label for ok, label in t.results if not ok]
    print(f"\n{len(t.results) - len(failed)} passed, {len(failed)} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
