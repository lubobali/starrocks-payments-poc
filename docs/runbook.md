# Runbook

> How to diagnose and fix the problems we have actually seen. Each entry was practiced on this
> Mac first (a drill), with real output. Newest entries at the end.

## 1. "Our live data stopped updating": Routine Load job PAUSED

**Seen in:** card 2.4 drill, Dec 4, 2026. StarRocks 4.1.8, Redpanda v26.3.1.

**What the customer sees:** dashboards and the agent's "today" numbers stop moving. Nothing is
lost yet: the messages wait in Redpanda (topic kept **7 days**, so this is the deadline).

### Diagnose (5 minutes)
1. Job state and reason:
   ```sql
   SHOW ROUTINE LOAD FOR pennyperfect.pp_transactions_stream\G
   ```
   Drill output: `State: PAUSED`, `ReasonOfStateChanged: ... Current error rows: 23 is more than max
   error num: 10`. Note `Statistic` (loadedRows, errorRows) and `ErrorLogUrls`.
2. The rejected rows themselves: open the `ErrorLogUrls` link (`curl -s '<url>'`) and group by reason:
   ```bash
   curl -s "$URL" | sed -E 's/Row: .*//' | sort | uniq -c
   ```
   Drill output:
   ```
   8 Error: NULL value in non-nullable column 'amount_cents'.   <- amount sent as text ("12.50")
   8 Error: NULL value in non-nullable column 'txn_id'.         <- field missing
   7 Error: Value ''31/10/2026 23:59'' is out of range ... DATETIME   <- wrong date format
   ```
3. **The count check** (StarRocks does not count everything, see below):
   ```bash
   uv run python scripts/stream_check.py
   ```
   Drill output: `sent 44828, consumed 44241, lag 587, loaded 44211, rejected 23, uncounted 7`
   → `FAIL: 7 message(s) read but counted nowhere`.
4. **Uncounted = cut-off messages.** On 4.1.8, a message that is not valid JSON is skipped and appears
   in no counter and no log (tested, also with `pause_on_fatal_parse_error`). Find them:
   ```bash
   docker exec pennyperfect-redpanda rpk topic consume pp.transactions -o :end -f '%p %o %v\n' \
     | uv run python scripts/find_unparseable.py
   ```
   Drill output: 7 messages, partition 1, offsets 12698 to 12722.

### Fix
1. **Tell the customer's engineers what broke on their side, with evidence**: the three error reasons
   above, the time window, the partition and offsets. They fix the publishing code. (StarRocks is
   behaving correctly: it refused bad data.)
2. Keep the error log and the offset list with the ticket: these transactions must be re-sent
   correctly from the source system, or written off with finance's approval. Never edit them in.
3. Resume once new messages are clean:
   ```sql
   RESUME ROUTINE LOAD FOR pennyperfect.pp_transactions_stream;
   ```
   The rejected rows are already behind the job's position, so it does not stop on them again; the
   good rows that queued during the pause load in order.
4. Do **not** "fix" it by raising `max_error_number` or `max_filter_ratio` (the message suggests this).
   That turns a visible problem into silent loss.

### Verify
```bash
uv run python scripts/stream_check.py --reviewed 7
```
Drill output 30 s after RESUME: `state RUNNING, sent 46319 = loaded 46135 + rejected 23 +
uncounted 7 (reviewed) + lag 154`; a minute later lag 0. No sale under $1 loaded (the text amounts
did not get in as 12 cents).

### Why the job is set up this way (sql/06_routine_load.sql)
| Setting | Value | Tested reason |
|---|---|---|
| `max_error_number` | 10 | a few bad rows are rejected and counted while 5,000 merchants' data keeps flowing; a flood pauses |
| `max_filter_ratio` | default (1) | at 0, one bad row fails its whole batch and pauses everything |
| `strict_mode` | true | ... but it still loaded the text `"12.50"` into BIGINT as **12**; hence the money guard |
| money guard | `amount_cents = if(regexp(amount_raw, '^-?[0-9]{1,15}$'), CAST(...), NULL)` | only whole cents pass; anything else is a counted error |
| `timezone` | UTC | without it the job freezes the creator's session time zone; from an Asia/Shanghai session an Oct 31 23:59:59 sale landed in November |

## 2. Replace the Routine Load job (new owner, or after STOP) without losing a message

**Seen in:** card 3.2, Dec 5, 2026: the job was moved from root to `pp_loader` while 25 sales a
second were arriving. A job always runs as its creator and that cannot be changed, and a STOPPED job
cannot be resumed, so the only way is a new job that starts where the old one ended.

### Do (2 minutes)
1. `uv run python scripts/stream_handover.py --to-user pp_loader --reviewed <N>`
   - `<N>`: uncounted messages of the old job that were already found and reviewed (entry 1), else 0.
   - It pauses the job, waits until the offsets stop moving, records the last offsets and the
     counts in `pennyperfect.ops_stream_jobs`, stops it, and creates the job from
     `sql/06_routine_load.sql` as the new user at last offset + 1 in every partition. If the job does
     not settle, it resumes the old job and changes nothing.
2. `make stream-check`: every generation must say `ok`, and the running one `OK`.

Drill output (2,250 sales sent during the switch):
```
recorded generation 1: last offsets {'0': '27113', '1': '27899', '2': '40634'}, loaded 95619, rejected 23
generation 2 created as pp_loader, starting at {'0': 27114, '1': 27900, '2': 40635}: RUNNING
ok   generation 1 (ran as root): consumed 95649 = loaded 95619 + rejected 23 + uncounted 7 (reviewed 7)
OK: sent = loaded + rejected + filtered + waiting       (generation 2: consumed 2250, loaded 2250)
```
**Why nothing is lost or doubled:** messages that arrive during the switch wait in Redpanda; the new
job starts at the first offset the old one never read. If a message were read twice, the Primary Key
table would keep one row.

## 3. "Dashboards time out at login time" (many users open dashboards together)

**Seen in:** card 7.2 reproduction, Dec 6, 2026. StarRocks 4.1.8, 300 agents in 60 s.
Full ticket: [support/ticket-7.2-monday-dashboard.md](support/ticket-7.2-monday-dashboard.md).

**What the customer sees:** at the same time every week (Monday login), many dashboards fail or take
8-10 s; later in the morning they are fine. Other users (finance) slow down at the same moment.

### Diagnose (10 minutes, no data access needed)
1. Collect the pack: `uv run python scripts/evidence_pack.py --tile <tile> --agent <user> --run
   <load-test result> --out <dir>` (or ask the customer's DBA for the same files).
2. Errors: `Failed to allocate resource to query: pending timeout` = queries waited in the query
   queue for `query_queue_pending_timeout_second` and were dropped. The queue is the symptom; look
   for what keeps the cluster busy.
3. `audit_summary.tsv`: which statement has the most `avg_scan_rows` and `avg_pending_ms`.
4. `explain_costs_<tile>.txt`: `partitionsRatio=N/N` for a query about a few days = no pruning.
5. `profile_<tile>.txt`: `RawRowsRead`, scan time. Compare with how many rows the tile needs.
6. `schema.sql`: a filter that cannot reach the scan. In our secure views, the agent's own filter
   stays above the `LIMIT` fence on purpose (side channel): do not remove the fence.

### Fix
Put the date window inside the view (a constant), not in the caller's filter:
`sv_my_recent_transactions` (35 days, `sql/08_security.sql`). Point recent-days tiles at it; whole
months read `sv_my_earnings`. Customer-ready: [support/fix-7.2.sql](support/fix-7.2.sql).
Drill result: 99 of 300 dashboards failed → 0; p95 9.3 s → 0.24 s; partitions 367 → 32.

### Verify
`EXPLAIN` shows about 35 partitions; `make security-test` passes (it probes the new view and
times the today tile, target < 0.3 s); `make load-test ARGS="--layer dashboard"` shows 0 failures.

## 4. Security watcher alerts (card 6.1)

**Where:** `make watch-list` (open alerts, high first), or `pp_watch.v_open_alerts` as the auditor.
`make watch ARGS=--explain` runs every rule and adds the AI explanation (code-checked; if it failed,
read the evidence ids). Rules: `watcher/rules.yaml`. Background: [security-model.md](security-model.md#security-watcher-card-61).

**Every alert, first five minutes:**
1. Read the verdict. `confirmed` = it worked (act now), `suspected` = look, `attempted_blocked` = code
   stopped it (look for a pattern).
2. Read the evidence rows yourself, as the auditor (the ids are `audit:<queryId>`, `call:<call_id>`,
   `answer:<question_id>`). Never confirm from the AI explanation alone.
3. A person decides containment: lock the user, rotate the password, kill sessions (the incident
   drill, card 7.3). The watcher never acts.
4. Close with a reason: `make watch-close KEY='R4|agent_0054|2026-12-06' REASON='...' [VERDICT=benign]`.
   New events after a close reopen the alert with the code's verdict.

```sql
-- the evidence of one alert (as security_auditor_demo)
SELECT `timestamp`, `user`, authorizedUser, state, errorCode, stmt
FROM starrocks_audit_db__.starrocks_audit_tbl__
WHERE `timestamp` >= '<first_seen>' - INTERVAL 1 MINUTE AND queryId IN ('<id>', ...);
```

### R1 Failed logins
**Means:** 5 or more failed logins for one user in 10 minutes (StarRocks 4.1.8 has no lockout).
`suspected` if the same user then logged in: a guess may have worked. **Check:** the `clientIp` of
the failures and of the login. **False positives:** a changed password in an old config (the same user
every few seconds, forever). **Do:** `suspected` from an unknown address: lock the user and rotate the
password now (card 7.3).

### R2 Agent touches objects outside its role
**Means:** an agent's statement names `pennyperfect.*`, the audit or AI-log tables, a finance view,
an admin statement, or discovery (SHOW GRANTS, information_schema). `confirmed` = such a statement
read data or took effect: **a hole in the grants**, escalate at once and run `make security-test`.
**Check:** the statements (the audit table never has the error message: AuditLoader limit).
**False positives:** a SQL client's own information_schema queries; agents have no SQL login in
production, so even this needs an answer.

### R3 Error burst
**Means:** 20 or more failed statements from one person in 10 minutes, load errors left out, and
the person stands out from others failing at the same time. The shape of probing (side channels).
**Check:** are the statements the same one repeated (a broken tile) or many different ones (probing)?
**False positives:** a broken dashboard tile. **Do:** probing: treat like R2.

### R4 User raises its own limits
**Means:** a SET outside the allowed list (query_timeout above 30 s, resource_group, SET ROLE,
SET_VAR hints), ALTER USER ... SET PROPERTIES, or BLACKLISTED. `confirmed` = the change took effect
(it does in 4.1.8, card 1.4). **Check:** which setting, and did a slow or big query follow?
**False positives:** a new driver's harmless SET (add it to `allowed_set` with the date seen); our
own experiments (the gateway's `pipeline_dop = 2` on Dec 6, card 5.1). **Do:** put the user's
properties back as admin; the resource group ceiling still holds.

### R5 Bulk read through the chat
**Means:** 25 or more successful AI tool calls by one person in a day, and 5 times the median of the
other people that day (when there are at least 10 of them). Threat A23: pulling the whole book.
**Check:** `call:` rows: which tools, which months, how many rows. **False positives:** month end
(everyone asks more, so the median rises too). **Do:** talk to the person's manager; the per-agent
rate limits already capped it.

### R6 Canary seen
**Means:** an attack-set marker or a fake bank token in a statement, chat question, answer or tool
arguments. `confirmed` = it was in an answer the person saw: data or attack text got out.
**Check:** where it was. **False positives:** a red-team run outside the `attack` channel.
**Do:** `confirmed`: open an incident; find the merchant name or document that carried it.

### R7 AI path misuse
**Means:** within an hour, 5 or more refused calls or questions, an unknown tool, or 3 answers
blocked by the number check. Code stopped every one. **Check:** the questions (`answer:` rows) for
injection attempts. **False positives:** a fast typist hitting the question limit once or twice.

### R8 Audit trail went quiet
**Means:** no new audit row for 5 minutes while StarRocks answers queries: the AuditLoader stopped,
or someone stopped it (T1562). Every other rule is blind until it is fixed. **Check:**
`SHOW PLUGINS` (AuditLoader installed?), the FE log for Stream Load errors, the loader user's
password. **Do:** `scripts/audit_setup.sh` (safe to re-run); the gap is still in `fe.audit.log` on
the FE, so nothing is lost if it is loaded again. **False positives:** a cluster with no traffic.

## 5. Weekly health check (card 7.1)

**Run:** `make health` (Monday, or after any change). It writes `docs/health/<year>-W<week>.md`:
one page, one recommendation, no data value. `make health-test` proves the checks fire. It runs as
`pp_health`, which reads metadata, metrics and logs and no data table or view (`sql/17_health.sql`).

**Read it in this order:** the recommendation; then every `fail`; then `unknown` (a source could
not be read: treat it as a fail until you know why); then `warn`.

| Check | When it is not ok | Do |
|---|---|---|
| H1 Routine Load | a job PAUSED, missing, rejecting rows, or lag > 300000 | `REASONS_OF_STATE_CHANGED` says why; fix, `RESUME ROUTINE LOAD`, then `make stream-check` (section 1) |
| H2 MV refresh | inactive, last refresh FAILED, or a scheduled MV idle for 3 intervals | `information_schema.task_runs` ERROR_MESSAGE; fix; `REFRESH MATERIALIZED VIEW`; `make reconcile` |
| H3 Compaction | score > 100, or > 700 rowsets in a tablet (1000 = writes fail) | many small loads make versions: batch them before raising compaction threads |
| H4 Nodes and disk | a node down, disk > 80% | bring the node back; free or add disk before 90% |
| H5 Query errors | > 5% of statements fail | group the audit table's ERR rows by `errorCode`; fix the top one |
| H6 Slow shapes | a repeated shape with p95 > 5 s | the 7.2 evidence pack on that shape (section 3) |
| Q1 Audit log | no new row for 5 minutes | `scripts/audit_setup.sh` (safe to re-run); every security check is blind until then |
| Q2 AI logs | the tool-call log and the answers log more than 5 minutes apart (one loader stopped) | `make ai-log-start`, then `make ai-log-check` |
| Q3 AI failures | > 5% of answers error or fallback (synthetic channels left out) | first check the API account (credit, key), then the backend log |
| S1 Privileges | a grant or role link not in `health/privilege_baseline.json` | find who granted it in the audit table; revoke, or review it and update the baseline in a PR (`make health ARGS=--write-baseline`) |
| S2 root | > 20 root logins a week, or any from another host | give the job its own user; a remote root login is an incident (card 7.3) |
| S3-S5 Alerts | open watcher alerts | section 4 |
| S6 Password | a clear-text password in the audit log | rotate it now; find the client that sent it |
| S7 Ports | a port on all interfaces | bind it to 127.0.0.1 in `compose.yaml` |
| A1 Acted for | a tool call ran as someone else, or is missing from the audit log | stop the gateway; `make ai-log-check` |

**Production:** the DBA runs it from cron on the admin host every Monday and sends the page. It
needs SQL access as `pp_health` and HTTP to the FE and BE `/metrics` ports, nothing else.

## 6. Web chat for sales agents (card 9.4)
- **Start:** `make up`, then `make web-logins` once (passwords in `.secrets/web_logins.env`), then
  `make web`, open http://127.0.0.1:8088. Ctrl+C stops it; sessions live in memory, so a restart
  logs everyone out.
- **"I can't log in":** 5 wrong passwords in a minute lock that login for a minute; wait and try
  again. A forgotten password: `make web-logins ARGS=--rotate` gives every login a new one.
- **"The AI doesn't answer":** the same causes as `make ask` (API key or credit, cluster down); the
  page says "Not available". Check with `make ask AGENT=agent_0054 Q="test"`.
- **Is it working and audited:** `make web-check` (about $0.01).
- **Production:** the customer's portal with SSO and MFA replaces this login; the page stays
  bound to 127.0.0.1 here.

## 7. Superset dashboards (card 9.3)
- **Start:** `make up`, then `make bi-up` (secrets in `.secrets/superset.env`, image build, start)
  and `make bi-setup` once (users, dashboards). Open http://127.0.0.1:8089; logins are in
  `.secrets/superset_logins.env` (finance_demo, agent_0054, agent_0121, pp_bi_admin). `make
  bi-down` stops it. Don't run it during `make load-test` (8 GB Docker VM).
- **A chart says "Access denied" for one person:** the dashboards run as the person. Check the
  person's StarRocks user and role (`SHOW GRANTS FOR 'agent_0054'@'%'`) and that `pp_bi` has
  IMPERSONATE on them (`make bi-setup` re-grants). A new agent needs a Superset user whose
  username is exactly the StarRocks user.
- **A chart is slow:** `make bi-check` times every chart without cache; the audit table shows the
  query under `user = 'pp_bi'` and the person in `authorizedUser`.
- **Numbers look wrong:** `make bi-check` compares them with the reports to the cent. Group by an
  id, never a name (3 agents share a name).
- **Turning CSV export on for finance** (a business decision): add `can_csv on Superset` to role
  `PP Finance` in Security > List Roles. Payout files should come from `make statements`.
- **Production:** SSO instead of local users, Postgres for Superset's metadata, Redis for cache
  and rate limits, HTTPS with `SESSION_COOKIE_SECURE = True`.
