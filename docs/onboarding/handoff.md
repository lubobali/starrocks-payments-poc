# Sales handoff: PennyPerfect Payments

> Fictional customer. This is the document a post-sales engineer writes on day one, from the
> sales notes and the kickoff call, before touching the cluster.

## Customer profile
PennyPerfect Payments is a mid-size **ISO / merchant services company**: a middleman between merchants
and card processors. They sign up merchants (mostly restaurants and retail), route their card payments
through 3 processors, and earn a share of the processing fees (the **residual**). A network of sales
agents brings in the merchants and earns a commission on that residual.

| | |
|---|---|
| Merchants | ~5,000 |
| Sales agents | ~300 |
| Card processors | 3 |
| Card transactions | ~2M a day |
| History they need | 18 months |
| Where their data lives today | Postgres, in their own AWS account |
| Team on their side | 2 data engineers, 1 finance lead, 1 security lead |

## Their pains, in their words
- "Our residual report takes **40 minutes** on Postgres."
- "Month-end close takes **3 days**. Finance re-checks every number by hand."
- "Dashboards **time out** when the agents log in on Monday morning."
- "We want an **AI assistant** so 300 agents can ask 'what did I earn this month?' without calling us."
- Security lead: "Agents must **never** see each other's merchants or earnings. And no full card numbers, ever."

## Success criteria (agreed at kickoff)
Each criterion has a test and a card that proves it. Nothing counts as done on opinion.

| # | Criterion | How it is measured | Proved in |
|---|---|---|---|
| 1 | Residual report over 12 months **< 1 second** | Same report SQL, timed 10 runs, median and worst, through the secured path | 3.1 (materialized views), measured in 5.1 |
| 2 | 300 AI agent sessions at once, **p95 < 1 second**, while live data keeps loading | Load test: 300 agent sessions at once, each as its own read-only user, fixed-tool queries plus varied ad-hoc queries, with the stream running; resource group keeps finance's report fast | 5.1 |
| 3 | Live data fresh **within 5 minutes** | Time from an event entering the stream to being visible in a query | 2.4 (Routine Load) |
| 4 | Totals reconcile **to the cent** | StarRocks totals vs the generator's control totals, by month, processor, merchant and agent: difference = 0 | 2.1 (money rules), 3.3 (reconcile) |
| 5 | **Security:** no agent (human or AI) sees another agent's data; no full card numbers stored; every access audited; zero silent successes in prompt-injection tests | Row-access tests per agent; scan for card numbers; audit log query; attack test set | 1.3, 3.2, 4.2 (v1); 4.3 (v2) |

## Deployment decision

**For production we recommend PhoenixAI Cloud (BYOC) on AWS, in shared-data mode.**

- **BYOC (bring your own cloud):** the vendor operates StarRocks, but the data and the compute stay in
  PennyPerfect's own AWS account. Their data is already in AWS, and their security lead wants it to
  stay there.
- **Shared-data mode:** data sits in their S3; compute nodes (CNs) only compute and cache hot data, and
  can be added or removed in seconds ([architecture](https://docs.starrocks.io/docs/introduction/Architecture/)).
  This fits month-end close: add compute for 3 days, remove it after.
- **Why not shared-nothing in production:** shared-nothing stores data on the compute nodes. It gives the
  best raw speed, but storage and compute grow together. The docs say that when the cache is hit, shared-data
  query performance is comparable to shared-nothing ([architecture](https://docs.starrocks.io/docs/introduction/Architecture/)).
- **Day-one decision:** a cluster cannot be switched between the two modes in place
  ([feature support](https://docs.starrocks.io/docs/deployment/feature-support-shared-data/)). Changing
  later means a new cluster and a data migration
  ([migration tool](https://docs.starrocks.io/docs/administration/data_migration_tool/)). Before
  committing, check that every feature we need is supported in shared-data (same feature support page).

**This PoC runs shared-nothing, in one container on a Mac** that stands in for their AWS account
(card 0.2). Tables, money logic, security and the AI agent work the same in both modes; only where the
data is stored changes. This gap is written down on purpose. One shared-data run is card 9.2 (v2).

**When on-prem (PhoenixAI Anywhere, self-managed) fits better:** a bank or fintech whose rules do not
allow a vendor inside their cloud, or an air-gapped network. Then the customer runs StarRocks and
support works only from what they send: query profiles, EXPLAIN plans, schema, statistics, metrics and
logs, never raw data. Cards 7.1 and 7.2 already work this way. The full on-prem section is in the
go-live report (8.2).

## Scale: real volume vs this PoC
- **Real volume:** ~2M transactions a day × 18 months ≈ **1.1 billion rows**.
- **This PoC:** StarRocks has 6 GB of memory on a laptop, so it runs a **scaled set**. The generator
  (2.1) can produce the full 5,000 merchants; the row count we load is set in 2.2 after a load test,
  and written in the README next to every result.
- **Why the results still mean something:** the table design, partitioning, materialized views,
  security and reconciliation are the same at any size. Speed numbers are reported with the row count
  and the hardware next to them, never as a promise for production.
- **Production sizing, first estimate** (from [Plan StarRocks Cluster](https://docs.starrocks.io/docs/deployment/preparation/plan_cluster/)):
  3 FE nodes for high availability (8 cores, 16 GB each); 3 CN nodes to start (16 cores, 64 GB each),
  with the local cache sized to hold the hot data (the last few months). **To confirm with a load test**
  on their real volume before go-live.

## Open questions for the kickoff call
Things only PennyPerfect can answer. Until then, the assumptions in [plan.md](plan.md) apply.

1. **Processor files:** format and delivery of each processor's transaction and residual files (SFTP,
   API, Kafka?), and how late corrections arrive.
2. **Month-end cut-off:** which timezone and hour closes the month? (We assume UTC midnight.)
3. **Residual and commission rules:** who owns them, and where are they written today? We need one
   signed-off version before building the money logic.
4. **Access:** which identity provider (SSO)? Who besides agents gets access (finance, support, auditors)?
5. **Compliance:** PCI DSS scope, SOC 2, data retention (is 18 months a rule or a wish?), right to delete.
6. **Peaks:** busiest hours and days (we were told Monday morning and month-end).
7. **Go-live owner:** who signs off on each success criterion?
8. **Support:** support tier, on-call contacts, and the escalation path for an S1.
