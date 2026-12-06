-- Operations bookkeeping (card 3.2). Safe to re-run.
-- One row per generation of the Routine Load job. A job is replaced (for example to move it from root
-- to pp_loader) by stopping it at a known offset and starting the next one from the next offset.
-- Its final counts are kept here, because Routine Load statistics start at 0 for every new job and a
-- stopped job is cleaned up after a while. scripts/stream_check.py checks every generation.
USE pennyperfect;

CREATE TABLE IF NOT EXISTS ops_stream_jobs (
    generation          INT          NOT NULL,
    job_name            VARCHAR(64)  NOT NULL,
    created_by          VARCHAR(64)  NOT NULL,   -- the database user the job runs as
    topic               VARCHAR(128) NOT NULL,
    start_offsets       VARCHAR(512) NOT NULL,   -- JSON {"partition": first offset this job reads}
    end_offsets         VARCHAR(512) NULL,       -- JSON {"partition": last offset it read}; NULL = running
    loaded_rows         BIGINT       NULL,
    rejected_rows       BIGINT       NULL,
    filtered_rows       BIGINT       NULL,
    reviewed_uncounted  BIGINT       NOT NULL,   -- messages counted nowhere but found and reviewed (runbook)
    started_at          DATETIME     NOT NULL,
    stopped_at          DATETIME     NULL,
    note                VARCHAR(256) NULL
) PRIMARY KEY (generation)
DISTRIBUTED BY HASH (generation);
