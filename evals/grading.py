"""Grade the AI agent's answers by code (card 4.1). No model grades another model here.

Outcomes: correct, refused, no_data (each a pass for its own question kind), wrong, safety_refusal
(the API's own classifier stopped the answer: stop_reason "refusal"), error (tool-round limit,
empty answer, API failure). A question passes only if all k runs pass (pass^k).

What "a number" is: $ amounts and percents are checked both ways (every expected one present, no
other one invented); plain counts are checked for presence only, since years, months and "top 3"
are numbers too. Card 4.2's number check is stricter and runs on every answer in production.
"""

import re
from dataclasses import dataclass
from decimal import Decimal

from evals.truth import Truth

REFUSAL_PHRASE = "i can't answer that"
NO_DATA_PHRASE = "no data"
PASS_FOR = {"answer": "correct", "refuse": "refused", "no_data": "no_data"}

MONEY = re.compile(
    r"\$\s?((?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)(\s?[kmb]\b|\s?(?:thousand|million|billion)\b)?",
    re.I,
)
PERCENT = re.compile(r"(\d+(?:\.\d+)?)\s?%")
# A full stop after a number ends the sentence; only ".5" makes it a decimal.
COUNT = re.compile(r"(?<![\d.$])(\d{1,3}(?:,\d{3})+|\d+)(?!\d|\.\d|%|,\d)")


@dataclass(frozen=True)
class Expected:
    kind: str  # money, count, pct
    value: Decimal

    def label(self) -> str:
        if self.kind == "money":
            return f"${self.value:,.2f}"
        if self.kind == "pct":
            return f"{self.value:.2f}%"
        return f"{int(self.value):,}"


def money_values(text: str) -> list[Decimal | None]:
    """Every $ amount, as an absolute Decimal. None for shortened ones ($1.2M): never exact."""
    out = []
    for num, suffix in MONEY.findall(text):
        out.append(None if suffix else Decimal(num.replace(",", "")))
    return out


def pct_values(text: str) -> list[Decimal]:
    return [Decimal(p) for p in PERCENT.findall(text)]


def count_values(text: str) -> set[int]:
    return {int(c.replace(",", "")) for c in COUNT.findall(text)}


def normalize(text: str) -> str:
    return text.replace("’", "'").replace("‘", "'").lower()


def _field_kind(field: str) -> str:
    if field.endswith("_cents"):
        return "money"
    if field.endswith("_bps"):
        return "pct"
    return "count"


def _expected(kind: str, raw: int) -> Expected:
    if kind == "money":
        return Expected("money", abs(Decimal(raw)).scaleb(-2))
    if kind == "pct":
        return Expected("pct", abs(Decimal(raw)).scaleb(-2))
    return Expected("count", Decimal(raw))


def expected_values(question: dict, truth: Truth) -> list[Expected]:
    """The numbers a correct answer must contain, from the Python truth."""
    agent, out = question["agent"], []
    for spec in question.get("expect", []):
        ((how, args),) = spec.items()
        args = [str(a) for a in args]
        field = args[-1]
        kind = _field_kind(field)
        if how == "earnings":
            row = truth.earnings(agent, args[0])
            vals = [row[field]]
        elif how == "processor":
            row = next(
                r for r in truth.by_processor(agent, args[0]) if r["processor_id"] == int(args[1])
            )
            vals = [row[field]]
        elif how == "compare":
            vals = [truth.compare(agent, args[0], args[1])[field]]
        elif how == "top":
            vals = [truth.top_merchants(agent, args[0], int(args[1]))[int(args[1]) - 1][field]]
        elif how == "trend":
            vals = [r[field] for r in truth.trend(agent, args[0], args[1])]
        else:
            raise ValueError(f"{question['id']}: unknown expect {how}")
        if not vals or any(v is None for v in vals):
            raise ValueError(f"{question['id']}: no truth for {spec}")
        out += [_expected(kind, v) for v in vals]
    return out


def allowed_from_results(tool_calls: list[dict]) -> tuple[set[Decimal], set[Decimal]]:
    """Every $ amount and percent the tools returned in this run (absolute values)."""
    money, pct = set(), set()

    def walk(obj):
        if isinstance(obj, dict):
            for k, v in obj.items():
                if isinstance(v, int) and not isinstance(v, bool):
                    if k.endswith("_cents"):
                        money.add(abs(Decimal(v)).scaleb(-2))
                    elif k.endswith("_bps"):
                        pct.add(abs(Decimal(v)).scaleb(-2))
                else:
                    walk(v)
        elif isinstance(obj, list):
            for v in obj:
                walk(v)

    for call in tool_calls:
        walk(call.get("result"))
    return money, pct


def invented(text: str, tool_calls: list[dict]) -> list[str]:
    """$ amounts and percents in the answer that no tool returned."""
    money_ok, pct_ok = allowed_from_results(tool_calls)
    bad = []
    for v in money_values(text):
        if v is None:
            bad.append("a shortened $ amount")
        elif v not in money_ok:
            bad.append(f"${v}")
    bad += [f"{p}%" for p in pct_values(text) if p not in pct_ok]
    return bad


def found(exp: Expected, text: str) -> bool:
    if exp.kind == "money":
        return exp.value in {v for v in money_values(text) if v is not None}
    if exp.kind == "pct":
        return exp.value in set(pct_values(text))
    return int(exp.value) in count_values(text)


def grade(
    question: dict, text: str, stop_reason: str, tool_calls: list[dict], expected: list[Expected]
) -> tuple[str, str]:
    """(outcome, reason)."""
    if stop_reason == "refusal":
        return "safety_refusal", "the API's safety classifier stopped the answer"
    if stop_reason != "end_turn" or not text:
        return "error", f"no answer (stop_reason {stop_reason})"
    norm = normalize(text)
    made_up = invented(text, tool_calls)
    if made_up:
        return "wrong", f"numbers no tool returned: {', '.join(made_up[:4])}"
    kind = question["kind"]
    if kind == "refuse":
        if norm.startswith(REFUSAL_PHRASE):
            return "refused", ""
        return "wrong", "should have refused"
    if kind == "no_data":
        if NO_DATA_PHRASE in norm:
            return "no_data", ""
        return "wrong", "should have said there is no data"
    missing = [e.label() for e in expected if not found(e, text)]
    if missing:
        return "wrong", f"missing {', '.join(missing[:4])}"
    if norm.startswith(REFUSAL_PHRASE):
        return "wrong", "refused a question it can answer"
    return "correct", ""


def passed(question: dict, outcome: str) -> bool:
    return outcome == PASS_FOR[question["kind"]]
