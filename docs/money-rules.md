# Money rules

> The single definition of how PennyPerfect's money is calculated. Written before any code.
> It is built twice, independently: in Python (`generator/money.py`, the source of truth) and in SQL
> in StarRocks (cards 3.1 and 4.1). Card 3.3 proves the two agree to the cent.
> All rates below are **fictional**. They are not any real processor's or card network's rates.

## Basics
- **All money is in integer cents.** $12.34 is `1234`. No floating point anywhere.
- **Rates are integer basis points (bps).** 1 bps = 0.01%, so 275 bps = 2.75%.
- **Months are UTC calendar months.** The month closes at 00:00:00 UTC on the 1st.
- **Refunds and chargebacks count in the month they happen**, not the month of the original sale.
- The transaction data holds **amounts only, not fees.** Fees are always calculated from the rate tables,
  so the SQL build cannot just add up numbers the Python build already worked out.

## Rounding
**Rule: round half away from zero.** 2.5 → 3, 2.4 → 2, −2.5 → −3.

**Where:** only at the level where money is really charged or paid:

| Amount | Rounded per |
|---|---|
| merchant fee, processor cost | transaction |
| residual | processor × merchant × month |
| agent commission | agent × merchant × processor × month |

Totals (per agent, per month, per company) are **sums of already-rounded lines, never rounded again.**

**One helper does it**, in integer math: `div_round(n, d)` = `n / d` rounded half away from zero.

**Traps this avoids** (checked on StarRocks 4.1.8, Dec 4, 2026):

| | Python | StarRocks |
|---|---|---|
| `round(2.5)` | **2** (half to even) | **3** (half away from zero) |
| `-7 // 2` vs `-7 DIV 2` | **−4** (floor) | **−3** (toward zero) |
| `0.125` to 2 places | depends on float | **0.13** |

So Python's `round()` and `//` are never used on money; a test fails if they appear in the generator
outside the helper. In SQL, money is never divided with `/` (BIGINT / INT gives DOUBLE). The SQL helper is
integer-only and was tested equal to the Python one on 981 cases, including every exact half (card 3.1):
```sql
CASE WHEN n >= 0 THEN (n * 2 + d) DIV (d * 2) ELSE -((-n * 2 + d) DIV (d * 2)) END
```
Not `sign(n) * ...`: `sign()` returns FLOAT in StarRocks, which would turn money into floating point.

**Overflow (corrected in 3.1).** An earlier version of this page said `sql_mode` `ERROR_IF_OVERFLOW` turns
an overflow into an error. Tested on 4.1.8: it covers DECIMAL only. **BIGINT arithmetic wraps silently**
(`9223372036854775807 * 2 = -2`, with or without that mode). So we keep every product far below the
BIGINT limit (9.2 × 10^18) and check the inputs:

| Product | Bound on the input | Largest product |
|---|---|---|
| amount × bps (fees, cost) | \|amount\| ≤ 10^9 cents ($10M per transaction), bps ≤ 10,000 | 2 × 10^13 |
| net × share, residual × split | \|net\| ≤ 10^12 cents per merchant-month | 2 × 10^16 |

`scripts/verify_money.py` fails if loaded data passes these bounds (largest amount today: $5,000).

## Rate tables (fictional)

**Pricing plans: what the merchant pays**

| Plan | Percent | Fixed per sale | Chargeback fee |
|---|---|---|---|
| P1 Restaurant | 275 bps | 10¢ | 2500¢ |
| P2 Retail | 250 bps | 10¢ | 2500¢ |
| P3 High volume | 199 bps | 5¢ | 2500¢ |

**Interchange: what the card network side costs, by brand**

| Brand | Percent | Fixed per sale |
|---|---|---|
| Visa | 165 bps | 10¢ |
| Mastercard | 170 bps | 10¢ |
| Discover | 160 bps | 5¢ |
| Amex | 230 bps | 10¢ |

**Processors: markup, PennyPerfect's share of the net, chargeback cost**

| Processor | Markup | PennyPerfect's share | Chargeback cost |
|---|---|---|---|
| 1 Processor Alpha | 10 bps | 8000 bps (80%) | 2000¢ |
| 2 Processor Bravo | 12 bps | 7500 bps (75%) | 2000¢ |
| 3 Processor Charlie | 8 bps | 8500 bps (85%) | 2000¢ |

**Agents:** each agent has a commission split between 3000 and 5000 bps (30%–50%) of the residual.
Each merchant has one plan, one processor and one agent.

## Formulas

**Per transaction** (amount is negative for refunds and chargebacks):

```
pct_fee         = div_round(amount × plan.percent_bps, 10000)
merchant_fee    = pct_fee + plan.fixed_cents            (sale)
                = pct_fee                               (refund: fixed fee is not refunded)
                = pct_fee + plan.chargeback_fee_cents   (chargeback)

pct_cost        = div_round(amount × (interchange.percent_bps[brand] + processor.markup_bps), 10000)
processor_cost  = pct_cost + interchange.fixed_cents[brand]     (sale)
                = pct_cost                                       (refund: fixed cost is not returned)
                = pct_cost + processor.chargeback_cost_cents     (chargeback)

net             = merchant_fee − processor_cost         (may be negative)
```

**Per processor × merchant × month:**
```
residual   = div_round(sum(net) × processor.share_bps, 10000)
```

**Per agent × merchant × processor × month:**
```
commission = div_round(residual × agent.split_bps, 10000)
```

## Worked examples (calculated by hand; they are also the test cases)

**E1. Plain sale.** Visa, $100.00, plan P1, Processor Alpha.
- merchant fee = 10000 × 275 / 10000 = 275 → 275 + 10 = **285**
- processor cost = 10000 × (165 + 10) / 10000 = 175 → 175 + 10 = **185**
- net = **100**

**E2. Normal rounding.** Mastercard, $12.34, plan P1, Processor Bravo.
- merchant fee = 1234 × 275 / 10000 = 33.935 → 34 → **44**
- processor cost = 1234 × (170 + 12) / 10000 = 22.4588 → 22 → **32**
- net = **12**

**E3. Exact half.** Visa, $10.60, plan P2, Processor Alpha.
- merchant fee = 1060 × 250 / 10000 = **26.5 → 27** → **37** (Python's `round()` would give 26 → 36: one cent off)
- processor cost = 1060 × 175 / 10000 = 18.55 → 19 → **29**
- net = **8**

**E4. Refund of E1.** Visa, −$100.00, plan P1, Processor Alpha.
- merchant fee = −10000 × 275 / 10000 = **−275** (the 10¢ fixed fee is not refunded)
- processor cost = −10000 × 175 / 10000 = **−175**
- net = **−100**

**E5. Chargeback.** Visa, −$50.00, plan P1, Processor Alpha.
- merchant fee = −5000 × 275 / 10000 = −137.5 → **−138**, + 2500 chargeback fee = **2362**
- processor cost = −5000 × 175 / 10000 = −87.5 → **−88**, + 2000 chargeback cost = **1912**
- net = **450**

**E6. Negative net.** Amex, $20.00, plan P3, Processor Charlie.
- merchant fee = 2000 × 199 / 10000 = 39.8 → 40 → **45**
- processor cost = 2000 × (230 + 8) / 10000 = 47.6 → 48 → **58**
- net = **−13** (PennyPerfect loses 13¢ on this sale: Amex costs more than plan P3 charges)

**E7. Month boundary.** A sale at `2026-10-31 23:59:59` UTC counts in **October**. Its refund at
`2026-11-01 00:00:00` UTC counts in **November**.

**E8. Residual and commission.** Merchant on plan P1 and Processor Alpha (share 8000 bps); agent split
4000 bps. October transactions: E1 (net 100), E5 (net 450), and a Visa sale of $10.60 on plan P1:
- that sale: merchant fee = 1060 × 275 / 10000 = 29.15 → 29 → 39; cost = 18.55 → 19 → 29; net = 10
- sum of net = 100 + 450 + 10 = **560**
- residual = 560 × 8000 / 10000 = **448**
- commission = 448 × 4000 / 10000 = 179.2 → **179**
