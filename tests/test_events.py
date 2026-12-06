"""The call log's events (card 4.2): same fields as the tables, capped, confirmed or refused."""

import re
from pathlib import Path

import pytest

from mcp_server import events
from mcp_server.events import (
    ANSWER_FIELDS,
    TOOL_CALL_FIELDS,
    EventLogError,
    KafkaEventLog,
    answer_event,
    tool_call_event,
)

ROOT = Path(__file__).resolve().parents[1]


def table_columns(table: str) -> tuple[str, ...]:
    sql = (ROOT / "sql" / "13_ai_log.sql").read_text()
    body = re.search(rf"CREATE TABLE IF NOT EXISTS pp_ai\.{table} \((.*?)\n\) PRIMARY", sql, re.S)
    return tuple(re.findall(r"^\s+(\w+) [A-Z]", body.group(1), re.M))


def test_event_fields_are_the_table_columns_in_order():
    # Routine Load maps JSON keys to columns by name (sql/14_ai_log_routine_load.sql).
    assert TOOL_CALL_FIELDS == table_columns("ai_tool_calls")
    assert ANSWER_FIELDS == table_columns("ai_answers")


def test_routine_load_jobs_run_as_loader_on_these_topics():
    sql = "".join(
        (ROOT / "sql" / f).read_text()
        for f in ("14_ai_tool_calls_routine_load.sql", "15_ai_answers_routine_load.sql")
    )
    assert f'"kafka_topic" = "{events.TOOL_CALLS_TOPIC}"' in sql
    assert f'"kafka_topic" = "{events.ANSWERS_TOPIC}"' in sql
    assert sql.count('"strict_mode" = "true"') == 2 and sql.count('"max_error_number" = "0"') == 2
    start = (ROOT / "scripts" / "ai_log_start.sh").read_text()
    assert "SR_USER=pp_loader" in start


def test_text_fits_the_column_in_bytes_not_characters():
    """StarRocks VARCHAR(n) counts bytes: 600 Cyrillic characters are 1,200 bytes."""
    e = answer_event(question_text="я" * 600, answer_text="€" * 2000, failed_numbers="é" * 400)
    assert len(e["question_text"].encode()) <= 1000 and e["question_text"] == "я" * 500
    assert len(e["answer_text"].encode()) <= 4000 and set(e["answer_text"]) == {"€"}
    assert len(e["failed_numbers"].encode()) <= 512


def test_every_capped_field_matches_its_column_size():
    sql = (ROOT / "sql" / "13_ai_log.sql").read_text()
    for field, cap in events.CAPS.items():
        assert re.search(rf"^\s+{field} VARCHAR\({cap}\)", sql, re.M), field


def test_unknown_field_is_a_bug():
    with pytest.raises(ValueError):
        tool_call_event(call_id="x", note="not a column")


def test_text_is_cleaned_and_capped_line_breaks_kept():
    e = answer_event(question_text="a\u200bb" + "x" * 2000, answer_text="line 1\nline 2\x07")
    assert e["question_text"].startswith("abx") and len(e["question_text"]) == 1000
    assert e["answer_text"] == "line 1\nline 2"
    assert e["outcome"] is None  # every column present, unset ones are NULL


class FakeProducer:
    def __init__(self, conf, outcome):
        self.conf, self.outcome, self.sent = conf, outcome, []
        self._cb = None

    def produce(self, topic, key, value, on_delivery):
        self.sent.append((topic, key, value))
        self._cb = on_delivery

    def flush(self, timeout):
        if self.outcome == "ok":
            self._cb(None, None)
        elif self.outcome == "refused":
            self._cb(type("E", (), {"name": lambda self: "TOPIC_AUTHORIZATION_FAILED"})(), None)
        return 0 if self.outcome != "timeout" else 1


def kafka_log(monkeypatch, outcome):
    made = {}

    def producer(conf):
        made["p"] = FakeProducer(conf, outcome)
        return made["p"]

    import confluent_kafka

    monkeypatch.setattr(confluent_kafka, "Producer", producer)
    return KafkaEventLog(bootstrap="broker:9092"), made


def test_kafka_log_needs_all_replicas_and_idempotence(monkeypatch):
    log, made = kafka_log(monkeypatch, "ok")
    log.send("pp.ai_answers", "q1", {"question_id": "q1"})
    conf = made["p"].conf
    assert conf["acks"] == "all" and conf["enable.idempotence"] is True
    assert made["p"].sent == [("pp.ai_answers", b"q1", b'{"question_id":"q1"}')]


@pytest.mark.parametrize("outcome", ["refused", "timeout"])
def test_kafka_log_raises_unless_confirmed(monkeypatch, outcome):
    log, _ = kafka_log(monkeypatch, outcome)
    with pytest.raises(EventLogError):
        log.send("pp.ai_answers", "q1", {"question_id": "q1"})
