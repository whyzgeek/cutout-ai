# 03 · Architecture (v2, agreed with the user 2026-11-30)

> Reworked against the agreed requirements ([10-requirements.md](10-requirements.md)), the glossary
> ([01-problem.md](01-problem.md)) and decisions D13 and D15.
>
> Choices the requirements don't settle are marked **[call]**. They are collected in §12 (plus §5.5) and were
> **confirmed by the user on 2026-11-30** (decision D16). The whole document was agreed the same day. Requirement IDs (R…) show what each part serves.

## 0 · Shape at a glance

```
 user ─▶ DRIVER HARNESS: OpenCode + driver model (local), on a dedicated Cutout config (§5.4)
           ├─ skill "cutout": judgement: split, treat, scope, explain (§7)
           ├─ its own tools, MCP servers, plugins, permission rules, prompts
           └─ MCP (stdio) ─▶ HUB (Python; started by OpenCode; no judgement)          (D15)
                              ├─ config (read-only) + project state (.cutout/)
                              ├─ sensitivity map, detectors, stand-in engine, mapping store (secret)
                              ├─ policy pipeline for every proxied call (§3.4)
                              ├─ executors: file tools · driver MCP servers · LOCAL SANDBOX (bwrap) · via driver
                              ├─ checkpoints, return scan, crossing log, budgets, task ledger
                              └─ ACP client ═ docker run -i ═▶ DELEGATE container (one per delegate)
                                    ▲  unix-socket bridges          Claude Code / OpenCode Cloud
                                    ├── proxied-tools MCP (scoped,   own tools off, empty /work,
                                    │    per-session token)          credential only; --network none
                                    └── egress proxy (internet yes;  + egress proxy bridge
                                         host/LAN/loopback no)
```

The **driver model** judges; the **hub** enforces (D10). Everything that leaves the machine leaves through the
hub, so it is logged once, in one place (R3.1, R8.2).

## 1 · Components

| Component | What it is | Serves |
|---|---|---|
| **Driver harness** | OpenCode on a local model, started on a dedicated Cutout config that has only local providers and the hub as an MCP server (§5.4) | D2, R9.7 |
| **Driver skill** `cutout` | Teaches the driver model its role: treatments, scope, stand-in hints, explaining requests, reporting (§7) | D10, R2.x |
| **Hub** | One Python program, an MCP stdio server started by the driver harness. All mechanics, no judgement | D13, D15 |
| **Driver plugin** `cutout` | A thin OpenCode plugin: forces OpenCode to ask on every `approve` (its `evaluate` hook overrides saved "always" rules) and reports the user's answer with the call's arguments; reports tool runs' real output, so a plugin tool's result never comes from the model. It reports over the hub's Unix socket (`.cutout/hub-<pid>.sock`), which accepts only the hub's parent process, OpenCode, where the plugin runs. The hub does the enforcing | D17, D18 |
| **Delegate containers** | One container per delegate (and per consult), running a foreign harness over ACP | R9.1–R9.4 |
| **Local sandbox** | `bwrap` on the host for proxied commands and cloud-built tools: only the scope is visible, network off unless scoped | R2.8, R2.10 **[call]** |
| **Config** `cutout.toml` | User-owned; the hub only reads it | R3.3, R4.1 |
| **Project state** `.cutout/` | Written by the hub: sensitivity map, the user's "always" rules, mapping store, crossing log, checkpoints, tools | R3.6, R8 |

## 2 · Hub tools offered to the driver (MCP)

Kept few and coarse, because the driver model is small and slow (R6.3; Minions).

| Tool | Does | OpenCode permission |
|---|---|---|
| `profiles()` | Profiles allowed for this project: tier, providers, price or subscription, remaining budget | allow |
| `assess(paths)` | Runs the detectors; returns a short sensitivity-map summary to review | allow |
| `classify(paths, to)` | Raises a class to `to`. Lowering is refused (R3.10) | allow |
| `consult(task, profile, question, keep?)` | Applies stand-ins, logs, runs the question in a delegate container with no proxied tools, maps the answer back (R2.3, R7.3) | allow |
| `delegate(task, profile, brief, scope, driver_model, group?)` | Checks and queues, takes a checkpoint, starts a delegate (§3.3). Returns an id | allow |
| `wait(ids, timeout)` | Batched events: scope requests, approvals needed, questions, plugin-tool runs, progress, done, budget or usage limit | allow |
| `reply(id, text)` | Answers a delegate's question; same checks as a consult (R6.5) | allow |
| `approve(request_id, choice, text)` | Grants a pending request "once" or "always". `text` must equal the hub-written request text (§3.5) | **ask** |
| `deny(request_id, reason)` | Refuses a pending request; the reason goes back to the delegate (R3.5) | allow |
| `restore(path)` | Maps fakes back to real values in output meant for the real person; marks the file `sensitive` (R7.3, R3.11) | ask |
| `disclosed(task)` | What this task has disclosed so far: values, types, providers (R2.12) | allow |
| `cancel(id)`, `undo(id)` | Stop a delegate; restore its checkpoint (R6.7) | allow / ask |
| `run_offline(tool, args, read)` | Runs a cloud-built tool in the local sandbox with no network (R2.10) | ask |

## 3 · Flows

### 3.1 Project setup

1. The driver model calls `assess`. The hub runs the detectors and the config's path rules, then returns a compact
   summary (areas and classes, not every file).
2. The driver model adds its own judgement with `classify` (raise only) and shows the user the summary to review
   once (R3.6). The user's changes downward go through config (`secret`) or an "always" answer (`sensitive`)
   (R3.10).
3. The hub stores the map in `.cutout/map`. Unclassified content uses the project's default class (R3.9).

### 3.2 Consult

`consult` → stand-in pass (§4) → running-total data attached to the result for the driver model (R2.12) →
crossing logged → a delegate container with the profile's harness, **no proxied tools**, web tools allowed
(R2.3, R5.8) → answer returned with stand-ins mapped back (R7.3). Raw documents can't be passed: the tool takes
text only (R2.9).

### 3.3 Delegation lifecycle

1. **Checks before start** (all mechanical):
   - profile allowed for the project (R4.3), budget left (R4.4), mode `ask` → needs approval (R2.7);
   - `group` given → delegates in the group share no provider (R2.13);
   - write scope overlaps a running delegate → queued (R6.1).
2. **Checkpoint** of the write scope only (R6.7). **[call]** In a git repo: a commit object on a private ref
   (`refs/cutout/…`), leaving the user's branch and index untouched; outside git: a copy of the write-scope files.
   Because writes are possible only inside the write scope (R2.8), that is enough to undo the delegation.
3. **Start**: container from the profile's image, own tools off (R5.5, R9.4), credential from the named
   environment variable (R5.11), egress bridge (R9.2), model check (R4.7). Then ACP `session/new` with the
   proxied-tools MCP server for this delegate's scope only (R9.3).
4. **Brief**: a boundary preamble stating the scope (R2.8b), then the brief after the stand-in pass. Logged.
5. **Running**: proxied calls go through the pipeline (§3.4). Events queue for `wait`. A call can wait hours for
   the user (R6.2). Sessions stay open for follow-ups (R6.4).
6. **Done**: the hub diffs the write scope against the checkpoint and runs the **return scan** (§4.5). The driver
   model gets a short summary: files changed, flags, cost (R6.3).
7. `undo(id)` restores the checkpoint at any time.

### 3.4 Policy pipeline for each proxied call

| Step | Check | Outcome |
|---|---|---|
| 1 | Resolve what the call touches: paths, command, MCP tool, network | — |
| 2 | **Hard rules** (R3.1): a `secret` path, `cutout.toml`, `.cutout/` | Refused, with the config rule that would allow it (R3.2) |
| 3 | **Driver harness permissions** (`deny`) | Refused with reason (R3.5); never more than the driver has |
| 4 | **Scope** (R2.8) | Outside → a scope request to the user (§3.5) |
| 5 | **Driver harness permissions** (`ask`) | An approval request to the user (R3.8) |
| 6 | **Execute**: map stand-ins back in *execution arguments* (paths, command lines, search patterns, MCP arguments), not in file content being written (§4.4) | File tools: hub directly. Commands: local sandbox. Driver MCP servers: hub connects itself. Plugin tools: via the driver (one driver turn, slow); the result comes from the driver plugin's report of the real execution, not from the model (D17) |
| 7 | **Outgoing result**: secrets → placeholders, `sensitive` → stand-ins with structure kept (R5.6, R5.9); detector hits on `normal` content → flagged | Logged as a crossing (R8.2); task ledger updated (R2.12) |

In-scope calls allowed at steps 3 and 5 run with no driver model turn (R5.3). Read-only calls run in parallel
(R5.4).

### 3.5 Requests and approvals

- The hub writes each request's text itself: what was asked, the delegate's reason, what would be exposed and to
  which provider (R2.8c). The driver model adds its view and calls `approve(request_id, choice, text)`.
- `approve` has OpenCode permission **ask**, so OpenCode shows its own prompt (R3.4). **[call]** The hub refuses
  an `approve` whose `text` differs from its own text. So what the user reads in the prompt is the hub's wording,
  not something a tricked model could rewrite.
- **An approval counts only on a "once" answer for that exact call (D18).** The driver plugin reports each answer
  to the hub. OpenCode's own "always" saves a blanket rule for the tool (M0), so the plugin's permission
  `evaluate` hook forces `ask` on every `cutout_approve`, overriding any saved rule, and an "always" answer is
  treated as not given (M0 check 3b). Only one `approve` may be
  pending at a time; a concurrent one is refused, so one answer can't cover two requests.
- Related requests are grouped into one approval (R3.6). Cutout's "always" is a choice inside the hub-written
  request, not OpenCode's button; it becomes a project rule in `.cutout/rules`, which the user can see (R3.6, R2.8d).
- If the user rejects the OpenCode prompt, OpenCode ends the driver's turn. The request stays
  pending until the user tells the driver what to do.

## 4 · Data handling

### 4.1 Classes and the map
Classes as in the glossary. Stricter wins between the detectors and the driver model; the model can only raise a
class (R3.10). `cutout.toml` and `.cutout/` are always `secret` to delegates, so a delegate can never edit its own
rules (R3.3).

### 4.2 Detectors
A pluggable set, chosen after a comparison (D13): a secret-rule set, a personal-data detector, and the config's
path and glob rules. Each hit is a typed entity: `SECRET`, `PERSON`, `DATE_OF_BIRTH`, `ADDRESS`, `ID`, `MONEY`
and so on.

### 4.3 Stand-ins
- **Kind by type** (R5.7): `SECRET` → placeholder; personal data → realistic fake; identifiers → a fake in the
  same format (with a valid checksum where one exists).
- **Properties kept** (R2.11) **[call]** by default per type: dates of birth keep the age in years; addresses keep
  the region (city, province or state, postcode prefix); money keeps its band. The driver model can name extra
  properties to keep with `keep`. If it can't tell which matter, it asks the user (R2.11).
- **Stable**: one fake per real value per project, stored in the **mapping store** (`.cutout/standins`), which is
  `secret`, survives restarts and is deleted with the project state (R5.7, R8.3).

### 4.4 Mapping back
- **Always** mapped back: execution arguments of proxied calls (R5.10, R7.3), and consult answers.
- **Never by default**: content a delegate writes into files (fakes stay, R7.3). Placeholders for secrets are
  never written as real values into files.
- **On request**: `restore(path)` for output meant for the real person, logged and the file marked `sensitive`
  (R3.11).

### 4.5 Return scan (after each delegation)
The hub, not the model, does this mechanically **[call]** (R7.4 says "the driver"; the hub is part of the driver
side). It looks at the diff against the checkpoint for:
- new network calls or URLs;
- new dependencies (manifest and lock files);
- use of credentials or environment variables;
- **real values from the mapping store appearing in files**, for example written through a shell redirection that
  got mapped back (a known gap in §4.4).

It flags, it doesn't block. Flags go to the crossing log and the summary.

### 4.6 Running total
The hub keeps a per-task **ledger** of what crossed: entity types, stand-ins, any real values the user approved,
and providers. `disclosed(task)` gives the driver model what it needs for the R2.12 judgement. The skill tells
it to check before each send.

## 5 · Isolation

### 5.1 Delegate containers (R9.1–R9.4, R9.6)
- One image per harness: Claude Code with `claude-agent-acp`, and OpenCode with `opencode acp`.
- `--network none`, with no host mounts except one read-only folder holding the bridges' sockets, and an empty
  `/work`. Two unix-socket bridges are the only ways out:
  1. the proxied-tools MCP endpoint for this delegate, with a per-session token;
  2. an HTTP(S) proxy run by the hub that allows the internet and refuses private, loopback and link-local
     addresses, resolving DNS itself. The harness reaches it through `HTTPS_PROXY`.
- The credential comes in as an environment variable at launch (R5.11).
- The delegate's own subagents run inside the same container and scope (R2.8f).
- If anything here fails to come up, nothing is delegated or consulted, and the user is told why (R9.6).

### 5.2 Local sandbox for proxied commands **[call]**
Scope checks on a command string can't contain what an interpreter does ("execute is the real perimeter",
Dragoman). So proxied commands run under `bwrap` on the host:
- system and toolchain directories read-only;
- the read scope read-only, the write scope read-write;
- a private, empty home;
- no network unless the scope grants it;
- the environment scrubbed (warden);
- secret placeholders swapped in only inside this run (R5.10).

The same sandbox runs cloud-built tools with no network (R2.10). It is Linux-only for v1. Verified on this
machine: `bwrap` runs without root and with `--unshare-net`.

### 5.3 Driver harness (R9.5)
On the host. Optionally in a container later; the hub's protocols are the same either way.

### 5.4 Dedicated driver config (R9.7) **[call]**
`cutout init` writes an OpenCode config just for the driver:
- local providers only, as an allowlist (`enabled_providers`; this also shuts out OpenCode's built-in free cloud
  provider and any provider a project's own `opencode.json` adds);
- the hub as an MCP server, with `codemode: false` so approval prompts name the hub's tool directly;
- the permissions for the hub's tools (§2);
- the user's chosen local MCP servers and plugins, referenced, not copied.

A `cutout` launcher starts OpenCode with that config through `OPENCODE_CONFIG_DIR`, which replaces the user's
global config, and its own data dir (stored credentials live there). Not `OPENCODE_CONFIG`: M0 showed it
merges with the global config, so the user's cloud providers stayed available. At startup the hub
reads the driver config. If any agent or provider there is a cloud model, it refuses to work and names it
(R9.7). This keeps the user's everyday OpenCode setup, with its cloud providers and subagents, untouched and
separate.

### 5.5 Switching the driver model (R1.5)
- **Switches stay local:** the dedicated driver config (§5.4) lists only local providers, so the user can switch to
  any local model and nothing else.
- **No state in the model:** scopes, stand-ins, the mapping store, ledgers, pending requests and delegates all
  live in the hub. A switch mid-task loses nothing; the new model picks up from `wait` and `disclosed`.
- **Nothing model-specific:** the skill and the hub's tool outputs assume no particular model: compact outputs,
  small steps, and no assumption that the model can read images (R2.9, R2.10).
- **Recorded:** the driver passes its model name with each `consult` and `delegate`, and the crossing log keeps
  it, so R10 results can be split by driver model. **[call]**

## 6 · Config and state

**`~/.config/cutout/cutout.toml`** (user-owned, read-only to the hub; a project may add `cutout.toml` at its root, which can only restrict: D19):

| Section | Holds |
|---|---|
| `[driver]` | path to the driver OpenCode config; which providers count as local |
| `[profiles.<id>]` | harness, model, tier, `providers = [...]`, `auth_env`, price or `subscription = true`, limits, image (R4.1) |
| `[project]` | mode `local-only` / `ask` / `auto` (R2.7), `default_class` (R3.9), allowed profiles (R4.3) |
| `[rules]` | `secret` and `sensitive` paths and globs (a project config may add these); `normal` lowers detector and built-in classes, user config only (R3.2, D20) |
| `[detectors]` | which detectors build the map, and the spaCy model (D20) |
| `[budgets]` | per task, day, profile: money for API keys, turns and time for subscriptions (R4.4) |
| `[sandbox]` | local subagents allowed (R9.8); extra read-only toolchain paths |

**`.cutout/`** (hub-written, never served to delegates): `map`, `rules` (the user's "always" answers),
`standins` (secret), `log/crossings.jsonl`, `checkpoints/`, `tools/` (R2.10), `tasks/` (ledgers).

## 7 · Driver skill (`src/cutout/prompts/driver-skill.md`, installed as `skills/cutout/SKILL.md`)

1. **Project start:** `assess`, add judgement, show the user the summary once.
2. **Per task:** split it into parts. For each part, decide *whether* anything needs to leave, then *what* (R2.2):
   - keep local;
   - consult, where the answer may be a plan or a script (R2.3);
   - delegate.
3. **Too sensitive and too hard:** try a consult or smaller steps within a budget, then say plainly what can't be
   done (R2.6).
4. **Delegate:** work out the scope from the part's dependencies: write, read, tools, commands (R2.8a). Name the
   properties fakes must keep (R2.11). Use `group` for independent splits (R2.13). Check `disclosed` before each
   send (R2.12).
5. **During:** `wait`. For each request, add a view (justified or not, and why) and pass it to the user through
   `approve`. Answer questions with `reply`.
6. **After:** no quality review (R7.1). Read the return-scan flags, use `restore` only for output meant for the
   real person, and tell the user what crossed and the cost.
7. **When unsure about anything:** ask the user (R2.5).

## 8 · Reuse (copy and trim; D13)

| Source | Becomes |
|---|---|
| Earlier code: `agent/session.py`, `agent/launch.py` | ACP client, container launch |
| Earlier code: `agent/profiles.py` | Foreign-harness adapters: isolated configs, own tools off, credentials by name |
| Earlier code: `discover.py` | Reading the driver's OpenCode config: MCP servers, plugins, permissions |
| Earlier code: `mcp_proxy.py` | Hub-side connections to the driver's MCP servers |
| Earlier code: `gate.py` | The per-delegate proxied-tools MCP endpoint with a token |
| Earlier code: `sandbox/` | `--network none`, unix-socket bridges, cleanup on timeout |
| Earlier code: `models.py` | `cutout.toml` schema (Pydantic v2) |
| Earlier code: `tests/fake_agent.py` | Scripted fake delegate for contract tests |
| Official | `claude-agent-acp`, `opencode acp`, MCP Python SDK |
| Ideas, with credit | acpbridge (own tools off, long-held calls, read-only batching), Dragoman (boundary preamble, deny is final, rule to paste, hub-written approvals in spirit), warden (fail closed, env scrubbing), rehydra and redact (placeholder swap at execution), og-local (stable stand-ins for the prompt cache), PlanTwin and PrivMeSA (ledger), Minions (consult returns a plan) |

## 9 · Code layout (`src/cutout/`, Python ≥ 3.11, uv, ruff, mypy `--strict`, pytest, Apache-2.0)

| Module | Responsibility |
|---|---|
| `config.py` | Config and project-state loading; refuses to write config |
| `driver_mcp.py` | The tools in §2 |
| `pipeline.py` | The policy pipeline (§3.4) |
| `scope.py` | Scope model and checks; requests and "always" rules |
| `classes.py`, `detect/` | Sensitivity map and pluggable detectors |
| `standins.py` | Fakes, placeholders, mapping store, mapping back |
| `executors/` | `files.py`, `mcp_relay.py`, `sandbox.py` (bwrap), `via_driver.py` |
| `delegates/` | `acp.py` (client), `container.py`, `egress.py`, `guest_bridge.py`, `adapters.py` (Claude Code, OpenCode), `images.py` and `images/`, `api_agent.py` (direct-API profiles, R11.1) |
| `checkpoint.py`, `scan.py` | Checkpoints and undo; the return scan |
| `ledger.py`, `log.py`, `budget.py` | Running total, crossing log, budgets |
| `cli.py` | `hub` (the MCP server the driver harness starts), `images`, `selftest`; later `init`, `doctor`, `driver` (launcher), `undo` |

A timeout on every subprocess and network call. Every module named in a requirement has a contract test.

## 10 · Milestones

| # | Deliverable | Exit criterion |
|---|---|---|
| **M0 Spike** | Prove the risky assumptions (§11) | Every item in §11 answered yes, or the design changed |
| **M1 Hub core** | Config, map, detectors, stand-ins, pipeline, sandbox, checkpoints, ledger and log, driver tools | Contract tests pass with the fake delegate; R10.4 deterministic tests pass |
| **M2 Delegates** | ACP client, containers, egress, both adapters, model check | Isolation self-test passes for both harnesses |
| **M3 Driver skill** | Skill, `init`, `doctor`, launcher | End to end on both R10.6 families (tax and code) |
| **M4 Evaluation, v0.1** | R10.1–R10.5 runs, README, SECURITY.md; polished public docs (how to use, use cases such as the tax folder and a coding project, how it works and its security design); CI/CD with the full set of status badges on the README; a logo; the history cleaned of working material (machine facts, local paths, `.scratch/`, `spike/`), then the GitHub repo switched to public *(user, 2026-12-01)* | Results and docs published; the repo public |

## 11 · What M0 must check

1. Claude Code (`claude-agent-acp`) and `opencode acp` run in `--network none` containers with own tools off, and
   use an injected MCP server over a socket bridge.
2. Both harnesses respect `HTTPS_PROXY`. The egress proxy allows the internet and refuses the host, LAN and
   loopback. Where Claude's WebFetch runs.
3. OpenCode 2.4.x: the `ask` permission on `approve` shows a prompt with the arguments readable; what "always"
   in that prompt does to later calls (it must not silently approve future requests); `OPENCODE_CONFIG` for the
   dedicated driver config.
4. The driver model can run `delegate` → `wait` → `approve` reliably through long MCP calls
   (`mcp.timeout.execution`), and OpenCode's 60-minute idle stop doesn't hit.
5. `bwrap` runs a project's real test command with only the scope visible: the toolchain works and the network
   is off.
6. A plugin tool can be run for a delegate through the driver (the slow path).
7. Model verification (R4.7) and usage reporting per profile over ACP.

## 12 · Calls to confirm, and known limits

**Calls (Claude's proposals, confirmed by the user 2026-11-30, D16):**
1. A host sandbox (`bwrap`) for every proxied command and every cloud-built tool (§5.2).
2. Approval text written by the hub and checked on `approve` (§3.5).
3. Checkpoints of the write scope only; a private git ref in git repos (§3.3).
4. Mapping back in execution arguments, not in written content, with the return scan catching leaks (§4.4,
   §4.5).
5. The return scan done by the hub mechanically, not by the model (§4.5).
6. A dedicated driver OpenCode config and a `cutout` launcher (§5.4).
7. Default properties kept by fakes per type (§4.3).
8. Plugin tools kept in v1 through the slow via-driver path, with the result taken from the driver plugin (D17).

**Known limits** (documented, accepted under R1.3):
- An interpreter inside the sandbox can still do anything within the scope it was given.
- Detectors miss encoded or split secrets and data with no recognisable shape.
- Web tools can carry out what a delegate has read (D7, R5.8).
- ACP can't prove which model answered each turn (R4.7). Claude Code's adapter reports the model per reply (a self-report); OpenCode reports nothing per turn (M0).
- The local sandbox is Linux-only in v1.
- A router (e.g. OpenRouter) can send one model id to different upstream hosts; the profile lists the router
  among its providers.
- Claude Code reports a reply's model in the same stream as its tool calls: the hub refuses calls until a model
  is reported and after a wrong one, which relies on the report arriving first (the adapter's order).
- Images pin their harness versions and base image tags, not digests or every npm dependency.
