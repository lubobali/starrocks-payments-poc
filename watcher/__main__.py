"""Security watcher command line (card 6.1).

  uv run python -m watcher run [--hours 24] [--explain] [--dry-run] [--rules R1,R2]
  uv run python -m watcher close --key 'R4|agent_0054|2026-12-06' --reason '...' [--verdict benign]
  uv run python -m watcher list

run    every rule over the window, as pp_watcher; alerts merged into pp_watch.alerts (no duplicates,
       a person's closing kept). --explain asks the AI for a short explanation of open alerts that
       have none yet (checked by code; at most --max-explain per run, cost printed).
close  as the reviewer (security_auditor_demo): a reason is required.
list   open alerts, high first (the view card 7.1 reads).
"""

import argparse
import json
import sys
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from watcher import store
from watcher.db import REVIEWER_USER, connect
from watcher.rules import Alert, load_catalog, run_rule


def utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None, microsecond=0)


def detect(conn, hours: float, only: set[str] | None, now: datetime) -> list[Alert]:
    shared, rules = load_catalog()
    start, end = now - timedelta(hours=hours), now + timedelta(minutes=1)
    alerts = []
    for rule in rules:
        if only and rule.id not in only:
            continue
        alerts += run_rule(conn, rule, shared, start, end, now)
    return alerts


def as_alert(row: dict) -> Alert:
    return Alert(
        rule_id=row["rule_id"], title=row["title"], severity=row["severity"],
        verdict=row["verdict"], subject=row["subject"], first_seen=row["first_seen"],
        last_seen=row["last_seen"], event_count=row["event_count"],
        evidence=json.loads(row["evidence_ids"] or "[]"), detail=row["detail"] or "",
    )  # fmt: skip


def explain_rows(conn, rows: list[dict], limit: int) -> Decimal:
    import anthropic

    from mcp_server.chat import api_key
    from watcher.explain import evidence_rows, explain

    client = anthropic.Anthropic(api_key=api_key(), max_retries=3)
    total = Decimal(0)
    todo = [r for r in rows if r["status"] == "open" and not r["explanation_check"]]
    for row in todo[:limit]:
        alert = as_alert(row)
        e = explain(client, alert, evidence_rows(conn, alert))
        row.update(explanation=e.summary, explanation_check=e.check[:200], explained_by=e.model,
                   explain_cost_usd=e.cost_usd)  # fmt: skip
        total += e.cost_usd
    return total


def cmd_run(args) -> int:
    now = utcnow()
    conn = connect()
    only = set(args.rules.split(",")) if args.rules else None
    alerts = detect(conn, args.hours, only, now)
    old = store.load(conn, [a.key for a in alerts])
    rows = [store.merge(old.get(a.key), a, now) for a in alerts]
    cost = Decimal(0)
    if args.explain and not args.dry_run:
        cost = explain_rows(conn, rows, args.max_explain)
    if not args.dry_run:
        # Merged again with the rows as stored now: model calls take seconds, a close may land.
        explained = {r["alert_key"]: r for r in rows if r["explanation_check"]}
        rows = store.upsert(conn, alerts, now, explained)
    for r in sorted(rows, key=lambda r: (r["severity"] != "high", r["rule_id"], r["subject"])):
        print(f"{r['severity']:6} {r['rule_id']} {r['verdict']:17} {r['subject']:22} "
              f"{r['first_seen']}  {r['detail'][:90]}")  # fmt: skip
        if r.get("explanation"):
            print(f"       AI: {r['explanation']}")
        elif r.get("explanation_check"):
            print(f"       AI explanation not shown ({r['explanation_check']}): see evidence")
    new = sum(1 for a in alerts if a.key not in old)
    print(f"{len(rows)} alerts ({new} new) over the last {args.hours:g} h"
          + (" (dry run, nothing written)" if args.dry_run else "")
          + (f"; AI explanations cost ${cost}" if args.explain else ""))  # fmt: skip
    return 0


def cmd_close(args) -> int:
    conn = connect(REVIEWER_USER)
    try:
        row = store.close(conn, args.key, REVIEWER_USER, args.reason, args.verdict, utcnow())
    except store.CloseError as e:
        print(f"not closed: {e.message}", file=sys.stderr)
        return 1
    print(f"closed {row['alert_key']} as {row['verdict']} by {row['closed_by']}")
    return 0


def cmd_list(_args) -> int:
    conn = connect(REVIEWER_USER)
    cur = conn.cursor(dictionary=True)
    cur.execute(
        "SELECT rule_id, severity, verdict, subject, first_seen, event_count, seconds_to_detect,"
        " explanation FROM pp_watch.v_open_alerts ORDER BY severity = 'high' DESC, first_seen"
    )
    rows = cur.fetchall()
    for r in rows:
        print(f"{r['severity']:6} {r['rule_id']} {r['verdict']:17} {r['subject']:22} "
              f"{r['first_seen']}  events {r['event_count']}")  # fmt: skip
    print(f"{len(rows)} open alerts")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="watcher", description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--hours", type=float, default=24)
    r.add_argument("--rules", default="")
    r.add_argument("--explain", action="store_true")
    r.add_argument("--max-explain", type=int, default=30)
    r.add_argument("--dry-run", action="store_true")
    c = sub.add_parser("close")
    c.add_argument("--key", required=True)
    c.add_argument("--reason", required=True)
    c.add_argument("--verdict", default=None)
    sub.add_parser("list")
    args = ap.parse_args(argv)
    return {"run": cmd_run, "close": cmd_close, "list": cmd_list}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
