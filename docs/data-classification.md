# Data classification and card-data rules

> Written before any data exists. Every later card (generator, tables, views, AI tools, logs) follows
> these rules. The data is fictional, but it is handled as if it were real payments data.

The per-column list is [`data-classification.yaml`](data-classification.yaml): every planned table and
column with its class. Tests keep it complete (`tests/test_data_classification.py`); later cards check
the generator (2.1) and the live StarRocks schema (2.2) against it.

## The four classes

| Class | Examples | Who may see it | Where it may go | AI model |
|---|---|---|---|---|
| **Public** | processor names | anyone | anywhere | yes |
| **Internal** | IDs, dates, merchant city, transaction type | PennyPerfect staff and the database users that need it | StarRocks views, logs, internal reports | only inside a tool result scoped to the asking agent |
| **Confidential** | money amounts, merchant names, agent names and emails, commission splits, card token, last 4, BIN | the owner of the row (an agent sees only their own) and finance | StarRocks views filtered per user; never in logs as values; exports only for finance | only the asking agent's own amounts, inside a tool result; never card fields |
| **Restricted** | merchant bank account token and last 4 | finance admins only, through one restricted view | nowhere else: no agent view, no logs, no exports, no AI | never |

Rules that apply to every class:
- **Least access.** Users get SELECT on views, never on base tables. The documented grants are per
  table or view ([privileges](https://docs.starrocks.io/docs/administration/user_privs/authorization/privilege_item/));
  4.1.8 also has a column-privilege FE setting (`authorization_enable_column_level_privilege`, off by
  default) that we do not use. **Views are how columns are controlled**: a column that is not in a view
  cannot be read through it.
- **Row ownership.** An agent's views return only that agent's merchants and earnings (card 3.2).
  Native row access and masking policies exist only in the commercial product, not in open-source
  StarRocks, so this is done with secure views.
- **Agent identity.** Each agent has one StarRocks user, named in `dim_agent.db_user`
  (`agent_0001` ...). Views match `current_user()` to it, and only `status = 'active'` agents see
  rows. The AI agent's gateway switches to the asking agent's user (`EXECUTE AS`), so it is filtered
  the same way. [Security model](security-model.md).
- **Money** is stored in integer cents (`*_cents`), never floating point, and is Confidential.

## Card data
Stricter than the PCI DSS minimum, on purpose.

**Never stored, anywhere** (tables, files, logs, tests, git):
- the full card number (PAN)
- CVV / CVC, track data, PIN or PIN block

**Stored instead**, and only in `fact_transactions`:

| Field | What it is | Class | Shown to |
|---|---|---|---|
| `card_token` | a random token from the (fictional) card vault | Confidential | nobody; used only to group transactions of the same card |
| `card_last4` | last 4 digits | Confidential | the merchant's own agent and finance |
| `card_brand` | Visa, Mastercard, Amex, Discover | Internal | anyone with access to the transaction |
| `card_bin` | first 6 digits (issuer range) | Confidential | finance views only |

Why these choices:
- **Display:** PCI DSS Requirement 3.4.1 allows at most the BIN and the last four digits to be shown
  ([PCI SSC FAQ 1492](https://www.pcisecuritystandards.org/faqs/1492/)). We show **last 4 only** by
  default and the BIN only to finance. Display masking (3.4.1) and making stored PAN unreadable (3.5.1)
  are separate requirements; we meet the second by never storing the PAN at all.
- **Random token, not a hash.** Hashes of a PAN can be attacked, and since 31 March 2025 PCI requires
  them to be keyed (3.5.1.1). A random token carries no information about the card.
- **BIN and last 4 are separate columns**, never joined into one string, and the BIN is 6 digits, not 8.
- **Commit guard.** `scripts/check_no_card_numbers.py` runs on every commit (prek) and blocks any
  13–19 digit number in a card-brand range that passes the Luhn check. It prints the number masked.

## What may reach the AI model
- **Only tool results**, from our MCP server's fixed tools, **scoped to the agent who asked**.
- **Never** raw tables, other agents' rows, Restricted fields, or any card field (earnings questions
  never need them). Tool views simply do not contain those columns.
- The model's provider is outside PennyPerfect's account. For a stricter customer, the model runs
  inside their AWS account (Claude on Amazon Bedrock), so even tool results stay inside.

## Logs
- **No secrets** in any log (gitleaks on every commit; passwords passed by variable name only).
- **No Restricted fields and no card values in SQL text.** The StarRocks audit log stores the full SQL
  of every query ([AuditLoader](https://docs.starrocks.io/docs/administration/management/audit_loader/)),
  so our tools pass only IDs, months and dates as parameters. The audit log itself is Confidential.
- Our MCP server's call log keeps who asked, which AI agent and tool, the parameters and the number of
  rows returned, **not the result values**.

## Retention and deletion

| Table | Kept | How it is removed |
|---|---|---|
| `fact_transactions` | 18 months | daily partitions; older partitions dropped automatically (partition time-to-live, exact property checked against the docs in 2.2) |
| `processor_residuals` | 18 months | monthly partitions dropped |
| `dim_merchant`, `dim_agent` | while active, then 18 months | delete by key (Primary Key tables) |
| `pp_ai.ai_tool_calls`, `pp_ai.ai_answers` (AI call log, 4.2), `starrocks_audit_db__.starrocks_audit_tbl__` (audit log, 3.2) | 18 months | daily partitions dropped (`partition_retention_condition`) |
| Redpanda topic `pp.transactions` (same fields as `fact_transactions`) | 7 days | topic retention (`retention.ms`); also how long a paused load can wait |
| Redpanda topics `pp.ai_tool_calls`, `pp.ai_answers` (same fields as the pp_ai tables) | 7 days | topic retention (`retention.ms`) |
| `dim_processor`, `dim_pricing_plan` | kept (pricing versioned) | not removed |

A merchant's request to delete their data = delete their rows by `merchant_id` in every table, then
re-run the reconciliation (3.3) so totals are restated, not silently changed.

## Encryption
- **In transit:** in this PoC everything is on one Mac (127.0.0.1). In production, clients connect over
  TLS ([SSL authentication](https://docs.starrocks.io/docs/administration/user_privs/ssl_authentication/)).
- **At rest, this PoC:** the Mac's disk is encrypted (FileVault). StarRocks' own encryption is **not**
  on, written down honestly below.
- **At rest, production:** StarRocks transparent data encryption, `enable_transparent_data_encryption`
  ([BE configuration](https://docs.starrocks.io/docs/administration/configuration/BE_parameters/stats_storage/)).
  It cannot be changed at runtime and must be enabled **before the cluster is created**, with the same
  setting on FE and BE. Plus AWS KMS encryption on the storage underneath.
- **Gap:** our PoC cluster (card 0.2) was created without it. Turning it on means rebuilding the
  cluster; that is a phase-2 hardening step.

See [ADR 0001](adr/0001-card-data.md) for the card-data decision.
