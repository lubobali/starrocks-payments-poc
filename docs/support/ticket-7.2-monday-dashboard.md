# Ticket 7.2: agent dashboard slow on Monday morning

Card 7.2. A support ticket worked the way it is worked for a bank or other security-heavy customer:
support never logs in to the customer's cluster and never sees a data value. Everything below
comes from the evidence pack the customer's DBA sent:
[`evidence/7.2-before/`](evidence/7.2-before/) (built by `scripts/evidence_pack.py`; what it holds
and removes: [`evidence/README.md`](evidence/README.md)). The fix is checked with the same pack
after it ([`evidence/7.2-after/`](evidence/7.2-after/)).

Single laptop, scaled data (StarRocks 4.1.8, 1 FE + 1 BE, 10 cores; 295.6M transactions, 300
agents). Reproduced on Dec 6, 2026 with `make load-test ARGS="--layer dashboard"`: 300 agents
open the agent home dashboard (4 tiles, `sql/dashboards/agent_home/`) within 60 seconds while new
transactions stream in.

## 1. Support notes (from the pack only)

**What the customer reported.** "Dashboards time out when the agents log in on Monday morning."

**What the pack shows.**

| Evidence | File | What it says |
|---|---|---|
| Timings | `timings.json` | 99 of 300 dashboards failed; the rest took p50 8.0 s, p95 9.3 s. Every tile failed some of the time. Finance's report took 7.5 s at the same moment. StarRocks CPU median 1,054% of 10 cores |
| Errors | `timings.json` (`tile_errors`) | All failures are `Failed to allocate resource to query: pending timeout`: the query waited in the query queue for the 8 s limit (`settings.txt`: `query_queue_pending_timeout_second 8`) and was dropped. No crash, no memory error |
| Audit summary | `audit_summary.tsv` | Per tile: 300 queries from 300 users. The 3 tiles on `sv_my_transactions` scanned **about 5.1M rows on average** each; the tile on `sv_my_earnings` scanned 52.7K. Average wait in the queue **6.8 s**, average CPU per query about 370 ms |
| Plan | `explain_costs_01_today_so_far.txt` | A tile asking for **one day** (`txn_date = '2026-12-06'`) opens `partitionsRatio=367/367, tabletsRatio=734/734`: every day partition of the fact table |
| Profile | `profile_01_today_so_far.txt` | One "today so far" tile, alone: Total 636 ms, `RawRowsRead` 28.9M, scan time 395 ms |
| Schema | `schema.sql` | `sv_my_transactions` keeps each agent's rows inside a sub-query with `LIMIT 9223372036854775807`; the tile's date filter is outside it |
| Sizes | `table_sizes.txt` | `fact_transactions`: 295.6M rows in 367 day partitions, 734 buckets |

**Root cause.** The queue timeouts are a symptom: the cluster was busy, so queries waited and then
gave up. It was busy because each dashboard tile on raw transactions scans every day partition.
The tile's date filter never reaches the scan. The plan shows the filter on top and all 367
partitions underneath, and the schema shows why: the secure view puts its own rows in a sub-query
with a `LIMIT`, and StarRocks does not move a filter through a `LIMIT`. Around 900 such scans in a
minute (300 agents, 3 raw tiles each) need more CPU than the cluster has, so the queue fills up.

**Why the view is built that way (do not "just remove the LIMIT").** The `LIMIT` is a security
fence. Without it, the optimizer pushes the caller's filter below the agent-only join, so the
filter is evaluated on other agents' rows too. A filter that errors or slows down only on a hidden
row then tells the caller the row exists (a side channel). The customer's own row-access tests
check this (`scripts/test_row_access.py`, section 4). The fix must keep the fence.

**Fix.** Add the date window inside the fence, as a constant chosen by the view, not by the caller:
`t.txn_date >= CURRENT_DATE() - INTERVAL 35 DAY`. StarRocks folds `CURRENT_DATE()` when it plans
the query and prunes partitions with it. The caller's filter still stays outside the fence, so the
side channel stays closed. The window (today and the 35 days before) covers any 7-day tile and
month to date, since a month has at most 31 days; whole-month questions
already read the monthly MV view (`sv_my_earnings`, 52.7K rows scanned). New view:
`sv_my_recent_transactions`; the 3 raw tiles move to it.

**Considered and not chosen.** An async MV of daily totals per agent: fast, but it lags the live
stream (refresh interval), so "today so far" would be stale, and it adds a second copy of money
data. Raising the queue limits: does not remove the work, only moves the timeout. More hardware:
helps, but the tiles would still read 10x more than they need.

## 2. Verification (the same pack, after the fix)

| | Before | After |
|---|---:|---:|
| Dashboards that failed (300 agents in 60 s) | 99 | **0** |
| Dashboard p50 / p95 (dashboards that loaded) | 8.0 s / 9.3 s | **0.08 s / 0.24 s** |
| Tile on raw transactions: partitions read (32 = the day partitions in the window) | 367 of 367 | **32 of 367** |
| Same tile alone: total / `RawRowsRead` / scan time | 636 ms / 28.9M / 395 ms | **193 ms / 6.0M / 59 ms** |
| Average rows scanned per raw tile (audit) | 5.1M | 0.8M |
| Average wait in the queue (audit) | 6.8 s | **2 ms** |
| StarRocks CPU median | 1,054% | 171% |
| Finance report during the login wave, p50 | 7.5 s | 0.06 s |

Security after the fix (customer-side test, `make security-test`; its output is not in the pack,
it is in PR #43): 133 passed, 0 failed, and the today tile took 0.04-0.08 s median over two runs. The new view gets
every probe the old one had, aimed at a merchant that has rows in its window: own rows only, all 8 side-channel probes closed, unknown and
inactive users see 0 rows, no card token, BIN or bank account. The window holds exactly each
agent's own rows of today and the 35 days before (all 300 agents compared with the base table).

## 3. Reply to the customer

> **Subject:** [Sev 2] Agent dashboards time out at Monday login: cause found, fix attached
>
> Hi team,
>
> **Severity:** 2 (high). Many users affected at a fixed time each week; no data is wrong or lost;
> a dashboard opened later in the morning works.
>
> **Symptom.** When the sales agents log in on Monday morning, about a third of the agent home
> dashboards fail (we reproduced 99 of 300 in a 60-second login wave) and the rest take 8-9
> seconds. Finance reports slow down at the same moment.
>
> **Cause.** Three dashboard tiles ask for recent days ("today", "this week", "refunds in the last
> 7 days"), but StarRocks reads every day of history to answer them: 367 day partitions for a
> one-day tile (your EXPLAIN, `partitionsRatio=367/367`; your profile, 28.9M rows read for one
> agent's today). The agent-only view keeps each agent's rows inside a sub-query that StarRocks
> does not push filters into. That is on purpose: it stops one agent from learning about another
> agent's rows. With 300 agents logging in together, these full scans need more CPU than the
> cluster has, queries wait in the queue, and after 8 seconds they are dropped
> (`pending timeout`).
>
> **Fix.** Run the attached `fix-7.2.sql` (adds the view `pp_secure.sv_my_recent_transactions`:
> each agent's own transactions for today and the 35 days before, same security rule) and point the three
> recent-days tiles at it. Nothing is deleted; whole-month tiles stay on `sv_my_earnings`. In our
> reproduction this took the login wave from 99 failed dashboards to 0, and p95 from 9.3 s to
> 0.24 s.
>
> **How to verify** (as any agent user; the queries are in `fix-7.2.sql`):
> 1. `EXPLAIN` on the new view for today shows about 35 partitions, not all.
> 2. The profile shows `RawRowsRead` around one month of that agent's rows.
> 3. The new view returns the same count and sum as the old view for the same days.
> 4. Your row-access test (`make security-test`) passes; it now covers the new view.
>
> **Prevention.**
> - Dashboard tiles on raw transactions read the 35-day view or a monthly MV, never all history.
> - `make security-test` now times the "today" tile and fails above 0.3 s (it took 0.04-0.08 s).
> - Before a new tile goes live, run `EXPLAIN` on it and check `partitions=`.
> - If dashboards grow (more tiles, more agents), the next step is an MV of daily totals for the
>   history tiles; the live "today" tile stays on the view.
>
> We attached the before and after evidence packs. They contain no data values: string literals
> (except dates) and column min/max are masked, and the packs were checked against every merchant and agent name.
>
> Best regards,
> PennyPerfect StarRocks support
