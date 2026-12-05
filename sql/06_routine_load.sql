-- Live transactions: Redpanda topic pp.transactions -> fact_transactions (card 2.4).
-- Created by scripts/stream_start.sh (CREATE ROUTINE LOAD cannot be re-run, so make schema skips it).
-- Docs: https://docs.starrocks.io/docs/sql-reference/sql-statements/loading_unloading/routine_load/CREATE_ROUTINE_LOAD/
CREATE ROUTINE LOAD pennyperfect.pp_transactions_stream ON fact_transactions
COLUMNS (txn_id, txn_date, txn_ts, merchant_id, processor_id, agent_id, txn_type, currency,
         amount_raw, original_txn_id, card_token, card_last4, card_brand, card_bin,
         -- Money guard. Tested: strict_mode loads the text "12.50" into BIGINT as 12 (silently
         -- wrong money). Only a whole number of cents passes; anything else becomes NULL, which
         -- the NOT NULL column rejects as an error row (counted, with the row in the error log).
         amount_cents = if(regexp(amount_raw, '^-?[0-9]{1,15}$'), CAST(amount_raw AS BIGINT), NULL))
PROPERTIES (
    "format" = "json",
    "jsonpaths" = "[\"$.txn_id\",\"$.txn_date\",\"$.txn_ts\",\"$.merchant_id\",\"$.processor_id\",\"$.agent_id\",\"$.txn_type\",\"$.currency\",\"$.amount_cents\",\"$.original_txn_id\",\"$.card_token\",\"$.card_last4\",\"$.card_brand\",\"$.card_bin\"]",
    -- The default is Asia/Shanghai. Our times are UTC strings, but any time function in a
    -- mapping would shift 8 hours: set on purpose.
    "timezone" = "UTC",
    -- A value that does not fit its column (text in amount_cents) is an error, not a NULL.
    "strict_mode" = "true",
    "max_batch_interval" = "10",
    "desired_concurrent_number" = "3",
    -- A few bad rows are rejected and counted (Statistic.errorRows, ErrorLogUrls) while good data
    -- keeps flowing; more than 10 in one error window pauses the job. max_filter_ratio stays at its
    -- default on purpose: at 0, one bad row fails its whole batch and pauses the stream for all
    -- 5,000 merchants (tested). Cut-off JSON is skipped and counted nowhere (tested on 4.1.8):
    -- scripts/stream_check.py catches it by comparing consumed offsets with counted rows.
    "max_error_number" = "10"
)
FROM KAFKA (
    "kafka_broker_list" = "redpanda:9092",
    "kafka_topic" = "pp.transactions",
    "property.group.id" = "pp_starrocks",
    "property.kafka_default_offsets" = "OFFSET_BEGINNING"
);
