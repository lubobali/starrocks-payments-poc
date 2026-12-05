# ADR 0002: Live transactions through Redpanda and Routine Load

- **Status:** accepted
- **Date:** 2026-12-04
- **Card:** 2.4

## Context
Success criterion 3: new transactions visible within 5 minutes. PennyPerfect's payment systems are the
source of truth; StarRocks keeps an analytics copy. The copy must never lose or double a transaction
silently. StarRocks offers Routine Load from Kafka with exactly-once delivery
([Routine Load](https://docs.starrocks.io/docs/loading/kafka/RoutineLoad/)).

## Decision
- **Redpanda** (Kafka API, Community Edition, one broker on this Mac) → **Routine Load** → the same
  `fact_transactions` table as the batch data. Topic `pp.transactions`, 3 partitions, 7-day retention,
  message key = `merchant_id` (one merchant's events stay in order).
- **JSON with explicit `jsonpaths`**; `txn_ts` is a UTC `"YYYY-MM-DD HH:MM:SS"` string; job `timezone` = UTC.
- **Stream ids start at 1,000,000,000,000**: a live row can never overwrite a batch row in the Primary
  Key table. Replayed messages overwrite themselves (tested: 500 replayed, 0 new rows, same cents).
- **Errors:** `strict_mode`, a money guard on `amount_cents`, `max_error_number` = 10; plus
  `scripts/stream_check.py`, because cut-off JSON is not counted by StarRocks 4.1.8
  ([runbook entry 1](../runbook.md)).

## Results on this Mac (Dec 4, 2026)
| Test | Result |
|---|---|
| Freshness, 120 probes at the normal rate (~25/s) | p50 **14.5 s**, p95 **29.7 s**, worst 35.5 s (target < 300 s) |
| Burst 250/s for 2 min (10x normal, ~21M/day) | kept up; most behind ~5,100 messages (~20 s); caught up ~10 s after; StarRocks memory flat at 33% |
| Count check after normal runs, replay and drill | sent = loaded + rejected + reviewed + waiting, exactly |
| Messages vs card rules | 2,344-message sample passes the PAN guard; only the 14 approved fields |

## Security
**Here:** plaintext Kafka, but only inside the Docker network (`redpanda:9092`) and on 127.0.0.1:19092
for the producer (checked closed on the Mac's other addresses). Messages carry the same fields and
classes as `fact_transactions` ([data classification](../data-classification.md)): token, last 4,
brand, BIN, never a card number.

**Production path:**
- **TLS + SASL/SCRAM** on the Kafka listeners. Routine Load supports it through job properties
  ([CREATE ROUTINE LOAD](https://docs.starrocks.io/docs/sql-reference/sql-statements/loading_unloading/routine_load/CREATE_ROUTINE_LOAD/)):
  `"property.security.protocol" = "sasl_ssl"`, `"property.sasl.mechanism" = "SCRAM-SHA-512"`,
  `"property.sasl.username"`, `"property.sasl.password"`, `"property.ssl.ca.location"`.
- Kafka ACLs: the StarRocks consumer may only read `pp.transactions` with its group id; only the
  payment system may write.
- The job runs as a **loader user with INSERT on `fact_transactions` only**, not root (card 3.2).
- Alert on job state ≠ RUNNING, on lag, and on `stream_check` failing, well within the 7-day retention.

## Consequences
- Two writers to one table (batch and stream) are safe because their id ranges never overlap.
- The count check is part of operations, not a one-off test, until StarRocks counts unparseable messages
  (product feedback, card 8.1).
- On a cluster with more BEs and partitions, Routine Load runs more tasks in parallel
  (min of alive BEs, partitions, `desired_concurrent_number`); here there is one BE.
