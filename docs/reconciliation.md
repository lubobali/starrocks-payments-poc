# Reconciliation to the cent (card 3.3)

> Success criterion 4: totals reconcile to the cent against the source. StarRocks **4.1.8**, on
> this Mac, Dec 5, 2026. Run it: `make reconcile` (exit 1 on any unexplained difference).

## Result

| Check | Result |
|---|---|
| (a) Both money MVs refreshed `WITH SYNC MODE`, active, every month's count = fact table | pass (13 months) |
| (b) **DuckDB on the raw Parquet = Python control totals = StarRocks**, per month × processor × agent | **9,660 groups, 0 differences**: 293.8M transactions, 4 raw amounts in all three engines, 9 amounts MV vs Python |
| (c) Finance view finds the planted processor mistakes | **exactly 36 of 36** (9 short, 9 over, 9 missing lines, 9 unknown lines), **0 false alarms** |
| (d) Live data: Redpanda topic = StarRocks stream rows, row by row | **98,869 rows**, 99,399 messages, 500 replays counted once |
| (d) Bad messages = the job's own counts | rejected 23 = 23, cut-off 7 = 7 |
| (d) December MV = Python money rules on the topic's rows | 4,952 merchants × 9 amounts, 0 differences |
| (e) Sum of all 300 agents' secure views = company total | equal |
| `scripts/reconcile.py` total | **17 passed, 0 failed, 72 s** |
| Stale MV test (`--no-refresh` right after 1,500 new sales) | **caught**: December MV 97,369 vs table 98,869 |
| Finance view: all exceptions / one month / 12-month owed report (10 runs, as `finance_demo`) | median 0.05 / 0.03 / 0.04 s |

## The business part: what processors owe us

Each processor sends a statement after the month: what it paid PennyPerfect per merchant. Our side
is the residual computed from the transactions (`mv_residual_commission`). The view
`pp_secure.sv_fin_reconciliation` (finance only) puts both side by side for every closed month ×
processor × merchant with a `FULL OUTER JOIN`, so a line on one side only is never lost:

| Status | Meaning | What finance does |
|---|---|---|
| `MATCH` | paid = expected | nothing |
| `SHORT` | paid less | claim the difference |
| `OVER` | paid more | check, maybe return it |
| `MISSING_LINE` | we are owed for a merchant-month, no line | claim the whole amount |
| `UNKNOWN_LINE` | a line we cannot match (not our merchant, or wrong processor) | ask the processor |

`difference_cents = paid - expected` (a missing side counts as 0). Closed months only: the current
month still takes live sales, and statements come after month end.

`sql/reports/statement_reconciliation.sql` sums it per month and processor. Over the 12 months of
test data:

| Processor | Exceptions | Owed to us | Over-paid | Unknown lines |
|---|---|---|---|---|
| Processor Alpha | 18 | $3,298.64 | $13.35 | $1,219.49 |
| Processor Bravo | 11 | $1,614.22 | $9.98 | $729.05 |
| Processor Charlie | 7 | $2,888.03 | $0.00 | $41.27 |

**Test data:** the statements are fictional and the mistakes are planted on purpose
(`make statements`): the generator rebuilds only `processor_residuals.parquet` from the control
totals, with 12 mistakes in the October–November set and 24 in the history set, taking turns over
the 4 kinds, and writes an answer key (`_injected_statement_errors.json`, not data PennyPerfect would
have). The 294M transactions are not touched. `scripts/load_statements.sh` replaces a set's months
like a processor re-sending a statement: `pp_dba` deletes the old lines, `pp_loader` inserts the new
file. The delete matters: a Primary Key upsert alone would keep a line the new statement no longer
has, and a missing line would hide.

## Why three engines
Every earlier check used our own Python or StarRocks. DuckDB 2.0.1 reads the raw Parquet with its
own reader and its own SQL (`sum(BIGINT)` returns `HUGEINT`, so no overflow), so a bug in our
generator code or in the load cannot hide behind a check written the same way. The money amounts
(fee, cost, net, residual, commission) are compared between the Python money rules and the MV,
which compute them independently (`docs/money-rules.md`).

## Live data
December holds only stream rows, and no control totals exist for them: the source is the topic.
`reconcile.py` reads every message still in `pp.transactions`, parses it with the same rules as the
Routine Load job (required fields, whole-number amount, date formats), and keeps the last message
per `txn_id`, like the Primary Key table. The 2.4 drill replayed 500 messages on purpose: the topic
has 99,399 messages but 98,869 different rows, and the table has exactly those rows with the same
values. The topic keeps 7 days; after that the check compares only the rows still in it and says
so. The stream must be idle (lag 0, and no new message during the check), or the check fails and
asks to run again.

## Fresh MVs first
The MVs refresh every 15 minutes. A reconciliation on a stale MV reports false differences, so
`reconcile.py` refreshes both MVs `WITH SYNC MODE` (it waits until the refresh ends;
[docs](https://docs.starrocks.io/docs/sql-reference/sql-statements/materialized_view/REFRESH_MATERIALIZED_VIEW/)),
checks `IS_ACTIVE` and `LAST_REFRESH_STATE`
([information_schema.materialized_views](https://docs.starrocks.io/docs/sql-reference/information_schema/materialized_views/)),
and compares each month's count with the fact table. The count is needed: in the stale test both MVs
were active with `LAST_REFRESH_STATE = SKIPPED` while 1,500 new sales were missing from them.

## Found while building
- The history transaction files had been deleted after loading in card 3.1 (disk). The generator is
  deterministic, so they were made again from the same arguments; the control totals and dimension
  files are byte-identical (sha256) to the originals, and `verify_load.py history` passes.

## Not in this card
- Lake (Iceberg on S3) reconciliation: card 2.3, with AWS.
