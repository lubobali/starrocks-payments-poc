"""Create the database users of the role matrix (docs/security-model.md). Safe to re-run.

    uv run python scripts/create_users.py

- One user per sales agent, named by dim_agent.db_user (agent_0001 ... agent_0300), role pp_agent.
  The AI agent never shares one user: the MCP server switches to the asking agent's user.
  Their passwords are for tests and admin checks only; in production these users would sign in
  through SSO (or have no password at all, reached only through the gateway).
- finance_demo (pp_finance), finance_admin_demo (pp_finance_admin), pp_loader (pp_loader),
  pp_dba (built-in db_admin, for daily table and view work; root stays for users and grants).
- pp_mcp_gateway: the MCP server's own login. No role and no privileges of its own; only
  IMPERSONATE on each agent user, so it can run `EXECUTE AS agent_xxxx WITH NO REVERT` for the
  agent who asked and nothing else. The audit log records both names (tested on 4.1.8).
- pp_audit_loader (INSERT on the audit table, used by the AuditLoader plugin) and
  security_auditor_demo (pp_auditor: SELECT on the audit table only). Run sql/09_audit.sql first.
- pp_watcher (card 6.1): reads the audit table and the AI call log, writes pp_watch.alerts only
  (sql/16_watcher.sql).
- pp_health (card 7.1): the weekly health check; metadata, metrics and logs, no data table or view
  (sql/17_health.sql).
- pp_bi (card 9.3): Superset's login. No role and no SELECT; IMPERSONATE on every agent user and
  on the finance and dashboard-builder users, so each dashboard query runs as the person looking
  (sql/18_bi.sql). pp_bi_admin: the user behind Superset's admin login (role pp_bi_modeler).
- Random passwords go only to .secrets/db_users.env (git-ignored, mode 600) as PW_<user>=...
  A user that exists and already has a password there keeps it.
- SQL with passwords goes to the mysql client on stdin, never on a command line.
- Agent users get 10 connections and a 30 s query timeout as defaults. They are not limits: a user
  can raise both itself in 4.1.8; the ceiling is the resource group (sql/12_resource_groups.sql,
  card 1.4). Every user gets its role as the default role, because a granted role that is not
  active gives no privileges.
Run sql/08_security.sql first (roles and views).
"""

import os
import re
import secrets
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SECRETS = ROOT / ".secrets" / "db_users.env"
SR_SQL = str(ROOT / "scripts" / "sr_sql.sh")
STAFF = {
    "finance_demo": "pp_finance",
    "finance_admin_demo": "pp_finance_admin",
    "pp_loader": "pp_loader",
    "pp_dba": "db_admin",
    "pp_mcp_gateway": None,  # no role: IMPERSONATE on agent users only
    "pp_audit_loader": "pp_audit_loader",  # the AuditLoader plugin (scripts/audit_setup.sh)
    "security_auditor_demo": "pp_auditor",  # reads the audit table, nothing else
    "pp_watcher": "pp_watcher",  # the security watcher (card 6.1): reads logs, writes alerts
    "pp_health": "pp_health",  # weekly health check (card 7.1): metadata and logs, no data
    "pp_bi": None,  # Superset (card 9.3): IMPERSONATE only, reads nothing alone
    "pp_bi_admin": "pp_bi_modeler",  # Superset's admin login: builds dashboards (sql/18_bi.sql)
}
# Who Superset may run as: the people with a dashboard login (card 9.3), plus every agent.
# Never finance_admin_demo: it reads bank details, and no dashboard needs them (AI review, PR 52).
BI_TARGETS = ("finance_demo", "pp_bi_admin")
AGENT_PROPS = '"max_user_connections" = "10", "session.query_timeout" = "30"'
NAME = re.compile(r"^[a-z][a-z0-9_]{2,63}$")


def sql(query: str = "", stdin: str | None = None) -> str:
    args = [SR_SQL, "-B", "-N"] + (["-e", query] if query else [])
    return subprocess.run(args, input=stdin, capture_output=True, text=True, check=True).stdout


def read_secrets() -> dict[str, str]:
    if not SECRETS.exists():
        return {}
    pairs = (line.split("=", 1) for line in SECRETS.read_text().splitlines() if "=" in line)
    return {k.removeprefix("PW_"): v for k, v in pairs}


def write_secrets(pw: dict[str, str]) -> None:
    SECRETS.parent.mkdir(mode=0o700, exist_ok=True)
    tmp = SECRETS.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write("".join(f"PW_{u}={p}\n" for u, p in sorted(pw.items())))
    tmp.replace(SECRETS)
    SECRETS.chmod(0o600)


def main() -> int:
    agents = sql(
        "SELECT db_user FROM pennyperfect.dim_agent WHERE status = 'active' ORDER BY db_user"
    ).split()
    users = {a: "pp_agent" for a in agents} | STAFF
    bad = [u for u in users if not NAME.match(u)]
    if bad:
        print(f"refusing unsafe user names: {bad}", file=sys.stderr)
        return 1
    existing = set(re.findall(r"'([^']+)'@", sql("SHOW USERS")))
    pw = read_secrets()

    stmts, created, reset = [], 0, 0
    for user, role in users.items():
        props = f" PROPERTIES ({AGENT_PROPS})" if role == "pp_agent" else ""
        if user not in existing:
            pw[user] = secrets.token_urlsafe(24)
            stmts.append(f"CREATE USER '{user}'@'%' IDENTIFIED BY '{pw[user]}'{props};")
            created += 1
        elif user not in pw:  # exists but we lost its password: give it a new one
            pw[user] = secrets.token_urlsafe(24)
            stmts.append(f"ALTER USER '{user}'@'%' IDENTIFIED BY '{pw[user]}';")
            reset += 1
        if role:
            stmts.append(f"GRANT {role} TO USER '{user}'@'%';")
            stmts.append(f"SET DEFAULT ROLE {role} TO '{user}'@'%';")
    for agent in agents:
        stmts.append(f"GRANT IMPERSONATE ON USER '{agent}'@'%' TO USER 'pp_mcp_gateway'@'%';")
    for target in (*agents, *BI_TARGETS):
        stmts.append(f"GRANT IMPERSONATE ON USER '{target}'@'%' TO USER 'pp_bi'@'%';")
    # The one view pp_bi may read: a constant, so Superset can open pp_secure (sql/18_bi.sql).
    stmts.append("GRANT SELECT ON VIEW pp_secure.sv_bi_connect TO USER 'pp_bi'@'%';")
    write_secrets(pw)  # before the SQL runs, so a password is never set without being kept
    sql(stdin="\n".join(stmts) + "\n")
    print(f"{len(users)} users ({len(agents)} agents): {created} created, {reset} new passwords")
    print(f"passwords: {SECRETS.relative_to(ROOT)} (mode 600, git-ignored)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
