#!/usr/bin/env python3
"""Secrets for Superset (card 9.3). Safe to re-run: existing values are kept. Prints no secret.

    make bi-up        (runs this first)

Writes two files in .secrets/ (git-ignored, mode 600):
  .secrets/superset.env         read by the container (compose env_file): SUPERSET_SECRET_KEY,
                                SUPERSET_ADMIN_PASSWORD, SCARF_ANALYTICS=False
  .secrets/superset_logins.env  the dashboard logins for the owner to read, USERNAME=password:
                                PP_BI_ADMIN, FINANCE_DEMO, AGENT_0054 (Sofia), AGENT_0121 (Zoe)
The StarRocks password of pp_bi stays in .secrets/db_users.env (scripts/create_users.py);
scripts/superset_setup.py reads it from there and sends it to Superset's API, which stores it
encrypted with SUPERSET_SECRET_KEY.
"""

import os
import secrets
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SECRETS = ROOT / ".secrets"
ENV = SECRETS / "superset.env"
LOGINS = SECRETS / "superset_logins.env"
# Superset username = StarRocks user (impersonation). Sofia and Zoe are the demo pair (card 4.2).
LOGIN_USERS = ("pp_bi_admin", "finance_demo", "agent_0054", "agent_0121")


def read(path: Path) -> dict[str, str]:
    if not path.exists():
        return {}
    lines = (x for x in path.read_text().splitlines() if "=" in x and not x.startswith("#"))
    return dict(x.split("=", 1) for x in lines)


def write_private(path: Path, values: dict[str, str], header: str) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(header + "".join(f"{k}={v}\n" for k, v in values.items()))
    path.chmod(0o600)


def main() -> int:
    SECRETS.mkdir(mode=0o700, exist_ok=True)
    logins = read(LOGINS)
    for user in LOGIN_USERS:
        logins.setdefault(user.upper(), secrets.token_urlsafe(18))
    env = read(ENV)
    env.setdefault("SUPERSET_SECRET_KEY", secrets.token_urlsafe(48))
    env["SUPERSET_ADMIN_PASSWORD"] = logins["PP_BI_ADMIN"]
    env["SCARF_ANALYTICS"] = "False"  # no telemetry pixel (Superset docker-compose docs)
    write_private(LOGINS, logins, "# Superset logins (card 9.3). Do not share or commit.\n")
    write_private(ENV, env, "# Superset container secrets (card 9.3). Do not share or commit.\n")
    print(f"Superset secrets in .secrets/ ({len(logins)} logins; nothing printed)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
