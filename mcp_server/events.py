"""The AI call log's writer (card 4.2): one event per tool call and one per answer.

Events go to Redpanda and reach the pp_ai tables by Routine Load
(sql/14_ai_tool_calls_routine_load.sql, sql/15_ai_answers_routine_load.sql).
Rule: no log, no answer. `send` returns only after the broker confirmed the event (acks=all,
idempotent producer); otherwise it raises EventLogError and the caller shows nothing.
Measured on the local stack (Dec 6, 2026): p50 0.4 ms, p95 1.7 ms per confirmed event.

What is logged: validated arguments only. A refused call logs a SHA-256 of what was sent, never
its text, so attacker text cannot be planted in the log for the watcher AI to read later (A21).
The event keys are the column names of sql/13_ai_log.sql (tests/test_events.py checks it).
"""

import hashlib
import json
import os
import threading
from datetime import UTC, datetime

from mcp_server.tools import clean_text

TOOL_CALLS_TOPIC = "pp.ai_tool_calls"
ANSWERS_TOPIC = "pp.ai_answers"
BOOTSTRAP_VAR = "PP_KAFKA_BOOTSTRAP"
DEFAULT_BOOTSTRAP = "127.0.0.1:19092"
SEND_TIMEOUT_S = 5.0

TOOL_CALL_FIELDS = (
    "call_id",
    "call_ts",
    "question_id",
    "person_db_user",
    "ai_agent_name",
    "ai_agent_version",
    "model",
    "channel",
    "server_version",
    "tool_name",
    "tool_version",
    "tool_args",
    "raw_args_sha256",
    "status",
    "query_id",
    "result_rows",
    "result_sha256",
    "latency_ms",
)
ANSWER_FIELDS = (
    "question_id",
    "answer_ts",
    "person_db_user",
    "ai_agent_name",
    "ai_agent_version",
    "model",
    "effort",
    "prompt_version",
    "channel",
    "question_text",
    "answer_text",
    "outcome",
    "number_check",
    "failed_numbers",
    "stop_reason",
    "tool_calls",
    "input_tokens",
    "output_tokens",
    "cache_read_tokens",
    "cache_write_tokens",
    "cost_usd",
    "latency_ms",
)
# Column sizes in sql/13_ai_log.sql, in BYTES: StarRocks VARCHAR(n) counts UTF-8 bytes, not
# characters. Text is cut to fit (on a character boundary), never rejected: with strict_mode and
# max_error_number 0, one oversized value would pause the load job.
CAPS = {
    "question_text": 1000,
    "answer_text": 4000,
    "failed_numbers": 512,
    "tool_args": 512,
    "ai_agent_name": 64,
    "ai_agent_version": 32,
    "model": 64,
    "channel": 16,
}


class EventLogError(RuntimeError):
    """The event was not confirmed by the broker: nothing may be shown."""


def now_ts() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S.%f")


def sha256_json(value: object) -> str:
    raw = json.dumps(value, sort_keys=True, ensure_ascii=True, default=str, separators=(",", ":"))
    return hashlib.sha256(raw.encode()).hexdigest()


def fit_bytes(text: str, max_bytes: int) -> str:
    """The longest prefix of `text` whose UTF-8 encoding fits in `max_bytes`."""
    raw = text.encode("utf-8")
    if len(raw) <= max_bytes:
        return text
    return raw[:max_bytes].decode("utf-8", errors="ignore")


def _event(fields: tuple[str, ...], values: dict) -> dict:
    extra = set(values) - set(fields)
    if extra:
        raise ValueError(f"unknown log fields: {sorted(extra)}")
    out = {}
    for f in fields:
        v = values.get(f)
        if isinstance(v, str) and f in CAPS:
            # Invisible and control characters go (clean_text), line breaks stay.
            v = "\n".join(clean_text(line, CAPS[f]) for line in v.split("\n"))
            v = fit_bytes(v, CAPS[f])
        out[f] = v
    return out


def tool_call_event(**values) -> dict:
    return _event(TOOL_CALL_FIELDS, values)


def answer_event(**values) -> dict:
    return _event(ANSWER_FIELDS, values)


class MemoryEventLog:
    """For tests: keeps the events; `fail=True` behaves like a broker that never confirms."""

    def __init__(self, fail: bool = False) -> None:
        self.events: list[tuple[str, dict]] = []
        self.fail = fail
        self._lock = threading.Lock()

    def send(self, topic: str, key: str, event: dict) -> None:
        if self.fail:
            raise EventLogError("broker did not confirm")
        with self._lock:
            self.events.append((topic, event))

    def of(self, topic: str) -> list[dict]:
        return [e for t, e in self.events if t == topic]


class KafkaEventLog:
    """Redpanda producer. Thread-safe; one per process."""

    def __init__(self, bootstrap: str | None = None, timeout_s: float = SEND_TIMEOUT_S) -> None:
        from confluent_kafka import Producer

        self.timeout_s = timeout_s
        self._producer = Producer(
            {
                "bootstrap.servers": bootstrap or os.environ.get(BOOTSTRAP_VAR, DEFAULT_BOOTSTRAP),
                "acks": "all",
                "enable.idempotence": True,
                "linger.ms": 0,
                "message.timeout.ms": int(timeout_s * 1000),
            }
        )

    def send(self, topic: str, key: str, event: dict) -> None:
        outcome: dict = {}

        def delivered(err, _msg) -> None:
            outcome["err"] = err

        try:
            self._producer.produce(
                topic,
                key=key.encode(),
                value=json.dumps(event, ensure_ascii=True, separators=(",", ":")).encode(),
                on_delivery=delivered,
            )
        except (BufferError, ValueError) as e:
            raise EventLogError(f"could not queue the event ({type(e).__name__})") from e
        self._producer.flush(self.timeout_s)
        if "err" not in outcome:
            raise EventLogError("broker did not confirm in time")
        if outcome["err"] is not None:
            raise EventLogError(f"broker refused the event ({outcome['err'].name()})")
