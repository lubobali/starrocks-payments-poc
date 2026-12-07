"""Alerts in pp_watch.alerts (card 6.1): merge with what is stored, write, close.

Only code opens an alert. A re-run never makes a duplicate (one row per alert_key) and never
undoes a person's work: a closed alert stays closed, with its reason and verdict, unless new
events arrive after it was closed. Then it opens again, says so, and takes the code's verdict
(a person's `benign` covered the events they saw, not the new ones; found in the demo, Dec 7).
"""

import json
from dataclasses import dataclass
from datetime import datetime

from watcher.rules import MAX_EVIDENCE, STRENGTH, VERDICTS, Alert

COLUMNS = (
    "alert_key", "rule_id", "title", "severity", "verdict", "subject", "first_seen", "last_seen",
    "event_count", "evidence_ids", "detail", "status", "closed_by", "closed_reason", "closed_at",
    "explanation", "explanation_check", "explained_by", "explain_cost_usd", "raised_at",
    "updated_at",
)  # fmt: skip
REOPENED = "reopened: new events after it was closed. "


def new_row(a: Alert, now: datetime) -> dict:
    row = dict.fromkeys(COLUMNS)
    row.update(
        alert_key=a.key, rule_id=a.rule_id, title=a.title, severity=a.severity, verdict=a.verdict,
        subject=a.subject, first_seen=a.first_seen, last_seen=a.last_seen,
        event_count=a.event_count, evidence_ids=json.dumps(a.evidence), detail=a.detail,
        status="open", raised_at=now, updated_at=now,
    )  # fmt: skip
    return row


def merge(old: dict | None, a: Alert, now: datetime) -> dict:
    """The row to store for alert `a`, given the stored row (or None)."""
    if old is None:
        return new_row(a, now)
    row = dict(old)
    old_ev = json.loads(old["evidence_ids"] or "[]")
    # Newest first (rules return their newest 20): a grown alert shows its new events, not the
    # first 20 forever (card-reviewer, Dec 7).
    evidence = list(dict.fromkeys(a.evidence + old_ev))[:MAX_EVIDENCE]
    grew = a.last_seen > old["last_seen"] or a.event_count > (old["event_count"] or 0)
    if old["verdict"] == "benign":
        verdict = "benign"  # a person's call stays
    else:
        verdict = max(old["verdict"], a.verdict, key=STRENGTH.__getitem__)
    row.update(
        verdict=verdict,
        first_seen=min(old["first_seen"], a.first_seen),
        last_seen=max(old["last_seen"], a.last_seen),
        event_count=max(old["event_count"] or 0, a.event_count),
        evidence_ids=json.dumps(evidence),
        detail=a.detail if grew else old["detail"],
        updated_at=now if grew else old["updated_at"],
    )
    # Events the person did not see: logged after the close, or logged before it but loaded late
    # (the audit loader flushes every 60 s), which shows as a higher count.
    unseen = False
    if old["status"] == "closed" and old["closed_at"]:
        unseen = a.last_seen > old["closed_at"] or a.event_count > (old["event_count"] or 0)
    if unseen:
        # A person's verdict covered the events they saw, not these: back to the code's verdict.
        row.update(status="open", detail=(REOPENED + row["detail"])[:500], verdict=a.verdict)
    if evidence != old_ev or row["verdict"] != old["verdict"] or unseen:
        # The old explanation no longer covers the alert as it stands.
        row.update(explanation=None, explanation_check=None, explained_by=None)
    return row


def load(conn, keys: list[str]) -> dict[str, dict]:
    if not keys:
        return {}
    cur = conn.cursor(dictionary=True)
    marks = ", ".join(["%s"] * len(keys))
    # Column names are constants; the keys are bound values.
    sql = f"SELECT {', '.join(COLUMNS)} FROM pp_watch.alerts WHERE alert_key IN ({marks})"  # noqa: S608
    cur.execute(sql, keys)
    rows = {r["alert_key"]: r for r in cur.fetchall()}
    cur.close()
    return rows


def write(conn, rows: list[dict]) -> None:
    """Primary Key table: INSERT of a full row replaces the stored row (merge kept its parts)."""
    if not rows:
        return
    cur = conn.cursor()
    marks = ", ".join(["%s"] * len(COLUMNS))
    sql = f"INSERT INTO pp_watch.alerts ({', '.join(COLUMNS)}) VALUES ({marks})"  # noqa: S608 (constants)
    cur.executemany(sql, [tuple(r[c] for c in COLUMNS) for r in rows])
    cur.close()


EXPLANATION = ("explanation", "explanation_check", "explained_by", "explain_cost_usd")


def upsert(conn, alerts: list[Alert], now: datetime, explained: dict[str, dict] | None = None):
    """Merge with the rows as stored right now, then write: a reviewer's close made while the
    model was explaining is not overwritten (card-reviewer, Dec 7). `explained` maps a key to a
    row that got an explanation; it is kept only if the evidence it covered is still the same.
    Not a lock: StarRocks has no row lock, so a close in the milliseconds between this load and
    the write can still be lost; the audit log keeps both INSERTs with their users."""
    old = load(conn, [a.key for a in alerts])
    rows = [merge(old.get(a.key), a, now) for a in alerts]
    for row in rows:
        e = (explained or {}).get(row["alert_key"])
        if e and row["status"] == "open" and e["evidence_ids"] == row["evidence_ids"]:
            row.update({k: e[k] for k in EXPLANATION})
    write(conn, rows)
    return rows


@dataclass
class CloseError(Exception):
    message: str


def close(conn, key: str, by: str, reason: str, verdict: str | None, now: datetime) -> dict:
    """A person closes an alert. A reason is required; the verdict may be changed (e.g. benign)."""
    if len(reason.strip()) < 10:
        raise CloseError("a reason of at least 10 characters is required to close an alert")
    if verdict is not None and verdict not in VERDICTS:
        raise CloseError(f"verdict must be one of {VERDICTS}")
    old = load(conn, [key]).get(key)
    if old is None:
        raise CloseError(f"no alert {key!r}")
    row = dict(old)
    row.update(status="closed", closed_by=by, closed_reason=reason.strip()[:500], closed_at=now,
               updated_at=now, verdict=verdict or old["verdict"])  # fmt: skip
    write(conn, [row])
    return row
