# ADR 0005: Security watcher: rules detect, the AI only explains

- **Status:** accepted; built in card 6.1 (Dec 7, 2026)
- **Date:** 2026-12-05
- **Cards:** 4.0 (research), builds in 6.1
- **Evidence:** [ai-security-research.md](../ai-security-research.md) Q5

## Context
Nobody reads every audit-log line. An AI could read them, but two 2026 papers measured that attacker
text inside log fields fools LLM log analysis (up to 88% attack success; about 8% still gets through
layered defenses). In our logs the attacker writes much of the text: SQL statements, user names, chat
questions, tool arguments. No independent study shows an AI agent detecting attacks well on its own;
the measured gains are for analysts helped by an agent.

## Decision
- **Detection is code.** Rules over the StarRocks audit table and the MCP call log, each with a test
  that fires and a test that does not. First rules: repeated denied queries, many failed logins,
  queries on objects an agent never reads, unusual volume or hours per agent, bulk reads of one's own
  book through the chat, attack canaries from ADR 0004 seen anywhere, and a user that changes its own
  limits (a 4.1.8 behavior found in card 1.4).
- **An alert is data:** rule, severity, evidence row ids. Only code raises, closes or suppresses an
  alert.
- **The AI writes a short explanation**, in a fixed format: text plus the evidence row ids it cites.
  Code checks that every cited id is in the alert and every quoted value matches the row (the same
  idea as the number check). An explanation that fails is replaced by the raw evidence.
- **Log text goes to the model as quoted, length-capped, JSON-encoded data**, never inside
  instructions; the model has no tools.
- Log-injection cases are part of the attack set (ADR 0004).

## Not chosen
- **An AI that decides what is suspicious:** measured to be fooled by the very text attackers
  control, and no independent accuracy data exists.
- **A commercial SOC agent:** priced per compute unit, built for a SOC, and its decisions are still
  the model's.

## Consequences
- A missed attack means a missing rule, which is fixed with a test. The AI can make an alert unclear,
  never make it disappear (it has no tools and no database user). The watcher and reviewer users can
  rewrite an alert row (INSERT replaces a Primary Key row); that shows in the audit log.
- Threat-model rows T04, A12, A13 and A21 point here.

## Built (card 6.1, Dec 7, 2026)
- 8 rules (`watcher/rules.yaml`, `sql/watcher/`); verdicts set by code: confirmed, suspected,
  attempted_blocked; `benign` only by a person closing with a reason.
- What real logs taught the rules: the AuditLoader never loads `errorMessage` (match the statement);
  the AI path's person is `authorizedUser`; load must not look like probing (queue timeouts by
  `pendingTimeMs`, concurrency errors by the crowd test); clients send harmless SETs (allow-list).
- The explanation check blocked quoted attacker words ("approved test", "benign") in the first demo
  run; the prompt now says to name such text only as "instructions aimed at the reviewer".
- Results: `docs/security/watcher-demo.md`; triage: `docs/runbook.md` section 4.
