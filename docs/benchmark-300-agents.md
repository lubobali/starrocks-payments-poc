# 300 AI agents at once on live data (card 5.1)

**Single laptop, scaled data.** Every number here is from one machine and is not a production
promise. Apple M1 Pro, 10 cores, 16 GB; Docker 8 GB; StarRocks 4.1.8, 1 FE + 1 BE in one
container. Data: 294.3M transactions, 5,000 merchants, 300 sales agents. Live stream at 250
transactions a second during every run unless noted. Measured Dec 6, 2026 with
`scripts/load_test.py` (`make load-test`); machine-readable runs in `benchmarks/results/`
(git-ignored).

## Short answer

- **Our design works with 300 agents at once.** All 300 agents asking at their budget maximum (10
  questions a minute each: 48 questions and 58 tool calls a second), through the real secured
  path, with live data streaming in: **0 errors**. p95 per tool call 0.17 s and 0.72 s in two
  3-minute runs, and 1.88 s in one 2-minute run. So the 1 s target held in 2 of 3 runs at the
  budget maximum. At 6 questions a minute per agent and below, p95 stays under 0.1 s.
- **It did not work at the start of this card.** At the same load, 3,155 of 8,920 questions
  failed (tool timeout), and 300 agents in the same second, sent straight to StarRocks through the
  gateway (without the MCP server's cap), lost 195 of 300 calls to "Exceed concurrency limit".
  Three changes fixed it, below.
- **"0 errors" is checked twice.** The load tool counts them, and the AI call log (`pp_ai`) has
  every tool call's status: 109,300 `ok`, 15 `no_data`, 0 `error` across all load runs on Dec 6.
  A StarRocks error (queue timeout, limit, memory) is always logged as `error`
  (`mcp_server/tools.py`).
- **Agents writing their own SQL (the vendor pitch) broke the shared database on this laptop.**
  60 such agents next to the 300 fixed-tool agents made most tool calls time out. This is the
  measured reason for ADR 0003 (fixed tools only), not a theory.
- No Claude tokens were spent: a stub model stands in for Claude (fixed tool choices, 1.5 s of
  "model time" per round).

## What changed

| Change | Where | Why (measured) |
|---|---|---|
| One pipeline thread per tool query (`SET pipeline_dop = 1` in the gateway session) | `mcp_server/tools.py` | Tool queries read a few thousand MV rows. With the default, 64 parallel calls fight for the CPU: 64 at once, 47 calls/s and p95 2.0 s; with 1 thread, 85 calls/s and p95 0.86 s |
| Query queue on (select + group level; wait at most 8 s) | `sql/12_resource_groups.sql` | Without it, query 101 of `rg_agents` is rejected, not queued. With it, 300 at once: 0 of 300 lost |
| At most 64 tool calls at once per MCP server, from `agent.yaml` | `mcp_server/server.py`, `mcp_server/agent.yaml` | Before, anyio's default thread pool (40) set this by accident |

## Fixed tools, 300 agents, steady at the budget maximum

Full path: chat backend (budgets, number check, answer log) -> our MCP server (stdio) -> gateway
`EXECUTE AS` each agent -> secure views -> call log. "Tool" = from the model asking for a tool
until it has the result. "Question" includes 1.5 s of stub model time per round (2-3 rounds).

| Setting | Run | Tool p50 | Tool p95 | Tool p99 | Failed questions | Tool calls/s | StarRocks CPU median / max |
|---|---|---:|---:|---:|---:|---:|---:|
| Start of card: queue off, default threads | 3 min | 10.5 s | 14.5 s | 14.9 s | **3,155 questions** | 35.7 | 993% / 1,447% |
| + 1 pipeline thread | 3 min | 1.14 s | 4.96 s | 5.69 s | 0 | 58.5 | 824% / 1,864% |
| + query queue (**final**) | 2 min | 0.13 s | 1.88 s | 2.61 s | 0 | 58.0 | 481% / 1,516% |
| + query queue (**final**) | 3 min | 0.11 s | **0.72 s** | 1.14 s | 0 | 58.5 | 534% / 979% |
| + query queue (**final**) | 3 min | 0.06 s | **0.17 s** | 0.42 s | 0 | 58.4 | 404% / 533% |
| final, but v1 group queue (option a) | 3 min | 0.06 s | 0.15 s | 0.45 s | 0 | 58.5 | 385% / 923% |
| final, fewer queue slots (v2 level 2) | 2 min | 0.23 s | 2.17 s | 3.16 s | 0 | 58.3 | 655% / 912% |
| final, agents **not** in `rg_agents` | 2 min | 0.33 s | 5.80 s | 6.73 s | 0 | 58.2 | 734% / 1,192% |

Tool latency covers calls that returned; a call the chat gave up on (15 s tool timeout) is in
"Failed questions". The start-of-card row's tool p95 is therefore too low, not too high.

The three final runs differ: the slow one had CPU peaks of 1,516% against 533-979% in the
others. The cause was not proven; background work from the stream (compaction) is the likely
one. "Fewer slots" was worse, so the default (`query_queue_v2_concurrency_level` 4) stays.

**Rate sweep** (queue off, 1 thread, 2 minutes each): 2 questions a minute per agent: 11.6 tool
calls/s, p95 0.085 s; 4 a minute: 23.2/s, p95 0.089 s; 6 a minute: 34.8/s, p95 0.095 s. A busy
day is 20 questions per agent, far below these rates.

## 300 agents in the same second (burst)

| Path | Queue | Errors | p95 | Last one done |
|---|---|---:|---:|---:|
| Tool SQL straight to StarRocks (300 connections) | off | **195 of 300** "Exceed concurrency limit" | 3.0 s | 3.0 s |
| Tool SQL straight to StarRocks | on | 0 of 300 | 4.5 s; 6.5 s with the stream | 6.7 s |
| Tool SQL straight to StarRocks | on, v1 group queue (option a) | 0 of 300 | 5.7 s | 5.8 s |
| Full path, 300 questions | off | 0 (the 64-call cap kept StarRocks under 100) | tool 3.4 s, question 7.5 s | 8.1 s |
| Full path, 300 questions | on | 0 | tool 4.9 s, question 8.6 s | 9.6 s |

Everyone gets an answer; the last ones wait up to about 10 s on one laptop. A burst is not held
to the 1 s target here (card decision).

## Which queue: v2 slots (b) or the v1 group queue (a)

Both stop the rejections and both kept 300 agents at the budget maximum at 0 errors. v1 (one run:
p95 0.15 s; burst p95 5.7 s) is inside the spread of the three v2 runs (0.17-1.88 s; burst
4.5-6.5 s), so one laptop cannot pick a winner on speed. **Chosen: v2**, the 4.1 default: no FE
config change and no restart. v1 would make `rg_agents`' own `concurrency_limit` the queue
(v2 does not enforce it, StarRocks issue #79822); switch to v1 only if a per-group cap matters
more than staying on the default. To measure v1: `enable_query_queue_v2 = false` in
`config/starrocks/fe.conf` and a restart (done for this run, then set back).

## Agents writing their own SQL (pitch scenario, not our design)

Each of 60 agents logged in as its own read-only SQL user and sent 10 varied ad-hoc queries a
minute on its secure views (12 templates: filters, joins, groupings, top-N, recent
transactions), next to the 300 fixed-tool agents at the budget maximum. Queue on.

- Fixed-tool questions: 7,540 of 8,917 failed (tool timeout 15 s). Agent-written SQL: 1,835
  queries, 35 refused after 8 s in the queue, p50 4.4 s, p95 7.6 s. Finance report p95 8.8 s.
  StarRocks CPU median 1,015%.
- Why: 2 of the 12 templates read raw transactions (294M rows) through the security view:
  2.2 s and 0.84 s each, alone. The other 10 take 28-95 ms; a fixed tool call takes 60-110 ms.
  The view's security fence stops the agent's date filter from reaching the scan
  (`sql/08_security.sql`).
- In this run the SQL agents started with the warm-up and stopped 30 s before the end (a load
  tool bug found in review, now fixed); the fixed-tool failures happened during the overlap.
- With the queue off, the same mix also got 114 "Exceed concurrency limit" errors and 171
  "Memory of rg_agents exceed limit" errors (a separate 150-agent probe).

Free SQL lets one curious agent spend what 30 fixed questions cost, and the queue is shared. Our
assistant has fixed tools only (ADR 0003), so this load cannot come from it.

## Finance keeps working

Finance's 12-month residual report (`sv_fin_earnings`, as `finance_demo`), run again 5-10 s
after each one finished:

| While | Runs | p50 | p95 | Errors |
|---|---:|---:|---:|---:|
| Alone (stream on) | 18 | 0.10 s | 0.18 s | 0 |
| 300 agents at the budget max, agents in `rg_agents` (two runs) | 22 + 22 | 0.09 s, 0.05 s | 0.67 s, 0.09 s | 0 |
| 300 agents at the budget max, v1 group queue (option a) | 18 | 0.04 s | 0.19 s | 0 |
| 300 agents at the budget max, agents **not** in `rg_agents` | 15 | 0.19 s | 2.19 s | 0 |
| Pitch scenario (60 agents writing SQL) | 17 | 2.7 s | 8.8 s | 1 |

In the runs before the review fix, the finance and CPU samplers also ran during the 30 s warm-up
and the drain at the end, which pulls those medians toward idle; the load tool now counts only
the measured window (the option (a) rows use the fixed tool).

The resource group protects finance and the agents themselves: without it, finance p95 went from
0.67 to 2.19 s and the agents' p95 from 0.72 to 5.80 s.

## Live data during the storm

- Freshness during the final run (80 marked transactions, `scripts/freshness.py`): p50 12.5 s,
  p95 24.4 s, worst 25.5 s; 0 missing. Target: under 5 minutes (success criterion 3).
- `make stream-check` after: `OK: sent = loaded + rejected + filtered + waiting`.

## The five business questions, cold and warm

agent_0054, whole tool call through the gateway (connect, `EXECUTE AS`, query, close). Cold = the
first call after a StarRocks restart; warm = median of the next 10.

| Question (tool) | Cold | Warm |
|---|---:|---:|
| What did I earn in November? (`get_my_earnings`) | 591 ms | 100 ms |
| Top 5 merchants (`get_my_top_merchants`) | 156 ms | 111 ms |
| Last 12 months (`get_my_earnings_trend`) | 80 ms | 70 ms |
| By processor (`get_my_earnings_by_processor`) | 102 ms | 74 ms |
| Compare two months (`compare_my_months`) | 77 ms | 59 ms |

Before the restart, alone on an idle cluster, every tool call took 30-40 ms (connect 4 ms,
`EXECUTE AS` and the identity check 3 ms, query 25 ms, query id 3 ms).

## Cost of security

`make security-test` (`scripts/time_secure_views.py`), agent through the secure views vs root on
the tables, median of 10:

| Question | Agent, view | Root, tables |
|---|---:|---:|
| November commission by merchant | 0.03 s | 0.01 s |
| 12 months of commission | 0.02 s | 0.01 s |
| November sales by merchant (raw transactions) | 0.40 s | 0.02 s |
| One merchant's last 20 transactions | 0.08 s | 0.03 s |

Where it goes, for the earnings question: the MV alone 4.7 ms; with the security fence (the
filter cannot be pushed down) 9.1 ms; with the identity join on `current_user()` 23 ms. A copy
of the MV sorted by agent brought it to 15 ms (tested, not built: a change to the money MV).
After the heavy load runs, one of four `make security-test` runs had a worst view run of 1.10 s
(target 1 s); the other three: 0.60, 0.47, 0.37 s.

## Where the time goes, and what would make it faster

- The database CPU is the ceiling: about 85-100 tool calls a second on 10 laptop cores. Logins
  are not (7 ms), the call log is not (0.8 ms per event, 1,600 events/s), the MCP server is not.
- More BEs: StarRocks spreads the scans; a real cluster has several machines.
- Sort the earnings MV by agent (23 -> 15 ms per query, above).
- Keep agent-written SQL out of the shared cluster (ADR 0003), or give it its own group with a
  small CPU share and its own queue.

## Claude API at 300 agents (not load-tested: stub model)

From the Claude docs (rate limits, pricing, prompt caching; read Dec 6, 2026):

| | Start tier | Build | Scale |
|---|---|---|---|
| Requests a minute (Sonnet 5.5) | 4,000 | 10,000 | 13,000 |
| Input tokens a minute (cache reads not counted) | 2M | 5M | 10M |
| Monthly spend cap | $500 | $1,000 | $200,000 |

- 300 agents at the budget maximum = 3,000 questions a minute = about 7,500 model calls a minute:
  more than Start allows. 300 questions in one minute (about 750 calls) fits Start. Sudden bursts
  can hit ramp limits (429 `ramp_limit_exceeded`); the step size is not published.
- Measured cost per question (cards 4.1-4.3, Sonnet 5.5, effort low): $0.0024-0.0064. Haiku
  5.5 costs about 0.055x (list prices: input $0.10 vs $2, output $0.50 vs $10 per million
  tokens), but failed the 4.1 stability sweep, so the model stays Sonnet.

| A month, 300 agents | Sonnet 5.5 | Haiku 5.5 (if it passed the eval) |
|---|---:|---:|
| Typical: 20 questions a day, 30 days | $430-1,150 | about $25-63 |
| Working days: 5-10 questions a day, 22 days | about $80-420 | about $4-23 |
| Worst the budgets allow: 200 a day, 30 days | $4,300-11,500 | about $240-630 |
- Production: Build or Scale tier, the chat key in its own workspace with a spend limit (owner
  step T34), and the prompt cache warmed before the morning peak.

## How the runs were made

- `make load-test ARGS="--shape steady --minutes 3 --warmup 30 --finance-every 10"` (final runs);
  `--shape burst`; `--layer db` (tool SQL without the server); `--sql-agents 60` (pitch
  scenario); `--per-minute N` (sweep). Stream: `make stream DURATION=... RATE=250`.
- Settings changed only for a run (fewer queue slots; agents taken out of `rg_agents`) were set
  back after it and checked.
- A mistake caught during the card: one run series turned the queue off on exit a few seconds
  after the final settings were applied, so four runs believed to have the queue on had it off.
  They were run again with the setting checked before each run; only the re-runs are in the
  tables above (the queue-off mixed run is the "queue off" line under the pitch scenario).
