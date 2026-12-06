# 01 · Terminology and problem statement (agreed with the user, 2026-11-29)

## Terminology

| Term | Meaning |
|---|---|
| **User** | The person. Works only with the driver harness and never opens a foreign harness or cloud tool. |
| **Driver harness** | OpenCode running a local model (any local model). The only harness with real access to the machine, including everything installed in it: built-in tools, local MCP servers, plugins, skills. It makes all decisions. |
| **Driver model** | The local model inside the driver harness. It makes every judgement: splitting the task, choosing the treatment, setting scope, giving its view on requests. It varies: the user picks it and can switch it at any time, among local models. |
| **Hub** | Cutout's own program, started by the driver harness as an MCP server (D15). It enforces the hard rules and scopes, runs proxied calls, starts delegates and writes the crossing log. It makes no judgements. |
| **Foreign harness** | A harness running a cloud model. First two: **Claude Code** (Anthropic models), and **OpenCode Cloud** (a second OpenCode instance on a cloud model). Later: Codex, Gemini CLI, any ACP agent. |
| **Foreign harness profile** | One configuration of a foreign harness: harness, model, tier, price, credentials (by environment variable name), limits. Several profiles can use the same harness. |
| **Provider** | An organisation that receives content sent to a delegate: the model's host and any service in between (a router or gateway). Delegates are **independent** only if they share no provider; two harnesses or two accounts at the same company are not independent. Web services a delegate uses (search engines, sites) are not providers; they are the accepted D7 risk. |
| **Credential** | The key a delegate needs to reach its own provider (e.g. a Claude API key). Handed to the delegate's container at launch from the environment variable its profile names; sent only to the provider that issued it, never through proxied tools. Not a `secret` crossing. |
| **Tier** | Frontier, mid-size or fast, with different ability, speed and price. |
| **Proxied tools** | Any capability of the driver harness (built-in tools, local MCP servers, plugin tools) that it chooses to offer a foreign harness. It's exposed over MCP with the proxy in the middle, so the foreign harness feels it has normal local access, but the driver carries out or refuses every call. |
| **Delegation** | The driver handing work to a foreign harness and staying in the middle until it's done. |
| **Delegate** | One foreign harness session working on one delegated part, within its own scope. Two parts are two delegates, even on the same profile; a follow-up in the same session is the same delegate. *Avoid:* worker, consultant, subagent. |
| **Subagent** | An agent a harness launches inside itself. A delegate may run its own subagents: they are part of that delegate, inside its container and scope, and the driver harness doesn't see them. The driver harness's own subagents may not use cloud models (R9.7). |
| **Scope** | The files, places, tools and commands a delegate may use, set by the driver model before the delegation (R2.8). Only the user can widen it. |
| **Stand-in** | A value sent in place of a real one: a *placeholder* (`<PERSON_1>`) or a realistic *fake*. It maps back to the real value only locally. *Avoid:* redaction. |
| **Crossing** | Any content leaving the machine for a provider. Every crossing is logged. |
| **Sensitivity class** | How content may cross: **`normal`** may cross as it is; **`sensitive`** (personal or confidential data) crosses only as stand-ins unless the user approves the real data; **`secret`** (credentials, keys, anything the user marks) never crosses in raw form, but can be *used* in local tool calls through a placeholder the hub swaps for the real value on the machine. |
| **Sensitivity map** | The per-project record of which content is in which sensitivity class, built from the hub's detectors and the driver model's judgement and reviewed by the user. Unclassified content is `normal` unless the project's default is `sensitive`. |
| **Checkpoint** | A restorable snapshot of the working folder taken by the hub before each delegation, so that one delegation can be undone as a whole. |

**Short forms and replaced names:** **driver** is fine as short for *driver harness*; write **driver model** when
the local model specifically is meant. "Consultant" became **foreign harness**. Avoid "cloud harness" for a
foreign harness.

## Treatments: how the driver handles each part of a task

| Treatment | When | What happens |
|---|---|---|
| **Keep local** | Too sensitive even to anonymise (secret files, security-critical code), or so easy that a hand-over costs more | The driver harness does it alone |
| **Consult (anonymised)** | The data is sensitive but the know-how is generic | Ask about the concepts with the real data removed, then do the work locally. *Example from the user:* reviewing tax files, ask a foreign harness about the tax rules without the person's figures, then apply the answer locally. |
| **Delegate** | The part is safe to share | A foreign harness does the work. All its local tool calls and changes still go through the driver. |
| ~~*(candidate, from Minions)* Remote plans, local executes~~ | — | Settled: part of **Consult**; a consult's answer may be a plan or a script the driver runs locally (R2.3). |

## Problem statement

The user gives a task to the driver harness. The driver works like a **manager of sub-agents**:
- It splits the task.
- For each part, it weighs the privacy and security impact against the cost, speed and ability of the
  available foreign harness profiles.
- It then keeps the part local, consults with the data anonymised, or delegates it.

It decides everything itself, per project, including whether to use any foreign harness at all. It may use any
of its own capabilities, or none.

**Delegated work.** A delegated foreign harness works as it normally would, but its only access to the machine
is the proxied tools. Every call passes through the driver and is governed by the driver harness's own access
policy (OpenCode's permission rules):
- the driver approves or refuses routine calls itself;
- calls the policy marks for approval, and anything critical, go to the user, as OpenCode already does for its
  own tools.

The driver also reviews everything that comes back: changes, commands and claims.

**Why.** A local model is slow (low tokens per second) and less capable. Managing cloud harnesses gives the
user cloud-level speed and quality, while privileged data and actions never leave the driver's control.

**What the project delivers (generic, open source):**
1. The MCP layer that gives foreign harnesses the proxied tools, enforced through the driver harness's policy.
2. The mechanism for the driver to start a foreign harness, talk to it, delegate to it and stay in the
   middle.
3. A **driver skill** that teaches the local model its role:
   - which profiles and tiers exist, and their cost;
   - how to assess sensitivity;
   - when to keep, consult anonymised or delegate;
   - how to review results.
4. Adapters for the first two foreign harnesses: Claude Code, and OpenCode Cloud.

## Clarifications the user gave along the way

- **Reviews:** done by the driver itself or by the user, depending on how critical the work is. They follow the
  harness's own access policies, which may prompt the user.
- **Sensitive, security-focused work is not delegated.** The driver does it, possibly after an anonymised
  consult.
- **Non-local tools** (web search, web fetch, the foreign harness's own cloud tools) are **open**: foreign
  harnesses use them directly. Only local access is proxied.
- **Configuration is centralised,** and the driver side passes it to the foreign harnesses.
- **Isolation:** each foreign harness runs in its own container. The driver harness runs on the host or in its
  own container. All local work passes between them over defined protocols.
- **The user never opens a foreign harness:** the whole interaction is with OpenCode and the local model.
