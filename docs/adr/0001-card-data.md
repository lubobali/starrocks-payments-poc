# ADR 0001: Never store full card numbers; random token, last 4, brand and 6-digit BIN only

- **Status:** accepted
- **Date:** 2026-12-04
- **Card:** 1.3

## Context
PennyPerfect is an ISO in the card payment flow. Its analytics need to group transactions by card,
show agents which card a transaction was on, and let finance see issuer ranges. None of this needs the
full card number (PAN). Storing a PAN pulls every system that touches it into PCI DSS scope and makes
any leak a card-data breach.

- PCI DSS 3.4.1: at most the BIN and last four digits may be displayed
  ([PCI SSC FAQ 1492](https://www.pcisecuritystandards.org/faqs/1492/)).
- PCI DSS 3.5.1: stored PAN must be unreadable; hashes made after 31 March 2025 must be keyed (3.5.1.1).
- Open-source StarRocks has no column-level privileges and no masking policies
  ([privileges](https://docs.starrocks.io/docs/administration/user_privs/authorization/privilege_item/));
  native masking exists only in the commercial product
  ([CelerData masking policy](https://docs.celerdata.com/BYOC/docs/administration/user_privs/masking_policy)).
- The StarRocks audit log stores full SQL text
  ([AuditLoader](https://docs.starrocks.io/docs/administration/management/audit_loader/)).

## Decision
1. The PAN, CVV/CVC, track data and PIN are never received, stored, logged or committed.
2. `fact_transactions` stores `card_token` (random, from the card vault, never a hash), `card_last4`,
   `card_brand` and `card_bin` (6 digits), as separate columns.
3. Display: last 4 by default; BIN only in finance views; token never shown.
4. Column control through views (no column grants exist); card fields are in no view the AI model reads.
5. A prek hook (`scripts/check_no_card_numbers.py`) blocks any commit containing a Luhn-valid number in
   a card-brand range.

## Consequences
- **Good:** no PAN means nothing to decrypt or leak; PCI scope for the analytics platform stays small;
  the AI path has no card data to expose.
- **Cost:** no analysis that needs the full number (none of PennyPerfect's questions do). Fraud work
  that needs it stays in the processor's systems.
- **To watch:** a new data source that sends PANs must be tokenized before it reaches StarRocks; the
  generator (2.1) and the live schema (2.2) are checked against `docs/data-classification.yaml`.
