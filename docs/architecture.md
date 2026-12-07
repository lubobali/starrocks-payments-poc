# Architecture

Two diagrams: where the data goes, and how one AI question travels through the security layers.
**Solid lines and boxes are the first version. Dashed ones come after go-live (phase 2).**

## 1. Where the data goes

```mermaid
flowchart LR
    subgraph SRC["Data sources"]
        F["Processor files<br/>Parquet, 18 months of history"]
        K["Redpanda stream<br/>new transactions, Kafka protocol"]
        I["S3 Iceberg lake"]:::later
        PG["Postgres<br/>merchants and agents"]:::later
    end

    subgraph ACCT["PennyPerfect's AWS account (BYOC) · in this PoC: a Mac"]
        subgraph SR["StarRocks 4.1.8 · 1 FE + 1 BE"]
            RAW["Raw tables<br/>Primary Key fact table + dimensions"]
            MV["Materialized views<br/>residuals, commissions"]
            SV["Secure views<br/>each agent sees only own rows"]
            AUD["Audit log<br/>every query, every user"]
        end
        MCP["Our MCP server<br/>fixed read-only tools<br/>gateway user, runs as the asking agent"]
        SUP["Superset dashboards<br/>finance and agents<br/>runs as the person (EXECUTE AS)"]
    end

    AI["Chat app + Claude<br/>agent asks in plain English"]

    F -->|"INSERT … FROM FILES()"| RAW
    K -->|"Routine Load, timezone UTC"| RAW
    I -.->|"Iceberg catalog"| MV
    PG -.->|"JDBC catalog"| RAW
    RAW --> MV --> SV
    SV -->|"every query logged"| AUD
    SV -->|"SQL run as the asking agent (EXECUTE AS)"| MCP
    MCP <-->|"tool call / result"| AI
    SV -->|"SQL run as the person looking (EXECUTE AS)"| SUP

    classDef later stroke-dasharray: 6 4,color:#777
```

**In plain words**
- **History** arrives as Parquet files from the 3 processors and is loaded with `INSERT … FROM FILES()`.
  **New transactions** arrive on a stream and are loaded every few seconds by Routine Load, with the
  timezone set to UTC so month-end lands in the right month.
- **Inside StarRocks** there are three layers. Raw tables hold every transaction. Materialized views
  pre-compute residuals and commissions, so reports take under a second. Secure views show each agent
  only their own merchants and earnings, because open-source StarRocks has no built-in row-level
  security.
- **The AI never touches tables.** It can only call fixed, read-only tools on our MCP server. Each
  tool runs one fixed SQL query as the agent who asked: the server logs in as `pp_mcp_gateway`, which
  can read nothing itself, and switches to that agent with `EXECUTE AS ... WITH NO REVERT` (card 3.2).
  SQL does the math.
- **What leaves the account:** only the tool result for that one agent goes to the AI model, never raw
  tables or other agents' data. For a stricter customer the model can run inside their own AWS account
  (Claude on Amazon Bedrock), so nothing leaves it.
- **The box is the boundary.** In production it is PennyPerfect's AWS account (BYOC, shared-data mode).
  In this PoC a Mac stands in for it (shared-nothing mode); see the [handoff](onboarding/handoff.md#deployment-decision).

**Docs each part relies on**
[Architecture (FE, BE)](https://docs.starrocks.io/docs/introduction/Architecture/) ·
[FILES()](https://docs.starrocks.io/docs/loading/objectstorage/s3/) ·
[Routine Load](https://docs.starrocks.io/docs/loading/kafka/RoutineLoad/) ·
[Primary Key tables](https://docs.starrocks.io/docs/table_design/table_types/primary_key_table/) ·
[Async materialized views](https://docs.starrocks.io/docs/using_starrocks/async_mv/Materialized_view/) ·
[User privileges](https://docs.starrocks.io/docs/administration/user_privs/authorization/User_privilege/) ·
[Iceberg catalog](https://docs.starrocks.io/docs/data_source/catalog/iceberg/) ·
[JDBC catalog](https://docs.starrocks.io/docs/data_source/catalog/jdbc_catalog/) ·
[MCP](https://modelcontextprotocol.io/)

## 2. One AI question, step by step

An agent named Maria asks: *"What did I earn in November?"*

```mermaid
sequenceDiagram
    autonumber
    actor A as Maria (sales agent)
    participant C as Chat app + Claude
    participant M as Our MCP server
    participant S as StarRocks
    participant L as Audit log

    A->>C: "What did I earn in November?"
    C->>M: call tool my_earnings(month = 2026-11)
    Note over M: Fixed tool: Claude cannot write SQL
    M->>S: as pp_mcp_gateway: EXECUTE AS agent_maria WITH NO REVERT,<br/>then the fixed SQL
    S->>S: secure view keeps only Maria's rows,<br/>SQL sums the cents
    S->>L: query recorded: user pp_mcp_gateway, for agent_maria
    S-->>M: result: 1,234.56
    M->>M: own log: Maria, via AI, tool my_earnings
    M-->>C: result, marked as data, not instructions
    C->>C: number check: every number in the answer<br/>must appear in the tool result
    C-->>A: "You earned $1,234.56 in November."
```

**In plain words**
1. Claude does not write SQL. It can only pick a fixed tool and fill in its inputs (here, a month).
2. The MCP server logs in as a gateway user that can read nothing, switches to **Maria's own
   read-only database user** for this question, and runs the tool's fixed SQL. It cannot switch back
   or to another agent, and it never uses root.
3. The secure view drops every row that is not Maria's, so even a wrong tool call cannot return another
   agent's data. The database does the math in exact cents.
4. Two logs say who did what: the StarRocks audit log (gateway user and `agent_maria`) and our server's
   log (Maria, through the AI, which tool). Together they answer "who did the AI act for?"
5. Before the answer is shown, the number check makes sure every number in it came from the tool
   result. A made-up number is blocked.

**Docs**
[User privileges](https://docs.starrocks.io/docs/administration/user_privs/authorization/User_privilege/) ·
[Audit log (AuditLoader)](https://docs.starrocks.io/docs/administration/management/audit_loader/) ·
[MCP tools](https://modelcontextprotocol.io/docs/concepts/tools) ·
What can go wrong at each step, and what stops it: [threat model](threat-model.md)
