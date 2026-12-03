# PennyPerfect Payments: StarRocks onboarding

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
2. 100 concurrent agent queries, p95 < 1 second
3. Live data fresh within 5 minutes
4. Totals reconcile to the cent against the source
5. Security: no agent (human or AI) sees another agent's data, no full card numbers stored, every access audited, zero silent successes in prompt-injection tests

The data is fictional, but it is handled as if it were real and confidential: the same controls a payments customer would demand.

## Status
Iteration 0, starting. The work is planned as agile iterations on the project board (issues and milestones in this repo).
The results table, architecture diagram and go-live report will be added here as the iterations finish.
