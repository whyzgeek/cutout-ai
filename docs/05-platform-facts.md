# 05 · Platform facts (verified from docs and issues, 2026-11-29)

Re-check versions before relying on these; they change quickly.

## OpenCode
- **MCP client.** Config under `mcp.servers.<name>`:
  - `type: "local"` with `command`, `cwd`, `environment` (`{env:VAR}` substitution);
  - or `type: "remote"` with a `url`, OAuth by default.
  - Use `disabled` to switch one off.
  - Timeouts: `mcp.timeout.{startup, catalog, execution}`, per server too; e.g. `execution: 600000`.
  - Docs: https://opencode.ai/docs/mcp-servers/
- **MCP tool names** are normalised to `<server>_<tool>`, and permission actions can hide or deny them.
  "Code Mode" servers are reached through an `execute` tool.
- **Agents** (https://opencode.ai/docs/agents/):
  - Markdown or config, `mode: primary | subagent | all`, with their own model, prompt and `permissions`.
  - The V2 ruleset form is `[{action, resource, effect}]`.
  - Built-ins: build, plan, general (subagent), explore (subagent).
  - A subagent uses its own model, or inherits the parent's.
- **ACP:** `opencode acp` makes OpenCode an **ACP agent** (a server). OpenCode is **not** an ACP client, so it
  can't drive other ACP agents itself.
- **Plugins** (JS/TS): hooks such as `tool.execute.before` (block by throwing), `prompt`, `context`
  (outbound request) and `permission`.
  - **Bug reports:** plugin hooks didn't intercept **subagent** tool calls (issue **#5894**, Dec 2025).
    Related: #3808 (Task should inherit permissions for MCP), #4066 (a subagent didn't ask before bash), #4267,
    #2748.
  - warden claims V2 subagent blocking works on 2.0.18.
  - **Verify on the current version.**
- **No MCP elicitation and no MCP sampling.** The feature requests (#23066, #8251, #11948) are closed, and
  #66682 says ACP doesn't forward MCP elicitations. So an MCP server can't open its own prompt in OpenCode: use
  a tool whose OpenCode permission is `ask`, or the `question` tool.
- **The `question` tool is a form** (2.4.2, checked 2026-12-02): it waits on `GET /api/session/{id}/form`
  (`frm_...` ids, `fields` with `key`, `type`, `options`); answer with
  `POST /api/session/{id}/form/{formID}/reply` and `{"answer": {key: value}}`. The OpenAPI schema is at
  `/openapi.json` (with the server password).
- OpenCode V2 stops running sessions after 60 minutes with no recorded event (per acpbridge's notes).

### OpenCode 2.4.2: plugins, permissions and the server API (checked 2026-12-01, ticket 06)
- **Permission replies are `once`, `always` and `reject`** (the `Permission.Reply` enum in the server's OpenAPI
  schema, and what the prompt sends). "always" also saves a rule that later skips the prompt, unless a plugin's
  `evaluate` hook sets `event.effect = "ask"` again (it runs even for saved and configured `allow`).
- Plugin events (`ctx.event.subscribe({types: [...]})`): `permission.asked` has `data.id` (`per_...`),
  `data.action` (e.g. `cutout_approve`), `data.metadata.input` (the call's own arguments) and `data.source.id`
  (the tool call); `permission.replied` has `data.requestID` and `data.reply`.
- `ctx.tool.hook("execute.after", ...)` gets each tool run: `tool`, `id` (the call), `input`, `status`
  (`completed`), `result.content` (`[{type: "text", text}]`) and `result.output`. `ctx.tool` also has `list`,
  `transform`, `reload`.
- A plugin runs with the project folder as its working folder. Plugins load from
  `<project>/.opencode/plugins/<name>/index.ts` with `Plugin.define` (M0).
- `opencode serve --hostname --port` (no `--standalone` flag; without `--service` it stands alone) prints a
  password; the API is under `/api` with basic auth (`opencode:<password>`): `POST /api/session`,
  `POST /api/session/{id}/prompt` (`{"text"}`), `GET /api/session/{id}/permission`,
  `POST /api/session/{id}/permission/{requestID}/reply` (`{"decision": "once"|"always"|"reject"}`), and
  `GET /openapi.json`.
- OpenCode's first model request for a session generates its title, with no tools.

- **The hub must start fast.** OpenCode gives a local MCP server a short time to start; at 2.5 s of imports
  (the Anthropic SDK loaded at start) the real-OpenCode tests lost the hub, at 1.4 s they pass. Heavy imports
  (the Anthropic SDK, spaCy) are loaded only when used. *(M2, 2026-12-02; the exact limit wasn't measured.)*

### OpenCode 2.4.2: the driver's own config folder (M3, 2026-12-02)

- With `OPENCODE_CONFIG_DIR`, plugins in `<dir>/plugins/<name>/index.ts` load (as in a project's `.opencode`).
- Skills: OpenCode searches `.opencode/skills`, `.claude/skills` and `.agents/skills` from the project up, and
  `~/.config/opencode/skills` (which `OPENCODE_CONFIG_DIR` replaces), plus every folder in the config's `skills`
  array. `<dir>/skills` alone is *not* searched: list it in `skills`. A skill is `<source>/<id>/SKILL.md` (or
  `<source>/<id>.md`) with a `description` in its frontmatter; the ID comes from the path.
- Discovery is asynchronous: `GET /api/skill` lists only the built-in skills for the first seconds after start.
- `enabled_providers` becomes a policy: deny `provider.use` for `*`, allow it for the listed ones
  (`opencode debug config` shows it).

### OpenCode 2.4.2 as a delegate (M2, 2026-12-02)

- Installed from npm as `@opencode/cli@2.4.2` (the `opencode-ai` package stops at 1.x).
- `opencode acp` reads `OPENCODE_CONFIG_CONTENT`; in a container with no global config that is the whole
  config. The provider key can be referenced by name: `"apiKey": "{env:VAR}"`.
- It needs a writable home even for `--version` (it creates `~/.local/share/opencode/log`).
- Usage limits: its texts include "usage limit reached" and "Workspace usage limit reached. Model use is
  paused until the limit resets." (no reset time); an OpenAI-compatible provider may say `insufficient_quota`.
- Its `websearch` tool doesn't work through a plain HTTPS proxy (it needs OpenCode's own search backend);
  `webfetch` does. Nothing per turn says which model answered (M0 check 7).

### Claude Code's ACP adapter as a delegate (claude-agent-acp 0.113.0, M2)

- A rate-limited turn fails with an ACP error whose `data` is `{errorKind: "rate_limit", rateLimit:
  {resetsAt: <Unix seconds>}}`; `billing_error` and `account_on_hold` mean no quota left; other kinds (e.g.
  `overloaded`) are ordinary failures.
- The raw SDK messages report the model in `system/init` and on every assistant message; sub-agent replies
  carry a `parent_tool_use_id`, and the `result` message's `modelUsage` lists every model the turn used.

## Claude Code (CLI; `code.claude.com/docs`)
- **Tool restriction flags:**
  - `--tools "WebSearch,WebFetch"` restricts the *built-in* tools (`""` for none);
  - `--disallowedTools "mcp__*"` removes MCP tools;
  - `--strict-mcp-config` with `--mcp-config` uses only the servers you pass;
  - `--setting-sources` picks which settings load;
  - `--bare` skips auto-discovery (hooks, skills, plugins, MCP, CLAUDE.md);
  - `--safe-mode` disables customisations;
  - `--restricted` is for evaluation harnesses.
- **Non-interactive mode:**
  - `-p` with `--output-format json|stream-json`;
  - `--json-schema` for validated output;
  - `--permission-prompts none` denies anything unanswered;
  - `--permission-prompt-tool mcp__…` lets an MCP tool answer;
  - `--append-system-prompt` and `--system-prompt`;
  - `--resume` and `--continue`.
- **Permission rules** are evaluated in the order deny, then ask, then allow; a deny can't be overridden. Domain
  rules look like `WebFetch(domain:example.com)`.
- **Auth:** `CLAUDE_CODE_OAUTH_TOKEN` from `claude setup-token` (subscription) or `ANTHROPIC_API_KEY`.
- **Agent SDK** (Python `claude-agent-sdk`; https://code.claude.com/docs/en/agent-sdk/overview):
  `ClaudeSDKClient`, `query()`, options for tools and permissions, in-process MCP tools.
  - **Policy:** "Unless previously approved, Anthropic does not allow third party developers to offer claude.ai
    login or rate limits for their products, including agents built on the Claude Agent SDK. Use the API key
    authentication methods…"
  - So a **shared release** must support API keys. Personal use with your own login is the user's own
    business. acpbridge runs on the user's subscription through the user's own CLI login.
- **Web tools:** WebSearch runs on Anthropic's side. Where WebFetch fetches from (the CLI's machine or the
  server) is **unverified**; check it in the spike.
- **claude-agent-acp** (`@agentclientprotocol/claude-agent-acp`): the ACP adapter around the Agent SDK. It
  accepts MCP servers in `session/new`. It serves ACP v1 and v2 (preview).

## ACP (Agent Client Protocol): https://agentclientprotocol.com
- The client starts the agent over stdio, then `initialize`, `session/new` (with `cwd` and **a list of MCP
  servers the agent should connect to**), `session/prompt`, `session/cancel`, `session/load|resume|fork`,
  `setSessionMode`, `session/set_model`.
- The agent streams `session/update` events (message chunks, thought chunks, tool calls and updates, plans,
  usage) and asks the client with `session/request_permission`.
- **ACP can't prove which model answered a given turn** (Dragoman's note).

## MCP
- **Transports:** stdio, and streamable HTTP. Spec revision 2026-07-28 is current; OpenCode pools connections on
  it.
- Elicitation (form or URL) and sampling exist in the spec, but client support varies; **OpenCode has neither.**

## Earlier evidence
- OpenCode and Claude Code (via claude-agent-acp) both work as ACP agents in Docker, with `--network none` and
  unix-socket bridges to the model endpoints.
- OpenCode **ends its turn when a permission is rejected.**
- Claude Code needs an allow-list for injected MCP tools (e.g. `mcp__<server>`).
- Python 3.11: `asyncio.wait_for` breaks anyio cancel scopes in the MCP SDK; use `asyncio.timeout`.
