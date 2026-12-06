# ADR 0006: AI security review of pull requests, set up so a PR cannot steal from it

- **Status:** accepted, built in 6.3 ([docs/ai-review.md](../ai-review.md))
- **Date:** 2026-12-05
- **Cards:** 4.0 (research), builds in 6.3; repo settings in 8.3
- **Evidence:** [ai-security-research.md](../ai-security-research.md) Q1, Q5

## Context
Card 6.3 wants an AI security review on every pull request, on top of gitleaks, pip-audit, zizmor
and CodeQL. The repo goes public. AI agents in GitHub Actions have been abused through PR and issue
text several times (Nx s1ngularity, Comment and Control, PromptPwnd, Clinejection): untrusted text
in the prompt, broad tools, and secrets in the same job. AI review finds real bugs, but recall is
32-78% across frontier models and a PR can talk a reviewer out of a finding.

## Decision
- **`anthropics/claude-code-action`, pinned by SHA** (v1.0.296 today). Not
  `claude-code-security-review`: its README says it is "not hardened against prompt injection" and it
  has no releases.
- **Trigger `pull_request` only.** Never `pull_request_target`, `issue_comment` or `workflow_run`.
  Keep the action's defaults: only authors with write access, forks skipped, no bots. Never set
  `allowed_non_write_users`, `allow_fork_prs` or `allowed_bots`.
- **Least privilege:** `permissions: {}` at the top; the job gets `contents: read` and
  `pull-requests: write` only. Pass `github_token` so the action uses the job's token, not the
  Claude GitHub App (whose permission set includes writing code and workflows).
- **Tools:** read files (inside the checkout only), `gh pr diff` and the inline-comment tool. Dropped in the build: `gh pr view` (it would hand the model the PR body) and `gh pr comment` (its `--body-file` could post any file; the AI review of its own PR raised this). The summary comes back as structured data and a plain step posts it. No general
  shell, no installs, no running code, no web. Checkout with `persist-credentials: false`; no cache
  in the job; `--max-turns` and a 10-minute timeout.
- **The prompt holds only the repo and PR number.** The checklist (money rules, SQL, secrets, the
  table-function gap, card data) lives in a file on the base branch, which the action restores.
- **Advisory only:** it comments; it never approves, merges or blocks. It is not a required check.
- **Key:** its own Anthropic API key with a monthly spend limit, as a repo secret.
- **Our own Claude Code hooks are off in the review job** (`disableAllHooks`): the action restores
  `.claude/` from the base branch, but our hooks run Python from the checkout, which in CI is the
  PR's code (found while building 6.3; the action's source warns about this).
- **Risk tier by code** (`scripts/pr_risk_tier.py`, run from the base branch, no key); the AI can
  only raise it. Observe mode until card 8.3.
- **AI config files are code:** CODEOWNERS on `.github/workflows/`, `.claude/`, `CLAUDE.md` and
  `.mcp.json` (a 2026 attack used `.claude/settings.json` to run a backdoor).

## Not chosen
- **`claude-code-security-review`:** self-declared not hardened, no releases, the product in the
  Comment and Control finding.
- **Making the review a required check:** it is skipped for forks (and so "passes"), misses many bugs,
  and can be persuaded; the scanners stay the gate.
- **GitHub Copilot code review:** billed per review and the Copilot account is separate; it may be
  added later. CodeQL Autofix comes free once the repo is public.

## Consequences
- The worst case of a successful injection is a misleading comment, or the review key used up to its
  spend limit. It cannot push, merge, approve or read other secrets.
- zizmor has no AI-specific audit yet, so the workflow file is reviewed by hand whenever it changes.
- Threat-model rows T30 and A22 point here.
