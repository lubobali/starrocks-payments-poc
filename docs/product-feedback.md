# Product feedback for StarRocks (card 8.1)

Found while building PennyPerfect on StarRocks 4.1.8. The main item is written as a GitHub issue,
ready to paste into [StarRocks/starrocks](https://github.com/StarRocks/starrocks/issues). The owner
decides whether and when to post it. The other items are listed at the end.

---

## Show whether an async materialized view is behind its base tables (a documented column, not a debug JSON)

**Version:** StarRocks 4.1.8, shared-nothing, 1 FE + 1 BE (Docker, `starrocks/allin1-ubuntu`).

### Summary
There is no supported way to ask "is this async materialized view behind its base tables right
now?". After new rows reach a base table, `information_schema.materialized_views` keeps showing
`IS_ACTIVE = true`, `LAST_REFRESH_STATE = SUCCESS` (or `SKIPPED`) and `QUERY_REWRITE_STATUS =
VALID` until the next refresh. StarRocks already knows the answer: the optimizer does not rewrite a
query to the stale MV, and `inspect_mv_refresh_info()` lists the partitions that need a refresh.
That answer is not in any documented column.

The freshness columns added this year help a lot (`LAST_REFRESH_TIME` in #71642,
`BASE_TABLE_REFRESH_VERSION_TIMES` in #74717, `LAST_FRESHNESS_CONFIRMED_AT` in #74585). They say
when the MV was last fresh. This request is for the other half: whether it is behind now.

### Steps to reproduce
Runnable as one script on our side (`make feedback-repro`,
[`sql/feedback/mv_staleness_repro.sql`](../sql/feedback/mv_staleness_repro.sql)); it uses a scratch
database and drops it.

```sql
CREATE DATABASE pp_feedback_repro;
CREATE TABLE pp_feedback_repro.sales (
  sale_date DATE NOT NULL, merchant_id INT NOT NULL, amount_cents BIGINT NOT NULL
) DUPLICATE KEY (sale_date, merchant_id)
PARTITION BY date_trunc('month', sale_date)
DISTRIBUTED BY HASH (merchant_id) BUCKETS 1 PROPERTIES ("replication_num" = "1");
INSERT INTO pp_feedback_repro.sales VALUES
  ('2026-11-03', 1, 1000), ('2026-11-20', 2, 2500), ('2026-12-01', 1, 700);

CREATE MATERIALIZED VIEW pp_feedback_repro.sales_by_month
PARTITION BY month_start DISTRIBUTED BY HASH (month_start) BUCKETS 1
REFRESH ASYNC EVERY (INTERVAL 1 HOUR) PROPERTIES ("replication_num" = "1")
AS SELECT date_trunc('month', sale_date) AS month_start, count(*) AS sales,
          sum(amount_cents) AS amount_cents
FROM pp_feedback_repro.sales GROUP BY 1;
REFRESH MATERIALIZED VIEW pp_feedback_repro.sales_by_month WITH SYNC MODE;

-- Two new December sales arrive after the refresh.
INSERT INTO pp_feedback_repro.sales VALUES ('2026-12-07', 2, 300), ('2026-12-07', 3, 450);

SELECT (SELECT count(*) FROM pp_feedback_repro.sales WHERE sale_date >= '2026-12-01') AS table_dec,
       (SELECT sales FROM pp_feedback_repro.sales_by_month WHERE month_start = '2026-12-01') AS mv_dec;

SELECT IS_ACTIVE, LAST_REFRESH_STATE, QUERY_REWRITE_STATUS, LAST_FRESHNESS_CONFIRMED_AT
FROM information_schema.materialized_views
WHERE TABLE_SCHEMA = 'pp_feedback_repro' AND TABLE_NAME = 'sales_by_month';

SELECT inspect_mv_refresh_info('pp_feedback_repro.sales_by_month');
```

### Actual (run on Dec 7, 2026)
```
December sales in the table: 3; in the MV: 1
information_schema: IS_ACTIVE=true, LAST_REFRESH_STATE=SUCCESS, QUERY_REWRITE_STATUS=VALID, LAST_FRESHNESS_CONFIRMED_AT=2026-12-07 06:32:14
inspect_mv_refresh_info: mvToRefreshPartitions=['p202612_202701']
```
No single documented column or status says the MV is behind. Only the debug function names the
December partition. (It can be worked out by hand from two documented sources; see Workarounds.) The [`inspect_mv_refresh_info` page](https://docs.starrocks.io/docs/sql-reference/sql-functions/meta-functions/inspect_mv_refresh_info/)
does not document the `mvToRefreshPartitions` field. In `MetaFunctions` (branch-4.1.8) an internal
error in this check is logged and returns an empty set, so an empty list can mean "fresh" or
"failed".

### Expected
A documented, supported way to see that the MV is behind, in the place people already look
(`information_schema.materialized_views` and `SHOW MATERIALIZED VIEWS`). For example:
- `PENDING_REFRESH_PARTITIONS`: the MV partitions whose base data changed after the last refresh
  (empty when fresh);
- `IS_BEHIND_BASE`: true / false;
- `BEHIND_SINCE`: the earliest base-table change not yet in the MV.

### Why it matters
We built a payments analytics PoC (a fictional customer with ~2M transactions a day). Its money
reports read two async MVs (one refreshes every 15 minutes, one when its base changes), and
finance reads them through a view.
- **A short lag is fine by design.** Being 15 minutes behind is expected. The problem is not
  knowing whether the lag is 3 minutes or since yesterday. A failed or stuck refresh looks the same
  as a fresh MV. Issues such as #73687 ("The MV stays `IS_ACTIVE=true` /
  `LAST_REFRESH_STATE=SUCCESS` with stale rows") and PR #76758 ("Observed in production: an 8-day
  query returned 7 days", while a day partition was refreshing) show how this surprises people.
- **Direct reads have no protection.** The optimizer refuses to rewrite to a stale MV (default
  `query_rewrite_consistency = checked`), which is great. A report or a view that reads the MV
  directly gets the old numbers with no signal. In our live test (Dec 7, 06:10 UTC, 30 s after a
  burst of new sales), finance's view counted 1,881,657 December transactions while the table had
  1,882,407, and the MV's status still read SKIPPED / VALID.
- **Reconciliation gives false alarms.** A month-end check on a stale MV reports differences that
  are not real. We now force `REFRESH ... WITH SYNC MODE` and compare counts with the base table
  first ([reconciliation](reconciliation.md)).
- **Monitoring needs evidence, not a status.** An operations team wants to alert on "behind for
  more than 3 intervals" from the data the scheduler already computes, rather than trusting a
  status that only describes the last run.

### Workarounds we use today
- `REFRESH MATERIALIZED VIEW ... WITH SYNC MODE` before month-end close.
- Compare row counts per month between the MV and the base table.
- By hand: compare `MAX(VISIBLE_VERSION_TIME)` in `information_schema.partitions_meta` with the
  MV's `BASE_TABLE_REFRESH_VERSION_TIMES`. This needs a quoted JSON path
  (`$."default_catalog.db.table"`), admin access, and has one-second resolution, as the docs note.

### Suggested fix
1. Show the result of the check the refresh scheduler already runs (`MvRefreshArbiter`, which
   `inspect_mv_refresh_info` calls) as a column in `information_schema.materialized_views` and
   `SHOW MATERIALIZED VIEWS`. A value cached from the scheduler's last check would keep the
   system table cheap to read.
2. Document `mvToRefreshPartitions` in the `inspect_mv_refresh_info` reference.
3. Return an error, not an empty set, when the check fails.
4. Add a "Is my materialized view up to date?" section to
   [Troubleshooting asynchronous materialized views](https://docs.starrocks.io/docs/using_starrocks/async_mv/troubleshooting_asynchronous_materialized_views/),
   and add `SKIPPED` to the states it lists (the SHOW MATERIALIZED VIEWS page already has it).

### Related
#71642, #74717, #74585 (freshness columns, 2026) · #76758, #77023 (rewrite staleness baseline) ·
#73687, #81145, #76499 (MVs that looked healthy while stale) · #12880 (2022, an internal API for
outdated partitions).

### What worked well
The rewrite consistency check did its job: the stale MV was not used to answer a query on the base
table. `REFRESH ... WITH SYNC MODE`, nested async MVs, and FULL OUTER JOIN reconciliation over an
MV all worked as documented.

---

## Other items found while building
Smaller items, also listed on the project board (issue #19). Security-related
items are described in general words only.

**Security and access (4.1.8):**
- Views have no "security barrier" option, so a user's filter can run before the view's own filter;
  we put the view's filter behind a sub-query wall ([security model](security-model.md)).
- Failed logins are not in the audit log by default (the connection module is off).
- A user can raise its own `query_timeout` and `max_user_connections`, and pick any resource group
  by name; we put a ceiling on every resource group.
- Query profiles show every user the SQL text of everyone's queries by default; we turned the
  profile access check on.
- System tables show every user the metadata of all load jobs.
- Row access and masking policies cannot be used on a table that feeds a materialized view, so they
  cannot replace secure views on a fact table like ours.
- Two privilege gaps were reported to the vendor privately. Details here after they are fixed.

**Operations:**
- A Routine Load job's owner cannot be changed, and a stopped job cannot be resumed; moving a job
  off root means recording offsets by hand ([runbook](runbook.md)).

**Worked exactly as documented:** `EXECUTE AS ... WITH NO REVERT` with `IMPERSONATE` for an AI
gateway, with both names in the audit log; AuditLoader 5.0.0 on 4.1.8.
