-- Calendar dimension, built in SQL (2025-2027). Months are UTC calendar months.
USE pennyperfect;

CREATE TABLE IF NOT EXISTS dim_date (
    date_key     DATE        NOT NULL,
    year         INT         NOT NULL,
    month        INT         NOT NULL,
    month_key    CHAR(7)     NOT NULL,   -- 'YYYY-MM', same format as the control totals
    day_of_month INT         NOT NULL,
    day_of_week  INT         NOT NULL,   -- 1 = Sunday ... 7 = Saturday
    is_weekend   BOOLEAN     NOT NULL,
    is_month_end BOOLEAN     NOT NULL
) PRIMARY KEY (date_key)
DISTRIBUTED BY HASH (date_key);

INSERT INTO dim_date
SELECT d, year(d), month(d), date_format(d, '%Y-%m'), day(d), dayofweek(d),
       dayofweek(d) IN (1, 7), d = last_day(d)
FROM (SELECT date_add('2025-01-01', generate_series) AS d
      FROM TABLE(generate_series(0, 1094))) days;
