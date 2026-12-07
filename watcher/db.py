"""StarRocks connections for the watcher. Passwords come from the environment or from
.secrets/db_users.env (made by scripts/create_users.py); never printed or put on a command line."""

import os
from pathlib import Path

import mysql.connector

ROOT = Path(__file__).resolve().parents[1]
WATCHER_USER = "pp_watcher"  # reads the audit table and the AI logs, writes pp_watch.alerts only
REVIEWER_USER = "security_auditor_demo"  # a person who reviews and closes alerts (pp_auditor)


def password(user: str) -> str:
    var = f"PW_{user}"
    if os.environ.get(var):
        return os.environ[var]
    for line in (ROOT / ".secrets" / "db_users.env").read_text().splitlines():
        if line.startswith(var + "="):
            return line.split("=", 1)[1]
    raise RuntimeError(f"{var} not set and not in .secrets/db_users.env")


def connect(user: str = WATCHER_USER, host: str = "127.0.0.1", port: int = 9030):
    return mysql.connector.connect(
        host=host,
        port=port,
        user=user,
        password=password(user),
        autocommit=True,
        connection_timeout=10,
        use_pure=True,
    )
