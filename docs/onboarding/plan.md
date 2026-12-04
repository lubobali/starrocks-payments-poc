# Onboarding plan: PennyPerfect Payments

> Fictional customer. Built from the [sales handoff](handoff.md). The work is tracked as cards on the
> project board; each phase below is one iteration.

## Phases
Built like a building: each phase stands on the ones below it. **v1** is the core job plus basic
security; **v2** adds deep security, AI security agents, S3 and stretch work.

| Phase | What it delivers | v1 cards | v2 cards |
|---|---|---|---|
| 0 Foundations | Repo with a secret scan on every commit; StarRocks running and locked down | 0.1, 0.2 | full CI |
| 1 Handoff and security design | This plan, the architecture, data classification and card-data rules | 1.1, 1.2, 1.3 | 1.4 threat model |
| 2 Data onboarding | Money rules spec, generator, star schema and bulk load, live stream | 2.1, 2.2, 2.4 | 2.3 Iceberg on S3 |
| 3 Correct and secure data | Materialized views, roles and per-agent row access, reconcile to the cent | 3.1, 3.2, 3.3 | |
| 4 Secure AI agent | Business views, fixed tools, our own MCP server, number check | 4.1, 4.2 | 4.0 research, 4.3 attack set |
| 5 Prove it | Benchmark against success criteria 1 and 2, through the secured path | 5.1 | |
| 6 AI security agents | Watcher and red-team agents | | 6.1, 6.2, 6.3 |
| 7 Operate | Health check, a "slow Monday" support ticket | 7.1, 7.2 | 7.3 incident drill, 7.4 runbook |
| 8 Go-live | Product feedback, go-live report, video | 8.1, 8.2, 8.3 | |
| 9 Stretch | | | 9.1 JDBC Postgres, 9.2 shared-data, 9.3 Superset |

## Risks
| Risk | What could happen | Mitigation | Card |
|---|---|---|---|
| Data volume on a laptop | 1.1B rows do not fit in 6 GB | Load a scaled set, report row count and hardware next to every number | 2.2, 5.1 |
| Primary Key memory | Primary Key tables keep an index; a big one uses a lot of memory | Keep the key small; check memory after load | 2.2 |
| Wrong month for late events | Routine Load uses the cluster timezone (default Asia/Shanghai), so events near midnight land in the wrong day or month | Set the load timezone to UTC; test events at 23:59 on month-end | 2.4 |
| Money logic drift | SQL and the spec slowly disagree | Build the money logic twice (Python and SQL) and reconcile to the cent on every run | 2.1, 3.3 |
| No native row-level security in open-source StarRocks | An agent sees another agent's data | Secure views filtered by the logged-in user; tests per agent; per-agent views add up to the company total | 3.2, 3.3 |
| AI agent leaks data or invents numbers | Wrong earnings shown, or another agent's data | Our own MCP server with fixed read-only tools; SQL does the math; the number check blocks any number not in the tool output | 4.1, 4.2 |
| Official StarRocks MCP server | It defaults to root, one shared account, and has open security issues | Do not use it for agents; build our own small server | 4.2 |
| Materialized view not used | Queries miss the MV and stay slow | Check rewrite with EXPLAIN; keep MVs fresh | 3.1 |
| JDBC catalog is Beta | Postgres connection breaks | Stretch only; copy dimensions on a schedule if used | 9.1 (v2) |

## Assumptions (until the kickoff questions are answered)
- Month-end cut-off is **UTC midnight**.
- Money is stored in **integer cents or DECIMAL**, never floats; rounding happens per transaction, never on totals.
- The 3 processors' data arrives as files for history and as a stream for new transactions.
- Agents log in as themselves; each agent sees only their own merchants and earnings.
- No full card numbers or CVV are ever received or stored: only a token, the last 4 digits, brand and BIN.
- 18 months of history is required.

## Out of scope for this PoC
- A real AWS deployment (v1 uses no AWS; v2 adds one S3 bucket only).
- Multi-node clusters and high availability (sized on paper, not built).
- Billing, contracts and pricing.
- Real merchants, real card data or real processor rates: everything is fictional.
- A custom web app. The demo uses Claude Desktop with our MCP server, plus terminal proofs.
