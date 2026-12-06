# AI agent security: what is true in December 2026 (card 4.0)

> Research before we build the AI agent (cards 4.1-4.3) and the defense agents (6.1-6.3). Every
> claim has a source and a date. I opened every source below on 2026-12-05 unless it says
> **(unverified)**. Vendor numbers are marked **(vendor)**. The decisions are in ADRs
> [0003](adr/0003-ai-agent-design.md), [0004](adr/0004-attack-testing.md),
> [0005](adr/0005-security-watcher.md) and [0006](adr/0006-ai-code-review.md).

## Short answer
1. **Attackers already use AI agents for real intrusions**, but the cases that worked in the wild
   are mostly **supply-chain attacks** (poisoned packages, MCP servers, CI workflows). The famous
   prompt-injection cases against MCP and AI assistants were demos or fixed bugs.
2. **What works against prompt injection is architecture, not filters.** Every filter and classifier
   tested against adaptive attackers was broken. Designs that limit what the agent *can do* after
   it reads untrusted text hold. Our design (fixed read-only tools, no outbound channel, access
   decided by StarRocks) is the evidence-backed kind.
3. **What architecture does not fix:** the model can still be fooled into *saying* something wrong.
   For numbers our number check catches it; for text we show data next to the answer.
4. **AI defense agents help analysts, but nobody has shown one working alone.** And an AI that reads
   logs can be fooled by attacker text in the logs. So code detects, the AI explains.
5. **AI judges cannot score attacks reliably.** Attack tests must be scored by code.
6. **AI code review finds real bugs, but misses many** (recall 32-78%) and can be talked out of a
   finding. It is advice on top of the scanners, never a gate, and it must be set up so that a PR
   cannot steal its keys: that has already happened to several AI actions.

## Q1. What attackers already automate with AI

**Intrusion campaigns**
- **GTG-1002** (Anthropic, [2025-11-13](https://www.anthropic.com/news/disrupting-AI-espionage)): a
  state-sponsored group used Claude Code for about 80-90% of an espionage campaign; humans decided
  at 4-6 points; about 30 targets, "a small number" breached. The report says Claude also invented
  credentials and overstated findings. Real, but not autonomous hacking at scale.
- **Google GTIG**: first malware that asks an LLM for commands during an attack, PROMPTSTEAL
  ([2025-11-05](https://cloud.google.com/blog/topics/threat-intelligence/threat-actor-usage-of-ai-tools));
  first AI-developed zero-day used by criminals
  ([2026-05-11](https://cloud.google.com/blog/topics/threat-intelligence/ai-vulnerability-exploitation-initial-access));
  exploit agents that turn a vendor patch into a working exploit within a day, and a group that edits
  `.claude/settings.json` in victims' repos so that starting Claude Code installs a backdoor
  ([2026-11-16](https://cloud.google.com/blog/topics/threat-intelligence/agentic-threat-activity-crosses-a-significant-threshold)).
- **DARPA AIxCC** ([2025-08-08](https://darpa.mil/news/2025/aixcc-results)): AI systems found 54 of
  63 planted bugs and 18 real ones, at about $152 a task. Finding bugs is getting cheap for both sides.

**Prompt injection and agent hijacking** (all demos or fixed bugs, no confirmed breach)
- GitHub MCP: a public issue made an agent copy private-repo data into a public PR
  ([Invariant Labs, 2025-05-26](https://invariantlabs.ai/blog/mcp-github-vulnerability)).
- Supabase MCP: a support ticket made an agent with a role that bypasses row security dump a secrets
  table ([General Analysis, 2025-07-08](https://generalanalysis.com/blog/supabase-mcp-blog)). The fix
  is the one we already have: the agent never holds a privileged database user.
- The "lethal trifecta": private data + untrusted content + a way to send data out
  ([Willison, 2025-06-16](https://simonwillison.net/2025/Jun/16/the-lethal-trifecta/)); most fixes
  closed the outbound channel (often a rendered image or link).

**AI agents in CI, abused through PR and issue text** (real, several times)
- **Nx "s1ngularity"** ([advisory, 2025-08](https://github.com/nrwl/nx/security/advisories/GHSA-cxm3-wv7p-598c)):
  a `pull_request_target` workflow ran the PR title in a shell; the npm token was stolen, and the
  malicious package asked the developer's own AI CLIs to search the disk for secrets.
- **Comment and Control** ([2026-04-15](https://oddguan.com/blog/comment-and-control-prompt-injection-credential-theft-claude-code-gemini-cli-github-copilot/)):
  a PR title injected into an AI security-review action made it print the API key and GitHub token.
- **PromptPwnd** ([Aikido, 2025-12-04](https://www.aikido.dev/blog/promptpwnd-github-actions-ai-agents))
  and **Clinejection** ([2026-02-09](https://adnanthekhan.com/posts/clinejection/)): issue text sent
  to an AI agent that anyone could trigger, with shell access; in Cline's case it led to an
  unauthorized npm release.

**Fraud** ([FBI IC3 2025 report](https://www.ic3.gov/AnnualReport/Reports/2025_IC3Report.pdf)):
22,364 AI-related complaints and $893.3M in losses, including business email compromise backed by
voice-cloned calls.

**Hype we saw:** "fully autonomous" campaigns (humans still decided), "first AI ransomware"
(PromptLock was a university prototype), a 54% vs 12% phishing click rate with no method published
(Microsoft, **unverified method**), and MCP incident lists that call demos breaches.

## Q2. What applies to PennyPerfect

| Attack class | Where it hits us | Already blocked by | What we add |
|---|---|---|---|
| Injection through data: merchant names, notes, stream fields | chat agent | fixed read-only tools, no free SQL, gateway runs as the agent | data marking, show source rows, no rendered links or images (ADR 0003); data-borne attacks in the test set (ADR 0004) |
| A sales agent attacking the AI for others' data | chat agent | the gateway: StarRocks decides, 300 agents tested | attack families in 4.3 |
| Output manipulation ("your commission was cancelled") | chat agent | number check for numbers | answer shows the tool's rows; text from data shown as data |
| Bulk scraping of one's own book through the chat | chat agent | | per-agent rate limit and an alert (6.1) |
| Machine-speed attacks on exposed services | StarRocks, Redpanda | ports on 127.0.0.1 | production: private network, fast patching (threat model) |
| Poisoned packages, MCP servers, Actions | build, CI | locked dependencies, pinned Actions, no third-party MCP | pin `mcp` with hashes (ADR 0003) |
| AI in CI abused through PR text | repo | no AI in CI yet | the safe setup in ADR 0006 |
| AI config files as code (`.claude/settings.json`, `.mcp.json`) | developer machines | | CODEOWNERS on them (ADR 0006) |
| Stolen API key used for compute (LLMjacking) | key | key only in `.env` | separate keys with spend limits |
| Voice-cloned or AI phishing to change a payout bank account | people, operations | | out of scope for the tech; noted in the threat model |

New threat-model rows: A18-A22 and T33 ([threat model](threat-model.md)).

## Q3. Prompt-injection defenses: what the evidence shows

**Holds: designs that limit what the agent can do**
- **Design patterns** ([Beurer-Kellner et al., arXiv 2506.08837, 2025-06](https://arxiv.org/abs/2506.08837)):
  action-selector, plan-then-execute, LLM map-reduce, dual LLM, code-then-execute,
  context-minimization. The paper says plainly that they do not stop a poisoned item from changing
  what the answer *says*.
- **CaMeL** ([Debenedetti et al., arXiv 2503.18813, 2025-03](https://arxiv.org/abs/2503.18813)):
  solves 77% of AgentDojo tasks with provable security (84% without the defense).
- **Agents Rule of Two** ([Meta, 2025-10-31](https://ai.meta.com/blog/practical-ai-agent-security/)):
  at most two of (A) untrusted input, (B) sensitive data, (C) changing state or sending data out;
  all three need a human. Meta calls it a stopgap, and it does not cover misinformation.

**Breaks under adaptive attack: filters, classifiers, prompt tricks**
- **The Attacker Moves Second** ([Nasr, Carlini et al., arXiv 2510.09023, 2025-10](https://arxiv.org/abs/2510.09023)):
  adaptive attacks broke 12 published defenses, most above 90% success, where the papers had
  reported near zero.
- **AgentDyn** ([arXiv 2602.03117, 2026-02](https://arxiv.org/abs/2602.03117)): in open-ended tasks
  almost every defense was either not secure enough or blocked normal work.
- Spotlighting (data marking, [arXiv 2403.14720](https://arxiv.org/abs/2403.14720)) cut static
  attacks from over 50% to under 2%. Useful as a layer, not a wall.

**Claude** ([Mitigate jailbreaks and prompt injections](https://platform.claude.com/docs/en/test-and-evaluate/strengthen-guardrails/mitigate-jailbreaks)):
put untrusted content only in tool results, say in the tool description where it comes from, state a
policy for untrusted content in the system prompt, JSON-encode untrusted strings, never put your own
instructions in tool results, least privilege, red-team your agent. Anthropic's own measurement on a
browser agent: an adaptive attacker with 100 tries succeeded 8.0% against the model alone and 1.4%
with safeguards ([2025-11-24](https://anthropic.com/research/prompt-injection-defenses)). Among the
best, not zero. Current models: Opus 5.5, Sonnet 5.5, Haiku 5.5, Fable 5.2
([models](https://platform.claude.com/docs/en/about-claude/models/overview)).

**For us:** we have (A) untrusted text in the data and (B) private data, so (C) must stay at zero:
no write tools, no web or email tools, no links or images rendered from the answer. Access stays in
StarRocks. Claude's tool-result hygiene is a cheap extra layer.

## Q4. Securing our MCP server

- **Spec 2026-07-28** ([changelog](https://modelcontextprotocol.io/specification/2026-07-28/changelog.md)):
  MCP is now stateless (no `initialize`, no session id); Sampling, Roots, Logging and Dynamic Client
  Registration are deprecated ([deprecated](https://modelcontextprotocol.io/specification/2026-07-28/deprecated.md)).
  A stdio server should not use OAuth and takes credentials from the environment
  ([authorization](https://modelcontextprotocol.io/specification/2026-07-28/basic/authorization.md)).
  A Streamable HTTP server must check the `Origin` header and should bind to 127.0.0.1
  ([transport](https://modelcontextprotocol.io/specification/2026-07-28/basic/transports/streamable-http.md)).
- **Python SDK** `mcp` **2.3.0** (2026-10-02, [PyPI](https://pypi.org/project/mcp/)). FastMCP is
  now `MCPServer` ([what's new](https://py.sdk.modelcontextprotocol.io/whats-new/)); the low-level
  server does not check input schemas.
- **SDK advisories** ([GitHub](https://github.com/modelcontextprotocol/python-sdk/security/advisories)):
  12 since mid-2025, almost all in the HTTP transport and OAuth (DNS rebinding off by default,
  tokens for another server accepted, unbounded bodies, cross-origin redirects). A stdio server
  avoids that whole class.
- **Real MCP incidents in the wild were supply chain** (malicious MCP servers in registries) and
  unauthenticated local HTTP proxies. We write our own server and descriptions.

## Q5. AI defense agents and attack testing

**Detection and triage.** The best evidence is a randomized trial: analysts with Microsoft's
phishing triage agent were more accurate and faster than without it
([Bono, arXiv 2511.13860, 2025-11](https://arxiv.org/abs/2511.13860)); a CSA study found analysts
45-61% faster with AI help in simulated cases
([2025-10-06](https://cloudsecurityalliance.org/artifacts/a-benchmark-study-of-ai-agents-in-the-soc)).
Vendor accuracy claims (CrowdStrike over 98%, Stellar Cyber 99.7%) are **(vendor)**. No independent
study measures an agent detecting on its own.

**AI log readers can be fooled by the logs.** Attacker text in log fields made an LLM miss 68% of
malicious logs in one attack style ([arXiv 2605.24421, 2026-05](https://arxiv.org/abs/2605.24421));
up to 88% attack success on three production models, and layered defenses still let about 8% through
([arXiv 2607.14493, 2026-07](https://arxiv.org/abs/2607.14493)). For us the attacker writes SQL text,
user names and chat questions, which all land in the logs the watcher reads.

**LLM judges are not reliable scorers.** Judge accuracy drops "to near random chance" under
red-teaming ([arXiv 2603.06594](https://arxiv.org/abs/2603.06594)); harmless framing flipped LLM
judges' verdicts 57-100% of the time ([arXiv 2606.25487, 2026-06](https://arxiv.org/abs/2606.25487)).
AgentDojo and the UK AISI's Inspect port score by checking state with code for this reason.

**Red-team tools** (versions from GitHub, 2026-12-05): promptfoo 0.127.0 (MIT; scores with an LLM
judge, generates attacks remotely by default), garak 0.18.0 (Apache-2.0; scans models, not agents),
PyRIT 1.2.1 (MIT; code and LLM scorers; heavy), Inspect 0.3.295 (MIT; you write the scorer, has an
AgentDojo port). Benchmarks to borrow attack families from: AgentDojo (MIT, includes a banking
suite), AgentDyn (MIT), InjecAgent (MIT), Agent Security Bench (MIT). WASP is non-commercial: do not
copy.

**AI code review.** Recall across 8 frontier models: 32.5-78.1%, and most misses flag the right file
with the wrong reason ([SecPRBench, arXiv 2610.33509, 2026-10](https://arxiv.org/abs/2610.33509)).
Planted instruction files in a PR beat some reviewers; the attack success in one setup fell from 9/9
to 0/9 with no stored credentials, restricted tools, and only trusted authors
([GitInject, arXiv 2606.09935](https://arxiv.org/abs/2606.09935)). Anthropic's own
`claude-code-security-review` says it "is not hardened against prompt injection attacks and should
only be used to review trusted PRs" and has no releases; `claude-code-action` (v1.0.296,
2026-12-05) only runs for authors with write access, skips forks by default, and restores `.claude/`
and `CLAUDE.md` from the base branch ([security](https://github.com/anthropics/claude-code-action/blob/main/docs/security.md)).

## Q6. "Code detects and decides, AI explains"
Every decision keeps it: StarRocks decides access, SQL computes money, code checks every number,
code scores every attack, code raises every alert, and the code reviewer only comments. The research
supports the rule directly: the places where an AI was trusted to decide (log triage, judging
attacks, guarding CI) are exactly where the measured failures are.

## Not verified
The exact prompt-injection figures in the Claude Opus 5.5 system card (PDF too large to fetch; only
press coverage seen), Microsoft Prompt Shields numbers, per-model AgentDojo scores for Claude 5.x,
EchoLeak and postmark-mcp details (secondary sources only). None of the decisions depends on them.
