---
name: health-check
description: Run the weekly account health check (make health) and summarize the page in three lines. Use when asked for the account's health, the weekly report, or "how is the cluster".
disable-model-invocation: false
---

# Weekly health check (card 7.1)

1. Run `make health`. If a check is `unknown`, say which source could not be read; do not call it ok.
2. Read the page it wrote (`docs/health/<year>-W<week>.md`).
3. Answer in three lines:
   - the counts (ok, warn, fail, unknown);
   - the recommendation, word for word;
   - any `fail` by id and title.
4. Never paste data values; the page has none, and the answer must not add any.
5. For what to do next, point to `docs/runbook.md` section 5. A person decides any change.

(Kept in `docs/skills/` in the repo; Lubo copies it to `.claude/skills/health-check/SKILL.md`.)
