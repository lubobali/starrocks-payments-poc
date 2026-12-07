# Evidence packs

What a customer's DBA sends to support for a slow query, built by `scripts/evidence_pack.py`
(card 7.2). Support works only from these files: no login to the customer's cluster, no data values.

| File | What | How |
|---|---|---|
| `profile_<tile>.txt` | Query profile of one run of the slow query | `SET enable_profile = true`, then `get_query_profile(last_query_id())`, as the agent user (an agent can read only its own profiles here) |
| `explain_costs_<tile>.txt` | The plan with cost estimates: partitions and tablets read | `EXPLAIN COSTS`, as the agent user |
| `schema.sql` | DDL of the views and tables the query reads | `SHOW CREATE VIEW / TABLE / MATERIALIZED VIEW` |
| `table_sizes.txt` | Rows, partitions, buckets per table | counts only |
| `settings.txt` | Query queue, resource group, version | `SHOW GLOBAL VARIABLES`, `ADMIN SHOW FRONTEND CONFIG`, `SHOW RESOURCE GROUP` |
| `timings.json` | The load run: per-tile and whole-dashboard times, errors, CPU, the cluster settings it ran with | `scripts/load_test.py` result, without per-agent data |
| `audit_summary.tsv` | The slow window from the audit log, one row per statement: queries, users, ok/err, p50/p95, rows scanned, queue wait, CPU | `starrocks_audit_db__.starrocks_audit_tbl__` |

**Removed before anything is written:**
- String literals in SQL text become `'?'` (an agent's user name in a predicate, a name in a
  filter). Dates stay: they show partition pruning and are not confidential. DDL keeps its
  literals (`'active'`, `'sale'`: schema logic), and is canary-checked like the rest.
- Column statistics in EXPLAIN COSTS keep null fraction, row size and distinct count; **min and max
  become `?`**. They are real values: on Dec 6 they showed the smallest and largest transaction
  amounts.
- No query dump (`/api/query_dump`). It carries column statistics with min and max, and its default
  masking covers only database, table and column names
  ([StarRocks docs](https://docs.starrocks.io/docs/faq/Dump_query/)).
- No result rows.

**Checked before anything is written:** every merchant name, every agent display name and every
money value of 4 or more characters in the query's own result (`*_cents` columns; a shorter number
would match metrics everywhere) is searched for in every file; one hit and the script writes
nothing. Not covered: amounts that are not in the query's result, and money values under 4
characters; the masking rules above are what keeps those out. **Row counts do leave:** every profile says how many rows each step
handled, and support needs that to find the cause; a `COUNT(*)` in the result therefore shows up
in the profile (accepted: a count is not a name or an amount).

`tests/test_evidence_pack.py` checks the committed packs again: no unmasked min/max, no quoted
value other than a date or `'?'`, and no merchant name (when the generated data is present).
