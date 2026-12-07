#!/usr/bin/env python3
"""Logins for the web chat (card 9.4): a few demo sales agents, each mapped to one StarRocks agent.

    make web-logins              (once; again with ARGS=--rotate for new passwords)

Writes two files in .secrets/ (git-ignored, mode 600), and prints no password:
  .secrets/web_logins.env   USERNAME=password lines, for the owner to read and log in with
  .secrets/web_users.json   what the web app reads: agent, display name, scrypt salt and hash
The display names come from dim_agent (fictional data), read as root through scripts/sr_sql.sh.
"""

import argparse
import json
import os
import secrets
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from web.auth import hash_password  # noqa: E402

SECRETS = ROOT / ".secrets"
LOGINS = SECRETS / "web_logins.env"
USERS = SECRETS / "web_users.json"
SR_SQL = str(ROOT / "scripts" / "sr_sql.sh")
# username -> the StarRocks agent the login acts for. Sofia and Zoe are the demo pair (card 4.2).
DEMO = {
    "sofia": "agent_0054",
    "zoe": "agent_0121",
    "agent_0241": "agent_0241",
    "agent_0098": "agent_0098",
    "agent_0099": "agent_0099",
}


def agent_names() -> dict[str, str]:
    users = ", ".join(f"'{a}'" for a in DEMO.values())
    p = subprocess.run(  # noqa: S603 (our script; fixed SQL, no user input)
        [SR_SQL, "-B", "-N", "-e",
         f"SELECT db_user, agent_name FROM pennyperfect.dim_agent WHERE db_user IN ({users})"],
        capture_output=True, text=True, check=True,
    )  # fmt: skip
    return dict(line.split("\t", 1) for line in p.stdout.splitlines() if "\t" in line)


def write_private(path: Path, text: str) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(text)
    path.chmod(0o600)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--rotate", action="store_true", help="new passwords even if logins exist")
    args = ap.parse_args()
    if USERS.exists() and LOGINS.exists() and not args.rotate:
        print(f"logins already exist ({len(json.loads(USERS.read_text()))} users); "
              "ARGS=--rotate for new passwords")  # fmt: skip
        return 0
    names = agent_names()
    missing = sorted(set(DEMO.values()) - set(names))
    if missing:
        print(f"agents not found in dim_agent: {missing}", file=sys.stderr)
        return 1
    SECRETS.mkdir(mode=0o700, exist_ok=True)
    plain, users = [], {}
    for username, agent in DEMO.items():
        password = secrets.token_urlsafe(18)
        plain.append(f"{username.upper()}={password}")
        users[username] = {"agent": agent, "name": names[agent], **hash_password(password)}
    write_private(LOGINS, "# Web chat logins (card 9.4). Do not share or commit.\n"
                          + "\n".join(plain) + "\n")  # fmt: skip
    write_private(USERS, json.dumps(users, indent=1) + "\n")
    print(f"{len(users)} web logins written to .secrets/ (passwords are in "
          f"{LOGINS.relative_to(ROOT)}; nothing printed)")  # fmt: skip
    return 0


if __name__ == "__main__":
    sys.exit(main())
