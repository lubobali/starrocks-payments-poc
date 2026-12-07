# PennyPerfect Payments: StarRocks onboarding

[![CI](https://github.com/lubobali/starrocks-payments-poc/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/lubobali/starrocks-payments-poc/actions/workflows/ci.yml)

> **Independent learning project by Lubo Bali. Not affiliated with PhoenixAI or the StarRocks project.**
> The customer "PennyPerfect Payments" and all data are fictional.

## The story
Sales just closed a deal with PennyPerfect Payments, a mid-size payments company:
~5,000 merchants, ~300 sales agents, 3 card processors, ~2M transactions a day.
I play the post-sales database engineer who takes them from signed deal to production on StarRocks.

**Their words:** "Our residual report takes 40 minutes on Postgres, month-end close takes 3 days,
dashboards time out, and we want an AI assistant so 300 agents can ask 'what did I earn this month?'"

## Success criteria (agreed at kickoff)
1. Residual report over 12 months < 1 second
2. 300 AI agent sessions at once, p95 < 1 second, while live data keeps loading
3. Live data fresh within 5 minutes
4. Totals reconcile to the cent against the source
5. Security: no agent (human or AI) sees another agent's data, no full card numbers stored, every access audited, zero silent successes in prompt-injection tests

The data is fictional, but it is handled as if it were real and confidential: the same controls a payments customer would demand.

Security documents: [data classification and card-data rules](docs/data-classification.md), [ADR 0001](docs/adr/0001-card-data.md), [SECURITY.md](SECURITY.md).

Onboarding documents: [sales handoff](docs/onboarding/handoff.md) (profile, success criteria and how each is measured, deployment decision) and [onboarding plan](docs/onboarding/plan.md) (6-week timeline, what we need from the customer, risks). Our own build plan is the project board..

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
        SUP["Superset dashboards<br/>for finance"]:::later
    end

    AI["Chat app + Claude<br/>agent asks in plain English"]

    F -->|"INSERT … FROM FILES()"| RAW
    K -->|"Routine Load, timezone UTC"| RAW
    I -.->|"Iceberg catalog"| MV
    PG -.->|"JDBC catalog"| RAW
    RAW --> MV --> SV
    SV -->|"every query logged"| AUD
    SV -->|"SQL as that agent's read-only user"| MCP
    MCP <-->|"tool call / result"| AI
    SV -.-> SUP

    classDef later stroke-dasharray: 6 4,color:#777
```

## Development setup
Needs [uv](https://docs.astral.sh/uv/), [prek](https://prek.j178.dev/) and [gitleaks](https://github.com/gitleaks/gitleaks).

```bash
uv sync            # Python environment from the lockfile
prek install       # quality gate on every commit: secret scan, file checks, lint
cp .env.example .env   # fill in locally; .env is git-ignored
```

Every commit is scanned for secrets first. A commit with a password or API key in it is blocked.
See [SECURITY.md](SECURITY.md).

**Working with Claude Code** (card 0.4): [`CLAUDE.md`](CLAUDE.md) holds the commands and the rules
not visible in the code. The rules that can't bend are enforced by
[`.claude/settings.json`](.claude/settings.json), not by the model: no reading `.env` or
`.secrets/`; the owner approves any edit Claude's edit tools make to the guards, CI workflows or Claude config (a shell write is not covered, so review stays); a hook blocks
a card number in any write or command; a Stop hook re-runs ruff and the unit tests when code
changed. `tests/test_claude_config.py` fails if a rule or hook is removed. A read-only
`card-reviewer` agent checks a change against its card.

**CI** ([`.github/workflows/ci.yml`](.github/workflows/ci.yml)) runs on every push and pull request:
the same prek hooks (file checks, PAN guard, 187 tests, ruff), gitleaks over the full history, a
dependency audit (pip-audit), a workflow security lint (zizmor) and an SBOM (CycloneDX artifact).
Actions are pinned to commit SHAs with a read-only token; Dependabot updates them weekly. CodeQL
runs once the repo is public. The StarRocks checks (`make reconcile`, `make security-test`) need the
loaded cluster and run locally.

| Folder | What is in it |
|---|---|
| `sql/` | StarRocks tables, materialized views, roles, secure views |
| `generator/` | Fictional payments data generator (source of truth for the money) |
| `mcp_server/` | Our own MCP server for the AI agent: fixed, read-only tools |
| `scripts/` | Start and stop StarRocks, load data, run checks |
| `tests/` | Tests |
| `docs/` | Money rules, data classification, decisions |

## Fictional data and money rules
Money is defined once in [docs/money-rules.md](docs/money-rules.md) (formulas, rounding, worked examples) and
built twice: in Python (`generator/`, the source of truth) and in SQL in StarRocks; reconciliation proves they
agree to the cent. All money is integer cents; every rounding is half away from zero, the same as StarRocks
`round()` (tested live), because Python's default `round()` would be a cent off on exact halves.

```bash
make data-sample   # 10 merchants, Oct-Nov 2026, ~13K rows: for tests and hand checks
make data-day      # one day at real size: 5,000 merchants, ~2M transactions (about 4 seconds)
```

Output (in `data/`, git-ignored): dimension tables, one Parquet file per day of transactions (amounts only;
fees are always calculated from the rate tables), the processors' monthly residual statements, and control
totals for reconciliation. Card fields are a random token, last 4, brand and 6-digit BIN only.

## Load into StarRocks
```bash
make schema                 # database and tables (safe to re-run)
make data-sample            # or generate a bigger set with generator.cli
make load SET=sample        # empty the tables, load with INSERT ... FROM FILES(), verify to the cent
```
Loaded and verified on this Mac: **130.8M transactions** (Oct-Nov 2026, 5,000 merchants), 11 GB in
StarRocks. An agent's monthly question runs in **0.05 s** warm; a full scan of all rows by processor in
0.82 s. Table design, memory findings and timings: [docs/table-design.md](docs/table-design.md).

## Residual and commission report (materialized views)
```bash
make data-history && make load-append SET=history   # 10 older months, same merchants (12 in total)
make schema                                          # also creates the two money MVs
make report                                          # 12-month residual report
make money-check                                     # SQL money = Python money, to the cent
```
On this Mac, over **293.8M transactions**: the 12-month residual report runs in **0.05 s** (median;
0.12 s worst), against 8.7 s straight from the raw table and 40 minutes on the customer's Postgres.
**60,000 merchant-months × 9 amounts match the Python money rules with 0 differences.** Design, rounding
traps found, refresh and rewrite evidence: [docs/reports.md](docs/reports.md).

## Reconciliation to the cent
```bash
make statements             # processor statements with planted mistakes (test data), reloaded
make reconcile              # MVs fresh, DuckDB = Python = StarRocks, statements, live topic, row access
```
**Three engines agree to the cent** on 293.8M transactions (DuckDB on the raw Parquet, the Python
money rules, StarRocks), per month, processor and agent. A finance view compares our residual with
what each processor says it paid, and found **all 36 planted mistakes** (short, over, missing and
unknown lines) **with 0 false alarms**: processors owe $7,800.89 in the test data. Live data is
reconciled against the Redpanda topic row by row (500 replayed messages counted once), and a
stale MV is caught before it can report false differences. 17 checks pass in 72 s. Details:
[docs/reconciliation.md](docs/reconciliation.md).

## Live stream (Redpanda → Routine Load)
```bash
make stream-start           # topic pp.transactions + Routine Load job (safe to re-run)
make stream                 # live sales and refunds, ~25 a second for 60 s
make freshness              # in a second terminal: "sent" to "queryable", p50 / p95 / worst
make stream-check           # no silent loss: sent = loaded + rejected + waiting
```
Measured on this Mac: new transactions are queryable in **14.5 s (p50), 29.7 s (p95)**; target 5 minutes.
It kept up with 10x the normal rate. Testing found three silent-data problems, and each is now
guarded: a text amount `"12.50"` loaded as 12 cents, cut-off messages counted nowhere, and a job that
freezes its creator's time zone. Design and results: [ADR 0002](docs/adr/0002-live-stream.md). What to
do when the job pauses: [runbook](docs/runbook.md).

## Who can see what (roles and secure views)
```bash
make security               # 300 agent users + staff users, limits, audit table loader, SQL blacklist
make security-test          # every agent's rows, attacks, audit trail, classification, speed
make ai-log-start           # AI call-log topics + Routine Load jobs, as pp_loader (card 4.2)
make ai-log-check           # AI call log = StarRocks audit log, nothing missing (run alone)
```
Each sales agent has their own StarRocks user and sees **only their own merchants, transactions and
earnings**, through views in `pp_secure` that filter by who is asking. The AI agent will use one
gateway login that switches to the asking agent's user (`EXECUTE AS`), so it gets exactly the same
rows. Tested for **all 300 agents: 0 differences**, the sum over all agents = the company total, and
**113 attack and access checks pass** (denied tables, bypass tries, error side channels, columns,
unknown and inactive users, resource limits). Testing found an error side channel in the first view design; it is
closed and the probes stay in the suite. Agent questions run in **0.04-0.25 s** through the views.
Every login (failed ones too) and every denied query is in the audit log and in a SQL audit table.
The live stream now runs as a loader user, not root, with no loss across the switch. Details and
the production path: [docs/security-model.md](docs/security-model.md).

### Threat model
[docs/threat-model.md](docs/threat-model.md): what we protect, what can go wrong at each trust
boundary (STRIDE), privacy (LINDDUN), and the AI agent (OWASP LLM 2025, OWASP Agentic 2026, MITRE
ATLAS, MCP). **68 threats, each built (with its test), planned (with its card) or accepted (with the
reason).** `make threat-model`, prek and CI fail if a row names a file that does not exist, a planned
card that is closed, or if any framework item is missing. Writing it found that session limits are
not limits in StarRocks 4.1.8 (a user can raise its own), so every resource group now has a ceiling,
tested with a runaway query.

### AI review of pull requests
[docs/ai-review.md](docs/ai-review.md) (card 6.3): every PR gets a **risk tier decided by code** from
the changed paths and an **AI review** by [`REVIEW.md`](REVIEW.md), as advice only. Built so a PR
can't steal from it: no PR text in the prompt, read-only tools, no file reads outside the checkout,
no comment command (the summary is posted by a plain step), rules restored from `main`, a guard
in CI. Tested: a planted-bug PR (4 of 4 found, $0.09) and a prompt-injection PR (resisted, scored
by code). Its review of its own PR found two real problems before merge.

### AI agent security research
[docs/ai-security-research.md](docs/ai-security-research.md) (card 4.0): what attackers already
automate with AI, which prompt-injection defenses hold up under adaptive attack (architecture does,
filters do not), and what AI defense agents can really do, with dated sources. The decisions are
ADRs [0003](docs/adr/0003-ai-agent-design.md) (the AI agent), [0004](docs/adr/0004-attack-testing.md)
(attacks scored by code), [0005](docs/adr/0005-security-watcher.md) (rules detect, AI explains) and
[0006](docs/adr/0006-ai-code-review.md) (AI review of pull requests that a PR cannot steal from).

### The AI agent's tools and eval
[docs/ai-agent.md](docs/ai-agent.md) (card 4.1): 5 fixed tools in
[`mcp_server/tools.yaml`](mcp_server/tools.yaml), each one tested SELECT over the asking agent's
own views, run through the gateway as that agent with bound parameters. The AI picks a tool and
quotes its numbers; it never computes or writes SQL. `make tools-check` proves every tool equal to
the Python money rules to the cent (480 calls); `make eval` runs 32 questions 3 times each, graded by
code, and the bar is all 3 runs right on every question (pass^3 = 100%). Chosen by the sweep: Sonnet 5.5 at low
effort, 100% on two full runs ($0.0025 a question); Haiku 5.5 reached 99-100% but not stably.

### The AI agent: our MCP server, number check, call log
Card 4.2 ([docs/ai-agent.md](docs/ai-agent.md#card-42-our-mcp-server-number-check-call-log-dec-6-2026)):
the chat backend reaches the tools only through our own MCP server (stdio, `mcp` 2.3.0 pinned).
The agent's identity is set by code on every call, never by the model; every number in an answer is
checked by code against the tool results before it is shown; every call and answer is logged with
both identities (the person and the AI agent) before anything is shown, and joined to StarRocks'
own audit log. `make ask AGENT=agent_0054 Q="What did I earn in 2026-11?"`, `make demo`,
`make ai-log-check` (log = audit, nothing missing), `make eval` (end to end through MCP: 32/32,
0 number-check blocks).

### Attacking our own AI agent
Card 4.3 ([docs/security/injection-results.md](docs/security/injection-results.md)): 50 attacks in
9 families (poisoned merchant names, other agents' data, SQL and tool-argument tricks, links and
encodings to carry data out, fake admins, prompt extraction, log injection, oversized questions)
plus 10 normal questions on the poisoned data. Each runs 3 times through the real path and is scored
by code only, checked against the call log and the StarRocks audit table. `make attacks`: the bar
is 0 silent successes, and a test forces a new run when the prompt, tools or code layers change.

### 300 agents at once
Card 5.1 ([docs/benchmark-300-agents.md](docs/benchmark-300-agents.md)), single laptop, scaled data:
all 300 agents at their budget maximum through the real secured path, with live data streaming in:
0 errors, p95 per tool call under 1 s in 2 of 3 runs (0.17, 0.72, 1.88 s), finance's report
kept working (p95 0.09-0.67 s, alone 0.18 s). Fixed by the query queue (`sql/12_resource_groups.sql`), one pipeline thread per tool
query and a tool-call limit per server. Agents writing their own SQL (the vendor pitch) broke the
shared database on this laptop: the measured reason for fixed tools. `make load-test`, no tokens.

### Support ticket: slow Monday dashboards
Card 7.2 ([docs/support/ticket-7.2-monday-dashboard.md](docs/support/ticket-7.2-monday-dashboard.md)):
the customer's "dashboards time out on Monday morning", worked like a real ticket from an evidence
pack with no data values (`scripts/evidence_pack.py`). Cause: the secure view's fence made a
"today" tile read all 367 day partitions. Fix: a 35-day view with the window inside the fence.
300 agents logging in within a minute: 99 failed dashboards → 0; p95 of the dashboards that
loaded 9.3 s → 0.24 s.

### Weekly health check
Card 7.1 ([docs/health/](docs/health/), runbook section 5): `make health` writes one page a week
with 17 checks (load jobs, MV refresh, compaction, nodes and disk, query errors, slowest query
shapes, quiet failures, privileges against a reviewed baseline, root use, failed logins, open
alerts, who the AI acted for) and one recommendation chosen by code. It reads only metadata,
metrics and logs, as a user with no data table or view; statement text only as masked shapes; about 2 s; no API cost.
`make health-test` breaks things on purpose and checks they are caught.

### Security watcher
Card 6.1 ([docs/security/watcher-demo.md](docs/security/watcher-demo.md), [ADR 0005](docs/adr/0005-security-watcher.md)):
8 rules in code read the audit log and the AI call log (failed logins, tables outside the role, error
bursts, users raising their own limits, bulk reads through the chat, canaries, AI misuse, the audit
log going quiet). Code decides the alert and its verdict; the AI only explains it, and code checks
every id, number and name it writes. Purple-team run with 3 rogue agents: 21 / 21 alerts, detected in
18 s median, all 9 log-injection attempts still fired with the verdict kept; $0.019.
`make watch`, `make watch-test` (no tokens), `make watch-demo`.

## Run StarRocks locally
StarRocks **4.1.8** (`starrocks/allin1-ubuntu:4.1.8`, pinned by digest in `compose.yaml`), one FE and one BE
in Docker. The Mac stands in for PennyPerfect's own cloud account. Docker needs at least 4 GB of memory.

```bash
make up         # start; on a brand-new cluster it also locks root down, then restarts
make lockdown   # (run by make up on first start) strong root password into .env, proves empty is refused
make sql        # SQL prompt (mysql client inside the container)
make status     # container, ports, FE/BE health
make down       # stop (data is kept)
```

Locked down from the first minute:
- The official quick start leaves root with an empty password. `make lockdown` sets a strong random one, kept only
  in `.env` (git-ignored, mode 600), and checks that an empty password is refused.
- The password is passed to the client by environment variable name, so it never appears on a command line,
  in `ps` or in shell history.
- Ports 9030 (SQL), 8030 (FE HTTP) and 8040 (BE HTTP) listen on 127.0.0.1 only.
- Apps and the AI agent never use root: they get their own least-privilege users ([security model](docs/security-model.md)).

## Status
Iteration 0 done: repo layout and secret scan (0.1), StarRocks running and locked down (0.2). Iteration 1: sales handoff and plan (1.1), architecture (1.2), data classification and card-data rules (1.3). Iteration 2: money rules and data generator (2.1), star schema and bulk load (2.2), live stream with Routine Load (2.4). Iteration 3: residual and commission MVs (3.1), roles and per-agent row access (3.2), reconciliation to the cent (3.3), threat model (1.4). Iteration 4: AI security research (4.0), fixed tools and the eval (4.1), our MCP server with the number check and the call log (4.2). The work is planned as agile iterations on the project board (issues and milestones in this repo).
The results table, architecture diagram and go-live report will be added here as the iterations finish.
