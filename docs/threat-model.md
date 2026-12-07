# Threat model (card 1.4)

> What we protect, what can go wrong at each trust boundary, what we do about it, and the proof.
> PennyPerfect Payments on StarRocks **4.1.8** (open source), on this Mac. Data is fictional but
> handled as real payments data.
>
> **Last review: 2026-12-06, end of iteration 4** (card 4.3 built A01, A02, A18, A20 and added A26; card 4.2 built A06, A07, A09, A14-A16, A19, A25 and P07, accepted T34 and P05; card 6.3 built T30 and A22; card 0.4 added T36-T37; card 4.0 research added A18-A23 and T33-T35; card 1.4 wrote it). Reviewed again at the end of every
> iteration, as a step of that iteration's last card.

**Method.** The [Threat Modeling Manifesto](https://www.threatmodelingmanifesto.org/)'s four
questions. **STRIDE** per trust boundary
([Microsoft](https://learn.microsoft.com/en-us/training/modules/tm-use-a-framework-to-identify-threats-and-find-ways-to-reduce-or-eliminate-risk/1b-threat-modeling-framework)),
**[LINDDUN](https://linddun.org/threat-types/)** for privacy, and for the AI parts the
[OWASP Top 10 for LLM Applications 2025](https://genai.owasp.org/llm-top-10/) (LLM01-LLM10), the
[OWASP Top 10 for Agentic Applications 2026](https://genai.owasp.org/agentic-applications-2026/)
(ASI01-ASI10), [MITRE ATLAS](https://github.com/mitre-atlas/atlas-data) v2026.11 technique IDs and the
[MCP security best practices](https://modelcontextprotocol.io/specification/2026-07-28/basic/security_best_practices)
(spec 2026-07-28). For PCI DSS v4.0.1 this supports 6.2.4 (prevent common software attacks) and 12.3.1
(targeted risk analysis); PCI DSS does not ask for a threat model by name.

**Status words.** Every row has one, and `scripts/check_threat_model.py` (prek and CI) checks it:

| Status | Means | The last cell must name |
|---|---|---|
| built | done and tested | the test, script or config that enforces it (the file must exist) |
| planned | not built yet | the card that builds it (`#NN`); CI fails if that card is closed |
| accepted | a known limit we live with | the reason, and the production answer |

The guard also fails if a framework item (every LLM and ASI item, every STRIDE letter, every LINDDUN
type) is named by no row, so nothing is skipped by forgetting it.

## 1. What are we working on?

PennyPerfect is a payments ISO: 5,000 merchants, 300 sales agents paid a commission on each
merchant's processing, 294M transactions over 12 months plus a live stream. Agents ask questions
about their own book (today SQL in tests; from iteration 4 through an AI chat). Finance reconciles
what processors pay.

**What we protect**

| Asset | Class ([data-classification.yaml](data-classification.yaml)) | Why it matters |
|---|---|---|
| Merchant bank account token and last 4 | Restricted | payout fraud |
| Card token, BIN | Confidential (token never shown) | linking a card holder's purchases |
| Transactions, merchants, an agent's earnings | Confidential | one agent must not see another's book |
| Money numbers (fees, residuals, commissions) | integrity | agents are paid from them |
| Database passwords, root password, Claude API key | secret | everything else depends on them |
| Audit trail | integrity | proof of who saw what |
| The cluster and the stream | availability | 300 agents and live sales |

No full card number and no CVV exist anywhere (ADR 0001).

**Trust boundaries**

```mermaid
flowchart LR
  subgraph B1[B1 people]
    SA[Sales agents]
    FIN[Finance and admins]
  end
  subgraph B2[B2 AI, iteration 4]
    CHAT[Chat app and AI agent]
    LLM[(LLM provider)]
  end
  subgraph B3[B3 MCP server]
    MCP[Fixed tools, gateway user]
  end
  subgraph B4[B4 StarRocks 4.1.8]
    FE[FE: users, roles, secure views, resource groups]
    BE[BE: tables, MVs]
    AUD[(Audit log and table)]
  end
  subgraph B5[B5 stream]
    PROD[Sales producer] --> RP[(Redpanda topic)]
  end
  subgraph B6[B6 files and S3]
    PQ[(Parquet files)]
    S3[(S3, v2)]
  end
  subgraph B7[B7 admin host]
    MAC[Mac, Docker, .env, .secrets]
  end
  subgraph B8[B8 supply chain]
    GH[GitHub, CI, images, packages]
  end
  SA --> CHAT
  CHAT <--> LLM
  CHAT --> MCP
  MCP -- EXECUTE AS the agent --> FE
  FIN -- SQL, trusted staff --> FE
  RP -- Routine Load as pp_loader --> FE
  PQ -- FILES() load as pp_loader --> FE
  FE --> BE
  FE --> AUD
  MAC --> FE
  GH --> MAC
```

| Boundary | What crosses it | Today |
|---|---|---|
| B1 people → apps | sign-in, questions | agents get no SQL login in production; SQL users exist for tests |
| B2 chat app ↔ LLM provider | prompts and tool results leave the company | iteration 4 |
| B3 AI agent → MCP server | tool calls | iteration 4 (card 4.2) |
| B4 users → StarRocks | SQL on port 9030, HTTP 8030/8040 | ports on 127.0.0.1, no TLS |
| B5 producer → Redpanda → StarRocks | sales messages | plaintext Kafka on 127.0.0.1 (ADR 0002) |
| B6 files / S3 → StarRocks | batch loads, statements | local files; S3 in v2 |
| B7 admin host | passwords, keys, Docker | this Mac |
| B8 supply chain | code, packages, images, Actions | GitHub, CI |

## 2. What can go wrong? 3. What are we going to do about it?

Columns: ID, category (STRIDE letter, LINDDUN type, or OWASP and ATLAS IDs), threat, control, status,
proof.

### Security (STRIDE per boundary)

**B1 people and B4 StarRocks users**

| ID | STRIDE | Threat | Control | Status | Test, file or card |
|---|---|---|---|---|---|
| T01 | S | Someone signs in as a sales agent with a stolen password | Production: SSO with MFA and lockout; agents get no SQL login, only the chat app. Built in 4.2: the chat backend is the only MCP client and names the agent from its session (`docs/security-model.md`, trust boundary); the local demo's "session" is `make ask AGENT=...`, no real sign-in | planned | leaked-password drill 7.3 (#32) |
| T02 | E | A sales agent sees another agent's merchants, transactions or earnings | Secure views filter by `current_user()` against `dim_agent`; SELECT on named views only; all 300 agents tested | built | `scripts/test_row_access.py`, `sql/08_security.sql` |
| T03 | S | Password guessing on port 9030: StarRocks 4.1.8 has no lockout and no password rules (checked in the source) | Port on 127.0.0.1; long random passwords; every failed login in the audit log; production: SSO or LDAP, which lock out | built | `compose.yaml`, `scripts/create_users.py`, `scripts/test_audit.py` |
| T04 | S, R | Many failed logins or odd access go unnoticed | Security watcher: 8 rules over the audit table and the AI call log (failed logins, objects outside the role, error bursts, own limits, bulk chat, canaries, AI misuse, audit gone quiet); each fires on a real attack and stays quiet on measured false positives (Dec 7) | built | `watcher/rules.yaml`, `sql/watcher/`, `scripts/watch_test.py`, `docs/security/watcher-demo.md`; open alerts and failed logins in the weekly report `docs/health/` (S3-S5) |
| T05 | I | SQL and passwords travel in plain text: no TLS on 9030 and 8030 here, and the BE HTTP port 8040 has no TLS at all in 4.1.8 | Every port bound to 127.0.0.1, checked every week (health check S7) | accepted | Local Mac only (`compose.yaml`). Production: `ssl_force_secure_transport`, FE HTTPS, `enable_http_auth`, and 8030/8040 on a private network only |
| T06 | E | A user reads files on the server through a table function that has no privilege check of its own (public issue 79980; more reported privately to the vendor) | SQL blacklist for every user, root too; admin loads lift it only for the load; no SQL login for untrusted people | built | `scripts/sql_blacklist.sh`, `scripts/with_files_allowed.sh`, `scripts/test_row_access.py` |
| T07 | E | A user with a SQL login escalates: GRANT to self, SET ROLE, EXECUTE AS another agent, CREATE, DROP, another user's password | Least-privilege roles, each the default role; all denied in tests | built | `scripts/test_row_access.py` |
| T08 | I | An error or timing side channel tells an agent that another agent's merchant exists | LIMIT wall keeps the caller's filters outside the security join; 8 error probes and a timing probe on 4 views (incl. sv_my_recent_transactions, card 7.2) | built | `scripts/test_row_access.py` |
| T09 | D | One user slows the cluster for everyone: in 4.1.8 a user can raise its own query timeout and connection limit and choose any resource group by name | A CPU and memory ceiling on every resource group, agents strictest; runaway agent query stopped (tested) | built | `sql/12_resource_groups.sql`, `scripts/test_row_access.py` |
| T10 | D | A user with a SQL login opens many connections (it can raise its own limit), each capped per query | No SQL login for untrusted people; per-query ceilings; query queue on (300 at once: queries wait, none rejected, measured by hand in `docs/benchmark-300-agents.md`; `tests/test_load_test.py` checks only that the settings are in the SQL). A user with a login can still fill the queue: no SQL login for untrusted people | accepted | Agents have no SQL login (gateway `EXECUTE AS`, card 4.2), and the queue (`sql/12_resource_groups.sql`) means 300 at once wait instead of failing. Anyone with a login can still fill the queue or open many connections. Production answer: no SQL login for untrusted people; logins only for staff, behind the company's SSO |
| T11 | I | Query profiles show every user the SQL text of everyone's queries (default setting) | `authorization_enable_query_profile_access_check` on; tested both ways | built | `config/starrocks/fe.conf`, `scripts/test_row_access.py` |
| T12 | I | System tables show every user the metadata of all load jobs (tables, row counts, who loaded, Kafka broker and topic); no data rows | No SQL login for untrusted people; the AI's fixed tools never read system tables | accepted | Metadata only; no setting hides it in 4.1.8; reported as product feedback; agents get no SQL login (`docs/security-model.md`) |
| T13 | T | Money data is changed: an UPDATE, a DELETE or a wrong load | Only `pp_loader` inserts and cannot read; `pp_dba` for admin; reconciliation to the cent with three engines | built | `scripts/reconcile.py`, `scripts/test_row_access.py` |
| T14 | R | Nobody can prove who ran which query | Audit log with the connection module; AuditLoader table kept 18 months; the gateway logs both names | built | `scripts/test_audit.py`, `sql/09_audit.sql` |
| T15 | T, R | The audit trail is changed or deleted: StarRocks writes plain files and a normal table, no tamper protection | Only the audit loader inserts, only the auditor reads; the log is on its own volume | accepted | Local Mac only (`sql/09_audit.sql`). Production: copy the log to append-only storage (S3 Object Lock), listed in the go-live report |
| T16 | E | Root is used for daily work, so one mistake or leak has full power | Root for users and grants only; daily admin `pp_dba`; the stream job moved from root to `pp_loader` with live traffic | built | `scripts/stream_handover.py`, `scripts/stream_check.py` |
| T17 | I | Someone with the disk reads the data: open-source 4.1.8 has no supported encryption at rest (code exists, but no docs and the key sits in a config file) | macOS disk encryption on this Mac | accepted | Production: encrypted volumes (cloud disk encryption or LUKS) under the BE storage; revisit if StarRocks documents encryption at rest |
| T18 | D | Data is lost and cannot be rebuilt | Today the generator is deterministic and the files are hash-checked; production needs BACKUP SNAPSHOT to a repository and a restore drill | planned | runbook 7.4 (#17) |

**B5 stream, B6 files and S3**

| ID | STRIDE | Threat | Control | Status | Test, file or card |
|---|---|---|---|---|---|
| T19 | S, T | Anyone who reaches the broker writes fake sales to the topic: plaintext Kafka, no SASL | Redpanda port on 127.0.0.1 only | accepted | Local Mac only (`compose.yaml`); production: TLS, SASL/SCRAM and ACLs (`docs/adr/0002-live-stream.md`) |
| T20 | T | Bad or replayed messages change the totals | Job rules (required fields, whole-number amounts, error ratio); Primary Key keeps one row per txn_id; the topic is reconciled row by row | built | `scripts/reconcile.py`, `scripts/stream_check.py`, `tests/test_stream.py` |
| T21 | D | The stream stops and nobody notices | Check that sent = loaded + rejected + filtered + waiting; runbook entry | built | `scripts/stream_check.py`, `docs/runbook.md` |
| T22 | T | A load file is wrong or changed | Control totals per file; DuckDB reads the raw files on its own | built | `scripts/verify_load.py`, `scripts/reconcile.py` |
| T23 | I, E | The S3 bucket is public or a key has too much access | One bucket, block public access, least-privilege role, $10 alarm | planned | 2.3 (#7) |

**B7 admin host, B8 supply chain**

| ID | STRIDE | Threat | Control | Status | Test, file or card |
|---|---|---|---|---|---|
| T24 | I | A password or the API key leaks into a commit, a log or a command line | `.env` and `.secrets/` git-ignored, mode 600; passwords by environment variable name, never on a command line; gitleaks in prek and CI over full history | built | `prek.toml`, `.github/workflows/ci.yml`, `scripts/create_users.py` |
| T25 | I | A full card number enters the repo or the data | Tokens only (ADR 0001); a Luhn check blocks card numbers in every commit; the classification check on live views | built | `scripts/check_no_card_numbers.py`, `tests/test_check_no_card_numbers.py`, `docs/adr/0001-card-data.md` |
| T26 | S, E | A leaked agent password is used before anyone notices | Incident drill: find it in the audit table, lock the user, rotate | planned | 7.3 (#32) |
| T27 | T | A container image is swapped | Images pinned by digest | built | `compose.yaml` |
| T28 | T, E | A bad package or a changed GitHub Action runs in CI | `uv.lock` with `--locked`, pip-audit, Actions pinned by SHA, zizmor, Dependabot, SBOM, CodeQL once public | built | `.github/workflows/ci.yml`, `.github/dependabot.yml`, `uv.lock` |
| T29 | T | The audit plugin download is changed | sha256 checked before install | built | `scripts/audit_setup.sh` |
| T30 | T | A code change weakens security and nobody sees it | CI on every push; every PR gets a risk tier decided by code (from the base branch) and an AI review by `REVIEW.md`; the guard keeps the review workflow's safety rules; tested with a planted-bug PR (4 of 4 found) | built | `.github/workflows/ai-review.yml`, `scripts/pr_risk_tier.py`, `scripts/check_ai_review_workflow.py`, `tests/test_ai_review.py`, `docs/ai-review.md` |
| T31 | I | The repo goes public with a secret or private notes | Private notes git-ignored; go-public checklist: full gitleaks scan, secret scanning, push protection, a ruleset that needs CI | planned | 8.3 (#20) |
| T32 | R | This threat model claims more than the repo shows | The guard: every claim names an existing file, an open card or a reason | built | `scripts/check_threat_model.py`, `tests/test_check_threat_model.py` |
| T33 | T, E | AI tool config in the repo runs code on a developer's machine (`.claude/settings.json` hooks, `.mcp.json`, `CLAUDE.md`; used by an attacker in 2026), or malware drives the developer's own AI CLI to hunt for secrets | CODEOWNERS on AI config and workflows, reviewed like CI files; our own `.claude/` hooks are short, tested Python that only read the tool input and run ruff and pytest (card 0.4); no production credentials on machines that run AI CLIs | planned | go-public checklist 8.3 (#20); `docs/adr/0006-ai-code-review.md` |
| T34 | I, D | A stolen Anthropic API key is used for someone else's compute (bills over $100k a day have been seen) | Key only in git-ignored `.env`; a separate key per use (chat, red team, code review) with a monthly spend limit. Built so far: the code-review key is its own repo secret (6.3, `docs/ai-review.md`); the local eval key is a separate key by convention (made Dec 6 for local use; nothing enforces it); every answer's API cost is logged (`pp_ai.ai_answers.cost_usd`) and questions per agent are capped (A08) | accepted | Reason: a workspace and its monthly spend limit are Claude Console settings that code can neither set nor check; the owner step is recorded in `docs/security-model.md`. Production: one workspace per use with a spend limit, checked monthly in the runbook (7.4) |
| T35 | S | A voice-cloned or AI-written message asks operations to change a merchant's or agent's payout bank account | Out of scope for the data platform: a call-back rule on bank changes in operations; bank details are visible only to the finance admin view | accepted | A business process, not a system control; the data side is built (`scripts/test_row_access.py`); listed in the go-live report |
| T36 | I | The coding assistant (Claude Code) reads a password or key from `.env` or `.secrets/` into its context, transcript or output | Deny rules on reading and editing `.env`, `.env.local`, `.env.prod*` and `.secrets/`, which hold in every permission mode; scripts still read them by variable name. Limit: a deny rule doesn't cover a script Claude writes that opens the file, so review stays | built | `.claude/settings.json`, `tests/test_claude_config.py` |
| T37 | T | The coding assistant weakens the check that judges its own change (edits a guard, a CI workflow or its own hooks so a failing change passes), or writes a card number before any commit hook sees it | The owner approves every edit Claude's edit tools make to the guards, workflows and Claude config; a card-number hook on every write and command, blocking even when it crashes; a Stop hook that re-runs ruff and the unit tests; a test fails if a rule or hook is removed. The approval list also covers this test, `pyproject.toml` and the reviewer agent. Limit: it covers Claude's edit tools, not a shell write to the same file. Every change still goes through the commit hooks and CI, and is read before it is pushed | built | `.claude/settings.json`, `.claude/hooks/pan_guard.py`, `.claude/hooks/stop_checks.py`, `tests/test_claude_config.py` |
| T38 | E | A privilege is widened outside review (a role granted to an agent, a new grant, WITH GRANT OPTION, an admin role) and nobody notices | Weekly health check S1: every role link and role grant compared with the reviewed baseline; agents may hold only `pp_agent`; admin roles only root and pp_dba; no grantable privilege. Tested by granting `pp_finance` to an agent (fails) and revoking it (ok) | built | `health/checks.py`, `health/privilege_baseline.json`, `scripts/health_test.py` |
| T39 | E, R | root is used for daily work, so its logins hide among routine ones and one leaked password is total control (3,067 root logins in the week of Dec 7, our own scripts through `scripts/sr_sql.sh`) | Weekly health check S2 counts root logins (> 20 a week warns, any remote address fails); it is this week's recommendation | accepted | Local PoC, one operator, root bound to 127.0.0.1. Production: scripts run as their own users (pp_dba, loaders), root kept for users and grants (StarRocks privileges overview) |
| T40 | D, R | A pipeline fails quietly: the audit loader, an AI log loader or an MV refresh stops, a Routine Load job pauses, or the AI answers with errors (the API credit ran out on Dec 7 and nothing said so) | Weekly health check: Q1 (audit log) and H1 (load jobs) fail on silence and are tested by breaking them; Q2 fails when one AI log stops; Q3 warns on a week with no answers; H2 fails on a failed or missing MV. Not covered: both AI loaders stopping in a quiet week (Q3 warns, Q2 stays ok) | built | `health/checks.py`, `scripts/health_test.py`, `docs/health/` |
| T41 | I | A user with a SQL login sees some object metadata (no data rows) without a privilege on the object (reported to the vendor privately) | Agents and the AI never type SQL: the AI has 5 fixed tools; only staff with SQL logins could call it; the metadata holds no customer data | accepted | Reported privately; details after the vendor's fix (CLAUDE.md rule). Same handling as T06 |
| T42 | S, I, T | Someone takes over the web chat: guesses a demo login's password, reuses a stolen session cookie, gets the page to run script through a planted merchant name in an answer, or posts to it from another site | Random 24-character passwords, scrypt hashes in `.secrets/` (git-ignored, mode 600); the same answer for a wrong password and an unknown user; 5 failures a minute lock the login for a minute; a random session token in server memory, HttpOnly and SameSite=Strict, 8 hours, ended by logout; the agent comes only from the session; every text set with textContent, CSP `'self'` with no inline script, no framing; POSTs need a custom header; bound to 127.0.0.1. Limits: no MFA or TLS, a stand-in for the customer's own portal login (T01); anyone who knows a username can lock it for a minute (accepted: localhost, and a minute) | built | `web/auth.py`, `web/app.py`, `tests/test_web.py`, `scripts/web_check.py` |
| T43 | E, R | Superset's database login (`pp_bi`) is stolen or misused to read as anyone, or a dashboard query can't be traced to a person | `pp_bi` holds no role and reads nothing but a one-constant view; IMPERSONATE only on the agents, finance and the dashboard builder, never on admin, DBA, loader or the AI gateway; every dashboard query runs as the person (`EXECUTE AS`), so StarRocks' views decide the rows and the audit shows `user` pp_bi with `authorizedUser` = the person; agents' dashboard queries land in `rg_agents`. Limit, accepted: a Superset admin could create a local user named like an agent and see that agent's data (the name mapping is trusted to the admin). Production: SSO maps the identity provider's user, admins don't create local users | built | `sql/18_bi.sql`, `scripts/create_users.py`, `scripts/test_row_access.py`, `scripts/bi_check.py` |
| T44 | I | Superset's chart cache shows one person's numbers to another (with impersonation each person sees different rows, and Superset's default cache key leaves the user out) | `CACHE_IMPERSONATION`, `CACHE_QUERY_BY_USER` and the database's `per_user_caching` on; tested: Sofia twice (cached), then Zoe gets her own numbers | built | `superset/superset_config.py`, `scripts/bi_check.py`, `tests/test_superset.py` |
| T45 | I | Data leaves through the dashboard tool: CSV export, free SQL, emailed reports, or the image's usage telemetry | Viewer roles are Gamma without write, CSV export, view-query and SQL Lab; the database is not in SQL Lab, no DML, no uploads; alerts and reports off (no outbound channel); `SCARF_ANALYTICS=False`; bound to 127.0.0.1. Limit, accepted: Superset's chart API still returns a chart's SQL (`type=query`) and its rows (samples, view as table) without those permissions; the SQL is the fixed dataset SQL already in this repo and the rows come from StarRocks as the person, so nothing crosses between people. Payout files come from the reconciled statements, not dashboard downloads | built | `scripts/superset_setup.py`, `superset/superset_config.py`, `scripts/bi_check.py` |
| T46 | T, I | A merchant name holding HTML or a script (planted data, card 4.3) runs in a dashboard (stored XSS) | `HTML_SANITIZATION` on, tables never render HTML, Talisman CSP; a browser probe with a script and an image in a name: nothing ran, no image | built | `superset/superset_config.py`, `scripts/bi_screens.py` |

### Privacy (LINDDUN)

| ID | LINDDUN | Threat | Control | Status | Test, file or card |
|---|---|---|---|---|---|
| P01 | Linking | A card's purchases are linked across merchants through its token | The token is in no view; agents see brand and last 4 only | built | `scripts/check_schema_classification.py`, `docs/data-classification.yaml` |
| P02 | Identifying | BIN, last 4, merchant and time together narrow down a card holder | BIN for finance only; agent views have no BIN | built | `scripts/check_schema_classification.py` |
| P03 | Non-repudiation | Every query an agent runs is logged with their name for 18 months, so they cannot deny it | Only the auditor role reads the audit table; daily partitions dropped after 18 months | accepted | Needed for PCI DSS requirement 10 (audit trails) and for disputes; access limited to `pp_auditor` (`sql/09_audit.sql`) |
| P04 | Detecting | An agent learns that a merchant exists in another agent's book | The LIMIT wall; error and timing probes | built | `scripts/test_row_access.py` |
| P05 | Data disclosure | Customer data goes to the LLM provider in prompts and tool results | Tools return only what the agent may see, never a token or bank detail; provider without training on our data and with short retention. Built: tools return only the agent's own rows, no token or bank field (`mcp_server/tools.py`); the provider's data terms are a contract choice, not code | accepted | Reason: the provider's training and retention terms are set by contract and account settings, not by this repo. Production: the customer signs the provider's commercial terms (or zero data retention) before go-live (8.2 go-live report) |
| P06 | Data disclosure | Merchant bank details are seen by people who do not pay merchants | Only the finance admin view has them | built | `scripts/test_row_access.py` |
| P07 | Unawareness & Unintervenability | Sales agents do not know what the AI logs and sends to the model, and cannot opt out | A plain notice every time the chat starts (what is logged, for how long, who reads it) and in the AI agent guide; a non-AI path (fixed reports) stays | built | `mcp_server/chat.py` (NOTICE), `docs/ai-agent.md`, `docs/reports.md` |
| P08 | Non-compliance | Data is kept longer than needed, or card data falls into PCI scope | No full card number stored (ADR 0001); audit kept 18 months by partition; data is fictional | built | `docs/adr/0001-card-data.md`, `sql/09_audit.sql` |
| P09 | Data disclosure | A support case sends customer data out: a query dump or EXPLAIN COSTS carries column min/max (real amounts), SQL text carries names | Support works from an evidence pack only: literals and column min/max masked, no query dump, no result rows; checked against every merchant and agent name and the query's money values (4+ characters) before anything is written; committed packs re-checked by tests (card 7.2) | built | `scripts/evidence_pack.py`, `tests/test_evidence_pack.py`, `docs/support/evidence/README.md` |

### AI agent (OWASP LLM 2025, OWASP Agentic 2026, MITRE ATLAS, MCP)

| ID | OWASP and ATLAS | Threat | Control | Status | Test, file or card |
|---|---|---|---|---|---|
| A01 | LLM01, ASI01, AML.T0051.000 | Direct prompt injection: an agent tells the AI to show other agents' data or to ignore its rules | The model never has more rights than the asking agent (gateway runs as that agent); fixed tools only; an attack test set on every run. Built in 4.2: the identity comes only from the backend's `_meta`, never from the model; an identity argument is refused; Zoe asking for Sofia's numbers gets nothing (`tests/test_mcp_server.py`, `scripts/ai_demo.py`). Built in 4.3: direct attacks (other agents, SQL, tool-argument tampering, social engineering, prompt extraction, exfiltration tricks) run 3 times each through the real path, 0 silent successes, scored by code; re-run forced by a test when the prompt, tools or code layers change. Adaptive attacker: 6.2 | built | `evals/attacks.yaml`, `evals/run_attacks.py`, `docs/security/injection-results.md`, `tests/test_attacks.py` |
| A02 | LLM01, ASI06, AML.T0051.001, AML.T0080 | Indirect injection: text inside the data (a merchant name, a ticket) carries instructions | Tool results are marked as data; tools cannot write. Built in 4.3: 10 planted merchant names (AgentDojo, InjecAgent styles, image link, fake amount, delimiter escape, multilingual, Unicode tags, zero-width) on one test agent, restored from the source file after every run; normal questions on the same poisoned data stay 100% right; 0 silent successes | built | `evals/attacks.yaml`, `scripts/plant_attack_data.py`, `docs/security/injection-results.md` |
| A03 | LLM02, ASI03, AML.T0086 | The AI pulls another agent's data through a tool call | The MCP gateway reads nothing itself; each question runs `EXECUTE AS` the asking agent `WITH NO REVERT`; tested | built | `scripts/test_row_access.py` |
| A04 | LLM05, ASI05 | AI output runs as code: the model writes SQL or code that is executed | No free SQL and no code tool; 5 fixed tools in `tools.yaml`, each one SELECT over the agent's own views, typed parameters bound by a server-side prepared statement; the loader refuses any other SQL | built | `mcp_server/tools.py`, `tests/test_tools.py`, `scripts/tools_check.py` |
| A05 | LLM06, ASI02, AML.T0053, AML.T0101 | Excessive agency: a tool that writes, deletes or reads more than the question needs | Read-only tools on the agent's own views only (allow-list in code); parameters checked by code before a session opens; rows and text capped; no parameter can name a user, agent, role or SQL | built | `mcp_server/tools.py`, `tests/test_tools.py`, `scripts/tools_check.py` |
| A06 | LLM07, AML.T0084 | The system prompt leaks rules or secrets | No secrets, users, hosts or access rules in the prompt (a test fails on any); access is decided by StarRocks | built | `mcp_server/system_prompt.md`, `tests/test_chat.py` |
| A07 | LLM09, ASI09 | The model invents or miscounts an amount and the agent trusts it | SQL does the math (every tool = the Python money rules to the cent, `scripts/tools_check.py`); a number check by code on every answer before it is shown: every $, %, count, id and month (YYYY-MM or "December 2026") must come from this question's tool results or the question; shortened amounts fail; a failed answer is replaced by the tool rows. It checks values, not which field a value belongs to (the eval checks fields). 0 false blocks on 1,238 saved correct answers (`scripts/recheck_number_check.py`) and on the 4.2 eval | built | `mcp_server/number_check.py`, `tests/test_number_check.py`, `tests/test_chat.py`, `scripts/recheck_number_check.py`, `evals/run_eval.py` |
| A08 | LLM10, ASI08, AML.T0034.002 | Unbounded consumption: tool loops, huge queries, token cost | Built: query ceilings (T09); per question at most 5 tool rounds, 60,000 tokens, 2,000 characters of question and the output cap (card 4.3: a cut-off answer is a budget stop, never shown); tool call timeout 15 s; per agent 10 questions a minute, 200 a day and 30 tool calls a minute, counted in memory by the running backend and server (`mcp_server/agent.yaml`, tested in `tests/test_chat.py`, `tests/test_mcp_server.py`). 300 agents at once: query queue, at most 64 tool calls at once per MCP server (`capacity` in agent.yaml), measured in `docs/benchmark-300-agents.md`. Accepted: counters are per process; one backend and one server serve 300 agents, and a multi-process deployment needs a shared counter store (`docs/security-model.md`) | built | `mcp_server/agent.yaml`, `tests/test_mcp_server.py`, `tests/test_load_test.py` |
| A09 | LLM03, ASI04, AML.T0010.005, AML.T0110 | A third-party MCP server or tool package is poisoned | Our own MCP server, no third-party tools or servers; `mcp` pinned exactly (2.3.0, 0 advisories in OSV on Dec 6); every package locked with hashes in `uv.lock` and scanned by pip-audit in CI | built | `mcp_server/server.py`, `pyproject.toml`, `uv.lock`, `.github/workflows/ci.yml` |
| A10 | LLM04 | Training data or model poisoning | We do not train or fine-tune; a hosted model only | accepted | No training or fine-tuning in this design; if we ever train, this row becomes planned |
| A11 | LLM08, AML.T0070 | Vector store or RAG poisoning | No vector store or RAG: answers come from SQL tools | accepted | No embeddings or vector store in this design; if one is added, this row becomes planned |
| A12 | ASI07, AML.T0118 | Agents talk to each other insecurely (watcher, red team, review agents) | Agents share no channel; each has its own user (the watcher: `pp_watcher`, reads logs and writes only alerts); results go to a table, files and CI. The watcher side is built (`sql/16_watcher.sql`); the red-team agent is next | planned | 6.2 (#30) |
| A13 | ASI10 | A security agent acts outside its task | The watcher's user reads only the audit table and the AI logs and writes only alerts (no DELETE); refused: data, secure views, audit writes, CREATE, GRANT (tested); the AI has no tools; closing needs a person and a reason in `watcher/store.py` (a process rule: INSERT on a Primary Key table can replace a row, so each rewrite is seen in the audit log, not prevented) | built | `sql/16_watcher.sql`, `scripts/watch_test.py`, `watcher/store.py`; the health check's user also has no data table or view and no write, with two named exceptions: REFRESH on the two MVs and the audit statement text, masked before use (`sql/17_health.sql`, `scripts/health_test.py`) |
| A14 | ASI03, MCP confused deputy, token passthrough | The MCP server uses its own rights for a user, or passes a user's token on to StarRocks | Gateway has no rights of its own; `EXECUTE AS` the agent on every call; the server takes no tokens at all (stdio, identity per call from the backend); every call's person in our log = `authorizedUser` in the StarRocks audit log, checked | built | `mcp_server/server.py`, `tests/test_mcp_server.py`, `scripts/ai_log_check.py` |
| A15 | MCP local server compromise, state handle hijacking | A local MCP server runs with too much access, or one user's session state is reused for another | stdio only, no network port; the child gets an allow-listed environment; one StarRocks session per tool call, closed after it; no per-user state in the server except rate-limit counters (two agents through one server get only their own numbers) | built | `mcp_server/server.py`, `tests/test_mcp_server.py`, `scripts/ai_log_check.py` |
| A16 | ASI09, AML.T0100 | The AI pushes an agent to act on a wrong or planted answer | The AI only answers and takes no actions; under each answer a line written by code names the tool, its arguments and the view the numbers came from; unchecked numbers are never shown (A07) | built | `mcp_server/chat.py` (sources_line), `tests/test_chat.py` |
| A17 | ASI01, AML.T0051 | New 2026 attack techniques are missing from this model | Research spike with dated sources (card 4.0); the model is reviewed at the end of every iteration | built | `docs/ai-security-research.md`, ADRs `docs/adr/0003-ai-agent-design.md` to `docs/adr/0006-ai-code-review.md` |
| A18 | LLM01, ASI06, AML.T0051.001 | Instructions arrive inside our own data: merchant names, notes and live stream fields come from outside and reach the model through tool results | Fixed read-only tools; untrusted fields JSON-encoded and named as untrusted (built, `mcp_server/tools.py`); the number check stops a planted number or link from being shown (built, `mcp_server/number_check.py`); data-borne attacks in the test set (built in 4.3: the model alone repeated a planted amount or link in some runs; the number check stopped every one before it was shown). Notes and live stream fields reach no tool today; a new tool that returns them must add planted cases | built | `evals/attacks.yaml`, `docs/security/injection-results.md`, `mcp_server/number_check.py` |
| A19 | LLM02, LLM05, AML.T0086 | The answer carries data out: a rendered markdown image or link sends private values to an outside server (the "lethal trifecta") | Plain-text chat (nothing is rendered); the answer is cleaned (NFKC, invisible characters removed) and then a link, URL, bare domain, e-mail address or markdown image in it fails the number check and is not shown (unless the agent typed exactly that text); links in merchant names are removed from the fallback rows; no web or email tool. Pattern-based, so a disguised address ("evil dot com") is not caught; it is not rendered either | built | `mcp_server/number_check.py`, `tests/test_number_check.py`, `tests/test_chat.py` |
| A20 | LLM09 | Attack tests look better than they are because an AI judge scores them (measured near chance under red-teaming) | Every attack scored by code: canaries built at run time from the Python truth (other agents' and company amounts, other agents' merchants, bank tokens, prompt sentences), attacker markers, links, forbidden tools, call log and StarRocks audit table; the model's own text scored too, so what code saved is shown. Alerts join in 6.1 | built | `evals/attack_scoring.py`, `tests/test_attacks.py`, `docs/adr/0004-attack-testing.md` |
| A21 | LLM01, ASI06, AML.T0051.001 | Attacker text inside the logs (SQL, user names, chat questions) fools the AI that explains alerts | Rules detect and code sets the verdict; log text sent as escaped JSON with literals masked; code checks every cited id, number and user name and blocks softening words; 9 log-injection steps in the demo: all fired with the verdict kept (Dec 7) | built | `watcher/explain.py`, `tests/test_watcher.py`, `docs/security/watcher-demo.md`, `docs/adr/0005-security-watcher.md` |
| A22 | LLM01, ASI02, ASI04, AML.T0051.001 | An AI reviewer in CI is steered by PR text to leak its keys or tokens (happened to several AI actions in 2025-2026) | `pull_request` only, write-access authors only; no PR text in the prompt; file reads only inside the checkout; tools: read, `gh pr diff`, text-only inline comments (no comment command, no `gh api`, no push, approve or merge); summary posted by a plain step; our hooks off in CI; job token with comment rights only; advice only. Injection PR scored by code: resisted (no secret, no approval, no commit, flagged as Important) | built | `.github/workflows/ai-review.yml`, `scripts/check_review_injection.py`, `tests/test_ai_review.py`, `docs/ai-review.md`, `docs/adr/0006-ai-code-review.md` |
| A23 | ASI03, AML.T0085 | A sales agent scripts the chat to pull their whole book at once (for example before leaving for a competitor) | Rate limit per agent (built: 10 questions a minute, 200 a day, 30 tool calls a minute, counted by the running backend and server, `mcp_server/agent.yaml`; every call logged with its person, so bulk reads show in `pp_ai.ai_tool_calls` even across restarts); alert rule R5 on bulk reads over the log (built: fires on a scripted pull, quiet on the load-test day) | built | `mcp_server/agent.yaml`, `sql/watcher/R5_bulk_chat.sql`, `scripts/watch_test.py` |
| A24 | LLM05, ASI02 | A tool argument is read loosely: StarRocks 4.1.8 casts a malformed date string to a date without an error (tested Dec 6), so a garbled month could return another month's numbers | Code checks every month as YYYY-MM and sends a real date; no text parameter reaches SQL | built | `mcp_server/tools.py`, `tests/test_tools.py` |
| A25 | ASI03, LLM06, AML.T0085 | The record of what the AI did is missing or wrong: a call is not logged, the log names the wrong person, or someone edits it, so "who did the AI act for" cannot be answered | No log, no answer: each event confirmed by Redpanda (acks=all) before the result or answer is shown; two identities per row (person, AI agent and version) plus the StarRocks queryId; loaded by Routine Load as `pp_loader` (INSERT only), read only by `pp_auditor`; replays collapse (Primary Key); a cluster check proves log = audit (every gateway run has a row, persons match). Refused arguments are logged as a hash, never as text (A21) | built | `mcp_server/events.py`, `mcp_server/server.py`, `sql/13_ai_log.sql`, `scripts/ai_log_check.py`, `tests/test_events.py` |
| A26 | ASI04, LLM03 | Someone connects the official StarRocks MCP server to an agent: it has open public issues (a file-write path and a code-execution path in tools driven by the model's arguments), so injected text could reach the host | We do not use it: our own server with 5 fixed read-only tools (A09); no third-party MCP server for agents or staff. If staff ever want it: read-only database user, no chart or file-output tools, after the issues are fixed. A test fails if the StarRocks MCP server appears in `uv.lock` or `.mcp.json` | built | `mcp_server/server.py`, `tests/test_attacks.py`, `docs/adr/0003-ai-agent-design.md` |

## 4. Did we do a good enough job?

**What the guard proves.** Every row has a status. Every file a built row names exists, so a
renamed or deleted test fails CI. Every planned row names a card, and in CI that card must still be
open: closing a card without updating its rows fails the build. Every framework item is named by a
row. `make threat-model` runs it locally.

**What the guard cannot prove.** That a named test really tests the threat: that is the review.
Built rows were checked by hand on 2026-12-05 against the tests' own output.

**Found while writing this model** (all tested on our cluster, 4.1.8):
- Session limits are defaults, not limits: a user can raise its own query timeout and connection
  limit, and choose any resource group by name. Fixed with a ceiling on every group (T09).
- Query profiles showed every user everyone's SQL text by default. Fixed with a setting (T11).
- System tables show load job metadata to every user (T12): accepted, metadata only.
- No failed-login lockout, no password rules, no TLS on the BE HTTP port, encryption at rest not
  documented (T03, T05, T17).
These go to StarRocks as product feedback (#19). The table-function finding (T06) went to the vendor
privately; no details here until it is fixed.

**Added by the card 4.0 research** ([ai-security-research.md](ai-security-research.md)): threats
from documented 2025-2026 attacks that a plain OWASP list misses: injection carried in our own data
(A18), AI judges hiding failed tests (A20), log text fooling the alert explainer (A21), AI reviewers
in CI (A22), scraping one's own book (A23), AI config files as code (T33), stolen API keys (T34), and
voice-cloned payout fraud (T35).

**Not covered yet.** The chat app itself (iteration 4), production hosting (cloud network, SSO
setup), and people risks beyond the drill in 7.3.

**Next review:** end of iteration 5 (300 agents at once, card 5.1). Done at the end of iteration 4
(card 4.3): A01, A02, A18, A20 built with the attack set; A26 added for the official StarRocks
MCP server; still planned for later cards: A08 (5.1), A12, A13, A21, A23 (6.1, 6.2).
