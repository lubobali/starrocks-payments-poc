# Table design

> Why each table looks the way it does. Table type, primary key, partitioning and bucketing are
> hard or impossible to change later, so every choice has a reason, a doc link and evidence.
> DDL: [`sql/`](../sql). Checked on StarRocks 4.1.8, Dec 4, 2026.

## Star schema

| Table | Type | Key | Partitioned | Bucketed |
|---|---|---|---|---|
| `fact_transactions` | Primary Key | `(txn_id, txn_date, merchant_id)` | by day, 18-month retention | `HASH(merchant_id)`, automatic count |
| `processor_residuals` | Primary Key | `(statement_month, processor_id, merchant_id)` | by month, 18-month retention | `HASH(merchant_id)` |
| `dim_merchant`, `dim_agent`, `dim_processor`, `dim_pricing_plan`, `dim_interchange` | Primary Key | their id | no | by id |
| `dim_date` | Primary Key | `date_key` | no | by date |

## fact_transactions

**Primary Key table, for idempotency.** Card transactions never change: a refund is a new row. The
reason for a Primary Key table is that **loading the same file twice, or a stream replaying messages
(2.4), never creates duplicates**. Proven: reloading 11 day files left the row count and the cents
unchanged.
- The key must include the partition column (`txn_date`) and the bucket column (`merchant_id`), is
  NOT NULL and cannot change later ([Primary Key table](https://docs.starrocks.io/docs/table_design/table_types/primary_key_table/)).
- All key columns are integers or dates (20 bytes encoded), as the docs recommend for memory. The
  persistent index (on by default) keeps the key index on disk.

**Partition by day, keep 18 months.** `PARTITION BY date_trunc('day', txn_date)` creates partitions
during loads; `partition_retention_condition = txn_date >= CURRENT_DATE() - INTERVAL 18 MONTH` drops
older ones in the background (the 18 months from [data classification](data-classification.md))
([expression partitioning](https://docs.starrocks.io/docs/table_design/data_distribution/expression_partitioning/)).
Day partitions also let month-end queries skip every other day.

**Bucket by merchant.** `DISTRIBUTED BY HASH(merchant_id)` with the automatic bucket count, the
recommended approach ([data distribution](https://docs.starrocks.io/docs/table_design/data_distribution/)).
A few merchants are much bigger than the rest, so tablets are uneven; measured below.

**Sort by agent first.** `ORDER BY (agent_id, merchant_id, txn_ts)`. Inside one day partition, the
questions agents ask filter by their own `agent_id` first. The three columns make a 24-byte prefix,
under the 36-byte prefix index limit.

**Money and card fields.** Money is `BIGINT` cents (no DECIMAL in storage, no floats). Card fields are
only `card_token`, `card_last4 CHAR(4)`, `card_brand`, `card_bin CHAR(6)`
([ADR 0001](adr/0001-card-data.md)). **No fee columns:** fees are always calculated from the rate tables
([money rules](money-rules.md)).

## Loading
**`INSERT INTO ... SELECT ... FROM FILES('file:///mnt/pennyperfect/...')`.** Plain, typed SQL and no
extra service. FILES() reads a local or NAS path only if it is mounted at the same path on the FE and
BE; Stream Load does not accept Parquet ([FILES()](https://docs.starrocks.io/docs/sql-reference/sql-functions/table-functions/files/),
[Stream Load](https://docs.starrocks.io/docs/loading/StreamLoad/)). So `data/` is mounted **read-only**
into the container.

`make load SET=<name>` empties the data tables, loads, and verifies: row counts for every table,
amounts per month and type to the cent, and the latest timestamp of every day.

## Time zones (tested)
DATETIME has no time zone. A Parquet TIMESTAMP marked `isAdjustedToUTC=true` is converted to the
session time zone on load; one marked `false` is loaded as written
([FILES()](https://docs.starrocks.io/docs/sql-reference/sql-functions/table-functions/files/)). The
generator writes UTC wall-clock times with `isAdjustedToUTC=false`. Tested with an Oct 31, 23:59:59 row:

| Session time zone | Our format (`false`) | UTC-adjusted format (`true`) |
|---|---|---|
| UTC | 2026-10-31 23:59:59 → October | 2026-10-31 23:59:59 → October |
| Asia/Shanghai | 2026-10-31 23:59:59 → **October** | 2026-11-01 07:59:59 → **November** |

With the other format, a session left on Asia/Shanghai (the documented default) would move month-end
sales into the next month's residual statement.

## Persistence and the all-in-one image
- FE metadata and BE storage are **named Docker volumes**; the image's own start-up log names exactly
  these two folders. Proven: re-created the container twice; a test row and the root password survived.
- **Finding:** the image's start-up helper logs in to the FE **as root with `MYSQL_PWD`** to register
  the BE. After root gets a password, it fails ("Password error, stop retrying!") and **shuts the
  container down every ~25 seconds**. Fix: `compose.yaml` passes the `.env` password as `MYSQL_PWD`;
  `make up` starts a brand-new cluster without it, locks it down, then restarts with it. Tested from
  empty volumes: 0 restarts. The password is visible to anyone who can run `docker inspect` on this
  Mac; in production it would come from a secret store. (Product feedback for 8.1.)

## Size and memory (this laptop)
Loaded: **Oct-Nov 2026 at full size: 130,843,082 transactions**, 5,000 merchants, 300 agents
(generator seed 42). Verified: every row count, money per month and type to the cent, every day's
latest timestamp. Stored size **11.0 GB** (Parquet input 3.2 GB: random card tokens do not compress,
and the Primary Key table keeps an on-disk index). Load: about 4 seconds per day file (~2M rows).

Memory, in a 6 GB container on a Mac:
- **First attempt stopped itself** at 75% container memory after 12 days (25.6M rows). The cause was
  not a leak but two defaults that do not fit one shared container: the FE Java heap was allowed
  **8 GB** (`-Xmx8192m`) and the BE `mem_limit = 90%` assumed it had the container to itself.
- **Fix:** an explicit split in [`config/starrocks/`](../config/starrocks): FE heap 1.5 GB, BE 3.5 GB
  (`mem_limit = 3584M`), mounted read-only. On a real cluster FE and BE run on separate machines.
- **After the fix,** loading the remaining 49 days: the Primary Key memory (`update_mem`) levels off at
  ~1.56 GB (it is capped at 60% of the BE limit by `update_memory_limit_percent`, and idle index cache
  is freed after `update_cache_expire_sec = 360`); BE 2.1-2.6 GB; container 66-73%; **0 restarts.**

## Skew
61 day partitions; the automatic bucket count chose **2 tablets per day** (~1.2M rows each). On
2026-11-15: largest tablet / average = **1.03**. With 5,000 merchants hashed into 2 buckets the big
merchants even out, so skew is not a problem at this size. It would matter with many more buckets per
partition; then the options are a second bucket column or the v4.1 range distribution.

## First business queries
Run on the full 130.8M rows. "Cold" = first run after a StarRocks restart (the Mac's own file cache
may still be warm); "warm" = median of the next 5 runs. Query cache off (the default).

| Query | Cold | Warm |
|---|---|---|
| Monthly volume by processor, Oct-Nov (scans all rows, joins `dim_processor` and `dim_date`) | 2.02 s | 0.82 s |
| Busiest agent's November sales by merchant (661 merchants; filters `agent_id` and 30 days) | 0.09 s | 0.05 s |

The second query is the shape of every agent question: the day partitions skip October, and the sort
key (`agent_id` first) skips other agents' rows. Single laptop, scaled hardware: these are not
production numbers. The residual report (success criterion 1) comes in 3.1 with materialized views.

## Dashboards and recent-days questions (card 7.2)
Rule: a dashboard tile or question about **recent days** reads `pp_secure.sv_my_recent_transactions`
(each agent's transactions of today and the 35 days before); a question about **whole months** reads `pp_secure.sv_my_earnings` (the
monthly MV). Never all history from `sv_my_transactions` for a few days: its security fence keeps
the caller's date filter away from the scan, so a "today" tile read all 367 day partitions (28.9M
rows) and 300 agents logging in together timed out. The 35-day view keeps the fence but puts its
own window inside it: 32 partitions (those in the window), 0.04-0.08 s. Check a new tile with `EXPLAIN` (`partitions=`)
before it goes live. Ticket and numbers: [support/ticket-7.2-monday-dashboard.md](support/ticket-7.2-monday-dashboard.md).
