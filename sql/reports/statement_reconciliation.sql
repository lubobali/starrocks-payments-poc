-- Card 3.3: what each processor owes us (or we owe back), per closed month, from the finance view.
-- owed_to_us = short payments + missing lines; over_paid = may have to be returned;
-- unknown = lines we cannot match (to investigate with the processor).
SELECT
    month_start,
    processor_name,
    count(*)                                                                AS lines,
    sum(status = 'MATCH')                                                   AS matched,
    sum(status <> 'MATCH')                                                  AS exceptions,
    sum(expected_cents)                                                     AS expected_cents,
    sum(paid_cents)                                                         AS paid_cents,
    -sum(if(status IN ('SHORT', 'MISSING_LINE'), difference_cents, 0))      AS owed_to_us_cents,
    sum(if(status = 'OVER', difference_cents, 0))                           AS over_paid_cents,
    sum(if(status = 'UNKNOWN_LINE', paid_cents, 0))                         AS unknown_cents
FROM pp_secure.sv_fin_reconciliation
GROUP BY month_start, processor_name
HAVING exceptions > 0
ORDER BY month_start, processor_name;
