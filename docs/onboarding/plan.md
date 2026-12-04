# Onboarding plan: PennyPerfect Payments

> Fictional customer. This is the plan we share with PennyPerfect after the kickoff call, built from
> the [sales handoff](handoff.md). How the work is tracked on our side is at the bottom.

## Goal
Take PennyPerfect from signed deal to production on StarRocks in **6 weeks**, meeting the 5 success
criteria agreed at kickoff: fast residual reports, 300 AI agent sessions at once on live data, fresh data, totals right to the
cent, and agents who see only their own data.

## Timeline

| Week | What happens | What PennyPerfect gets at the end of the week |
|---|---|---|
| 1 | Kickoff, design and lockdown | StarRocks running in your AWS account, locked down; architecture and data classification signed off; money rules written down for your finance lead to approve |
| 2 | Load your data | 18 months of history loaded into a star schema; new transactions arriving live, within 5 minutes |
| 3 | Make it correct and secure | Fast residual and commission reports; every agent sees only their own merchants and earnings; totals checked against your source to the cent |
| 4 | AI assistant for agents | Agents ask "what did I earn this month?" in plain English; the database does the math, the AI only reads the result; every question logged |
| 5 | Prove it and hand over | Benchmark against the success criteria, including 300 AI agent sessions at once while data streams in; health check; your team trained on the first support cases |
| 6 | Go-live | Go-live report with results for every criterion, open items and our recommendation; production cut-over |

Each week ends with a short demo and a sign-off from your side before the next week starts.

## What we need from you
- **Week 1:** answers to the [open questions](handoff.md#open-questions-for-the-kickoff-call), sign-off
  on the money rules by your finance lead, and an AWS contact who can approve access.
- **Week 2:** sample files from each of the 3 processors and access to the transaction stream.
- **Week 3:** your security lead reviews the agent access rules.
- **Week 5:** 3 to 5 agents to try the AI assistant before go-live.
- **Week 6:** the owner of each success criterion signs it off.

## After go-live (phase 2)
Agreed as next steps, not part of the 6 weeks:
- A full threat model and a measured attack test against the AI assistant.
- AI security agents: one watches the access logs for strange behaviour, one attacks the assistant on a schedule to make sure it still holds.
- Your Iceberg data lake on S3 queried directly from StarRocks.
- Dashboards for finance (Superset).
- An incident drill and a runbook for your team.

## Risks
| Risk | What could happen | How we handle it |
|---|---|---|
| Wrong month for late transactions | The stream loader uses Asia/Shanghai time by default, so payments near midnight land in the wrong day or month | Set the loader to UTC; test transactions at 23:59 on the last day of the month |
| Money logic drift | Reports slowly disagree with your finance rules | Money rules written once and approved by finance; the logic is built twice and the two are compared to the cent on every run |
| Agents see each other's data | Open-source StarRocks has no built-in row-level security | Secure views filtered by the logged-in agent, tested for every agent; all agents' views must add up to the company total |
| AI assistant gives wrong numbers or leaks data | Wrong earnings shown, or another agent's data | The assistant can only call fixed, read-only reports; SQL does the math; any number not in the report result is blocked |
| Memory on large tables | The main transaction table keeps an index in memory | Keep its key small; check memory after the full load |
| Reports miss the fast path | A report does not use its materialized view and stays slow | Check every report's plan; keep the views fresh |

## Assumptions (until the open questions are answered)
- The month closes at **UTC midnight**.
- Money is kept in exact cents, never in floating-point numbers; rounding happens per transaction, never on totals.
- History arrives as files, new transactions as a stream.
- Each agent logs in as themselves and sees only their own merchants and earnings.
- No full card numbers or CVV are ever sent to us or stored: only a token, the last 4 digits, the brand and the BIN.
- 18 months of history is required.

## Not included
- Billing, contracts and pricing (handled by sales).
- Changes to your Postgres system or your processors' feeds.
- A custom web application for agents (the assistant runs in Claude Desktop).

---

## About this PoC (for reviewers)
- PennyPerfect is fictional. StarRocks runs on a Mac that stands in for their AWS account, in
  shared-nothing mode; production would use shared-data (see the [handoff](handoff.md#deployment-decision)).
  No AWS is used in the first version.
- Our build is tracked as cards on the project board, in iterations that match the weeks above. The
  first version covers weeks 1 to 6; "after go-live" is the second version.

| Week | Cards |
|---|---|
| 1 | 0.1, 0.2, 1.1, 1.2, 1.3, 2.1 |
| 2 | 2.2, 2.4 |
| 3 | 3.1, 3.2, 3.3 |
| 4 | 4.1, 4.2 |
| 5 | 5.1, 7.1, 7.2 |
| 6 | 8.1, 8.2, 8.3 |
| After go-live | 1.4, 2.3, 4.0, 4.3, 6.1, 6.2, 6.3, 7.3, 7.4, 9.1, 9.2, 9.3 |
