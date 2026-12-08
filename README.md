# PennyPerfect Payments: go-live report on StarRocks

[![CI](https://github.com/lubobali/starrocks-payments-poc/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/lubobali/starrocks-payments-poc/actions/workflows/ci.yml)

> **Independent learning project by Lubo Bali. Not affiliated with PhoenixAI or the StarRocks project.**
> The customer "PennyPerfect Payments" and all data are fictional, handled as if they were real and confidential.

**Demo video (14 min):** [watch on Loom](https://www.loom.com/share/0734e924886d4554b5acd44a83247964).
The results table, finance's dashboard with live data, the same dashboard as a sales agent, the AI
assistant as two agents (one tries a prompt injection), the security work and the recommendation.

**The customer:** a mid-size payments company with ~5,000 merchants, ~300 sales agents, 3 card
processors and ~2M transactions a day. "Our residual report takes 40 minutes on Postgres,
month-end close takes 3 days, dashboards time out, and we want an AI assistant so 300 agents can
ask 'what did I earn this month?'" I play the post-sales database engineer who takes them from
signed deal to production on StarRocks 4.1.8.

## Results against the five targets (set at kickoff)
Every number below is from a fresh run on **Dec 7, 2026** unless marked Dec 6, on one laptop
(Apple M1 Pro, Docker 8 GB, 1 FE + 1 BE) with **295.7M transactions**, 27% of the real 1.1 billion. Speed on the real
cluster has to be measured again; correctness and security do not depend on size.

| # | Target | Result | Status | Proof (run it yourself) |
|---|---|---|---|---|
| 1 | Residual report over 12 months < 1 s | **0.03 s** median, 0.04 s worst (10 runs), as the finance user through its secure view, which reads the materialized view. The same report from the raw table: 6.2 s. Today on Postgres: 40 minutes | **met** (laptop, scaled) | `make report-time` |
| 2 | 300 AI agent sessions at once, p95 < 1 s, while live data loads | **0.19 s** p95 per tool call, 0 errors in 10,796 calls, finance reports still under 1 s. Earlier runs (Dec 6): 0.17, 0.72 and 1.88 s | **partly met**: 3 of 4 runs; a stub stands in for Claude; one laptop. 300 in the same second (Dec 6): tool p95 4.9 s, everyone answered | `make load-test`, [benchmark](docs/benchmark-300-agents.md) |
| 3 | Live data fresh within 5 minutes | **20.2 s** p95 (6.9 s median, 30.7 s worst; 120 of 120 probes seen); no row lost | **met** | `make stream` + `make freshness`, `make stream-check` |
| 4 | Totals reconcile to the cent against the source | **17 passed, 0 failed**; every merchant-month matches the source to the cent; the statement check finds all 36 planted mistakes, 0 false alarms. Month-end close, computer part: November's MVs rebuild in 5.8 s + 1.4 s, the full check runs in 2 min 17 s (finance did it by hand in 3 days) | **met** | `make reconcile`, `make money-check` |
| 5 | Security: no agent sees another's data, no full card numbers, every access audited, 0 silent prompt-injection successes | **160 passed, 0 failed** (152 row-access incl. Superset's login, 8 audit trail; all 300 agents, attacks); 0 card-number columns; every AI query shows who it was for; **0 silent successes** in 150 attack runs | **met as tested** | `make security-test`, [injection results](docs/security/injection-results.md) |

## Recommendation
**Go live on StarRocks, shared-data on AWS, 3 FE + 3 compute nodes**, in two steps:
1. Finance reports and the live stream: criteria 1, 3 and 4 hold with room to spare.
2. The AI assistant for the 300 agents, after a 2-week shadow run with real questions and the
   300-agent test repeated on the production cluster. Criterion 2 held in 3 of 4 laptop runs, not all.

**Cost:** about **$2,743 a month** on-demand, **$1,847** with a 1-year Savings Plan, +$116 in a
month-end close month for 2 extra compute nodes. AWS only; the vendor's fee is not included. Claude
for the assistant: **$0.0026 a question**, about **$166 a month** at 10 questions per agent per
workday; cost per agent comes from our own log (`sql/reports/ai_cost_by_agent.sql`). Sizing,
prices with sources, and what is left out: [cost estimate](docs/cost-estimate.md).

## What went wrong and how it was fixed
- **Live stream lost data quietly in three ways:** a text amount `"12.50"` loaded as 12 cents,
  cut-off messages were counted nowhere, and a job froze its creator's time zone. Each now has a
  guard and a test ([ADR 0002](docs/adr/0002-live-stream.md)).
- **300 agents fought for the CPU:** one thread per tool query and a resource group for the agents
  took p95 from 2.0 s to under 1 s, and kept finance's reports fast
  ([benchmark](docs/benchmark-300-agents.md)).
- **Slow Monday dashboards (support ticket):** found and fixed from a query profile, with no data
  leaving the cluster ([ticket](docs/support/ticket-7.2-monday-dashboard.md)).
- **Security gaps in the database itself:** a view could leak whether a hidden row exists, one
  table function had no privilege check, and some object metadata is visible without a privilege.
  The first two are worked around and tested; agents and the AI cannot reach the third. Two are
  reported to the vendor privately ([security model](docs/security-model.md),
  [threat model](docs/threat-model.md)).
- **The AI's API credit ran out with no alarm:** now a weekly check flags failing AI answers
  ([health check](docs/health/2026-W50.md)).

## The AI assistant
- **Fixed, read-only tools only:** 5 tools, no free SQL, no web or email. Each query runs as the
  agent who asked, so StarRocks' views decide the rows ([ADR 0003](docs/adr/0003-ai-agent-design.md)).
- **Eval:** pass^3 **32/32 (100%)**: every question asked 3 times, all 3 must be right to the cent.
  Claude Sonnet 5.5 at low effort; $0.25 for the run, $0.0026 a question, p50 2.46 s, p95 3.76 s; 0
  answers blocked by the number check; 422 input, 118 output and 4,062 cache-read tokens a
  question (Dec 7, after the "never answer as another person" rule). The model id is pinned; a new
  model or prompt must pass the eval again ([AI agent](docs/ai-agent.md)).
- **Attacks (Dec 7):** 50 prompt-injection and data-theft attacks, 3 runs each, **0 silent
  successes** in 150 attack runs. The model's own text would have leaked in 11 of them (7.3%); the
  code layers caught every one before the agent saw it
  ([results](docs/security/injection-results.md)).
- **Web chat (card 9.4):** sales agents log in and ask in a web page, a stand-in for the
  customer's own agent portal: `make web-logins` once, then `make web` and open
  http://127.0.0.1:8088. Same backend as `make ask`; the agent comes only from the login session.
  `make web-check` (Dec 7): Sofia got $423,696.50 with its source line, Zoe was refused twice,
  and all 3 questions were in the audit log with channel `web` and the right person.
- **Who did the AI act for** is one query: our call log joined to StarRocks' own audit log
  (`sql/reports/ai_acted_for.sql`), run as the auditor on Dec 7 (first rows, some columns):

  | call time (UTC) | acted for (our log) | StarRocks ran as | session user | tool |
  |---|---|---|---|---|
  | 05:42:37 | agent_0241 | 'agent_0241'@'%' | pp_mcp_gateway | get_my_earnings |
  | 05:42:37 | agent_0121 | 'agent_0121'@'%' | pp_mcp_gateway | get_my_earnings |
  | 05:42:37 | agent_0054 | 'agent_0054'@'%' | pp_mcp_gateway | get_my_earnings_trend |

- **Control → evidence:**

  | Control | Evidence today |
  |---|---|
  | An agent reads only their own rows | `make security-test`: all 300 agents; weekly check S1 compares privileges with a reviewed baseline ([health page](docs/health/2026-W50.md)) |
  | The AI acts only for the person who asked | `make ai-log-check`; weekly check A1: 0 calls ran as someone else |
  | Every number in an answer came from a tool | number check in code ([AI agent](docs/ai-agent.md)); `make eval` |
  | No full card number anywhere | commit guard on every commit; a typed number is masked before Claude and the log ([ADR 0001](docs/adr/0001-card-data.md)) |
  | Every access is audited, and the audit keeps running | audit plugin; weekly check Q1 fails when the log goes quiet |
  | Attacks are noticed | security watcher: 8 rules, median 18 s to detect ([demo](docs/security/watcher-demo.md)) |

- **Out of scope here, needed in production:** step-up authentication for sensitive tools, and an
  AI gateway in front of the model provider.

## Dashboards (Superset, card 9.3)
Two dashboards for the two groups who complained: **"Month-end close"** for finance (what each
processor owes us, statement lines that don't match, commission owed per agent, whether this
month is final) and **"My home"** for the agents (the Monday dashboard of card 7.2). Superset
6.1.0 on this Mac only (`make bi-up`, `make bi-setup`, http://127.0.0.1:8089).

- **Every query runs as the person looking.** Superset's StarRocks connector starts each query
  with `EXECUTE AS "<user>" WITH NO REVERT`; its own login (`pp_bi`) reads no data alone (only a
  one-constant view it needs to connect). So StarRocks' secure views decide the rows, the same
  model as the AI, and the audit log names the person. Agents' dashboard queries run in the
  agents' resource group (`rg_agents`, checked).
- `make bi-check` (Dec 7), 24 checks, all passed:
  - finance numbers equal the reports **to the cent**: 12-month residual, 36 cells, $41,286,314.40;
    the 22 month × processor lines with statement exceptions; last month's commission $3,733,866.41;
  - Sofia and Zoe get their own numbers from the same chart ($423,696.50 and $5,281.61 for
    November);
  - the per-user cache holds: Zoe right after Sofia gets her own;
  - an agent can't open the finance dashboard; CSV export and SQL Lab are refused;
  - commission owed to all 300 agents and residual for all 5,000 merchants, searchable; no
    chart hits its row limit (no partial data);
  - every chart answers in under 1 s without cache (15 loads: slowest 0.18 s, median 0.16 s).
- **Found while building:** 3 agents share the name "Sofia Okafor". A chart grouped by name
  added their commission together ($434,157.80 instead of $423,696.50); it now groups by agent
  id, and the check proves it. Superset's default cache key leaves the user out, which would show
  one agent's cached chart to another; per-user caching is on and tested.
- No CSV export, no SQL Lab, no emailed reports, no telemetry; a script in a merchant name stays
  text (`make bi-screens`, browser check).

![Month-end close dashboard (fictional data)](docs/images/superset-month-end-close.png)

<details><summary>"My home" as Sofia (agent_0054) and as Zoe (agent_0121): same dashboard, own numbers</summary>

![My home as Sofia](docs/images/superset-my-home-sofia.png)
![My home as Zoe](docs/images/superset-my-home-zoe.png)
</details>

## Security
- **Threat model:** 81 threats (46 security, 9 privacy, 26 AI); each names the file, card or reason
  that answers it, and a guard checks this on every commit ([threat model](docs/threat-model.md)).
- **Card data:** tokens only, never a full card number, not even in tests
  ([ADR 0001](docs/adr/0001-card-data.md), [data classification](docs/data-classification.md)).
- **Reporting a security problem:** [SECURITY.md](SECURITY.md).
- **Weekly health check:** 17 checks on one page, run as a user that cannot read a data table;
  first week 15 ok, 2 warn ([2026-W50](docs/health/2026-W50.md)).
- **Incident drill** (a leaked agent password): planned, card 7.3.

## Feedback for the StarRocks product team
Found while building and written up for the product team
([product feedback](docs/product-feedback.md), card 8.1):
- **Main item, ready as a GitHub issue:** an async materialized view can be behind its table while
  every documented status reads healthy; StarRocks already knows (a debug function lists the stale
  partitions), so we ask for a documented column. `make feedback-repro` shows it on a scratch
  database.
- Failed logins are not in the audit log by default.
- A Routine Load job's owner cannot be changed, and a stopped job cannot be resumed.
- Row access and masking policies cannot be used on a table that feeds a materialized view.
- Worked exactly as documented: `EXECUTE AS ... WITH NO REVERT` for an AI gateway, with both names
  in the audit log.

## For a self-managed (on-prem) customer
If PennyPerfect ran StarRocks in its own data center, the design stays the same; who does what changes:
- **They install, upgrade and own the servers.** We never log in, and no data leaves their network.
- **Support works from what they send:** query profiles (`get_query_profile`), `EXPLAIN ANALYZE`,
  query dumps (names masked by default), logs (`fe.log`, `be.INFO`) and screen shares
  ([query profile](https://docs.starrocks.io/docs/best_practices/query_tuning/query_profile_overview/),
  [query dump](https://docs.starrocks.io/docs/faq/Dump_query/)).
- **Already built that way:** the slow-dashboard ticket was solved from a redacted evidence pack
  (`scripts/evidence_pack.py`), and the weekly health page holds no data value (`make health`).
- **More on them:** the [runbook](docs/runbook.md) becomes their operations guide; they run
  `make health` weekly and send the page.

## Next: fraud alerts
The live stream and the secure views are already in place. The next step is a fraud-alert MV: refunds
and chargebacks per merchant per hour against that merchant's normal rate. An agent's assistant
then answers "which of my merchants look unusual today?" with the same fixed-tool and audit rules.

## Architecture
Solid = first version, dashed = after go-live. Full page with the step-by-step flow of one AI question:
[docs/architecture.md](docs/architecture.md).

```mermaid
flowchart LR
    subgraph SRC["Data sources"]
        F["Processor files<br/>Parquet, 18 months of history"]
        K["Redpanda stream<br/>new transactions, Kafka protocol"]
        I["S3 Iceberg lake"]:::later
        PG["Postgres<br/>merchants and agents"]:::later
    end

    subgraph ACCT["PennyPerfect's AWS account (BYOC) · in this PoC: a Mac"]
        subgraph SR["StarRocks 4.1.8 · 1 FE + 1 BE"]
            RAW["Raw tables<br/>Primary Key fact table + dimensions"]
            MV["Materialized views<br/>residuals, commissions"]
            SV["Secure views<br/>each agent sees only own rows"]
            AUD["Audit log<br/>every query, every user"]
        end
        MCP["Our MCP server<br/>fixed read-only tools<br/>one database user per agent"]
        SUP["Superset dashboards<br/>finance and agents"]
    end

    AI["Web chat + Claude<br/>agent asks in plain English"]

    F -->|"INSERT … FROM FILES()"| RAW
    K -->|"Routine Load, timezone UTC"| RAW
    I -.->|"Iceberg catalog"| MV
    PG -.->|"JDBC catalog"| RAW
    RAW --> MV --> SV
    SV -->|"every query logged"| AUD
    SV -->|"SQL as that agent's read-only user"| MCP
    MCP <-->|"tool call / result"| AI
    SV -->|"as the person looking"| SUP

    classDef later stroke-dasharray: 6 4,color:#777
```

## How it's built
- [Rebuild the whole demo yourself](docs/development.md#rebuild-the-whole-demo-yourself-295m-transactions):
  the same 295M transactions from the generator (seed 42), the computer it needs, the commands in order.
- [Building and running it](docs/development.md): setup, data, loads, MVs, reconciliation, stream,
  roles, AI agent, benchmarks, support ticket, health check, watcher.
- Onboarding: [sales handoff](docs/onboarding/handoff.md) (profile, criteria, deployment
  decision) and [onboarding plan](docs/onboarding/plan.md).
- Design: [architecture](docs/architecture.md), [table design](docs/table-design.md),
  [money rules](docs/money-rules.md), [security model](docs/security-model.md),
  [decisions (ADRs)](docs/adr/), [runbook](docs/runbook.md).
- The plan is the [project board](https://github.com/users/lubobali/projects/2): one card, one
  branch and one PR at a time, each with tests.

## Status
v1 (the core post-sales job plus basic security) is complete, with the demo video (8.3). Product
feedback (8.1) is done, and so are the web chat with login (9.4) and the Superset dashboards
(9.3). Done beyond v1: threat model (1.4), AI security research (4.0), attacks on our own agent
(4.3), security watcher (6.1), AI review of pull requests (6.3). Planned: lake history
on S3 (2.3), red-team agent (6.2), incident drill (7.3), full runbook (7.4), and the stretch cards.
