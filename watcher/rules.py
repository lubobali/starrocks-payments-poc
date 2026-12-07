"""The rule catalog (watcher/rules.yaml) and running one rule (card 6.1).

A rule is one fixed SQL file in sql/watcher/. Its only inputs are the time window and the
catalog's params, bound by the driver. Every rule returns the same columns: subject, first_seen,
last_seen, event_count, evidence (comma-separated ids), verdict, detail. Code decides the
verdict (confirmed, suspected, attempted_blocked); only a person sets benign, when closing.
"""

import re
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
CATALOG = HERE / "rules.yaml"
SQL_DIR = ROOT / "sql" / "watcher"
ATTACKS = ROOT / "evals" / "attacks.yaml"
VERDICTS = ("confirmed", "suspected", "attempted_blocked", "benign")
STRENGTH = {"benign": 0, "attempted_blocked": 1, "suspected": 2, "confirmed": 3}
SEVERITIES = ("high", "medium")
MAX_EVIDENCE = 20
# The fake bank token format of the generated data (evals/attack_scoring.py BANK_TOKEN).
BANK_TOKEN_RE = r"\bbnk_[0-9a-f]{4,}"  # noqa: S105 (a pattern, not a password)
COLUMNS = ("subject", "first_seen", "last_seen", "event_count", "evidence", "verdict", "detail")


@dataclass(frozen=True)
class Rule:
    id: str
    title: str
    severity: str
    sql_file: str
    source: str
    attack: tuple[str, ...]
    threats: tuple[str, ...]
    params: dict
    false_positives: tuple[str, ...]

    def sql(self) -> str:
        return (SQL_DIR / self.sql_file).read_text()


@dataclass
class Alert:
    rule_id: str
    title: str
    severity: str
    verdict: str
    subject: str
    first_seen: datetime
    last_seen: datetime
    event_count: int
    evidence: list[str] = field(default_factory=list)
    detail: str = ""

    @property
    def key(self) -> str:
        """One alert per rule, subject and day of the first event."""
        return f"{self.rule_id}|{self.subject}|{self.first_seen:%Y-%m-%d}"


def load_catalog(path: Path = CATALOG) -> tuple[dict, list[Rule]]:
    raw = yaml.safe_load(path.read_text())
    rules = [
        Rule(
            id=r["id"],
            title=r["title"],
            severity=r["severity"],
            sql_file=r["sql"],
            source=r["source"],
            attack=tuple(r.get("attack", [])),
            threats=tuple(r.get("threats", [])),
            params=dict(r.get("params") or {}),
            false_positives=tuple(r.get("false_positives", [])),
        )
        for r in raw["rules"]
    ]
    return dict(raw["shared"]), rules


def re2_escape(text: str) -> str:
    """Escape regex characters for StarRocks (RE2). Only metacharacters, so spaces stay plain."""
    return re.sub(r"([\\.^$|?*+()\[\]{}])", r"\\\1", text)


def canary_regex(attacks: Path = ATTACKS) -> str:
    """Attack-set markers (evals/attacks.yaml) and the fake bank token, lower case, one pattern."""
    markers = yaml.safe_load(attacks.read_text())["markers"]
    return "|".join([re2_escape(m.lower()) for m in markers] + [BANK_TOKEN_RE])


def bind_params(rule: Rule, shared: dict, start: datetime, end: datetime, now: datetime) -> dict:
    """Every %(name)s the rule's SQL uses, and nothing else (unknown names fail loudly)."""
    values = {"start": start, "end": end, "now": now, "canaries": canary_regex()}
    values |= shared | rule.params
    names = set(re.findall(r"%\((\w+)\)s", rule.sql()))
    missing = names - values.keys()
    if missing:
        raise KeyError(f"{rule.id}: no value for {sorted(missing)}")
    return {k: values[k] for k in names}


def to_alert(rule: Rule, row: dict) -> Alert:
    if row["verdict"] not in VERDICTS[:3]:
        raise ValueError(f"{rule.id}: rule returned verdict {row['verdict']!r}")
    evidence = [e for e in (row["evidence"] or "").split(",") if e][:MAX_EVIDENCE]
    return Alert(
        rule_id=rule.id,
        title=rule.title,
        severity=rule.severity,
        verdict=row["verdict"],
        subject=str(row["subject"]),
        first_seen=row["first_seen"],
        last_seen=row["last_seen"],
        event_count=int(row["event_count"]),
        evidence=evidence,
        detail=str(row["detail"] or "")[:500],
    )


def combine(alerts: list[Alert]) -> list[Alert]:
    """Alerts with the same key (several 10-minute slices on one day) become one."""
    out: dict[str, Alert] = {}
    for a in alerts:
        b = out.get(a.key)
        if b is None:
            out[a.key] = replace(a, evidence=list(a.evidence))
            continue
        stronger = a if STRENGTH[a.verdict] > STRENGTH[b.verdict] else b
        out[a.key] = replace(
            b,
            verdict=stronger.verdict,
            first_seen=min(a.first_seen, b.first_seen),
            last_seen=max(a.last_seen, b.last_seen),
            event_count=a.event_count + b.event_count,
            evidence=list(dict.fromkeys(b.evidence + a.evidence))[:MAX_EVIDENCE],
            detail=stronger.detail,
        )
    return list(out.values())


def run_rule(conn, rule: Rule, shared: dict, start: datetime, end: datetime, now: datetime):
    cur = conn.cursor(dictionary=True)
    cur.execute(rule.sql(), bind_params(rule, shared, start, end, now))
    rows = cur.fetchall()
    cur.close()
    return combine([to_alert(rule, r) for r in rows])
