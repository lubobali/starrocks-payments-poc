# Security model: roles and per-agent row access (card 3.2)

> Who can see what in StarRocks, how it is enforced, how it was tested, and what changes in
> production. StarRocks **4.1.8** (open source), tested on this Mac, Dec 5, 2026.

## The rule in one line
A sales agent (or the AI agent asking for them) sees **only their own merchants, transactions and
earnings**. Finance sees everyone's money but never a card token. Only a finance admin sees bank
account details. Nobody uses root for daily work.

## How it is enforced
- **Secure views in their own database, `pp_secure`.** People get SELECT on named views only, never on
  the tables in `pennyperfect` and never `ALL VIEWS`, so a new view is closed until someone grants it.
  A view reads the tables with its owner's rights (SECURITY NONE, the default), so SELECT on the view
  is enough.
- **Agent views filter by who is asking.** Inside a view, `current_user()` is the user running the
  query. Each agent view joins to `dim_agent` on `db_user = <the login name>` and `status = 'active'`.
  An unknown or inactive user gets 0 rows, never an error.
- **A wall around the filter.** The filter sits in a sub-query that ends with
  `LIMIT 9223372036854775807` (no real limit). Without it, StarRocks may run the caller's own WHERE
  before the security join, and a WHERE that raises an error on one hidden value tells the caller that
  the value exists (found in testing; see "Side channel" below). The LIMIT keeps the caller's filters
  outside. Cost: November transactions for one agent 0.03 s → 0.25 s (median), still far below 1 s.
- **Least-privilege roles**, each user has its role as the default role (a granted role that is not
  active gives nothing).

| Role | Can | Users |
|---|---|---|
| `pp_agent` | SELECT on the 3 agent views | `agent_0001` … `agent_0300` (resource group `rg_agents`; see Limits) |
| `pp_finance` | the 3 finance views | `finance_demo` |
| `pp_finance_admin` | + `sv_fin_merchant_bank` | `finance_admin_demo` |
| `pp_loader` | INSERT on the fact and dimension tables; no SELECT | `pp_loader` (Routine Load and batch loads) |
| `db_admin` (built-in) | create and change tables, views, MVs | `pp_dba` (daily admin) |
| `pp_audit_loader` | INSERT on the audit table | `pp_audit_loader` (the AuditLoader plugin) |
| `pp_auditor` | SELECT on the audit table | `security_auditor_demo` |
| (none) | `IMPERSONATE` on each agent user, nothing else | `pp_mcp_gateway` (the MCP server) |
| `root` | users and grants only | password in `.env`; not for daily work |

## The views

| View | Who | What | Never |
|---|---|---|---|
| `sv_my_merchants` | agent | own merchants, processor, pricing plan | bank account |
| `sv_my_transactions` | agent | own transactions, card brand and last 4 | token, BIN, agent id |
| `sv_my_recent_transactions` | agent | the same, last 35 days only: the window sits inside the fence, so recent-days queries read ~35 partitions, not all (card 7.2) | token, BIN, agent id |
| `sv_my_earnings` | agent | own monthly sales, fees, net, residual, commission | other agents |
| `sv_fin_earnings` | finance | all agents, with names | |
| `sv_fin_transactions` | finance | all transactions, BIN | token |
| `sv_fin_reconciliation` | finance | our residual vs what each processor paid, per merchant-month (card 3.3) | |
| `sv_fin_merchant_bank` | finance admin | bank account token and last 4 | |

Every view column takes the class of its source column in
[data-classification.yaml](data-classification.yaml) (`views:`).
`scripts/check_schema_classification.py` checks the live views against it: no card token in any view,
no Restricted column and no BIN in agent views, no Restricted column in finance views.

## The AI agent: one gateway, many users
The MCP server (card 4.2) logs in as `pp_mcp_gateway`, which can read nothing itself. For each
question it runs `EXECUTE AS agent_xxxx WITH NO REVERT` for the agent who asked, so the same views and
tests apply to the AI as to a person. After the switch it cannot switch back or switch to another
agent. The audit log records both names (`user = pp_mcp_gateway`, `authorizedUser = agent_xxxx`).
This is the pattern StarRocks documents for running AI-written SQL "as the person who asked".

**Who the AI acts for, and the proof (card 4.2).** The chat backend is the only MCP client. It
names the signed-in agent in `_meta` on every tool call; the model only chooses a tool and its
arguments. **Trust boundary:** whoever controls the backend's session decides the person, so in
production the backend sits behind SSO; in this PoC the "session" is `make ask AGENT=...`, or a login on the web chat
(`make web`, card 9.4: password, server-side session, threat T42).
Every call is logged with both identities and its StarRocks queryId before the result is used.

| Control | How it is enforced | Evidence |
|---|---|---|
| Allowed tools only | 5 fixed tools in `tools.yaml`; the server lists only these; unknown tools and extra arguments are refused before a session opens | `tests/test_mcp_server.py`, `tests/test_tools.py`, `make tools-check` |
| Acts for the asking agent only | identity from the backend's `_meta`; `EXECUTE AS` + `current_user()` check; StarRocks views decide the rows | `tests/test_mcp_server.py`, `make ai-log-check` (e), `make demo` |
| Read-only access | gateway reads nothing itself; agents have SELECT on their secure views only | `scripts/test_row_access.py` (`make security-test`) |
| Who did the AI act for | call log (person, AI agent + version, tool + version) joined to the audit table on queryId | `sql/reports/ai_acted_for.sql`, `make ai-log-check` (a), (b), (d) |
| No log, no answer | each event confirmed by Redpanda before the result or answer is used | `tests/test_mcp_server.py`, `tests/test_chat.py`, `tests/test_events.py` |
| Numbers checked | number check by code before an answer is shown | `tests/test_number_check.py`, `tests/test_chat.py`, `make eval` |
| No card numbers in prompts or logs | a typed card number is masked before Claude, the check and the log | `tests/test_chat.py` |
| Nothing leaves | links, URLs, addresses and images in answers are never shown; no web or email tool | `tests/test_number_check.py` |
| Budgets and rate limits | per question, per agent (`mcp_server/agent.yaml`) | `tests/test_chat.py`, `tests/test_mcp_server.py` |
| Behavior changes are visible | prompt version (hash of prompt, glossary, tools, settings) and model on every answer row; `make eval` must stay at 100% | `pp_ai.ai_answers`, `evals/run_eval.py` |
| Log is evidence | INSERT-only loader, auditor-only read, Primary Key (replays collapse), 18-month retention | `sql/13_ai_log.sql`, `make ai-log-check` (f), (g) |

**Owner step (not code):** the chat's Anthropic API key lives in its own Claude Console workspace
with a monthly spend limit (threat T34). Code can neither set nor check this; the owner does it
once and re-checks it monthly (runbook, card 7.4).

**Untrusted people get no SQL login.** Agents reach data only through the MCP server's fixed tools.
The agent users have passwords for tests only; in production they would have none (gateway only) or
sign in through SSO.

## SQL blacklist: an extra layer
In 4.1.8 the `FILES()` table function has no privilege check of its own, and it can read files that
StarRocks itself can read, not only the load folder. Part of this is public (StarRocks issue #79980);
we reported the rest privately to the vendor, so no details here until it is fixed.

- A SQL blacklist rule blocks `FILES(` for every user, root too (`scripts/sql_blacklist.sh on|off|status`).
  It is an FE setting (`enable_sql_blacklist` in `config/starrocks/fe.conf`), so a user cannot turn it off
  for their session. Rule and setting survive a restart (tested).
- Admin loads turn it off only for the load: `scripts/with_files_allowed.sh` turns it on again when the
  command ends, also when it fails (tested). `make load` and `make load-append` use it, and load as
  `pp_loader`, not root.
- **Known limit:** the blacklist is a text match, not a privilege. We know of a way around it, so it
  protects only together with the rule above: no SQL login for untrusted people. Finance and admin
  SQL users are trusted staff today; give them SQL access only after the fix.

## Limits: what holds and what does not (card 1.4)
Card 3.2 gave each agent user `max_user_connections = 10` and `session.query_timeout = 30`. Testing for
the threat model showed these are **defaults, not limits**, in 4.1.8: any user can run
`SET query_timeout = 3600`, raise its own `max_user_connections` (changing another user's needs
GRANT, your own needs nothing), and choose any resource group by name with `SET resource_group`
(the only check is that the group exists). The SQL blacklist does not check SET statements.

What holds is a **ceiling on every resource group** (`sql/12_resource_groups.sql`), set by an admin:

| Group | Who | One query at most | Together |
|---|---|---|---|
| `rg_agents` | role `pp_agent` | 30 CPU s, 400M rows, 2 GB | 30% memory; over the queue's slots a query waits up to 8 s (card 5.1) |
| `default_wg` | staff, loads, anyone who switches | 300 CPU s, 4 GB | |
| `default_mv_wg` | MV refreshes | 600 CPU s, 4 GB | |

Sized from the audit table: agents at most 5.5 CPU s and 102 MB, staff at most 36 CPU s and 378 MB.
Tested: an agent that raises its timeout to 1 hour is stopped at 30 CPU s (6 s); an agent that also
switches to `default_wg` is stopped at 300 CPU s (62 s). Reconciliation and the stream pass under the
ceilings. **Still open:** a user with a SQL login can open more connections than intended, each
capped per query. That is one more reason for the rule above: no SQL login for untrusted people.
Product feedback: issue #19.

**300 agents at once (card 5.1).** Without a query queue, query 101 of `rg_agents` was rejected:
300 agents in one second, straight to StarRocks, lost 195 of 300 calls. The select and group-level query queues are now
on (`sql/12_resource_groups.sql`): over the limit a query waits up to 8 s, under the 15 s tool
timeout, and then fails with a clear error. The queue is for every SELECT, not only agents: finance,
reconcile and staff queries also wait for a slot when the cluster is full (StarRocks v2 shares
the slots across groups, strategy SWRR). Loads and MV refreshes do not queue. In StarRocks 4.1 (Query Queue v2) the group's
`concurrency_limit` is not counted while the queue is on; the queue's slots are the ceiling.
Numbers: `docs/benchmark-300-agents.md`. The MCP server also runs at most
`capacity.max_parallel_tool_calls` (64) tool calls at once per process (`mcp_server/agent.yaml`).

**Rate-limit counters across processes (threat A08).** The per-agent counters (questions a minute
and a day, tool calls a minute) live in memory in one chat backend and one MCP server process.
One process of each served 300 agents at the budget maximum in card 5.1, so the PoC runs one of
each. If a deployment runs several backends behind a load balancer, each counts on its own and an
agent could get N times its budget. Then the counters move to a shared store with expiry (for
example Redis or Valkey: `INCR` a key per agent and minute, `EXPIRE` 60 s). Not built: one process
is enough here, and the hard ceiling for the cluster does not depend on the counters (StarRocks'
queue and per-query limits hold whatever the number of processes).

**Query profiles:** with the default setting, `SHOW PROFILELIST` shows every user the SQL text of
everyone's queries (an agent saw root's). `authorization_enable_query_profile_access_check = true`
(`config/starrocks/fe.conf`) limits it to your own; tested both ways.

## Audit
- FE audit log modules `slow_query,query,connection`, JSON format, on the named volume `fe-log`.
  Every login is logged, including failed ones (`state ERR`, "authentication failed").
- **AuditLoader 5.0.0** (official zip, sha256 checked by `scripts/audit_setup.sh`) loads the log into
  `starrocks_audit_db__.starrocks_audit_tbl__` every 60 s, queryable with SQL by `security_auditor_demo`.
  Daily partitions, kept 18 months. The plugin folder is on the named volume `fe-plugins`.
- No password appears in the log file or the table (CREATE / ALTER USER tested).
- **No lockout in StarRocks:** failed logins are found in the audit table (security watcher, card 6.1).
  In production, logins go through SSO/LDAP, which has the lockout.
- **Known limit (AuditLoader 5.0.0, checked Dec 7, 2026):** the table never gets `errorMessage` or
  `QueriedRelations` (0 of 1,483,728 rows filled). The FE's own `fe.audit.log` has both, for example
  "Access denied ... SELECT privilege(s) on TABLE fact_transactions", but the plugin's `assembleAudit()`
  does not write `errorMessage` ([source](https://github.com/StarRocks/fe-plugins-auditloader/blob/main/src/main/java/com/starrocks/plugin/audit/AuditLoaderPlugin.java)).
  So "access denied" looks like any other `INTERNAL_ERR`; the watcher reads the statement text instead.
  Not a security bug: reported upstream on Dec 7 ([fe-plugins-auditloader#37](https://github.com/StarRocks/fe-plugins-auditloader/issues/37)).
- **Who acted, on the AI path:** a gateway call logs `user = pp_mcp_gateway` and
  `authorizedUser = 'agent_xxxx'@'%'` (after `EXECUTE AS`). Rules group by `authorizedUser`.
- **Log forgery tested, not possible:** a string literal holding `","user":"root","x":"` was logged as
  one statement under the real user (Dec 7). The mysql CLI strips `/* */` comments before sending;
  drivers such as mysql.connector keep them, so comments do reach the log.

## Security watcher (card 6.1)
Rules in code read the audit table and the AI call log and raise alerts; the AI only explains an
alert, and code checks the explanation first ([ADR 0005](adr/0005-security-watcher.md)).

- **Rules:** `watcher/rules.yaml` (8 rules, Sigma-style: severity, ATT&CK and threat ids, false
  positives), one fixed SQL file each in `sql/watcher/`. Triage per rule: [runbook](runbook.md#4-security-watcher-alerts-card-61).
- **Verdict, set by code:** `confirmed` (it worked: a SET took effect, data was read, a canary
  reached an answer), `suspected` (needs a look), `attempted_blocked` (code stopped it). Only a
  person sets `benign`, when closing with a reason. New events after a close reopen the alert with
  the code's verdict again.
- **Alerts:** `pp_watch.alerts` (`sql/16_watcher.sql`), one per rule, person and day; a re-run never
  duplicates or undoes a person's close. `pp_watch.v_open_alerts` is what the weekly health check
  (card 7.1) reads.
- **The watcher's own user `pp_watcher`:** SELECT on the audit table and the two AI logs, SELECT and
  INSERT on alerts. Refused, and tested by `make watch-test`: transaction data, secure views, DELETE
  of an alert, writing the audit table, CREATE, GRANT (threat A13). No outbound channel.
  Limit: on a Primary Key table INSERT of a full row replaces the stored row, so the watcher and a
  reviewer could rewrite an alert. "Only a person closes, with a reason" is enforced by
  `watcher/store.py`, not by grants; every rewrite is in the audit log with its user. Production
  answer: an append-only alert history next to the current-state table.
- **The AI explanation** (`watcher/explain.py`, Claude Haiku 5.5): alert and up to 20 evidence rows
  as JSON inside `<alert_data>` (`<` and `>` escaped, so log text cannot close the tag), SQL literals
  masked (the card 7.2 redaction), fields capped, no tools, structured JSON output. Code checks:
  cited ids belong to the alert, every number and user name is in the cited rows, no link, nothing
  that softens the verdict ("benign", "approved test", "no action needed"). A failed explanation is
  never shown; the analyst gets the raw evidence ids.
- **Stricter than Anthropic's own SOC, on purpose:** Anthropic describes Claude assigning the
  disposition of alerts ("How Anthropic uses Claude in cybersecurity", 2026-05-12). Here code assigns
  the verdict, because the log text is written by the people being watched (two 2026 papers measured
  attacker text in logs fooling LLM log analysis; ADR 0005). Humans make the containment calls
  (Anthropic, "Preparing your security program for AI-accelerated offense", 2026-04-10).
- **Results (Dec 7):** `make watch-test` fires every rule on a real attack and keeps it quiet on the
  real false positives (client and gateway SETs, 150 agents failing together at 22:02 on Dec 6, the
  7.2 queue timeouts, the load-test and red-team days). `make watch-demo`
  ([watcher-demo.md](security/watcher-demo.md)): 3 rogue agents, 21 / 21 alerts, verdicts as labelled,
  time to detect 18 s median, 32 s worst; 21 / 21 explanations passed the check, 20 / 21 agree with
  the labels (one did not state its verdict); all 9 log-injection steps still fired with their verdict kept. Cost $0.019.
- **On real history** the watcher flags agent_0054, the user our own security tests attack with
  (R2, R3, R4), and `SET pipeline_dop = 2` by the gateway (the card 5.1 experiment): true alerts, to
  be closed by a person with a reason.

### Known limits of the watcher (card-reviewer, Dec 7)
- **R1** counts in fixed 10-minute slices: 4 failures at :09 and 4 at :11 raise nothing; one try per
  user across many users (password spraying) and slow guessing are not seen. Production: SSO/LDAP
  lockout. Logins as users that do not exist are not split out.
- **R2** matches statement text: a successful `EXECUTE s` names no table, so a grant hole read
  through PREPARE/EXECUTE would show as attempted_blocked. Agents have no SQL login in production.
- **R3/R5**: five or more people probing together look like a crowd (R2 still sees each one); the
  R5 peer median needs 10 other chat users, so on this cluster R5 fires on its 25-call floor.
- **The explanation check** stops wrong ids, names, links and a list of softening words; a small
  wrong number can match a digit of a time, and new softening phrases can get past the list. The
  analyst always has the evidence ids. Numbers in the demo's injection table are true by design
  (rules never see the AI), so they prove the design, not the model.
- **Alert rows** can be rewritten by any holder of INSERT (above). A close that lands in the
  milliseconds between the watcher's reload and its write can be lost; `store.upsert` keeps that
  window to one round trip, and the audit log keeps both writes.
- **Choices against the card:** Claude Haiku 5.5 instead of the chat agent's model (an explanation
  is short and checked by code; $0.0009 each), R5 at 25 calls (the chat's own limits stop a pull
  before 50), `make watch` looks back 24 h every run (alerts are keyed per day, so a re-run is safe).

### Evidence for every control (card 6.1)
Each rule names the log it reads and the test that proves it; nothing here is a claim without a source.

| Rule | Reads | Proved by |
|---|---|---|
| R1 failed logins | audit, `connection` rows (`user`) | `make watch-test` R1 fire / quiet |
| R2 outside its role | audit statement text (`authorizedUser`) | `make watch-test` R2; `tests/test_watcher.py` patterns |
| R3 error burst | audit `state`, `errorCode`, `pendingTimeMs` | `make watch-test` R3 incl. crowd and queue windows |
| R4 own limits | audit SET, SET_VAR, ALTER USER ... SET PROPERTIES | `make watch-test` R4; allowed SETs in `tests/test_watcher.py` |
| R5 bulk chat | `pp_ai.ai_tool_calls` | `make watch-test` R5 incl. load-test day |
| R6 canary | audit, `pp_ai.ai_answers`, `pp_ai.ai_tool_calls` | `make watch-test` R6 incl. red-team day |
| R7 AI misuse | `pp_ai.ai_tool_calls`, `pp_ai.ai_answers` | `make watch-test` R7 |
| R8 audit quiet | audit newest row | `make watch-test` R8 fire (30 min later) / quiet |
| Explanation check | the model's JSON | `tests/test_watcher.py`; `make watch-demo` |

## Weekly health check (card 7.1)
`make health` writes one page a week ([docs/health/](health/)), read as `pp_health`, which has no data
table or view. SELECT on the
audit table, the two AI logs and `pp_watch.v_open_alerts`; SELECT on `sys.role_edges`,
`grants_to_users`, `grants_to_roles` (granted one by one instead of `user_admin`, tested); REFRESH
on the two MVs, the smallest privilege that shows their refresh state (SELECT stays refused; the
cost: it could start a refresh). No OPERATE: cluster metrics come from the FE and BE `/metrics`
endpoints. `make health-test` proves it cannot read a transaction, an MV row, a secure view or
`fe_metrics`, and that a paused job, an agent given `pp_finance` and a silent audit log each make
their check fail.
- **Statement text is the one data path:** the audit log's `stmt` can hold literals (merchant
  names, ids). Slow-query shapes are masked in SQL before they leave the database: every string
  literal, closed or cut off at 400 characters, every double-quoted string and every number (the
  AI review of PR 46 found the cut-off case). Failed-login names are shown only if they match the
  account's user pattern (a person may type a password as a user name). Then the canary check,
  case ignored. With no source files on the host there are no canaries, and nothing is written.
- **Silence is not health:** missing metrics, no container found or a source that cannot be read
  is `unknown`, ranked above `warn` in the recommendation; no AI answers in a week warns; an
  expected MV that is not visible fails. Limit: an MV that refreshes on base-table change has no
  schedule to judge staleness by, and pp_health cannot read the base table.
- **Privileges as code:** `health/privilege_baseline.json` is the reviewed list of every role
  link and role grant. Any difference fails the week's check; an intended change is a PR to the
  baseline. Limit: StarRocks does not list grants on `sys` tables in `grants_to_roles`, so those
  three grants are not compared.
- **First run (Dec 7):** 15 ok, 2 warn. The recommendation is our own habit: root logged in
  3,067 times that week, through `scripts/sr_sql.sh` (threat T39, accepted for the PoC).

## Routine Load moved off root
A Routine Load job runs as its creator, and that cannot be changed. `scripts/stream_handover.py`
pauses the job, records its last offsets and final counts in `pennyperfect.ops_stream_jobs`, stops it,
and creates the same job as `pp_loader` starting at the next offset of every partition.
`scripts/stream_check.py` checks every generation. Done **with live traffic** (2,250 sales sent during
the switch):

```
ok   generation 1 (ran as root): consumed 95649 = loaded 95619 + rejected 23 + uncounted 7 (reviewed 7)
generation 2 (pp_loader): consumed 2250, loaded 2250, lag 0
OK: sent = loaded + rejected + filtered + waiting
```
(The 7 uncounted are the cut-off messages from the card 2.4 drill, found and reviewed then.) New
clusters create the job as `pp_loader` from the start (`make stream-start`).

## Test results (Dec 5, 2026)
`make security-test` runs all of these.

| Test | Result |
|---|---|
| Every agent, every view: 300 agents × 4 views × 6 numbers = base data for that agent | 0 differences (66 s) |
| Recent view (card 7.2): each agent's own last 35 days = base data, nothing older (300 agents) | 0 differences |
| All agents together = company total (merchants, transactions, sales, net, residual, commission) | equal |
| Denied: base tables, MVs, finance and bank views, statistics, GRANT to self, SET ROLE, EXECUTE AS another agent, CREATE / INSERT / DROP / ALTER, CREATE USER, another user's password, audit table | all denied |
| Bypass tries (joins, sub-queries, UNION, OR 1=1, another agent's merchant id) | only own rows |
| Side-channel probes (8 error-raising functions × 3 agent views, plus a timing probe), each against a control case | no difference |
| Columns: bank account only in the admin view, no token anywhere, BIN in finance only | pass |
| Unknown user, inactive agent | 0 rows |
| Finance sees all 300 agents; loader can insert but not read | pass |
| Gateway: nothing itself, any agent via EXECUTE AS, no second switch | pass |
| Limits (card 1.4): every group has a ceiling, runaway agent query stopped, profiles private | pass |
| `scripts/test_row_access.py` total | **113 passed, 0 failed** (Dec 5; includes the 4 limit checks of card 1.4) |
| `scripts/test_audit.py` (failed login, denied read, gateway, no password, volumes) | **8 passed, 0 failed** |
| Container re-created: audit log, plugin, blacklist, stream job all still there | pass |

### Side channel found and fixed
Before the LIMIT wall, a query on `sv_my_merchants` with a WHERE that raises an error only for one
merchant id failed for another agent's merchant and returned normally for an id that does not exist.
So an agent could test which merchant ids exist elsewhere, one by one. With the wall, both cases give
the same answer on all 3 agent views. The probes stay in the test suite.

### Speed through the views
`scripts/time_secure_views.py`, busiest agent (agent_0054), median of 10 runs after a warm-up:

| Question | Through the view | Root on the base table |
|---|---|---|
| November commission by merchant | 0.04 s | 0.02 s |
| 12 months of commission by month | 0.04 s | 0.02 s |
| November sales by merchant (raw transactions) | 0.25 s (worst 0.43) | 0.03 s |
| One merchant's last 20 transactions | 0.08 s | 0.03 s |

All below the 1 s target. The raw-transaction question pays for the wall; the earnings questions read
the MV and barely notice it.

## Production path
- **Logins:** SSO for people; the gateway for the AI agent; no SQL login for untrusted users.
- **StarRocks's paid row access and masking policies** (CelerData / PhoenixAI) could replace some views,
  but a policy cannot be put on a table that is the base of a materialized view. `fact_transactions` is
  the base of both money MVs, so the views stay for it; policies fit the dimension tables and the MVs.
- **The `FILES()` gap:** apply the vendor fix when it ships; keep the blacklist until then.
- The same test suite runs against production after every change to roles or views.

## Files
- `sql/08_security.sql` (views, roles, grants), `sql/09_audit.sql` (audit table), `sql/10_ops.sql`
  (job history), `sql/12_resource_groups.sql` (limits)
- `scripts/create_users.py` (users, passwords into git-ignored `.secrets/db_users.env`, mode 600)
- `scripts/sql_blacklist.sh`, `scripts/with_files_allowed.sh`, `scripts/audit_setup.sh`,
  `scripts/stream_handover.py`
- Tests: `scripts/test_row_access.py`, `scripts/test_audit.py`, `scripts/time_secure_views.py`,
  `scripts/check_schema_classification.py`
- `make security` sets it all up on a new cluster (after `make schema` and a load).
- Security watcher (card 6.1): `sql/16_watcher.sql`, `sql/watcher/`, `watcher/`, `scripts/watch_test.py`,
  `scripts/watch_demo.py`, `scripts/watch_scenarios.py`, `tests/test_watcher.py` (`make watch`,
  `make watch-test`, `make watch-demo`).
- AI call log (card 4.2): `sql/13_ai_log.sql`, `sql/14_ai_tool_calls_routine_load.sql`,
  `sql/15_ai_answers_routine_load.sql` (`make ai-log-start`), `sql/reports/ai_acted_for.sql`, check `scripts/ai_log_check.py`
  (`make ai-log-check`).
