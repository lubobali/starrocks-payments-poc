-- Card 3.3: processor statement reconciliation, for finance.
-- What we are owed (our residual, from the transactions through mv_residual_commission) against
-- what each processor says it paid (processor_residuals), per month x processor x merchant.
-- Closed months only: the current month is still taking live transactions, and processors send
-- their statement after the month ends.
-- status:  MATCH         paid = expected
--          SHORT         paid less than expected          (difference < 0: they owe us)
--          OVER          paid more than expected          (difference > 0: we may owe it back)
--          MISSING_LINE  we expect money, no line at all  (difference = -expected)
--          UNKNOWN_LINE  a line we cannot match to our activity (wrong merchant or processor)
-- difference_cents = paid - expected, NULL counted as 0. All money in integer cents.
-- Safe to re-run. Read by role pp_finance only (agents never: tested in test_row_access.py).
CREATE DATABASE IF NOT EXISTS pp_secure;
USE pp_secure;

CREATE OR REPLACE VIEW sv_fin_reconciliation SECURITY NONE AS
SELECT
    coalesce(e.month_start, s.statement_month)                       AS month_start,
    coalesce(e.processor_id, s.processor_id)                         AS processor_id,
    p.processor_name                                                 AS processor_name,
    coalesce(e.merchant_id, s.merchant_id)                           AS merchant_id,
    m.merchant_name                                                  AS merchant_name,
    e.expected_cents                                                 AS expected_cents,
    s.residual_cents                                                 AS paid_cents,
    coalesce(s.residual_cents, 0) - coalesce(e.expected_cents, 0)    AS difference_cents,
    CASE
        WHEN s.residual_cents IS NULL THEN 'MISSING_LINE'
        WHEN e.expected_cents IS NULL THEN 'UNKNOWN_LINE'
        WHEN s.residual_cents = e.expected_cents THEN 'MATCH'
        WHEN s.residual_cents < e.expected_cents THEN 'SHORT'
        ELSE 'OVER'
    END                                                              AS status
FROM (
    SELECT month_start, processor_id, merchant_id, sum(residual_cents) AS expected_cents
    FROM pennyperfect.mv_residual_commission
    WHERE month_start < date_trunc('month', current_date())
    GROUP BY month_start, processor_id, merchant_id
) e
FULL OUTER JOIN (
    SELECT statement_month, processor_id, merchant_id, residual_cents
    FROM pennyperfect.processor_residuals
    WHERE statement_month < date_trunc('month', current_date())
) s
    ON  e.month_start  = s.statement_month
    AND e.processor_id = s.processor_id
    AND e.merchant_id  = s.merchant_id
LEFT JOIN pennyperfect.dim_processor p ON p.processor_id = coalesce(e.processor_id, s.processor_id)
LEFT JOIN pennyperfect.dim_merchant  m ON m.merchant_id  = coalesce(e.merchant_id, s.merchant_id);

GRANT SELECT ON VIEW pp_secure.sv_fin_reconciliation TO ROLE pp_finance;
