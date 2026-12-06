# 04 · Prior art, and ideas to borrow (researched 2026-11-29)

**Credit everything here in the final README.** Status notes are as of the research date.

## Summary

The **plumbing already exists** in pieces:
- proxied tools for Claude Code (**acpbridge**);
- harness-to-harness ACP delegation with a permission engine (**Dragoman**);
- cloud subagents in OpenCode;
- redaction and anonymisation plugins (**warden**, **redact**, **rehydra**).

Research has explored the local model deciding what to disclose: **Minions**, **PAPILLON**, **ADAPT**,
**Privacy-R1**, **PrivMeSA** and **PlanTwin**.

**What none of them does, and stays ours:**
- the driver harness as a **manager** that triages and routes each part across **several foreign-harness
  profiles** by sensitivity *and* cost;
- **guarantees that hold for delegated and bridged calls**;
- **real container isolation** of the foreign harness process (the others isolate by configuration only);
- **one central config** for all of it.

## Projects

### opencode-claude-code-acpbridge (aorizondo): https://github.com/aorizondo/opencode-claude-code-acpbridge
An OpenCode plugin and model provider. It runs Claude Code over ACP (`claude-agent-acp`) as a *model* inside
OpenCode, on the user's Claude subscription. Claude thinks; OpenCode runs every tool.

**Ideas to borrow:**
- **Clean brain.**
  - Claude Code's built-in tools are off: Bash, Read, Write, Edit, MultiEdit, Glob, Grep, WebFetch, TodoWrite.
  - **OpenCode's tools and the MCP servers configured in OpenCode** are exposed to Claude through an internal
    MCP server (`mcp__opencode`, in `allowedTools`, so no double prompts).
  - No user settings: `settingSources: []`.
  - No claude.ai connectors (Gmail, Drive and so on): `strictMcpConfig`.
- **Permission bridge.** Claude's *native* capabilities (skills, Task subagents, WebSearch, NotebookEdit,
  ExitPlanMode) raise ACP `requestPermission`. That is turned into OpenCode's `question` dialog in the TUI.
  - Rules from `agents.<name>.permissions` are checked first.
  - Anything uncovered opens a dialog, so the bridge **fails closed**.
  - "Always allow" answers are stored.
- **Deferred tool calls.** Claude's MCP `tools/call` is held open until OpenCode has run the tool, with
  permissions, and returned the result. Claude-agent-acp's `MCP_TOOL_TIMEOUT` is about 27 hours, so waiting for
  a human approval never cuts the turn.
- **Parallel read-only tools.** `readOnlyHint` on read, glob, grep, webfetch and websearch: Claude batches them
  and OpenCode runs them in one step (`toolBatchMs` 40). Later calls are queued, never dropped.
- **Session continuity:**
  - one persistent Claude session per conversation; only the unseen part of the history is sent, so the
    prompt cache is reused;
  - resume across restarts (a sessions map);
  - `smartRevert` forks the session at a revert;
  - `splitReplay` for long replays;
  - another model's turns are wrapped in `<other_model_turn>`;
  - `autoCompactPct` 75: Claude compacts before OpenCode does;
  - `maxLiveSessions` 6, plus idle and child time-to-live limits.
- **Cost and limits:** `maxTurns`, `maxBudgetUsd` per turn, a plain "usage limit reached (resets …)" error with
  no retry loop.
- **Model pairing:** `acp/` models are reserved for the `claude-*` agents, and subagents get their own model.
- **Attachments:** images and PDFs, based on the agent's `promptCapabilities`.
- **Observability and tests:**
  - a decision log per turn;
  - `ACP_RECORD` records real prompts, which are sanitised into test fixtures;
  - a fake ACP agent for unit tests, plus verify scripts against the real agent.
- **Agents per session mode:** default, plan, acceptEdits, auto, bypassPermissions.

**Gaps for us:**
- Claude Code runs **on the host, in the project directory**; isolation is configuration only.
- **No privacy judgement.**
- Claude is the brain, not a subordinate.

### Dragoman (jfedgar): https://github.com/jfedgar/dragoman
A design-stage README written before the code; the OpenCode receiver is probed. It lets any harness call any ACP
harness as a subagent (`drago run|spawn|status|await|approve|deny|reply`). Written in Rust, with one policy file.

**Ideas to borrow:**
- **Profiles per tool kind:** read, search, fetch, edit, execute, delete and move. Each can be a simple value
  (`true`, `false`, `"ask"`, `"cwd"`, globs) or an ordered rule list where the last match wins.
  - Presets: researcher, workspace, locked-down.
  - A **hard-coded read-only default** when no profile is named; it can't be widened.
- **Guardrails:** a deny-only list that overrides every profile (sudo, `rm -rf`, force-push, `curl | sh`,
  `~/.ssh`, `.env`, git hooks, system dirs, the policy file itself). **Deny is final:** a caller can answer an
  ask but never approve past a deny.
- **Escalation, never silent failure.** An uncovered request pauses the run with `NEEDS_DECISION run=<id>`: what
  was requested, which profile and guardrails were checked, and **the exact rule that would cover it, ready to
  paste**. Then `approve`, `deny` or `reply "guidance"` resumes the same session.
  - The motivating failure: a headless harness auto-rejected a permission and still exited 0.
- **Approval visible to the human.** `approve` is a separate subcommand, kept **off** the caller harness's
  allow-list, so each approval becomes a normal permission prompt in the user's own harness.
- **Tiny caller context:** about 3 lines per delegation (the command, a completion ping, a distilled result).
  No polling, no transcript coming back.
- **Boundary preamble:** each task starts with the profile's limits, so the subagent plans within them.
- **Shell-parse commands.** Chaining, substitution or redirection (`;`, `&&`, `|`, `$()`, backticks, `>`)
  escalates to ask even if an allow rule matches. Deny rules match the raw string.
- **Model pin hard-verified before the first turn;** mid-session model changes are watched. Stated limit: ACP
  can't prove which model answered a turn.
- **One user-owned policy file;** the tool never edits it, and subagents can't touch it. A suggested rule is
  printed for the human to paste.
- **Skill emission per caller harness** (`drago skill --caller …`), and a Claude Code plugin.
- **Call modes per caller:** background run with wake-up (Claude Code); spawn plus poll (Codex); blocking run and
  chunked await (OpenCode, with a generous tool timeout).
- **Security lessons** (stated honestly):
  - **read + fetch is an exfiltration pair** (a GET query string carries data), so use domain allow-lists;
  - **execute is the real perimeter** (an interpreter is arbitrary code);
  - **policy is not a sandbox**;
  - environment attacks are out of scope.

**Gaps for us:** receivers run with host file access; there's no privacy or anonymisation layer; no cost-based
routing.

### opencode-warden (toreuyar): https://github.com/toreuyar/opencode-warden
**Ideas to borrow:**
- Blocks sensitive paths (`.env`, `*.pem`, `*.key`, kubeconfig, tfstate).
- 65 secret regex rules on tool **inputs and outputs** and on **outbound model requests, including compaction,
  `session.generate` and titles**.
- Scrubs environment variables before shells; a shell backstop.
- An **optional local-LLM safety evaluator** across 12 risk dimensions (exfiltration, destruction, privilege
  escalation, remote or indirect execution…). It works with llama.cpp or llama-swap, with queues and retry
  limits for small GPUs.
- A shell complexity pre-check; per-path redaction exemptions.
- **Fails closed:** a bad config means lockdown; an unreachable evaluator blocks.
- Audit log in `.opencode/warden/audit.log`.

**Lessons:**
- **Hook order between plugins isn't a security boundary** (load warden last).
- The host persists the model's raw tool input before the hooks run, so **data stays at rest** in the session
  store; only the outbound copy is redacted.
- It claims V2 path, shell and **subagent** blocking validated on OpenCode 2.0.18.

### opencode-redact (afriemann; @kkchengg variant) and rehydra (@rehydra/opencode)
- **Two-way, typed placeholders.** Secrets are redacted in the prompt and in context before sending, then
  **rehydrated just before a local tool runs** (`tool.execute.before`). The model never sees the value; the
  tool still gets it.
- **Limits:**
  - it works only if the model echoes the placeholder verbatim;
  - the vault is in-process and lost on restart;
  - encoded, split or shapeless secrets are missed.
- rehydra disables URL and IP detection by default, because coding agents use them constantly.

### og-local (outgate-ai): https://github.com/outgate-ai/og-local
- A local proxy on the agent's LLM traffic.
- A local **ONNX PII model** (`openai/privacy-filter`) instead of regexes.
- **Deterministic placeholders per session,** so the provider's prompt cache keeps working; responses are
  restored, including streamed ones.

### Others (less central)
- **PAL MCP / Zen (BeehiveInnovations), `clink`:** CLI-to-CLI subagents with full tools; consensus between
  models.
- **consult7:** consult large-context models.
- **OpenClaw ACP agents, Octop:** ACP delegation to external CLIs.
- **localagents, claude-code-delegate-local:** the reverse direction (Claude delegates to local models).
- **Redaction proxies:** PrivAiTe, llm-sanitizer, Agent Redactor, pyveil, veil-mcp ("a local firewall for MCP
  tool calls").
- **MCP gateways:** AWS AgentCore MCP bridge (a cloud agent reaching local MCP tools), Microsoft mcp-gateway,
  approval-aware MCP proxies.
- **Middleman (middleman.tools):** local-first manager/worker agent orchestration.

## Research papers

| Paper | Key result or idea | What we take |
|---|---|---|
| **Minions** (Stanford Hazy Research, arXiv 2502.15964) | Plain chat between a local and a cloud model gives a 30.4× cost cut but only 87% of the cloud model's quality. **MinionS:** the cloud model splits the work into small chunks the local model runs in parallel; a 5.7× cost cut at **97.9%** of the quality. The local model struggles with multi-step instructions and long contexts. Secure Minions adds end-to-end encryption. | The "remote plans, local executes" treatment; small steps for the local model |
| **PAPILLON** (NAACL 2025, arXiv 2410.17127) | "Privacy-Conscious Delegation": the local model writes privacy-preserving prompts. 85.5% quality, 7.5% leakage. **PUPA** benchmark. | The consult-anonymised pattern; PUPA for leakage tests |
| **ADAPT, "Learning to Keep Secrets"** (ACL ARR 2026) | Static pipelines over-share; train the local model to decide **whether** to delegate, then how. Prompt-only privacy is brittle for small models. | Decide whether before what; hard rules in the hub |
| **Privacy-R1** (ACL 2026) | Learned chunk routing, local or remote. Tells **task-critical** personal data (send it) from **replaceable** data (keep it local); static rewriting destroys task-critical content. Med-PCD dataset. | A task-critical flag in triage; don't redact blindly |
| **PrivMeSA** (arXiv 2609.38458) | Quasi-identifiers add up across turns and visits; privacy is judged over the **whole outbound transcript**. A **local lesson memory** reuses earlier advice. Disclosure of personal details fell from 98% to 0.2%. | Transcript-level leakage checks; local lesson memory |
| **PlanTwin** (arXiv 2603.18377) | A cloud planner sees only a **de-identified, schema-constrained digital twin** through a bounded capability interface. A **local gatekeeper** enforces policies and **cumulative disclosure budgets**. No sensitive item disclosed, under 2.2% utility loss. | Disclosure budgets per task; a "twin" or summary as a release option. **Closest research match.** |
| **AWCP** (arXiv 2602.20493) | Workspace delegation: project the workspace to a remote executor that uses its normal tools | The alternative to proxied tools; we check each access instead |
| **LLM-Redactor** (arXiv 2604.12064) | An empirical evaluation of eight redaction techniques for coding agents | Read before choosing detectors |
