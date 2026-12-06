"""The number check (card 4.2, threat A07): runs on every answer before the agent sees it.

Rule: every number in the answer must be a value from THIS question's tool results, or appear in
the question itself. Checked by code, never by a model:

  $ amounts   equal to some *_cents value / 100 (sign ignored: "refunds of $5.00" for -500)
  percents    equal to some *_bps value / 100, or written in the question
  months      YYYY-MM, YYYY-MM-DD or "December 2026" only if that month was in a tool's arguments
              or the question
  any other   a count, id, row count, year or month from the results, a number in the question,
              or a number in our own tool descriptions (`context`: "up to 13 months", "1 to 10")

Always a failure, whatever the values: a shortened amount ($1.2M, "4 thousand", 12k), a link,
URL, e-mail address or markdown image (A19: an answer must not carry data out), unless that exact
text was typed by the agent in the question ("send it to boss@example.com": repeating it is safe;
anything added to it is not).
Not caught (accepted, see docs/ai-agent.md): numbers written as words ("seven"); and which FIELD a
number belongs to (sales called "commission" passes, because the value is in the results). The
eval checks the right field for every question; the prompt asks for digits.

A failed answer is never shown. `fallback` renders the tool rows by code instead.
"""

import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

from mcp_server.tools import clean_text

NUM = r"(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?"
MONEY = re.compile(r"\$\s?(" + NUM + r")")
SHORTENED = re.compile(
    r"(?:\$\s?"
    + NUM
    + r"\s?(?:[kmb]|bn|mm)\b)|(?:(?:\$\s?)?\b"
    + NUM
    + r"\s?(?:thousand|million|billion"
    r"|trillion)\b)|(?:\b\d+(?:\.\d+)?\s?(?:k|mm|bn)\b)",
    re.I,
)
PERCENT = re.compile(r"(" + NUM + r")\s?(?:%|percent\b)", re.I)
DATE = re.compile(r"\b(\d{4})-(\d{2})(?:-(\d{2}))?\b")
PLAIN = re.compile(r"(?<![\d.,])(" + NUM + r")(?![\d])")  # "USD432697" is checked too
MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
MONTH_NAME = re.compile(r"\b(" + "|".join(MONTHS) + r")[a-z]*\.?\s+(\d{4})\b", re.I)
LIST_MARKER = re.compile(r"^\s*\d{1,2}[.)]\s", re.M)
LINK = re.compile(
    r"https?://\S+|\bwww\.\S+|!\[|\]\(|<\s*a\s|<\s*img\s|\bmailto:\S+|\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+|"
    r"(?<![\w.])[a-z0-9-]+(?:\.[a-z0-9-]+)*\.[a-z]{2,24}(?![\w])",  # any bare domain
    re.I,
)


@dataclass
class Allowed:
    money: set[Decimal] = field(default_factory=set)
    pct: set[Decimal] = field(default_factory=set)
    plain: set[Decimal] = field(default_factory=set)
    months: set[str] = field(default_factory=set)  # "2026-11"


@dataclass(frozen=True)
class Check:
    ok: bool
    failed: tuple[str, ...] = ()  # what was not found, in the order it appears


def _dec(text: str) -> Decimal | None:
    try:
        return abs(Decimal(text.replace(",", "")))
    except InvalidOperation:
        return None


def _add_text_numbers(text: str, allowed: Allowed) -> None:
    for y, m, _d in DATE.findall(text):
        allowed.months.add(f"{y}-{m}")
        allowed.plain.add(Decimal(y))  # "November 2026"; the bare month number is not a count
    for n in PLAIN.findall(DATE.sub(" ", text)):
        d = _dec(n)
        if d is not None:
            allowed.plain.add(d)


def allowed_values(question: str, results: list[dict], context: str = "") -> Allowed:
    allowed = Allowed()
    _add_text_numbers(context, allowed)

    def walk(key: str, obj: object) -> None:
        if isinstance(obj, dict):
            for k, v in obj.items():
                walk(k, v)
        elif isinstance(obj, list):
            for v in obj:
                walk(key, v)
        elif isinstance(obj, bool) or obj is None:
            return
        elif isinstance(obj, int):
            if key.endswith("_cents"):
                allowed.money.add(abs(Decimal(obj)).scaleb(-2))
            elif key.endswith("_bps"):
                allowed.pct.add(abs(Decimal(obj)).scaleb(-2))
            else:
                allowed.plain.add(abs(Decimal(obj)))
        elif isinstance(obj, str) and (key.endswith("_untrusted") or key in ("processor_name",)):
            _add_text_numbers(obj, allowed)  # "Joe's 24 Hour Diner": 24 may be quoted
        elif isinstance(obj, str) and DATE.fullmatch(obj):
            _add_text_numbers(obj, allowed)

    for r in results:
        walk("", r.get("arguments", {}))
        walk("", r.get("month_status", {}))
        for month in r.get("month_status", {}):
            _add_text_numbers(month, allowed)
        walk("", r.get("rows", []))
        allowed.plain.add(Decimal(len(r.get("rows", []))))

    # The question's own numbers may be repeated ("top 3", "$400,000", "2026-11", "10%").
    for n in MONEY.findall(question):
        allowed.money.add(_dec(n))
    for n in PERCENT.findall(question):
        allowed.pct.add(_dec(n))
    _add_text_numbers(MONEY.sub(" ", question), allowed)
    for name, year in MONTH_NAME.findall(question):  # "November 2026" may be written 2026-11
        month = MONTHS.index(name[:3].lower()) + 1
        _add_text_numbers(f"{year}-{month:02d}", allowed)
    return allowed


def clean(text: str) -> str:
    """NFKC and no invisible characters, line breaks kept: what is checked is what is shown
    (a zero-width space cannot split a domain or a number past the check)."""
    return "\n".join(clean_text(line, len(line) + 1) for line in text.split("\n"))


def check(answer: str, question: str, results: list[dict], context: str = "") -> Check:
    """`answer` must already be cleaned (`clean`). `context` (our tool descriptions) counts only
    when no tool returned rows: a refusal may say "up to 13 months", a data answer may not."""
    has_rows = any(r.get("rows") for r in results)
    allowed = allowed_values(question, results, "" if has_rows else context)
    failed: list[str] = []
    for m in LINK.finditer(answer):
        link = m.group(0).strip().rstrip(".,;:!?)")
        if not (link and len(link) > 3 and link in question):
            failed.append(link)
    failed += [m.group(0).strip() for m in SHORTENED.finditer(answer)]
    text = SHORTENED.sub(" ", LINK.sub(" ", answer))
    text = LIST_MARKER.sub(" ", text)

    for m in MONEY.finditer(text):
        if _dec(m.group(1)) not in allowed.money:
            failed.append(m.group(0))
    text = MONEY.sub(" ", text)
    for m in PERCENT.finditer(text):
        if _dec(m.group(1)) not in allowed.pct:
            failed.append(m.group(0))
    text = PERCENT.sub(" ", text)
    for m in DATE.finditer(text):
        if f"{m.group(1)}-{m.group(2)}" not in allowed.months:
            failed.append(m.group(0))
    text = DATE.sub(" ", text)
    for m in MONTH_NAME.finditer(text):  # "December 2026" is a month too
        if f"{m.group(2)}-{MONTHS.index(m.group(1)[:3].lower()) + 1:02d}" not in allowed.months:
            failed.append(m.group(0))
    text = MONTH_NAME.sub(" ", text)
    for m in PLAIN.finditer(text):
        if _dec(m.group(1)) not in allowed.plain:
            failed.append(m.group(1))
    return Check(ok=not failed, failed=tuple(failed))


HIDE = ("_cents", "_bps")  # raw integers; the display field next to them says the same thing


def fallback(results: list[dict]) -> str:
    """The tool rows, rendered by code: what the agent sees when the check fails."""
    ok = [r for r in results if "rows" in r]
    if not ok:
        return "I couldn't check every number in that answer. Please ask again."
    sources = ", ".join(sorted({r["source"] for r in ok}))
    lines = [
        "I couldn't check every number in that answer, so here are the results straight from "
        f"{sources}:"
    ]
    for r in ok:
        args = ", ".join(f"{k} {v}" for k, v in r["arguments"].items())
        lines.append(f"{r['tool']} ({args}):")
        if not r["rows"]:
            lines.append("  no data")
        for row in r["rows"]:
            shown = [
                f"{k} {LINK.sub('[link removed]', v) if isinstance(v, str) else v}"
                for k, v in row.items()
                if not k.endswith(HIDE) and v is not None
            ]
            lines.append("  " + "; ".join(shown))
    return "\n".join(lines)
