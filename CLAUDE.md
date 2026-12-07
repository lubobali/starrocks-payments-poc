# PennyPerfect StarRocks PoC

Fictional payments customer on StarRocks 4.1.8, handled as if the data were real and confidential.
Read `README.md` and the open card first; the board is the plan.

## Commands
- Unit tests (no cluster): `uv run pytest -q` → `187 passed` (count grows; zero failures)
- One file: `uv run pytest -q tests/test_money.py`
- Lint and format: `uv run ruff check .` → `All checks passed!`; `uv run ruff format --check .`
- Every commit hook (gitleaks, PAN guard, threat model, tests, ruff): `prek run --all-files` → all `Passed`
- Threat-model claims incl. open cards: `make threat-model` → `OK: 77 threats ...`
- Cluster checks (need `make up`): `make security-test`, `make reconcile`, `make money-check`
- SQL as a user: `SR_USER=agent_0054 scripts/sr_sql.sh < file.sql` (SQL on stdin; root if no user)

## Verifying your work
Run the unit tests, ruff and `prek run --all-files` before saying a task is done, and paste the
output. Cluster-touching work also runs the matching `make` check. If a test fails, fix the code,
not the test. A Stop hook re-runs the fast checks when code changed.

## Decisions not visible in the code
- Money math lives in SQL views and MVs, and in Python only as `Decimal`. Never float. Rules:
  `docs/money-rules.md`; proof: `make money-check`.
- Card data: tokens only, never a full card number, not even in tests or fixtures (ADR 0001).
  Build test numbers at runtime like `tests/test_check_no_card_numbers.py`.
- Passwords come from `.env` / `.secrets/` by environment variable name, never on a command line or
  in output. Claude can't read those files (deny rules); scripts read them.
- The AI agent gets fixed, tested read-only tools only; no free SQL, no outbound channel (ADR 0003).
  Code decides alerts and attack scores; the AI only explains (ADR 0004, 0005).
- Every threat-model claim must name an existing file, an open card or a reason; the guard checks.
- Security problems found in StarRocks itself: general words only in the repo until fixed upstream.

## Card workflow
Research (current code, official StarRocks docs, primary sources with dates) → expand the card
(What we found, Decision, Acceptance criteria, Steps) → owner says yes → build with tests →
commit → push → CI green → tick boxes, close, move to Done. One branch and PR per card
(`card/<n>-<name>`); Claude merges it after the owner says yes. Commit before switching branches.

## Mistakes already made twice
- Don't claim a number or test count the output doesn't show; quote the run.
- `SHOW PROCESSLIST` first column is the FE name, not the user; kill a query by its `Id`.
- A constant `SELECT` has no query profile; profile tests must read a table.
- `gh run list --commit` needs the full SHA.
- Ruff S607: resolve tools with `shutil.which`, not a bare name in `subprocess`.
