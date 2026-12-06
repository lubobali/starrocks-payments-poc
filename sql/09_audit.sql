-- Audit log as a table (card 3.2). Safe to re-run. Run as root.
-- The AuditLoader plugin (scripts/audit_setup.sh) copies every audit event (queries, slow queries,
-- logins, failed logins) from the FE into this table by Stream Load.
-- Columns: exactly the official DDL, so the plugin can load them
-- (https://docs.starrocks.io/docs/administration/management/audit_loader/).
-- Changed from the docs: 18-month retention instead of 30 partitions (docs/data-classification.md).
-- The table holds full SQL text, so it is Confidential: our tools pass only ids, months and dates.

CREATE DATABASE IF NOT EXISTS starrocks_audit_db__;

CREATE TABLE IF NOT EXISTS starrocks_audit_db__.starrocks_audit_tbl__ (
  `queryId` VARCHAR(64) COMMENT "Unique ID of the query",
  `timestamp` DATETIME NOT NULL COMMENT "Query start time",
  `queryType` VARCHAR(12) COMMENT "Query type (query, slow_query, connection)",
  `clientIp` VARCHAR(32) COMMENT "Client IP",
  `user` VARCHAR(64) COMMENT "Query username",
  `authorizedUser` VARCHAR(64) COMMENT "Unique identifier of the user, i.e., user_identity",
  `resourceGroup` VARCHAR(64) COMMENT "Resource group name",
  `catalog` VARCHAR(32) COMMENT "Catalog name",
  `db` VARCHAR(96) COMMENT "Database where the query runs",
  `state` VARCHAR(8) COMMENT "Query state (EOF, ERR, OK)",
  `errorCode` VARCHAR(512) COMMENT "Error code",
  `errorMessage` VARCHAR(1048576) NULL COMMENT "Error message returned to the client",
  `queryTime` BIGINT COMMENT "Query execution time (milliseconds)",
  `scanBytes` BIGINT COMMENT "Number of bytes scanned by the query",
  `scanRows` BIGINT COMMENT "Number of rows scanned by the query",
  `returnRows` BIGINT COMMENT "Number of rows returned by the query",
  `cpuCostNs` BIGINT COMMENT "CPU time consumed by the query (nanoseconds)",
  `memCostBytes` BIGINT COMMENT "Memory consumed by the query (bytes)",
  `stmtId` INT COMMENT "Incremental ID of the SQL statement",
  `isQuery` TINYINT COMMENT "Whether the SQL is a query (1 or 0)",
  `feIp` VARCHAR(128) COMMENT "FE IP that executed the statement",
  `stmt` VARCHAR(1048576) COMMENT "Original SQL statement",
  `digest` VARCHAR(32) COMMENT "Fingerprint of slow SQL",
  `planCpuCosts` DOUBLE COMMENT "CPU usage during query planning (nanoseconds)",
  `planMemCosts` DOUBLE COMMENT "Memory usage during query planning (bytes)",
  `pendingTimeMs` BIGINT COMMENT "Time the query waited in the queue (milliseconds)",
  `candidateMVs` VARCHAR(65533) NULL COMMENT "List of candidate materialized views",
  `hitMvs` VARCHAR(65533) NULL COMMENT "List of matched materialized views",
  `QueriedRelations` ARRAY<VARCHAR(65533)> NULL COMMENT "List of directly referenced tables and views",
  `warehouse` VARCHAR(32) NULL COMMENT "Warehouse name"
) ENGINE = OLAP
DUPLICATE KEY (`queryId`, `timestamp`, `queryType`)
COMMENT "Audit log table"
PARTITION BY date_trunc('day', `timestamp`)
PROPERTIES (
  "replication_num" = "1",
  "partition_retention_condition" = "`timestamp` >= CURRENT_DATE() - INTERVAL 18 MONTH"
);

-- The plugin's own login can only add rows (Stream Load needs INSERT).
CREATE ROLE IF NOT EXISTS pp_audit_loader;
GRANT INSERT ON TABLE starrocks_audit_db__.starrocks_audit_tbl__ TO ROLE pp_audit_loader;

-- Reading the audit trail is its own role (security review, the watcher agent in 6.1).
CREATE ROLE IF NOT EXISTS pp_auditor;
GRANT SELECT ON TABLE starrocks_audit_db__.starrocks_audit_tbl__ TO ROLE pp_auditor;
