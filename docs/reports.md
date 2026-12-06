# Residual and commission reports

> How PennyPerfect's money report is built in StarRocks, why, and the evidence. Card 3.1.
> SQL: [`sql/07_money_mvs.sql`](../sql/07_money_mvs.sql), reports in [`sql/reports/`](../sql/reports).
> Rules: [money rules](money-rules.md). Checked on StarRocks 4.1.8, Dec 5, 2026.

## Result
| Success criterion 1: residual report over 12 months < 1 second | |
|---|---|
| 12-month residual by month × processor, from the MV (10 runs) | median **0.05 s**, worst **0.12 s** |
| 12-month commission by agent, from the MV (10 runs) | median **0.03 s**, worst **0.05 s** |
| The same residual report computed from `fact_transactions` | **8.7 s** (identical rows) |
| Customer today, on Postgres | 40 minutes |

Data: **293.8M transactions**, Dec 2025–Nov 2026 plus live December. Oct–Nov are at full size
(130.8M rows); Dec 2025–Sep 2026 is history at 25% volume (162.9M rows), because 12 full months
(~80 GB) does not fit this laptop's free disk. The report reads ~60,000 MV rows either way, so its
speed does not depend on the base table size; the "from fact_transactions" time does.

## Correct to the cent
| Check | Result |
|---|---|
| Worked examples E1–E8 through the real MVs (`scripts/test_money_sql.py`, own test database) | all match, incl. E8 residual 448 and commission 179, and the Oct 31 23:59:59 / Nov 1 00:00:00 boundary |
| MVs vs the generator's control totals (`scripts/verify_money.py full history`) | **60,000 merchant-months × 9 amounts: 0 differences** (12 months: residual $41,286,314.40, commission $17,089,800.41) |
| No transaction dropped by the MV joins | count per month MV = `fact_transactions` |
| SQL `div_round` vs Python `div_round` (`scripts/test_div_round_sql.py`) | 981 cases incl. every exact half: 0 differences |

## Design
**Two layers, both partitioned by month** ([partitioned MVs](https://docs.starrocks.io/docs/using_starrocks/async_mv/use_cases/create_partitioned_materialized_view/)):
1. `mv_merchant_month`: the fee and cost of every transaction under the money rules (per-row
   rounding, CASE on sale/refund/chargeback, joins to the rate tables), summed per month × processor
   × merchant × agent. Rolled up from the daily partitions of `fact_transactions`.
2. `mv_residual_commission` (on layer 1, [nested MV](https://docs.starrocks.io/docs/using_starrocks/async_mv/Materialized_view/)):
   residual = `div_round(net × share)` per processor × merchant × month, commission =
   `div_round(residual × split)`. The rounding happens at exactly the levels the rules say: it cannot
   be done in one aggregation, which is why there are two layers.

**Integer-only money.** `BIGINT DIV BIGINT` truncates toward zero, so half-away-from-zero is
`CASE WHEN n >= 0 THEN (n*2 + d) DIV (2d) ELSE -((-n*2 + d) DIV (2d)) END`. Two traps found while testing:
- `sign()` returns **FLOAT**; `sign(n) * ...` would have put floating point into money.
- **BIGINT overflow wraps silently** (`9223372036854775807 * 2 = -2`), and `sql_mode`
  `ERROR_IF_OVERFLOW` covers DECIMAL only. Bounds are in [money rules](money-rules.md) and
  `verify_money.py` checks them (largest product today ~10^13, limit 9.2 × 10^18).

**Refresh: every 15 minutes, only changed months** ([CREATE MATERIALIZED VIEW](https://docs.starrocks.io/docs/sql-reference/sql-statements/materialized_view/CREATE_MATERIALIZED_VIEW/)).
Not on every change: the live stream commits every ~10 s, and the docs warn that frequent loads pile up
refresh tasks. Refunds and chargebacks count in the month they happen, so closed months never change;
in practice only the current month refreshes. First full refresh of all 13 months: **21.6 s**.
Under the live stream (~25 transactions a second, `information_schema.task_runs`):

| Refresh | Base partitions changed | MV partitions refreshed | Layer 1 | Layer 2 |
|---|---|---|---|---|
| 05:59 (scheduled) | December days | `p202612` only | 1 s | 1 s |
| 09:22 (one catch-up after the Mac slept ~3 h) | December days | `p202612` only | 1 s | 1 s |
| 09:44 (scheduled) | `fact_transactions` `p20261205` only | `p202612` only | 0.47 s | 0.28 s |

The 12 closed months were never touched. After the laptop woke up, the scheduler ran one catch-up
refresh instead of replaying every missed slot, and the next slot on its grid (09:29) did not run;
queries stayed correct meanwhile (see below), because stale partitions are read from the base table.

**Never stale, never wrong between refreshes.** `query_rewrite_consistency` is the default (`checked`):
StarRocks uses only MV partitions that are up to date. Tested during the live stream: right after a
refresh, a December query was answered from `mv_merchant_month`; 40 s later, with new rows, the same
query was answered from `fact_transactions`. Both answers equal the query with rewrite switched off.

**Closed months are not re-priced silently.** The rate and merchant tables are in
`excluded_trigger_tables` and `excluded_refresh_tables`. Tested in `test_money_sql.py`: plan P1 changed
from 275 to 300 bps → October (closed) unchanged after a normal refresh → re-priced only by
`REFRESH MATERIALIZED VIEW mv_merchant_month PARTITION START ('2026-10-01') END ('2026-11-01') FORCE`.
**Limit found:** the month being refreshed is recomputed whole at the current rates, so a rate change
in the middle of a month also re-prices that month's earlier days. The real fix is rates with
`valid_from` dates joined by transaction date (v2). Until then, rate changes happen on the 1st.

**Retention:** 18 months (`partition_retention_condition`), like the base table.

## Automatic query rewrite
A volume question written against `fact_transactions` (transactions and amount per month × processor,
12 months) is answered from `mv_merchant_month` without changing the SQL
([query rewrite](https://docs.starrocks.io/docs/using_starrocks/async_mv/use_cases/query_rewrite_with_materialized_views/)):

| | Time (5 runs) |
|---|---|
| rewrite off (`SET enable_materialized_view_rewrite = false`) | median 1.40 s |
| rewrite on (EXPLAIN: `TABLE: mv_merchant_month`, `MaterializedView: true`) | median **0.04 s**, identical 36 rows |

**First it did not rewrite.** `TRACE REASON MV` said: *"can not try view delta rewrite because no FK
constraints"*. The MV joins four dimension tables, and StarRocks cannot assume those inner joins keep
every transaction. Fix: declared (not enforced) `unique_constraints` and `foreign_key_constraints` in
`sql/07_money_mvs.sql`. Because they are not enforced, `verify_money.py` checks that no transaction is
dropped by the joins.

**Memory note.** The rewrite-off query first failed with *"Memory of process exceed limit"*: it ran
right after loading 163M rows, while the Primary Key index cache was still held (freed after
`update_cache_expire_sec` = 360 s). Minutes later it ran in 1.4 s. The MV query was unaffected: one more
reason reports and agents read MVs, not raw scans.

## Checking refresh health
```sql
SELECT table_name, is_active, last_refresh_state, last_refresh_duration
FROM information_schema.materialized_views WHERE table_schema = 'pennyperfect';

SELECT task_name, state, create_time, finish_time, error_message
FROM information_schema.task_runs WHERE `database` = 'pennyperfect' ORDER BY create_time DESC LIMIT 10;
```
An inactive MV (`is_active = false`, e.g. after a base table change) is not used by rewrite or
queries: `ALTER MATERIALIZED VIEW <name> ACTIVE`. Alerting on this comes with monitoring (card 6.x).

## Not in this card
- MVs over Iceberg history in S3: v2, with AWS (the original card mentioned lake data).
- Rate versioning (`valid_from`): v2.
- Processor statement reconciliation (what processors paid vs these numbers): card 3.3, [reconciliation.md](reconciliation.md).
