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
