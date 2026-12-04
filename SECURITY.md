# Security policy

## Reporting a problem
Please report it privately through GitHub: the **Security** tab, then **Report a vulnerability**.
Do not open a public issue for a security problem. Include what you found and how to reproduce it.
You can expect a first answer within 7 days.

## What this project is
An independent learning project. It is not audited or certified, and there is no bug bounty.
**All data is fictional**: no real merchants, card numbers or people. It is still handled as if it
were real payments data.

## Where secrets live
- Passwords and API keys live only in a local `.env` file, which git ignores. `.env.example` lists
  the names, never the values.
- Every commit is scanned for secrets (gitleaks, through prek) before it is created. A commit that
  contains a secret is blocked.
- The Claude API key is used only for local demos and evals. It is never committed or shared.

## Card data rules
No full card numbers and no CVV, anywhere: only a token, the last 4 digits, the card brand and the
BIN. The full rules are in [docs/data-classification.md](docs/data-classification.md), and every commit is
checked for card numbers (a prek hook blocks any Luhn-valid card number).

## Supported versions
Only the latest commit on `main` is supported.
