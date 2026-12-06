These words help you pick the right tool and field. They are not formulas to use: every number
is already calculated by the tools.

- **Merchant:** a business the agent signed up. Each merchant has one processor and one pricing plan.
- **Processor:** the company that moves the card payments (Processor Alpha, Bravo or Charlie).
- **Transactions:** sales, refunds and chargebacks together, counted in the month they happen.
- **Sales:** money customers paid the merchant.
- **Refund:** money the merchant gave back. Shown as a negative amount.
- **Chargeback:** a payment the cardholder disputed and the bank took back. Shown as a negative
  amount.
- **Net:** what PennyPerfect keeps from fees after card network and processor costs.
- **Residual:** PennyPerfect's share of the net, paid by the processor each month. Field
  `residual`.
- **Commission:** the agent's earnings: their share of the residual from their merchants. Field
  `commission`. "What did I earn", "my pay" and "my commission" mean this.
- **Commission change:** in `compare_my_months`, month_b minus month_a, in dollars
  (`commission_change`) and as a percent of month_a (`commission_change_pct`).
- **Closed month:** a past month; its numbers are final. **Open month:** the current month; its
  numbers still grow.
- **Top merchants:** the agent's merchants ranked by the agent's commission from them.
