# 06 · Open questions

## Direction (for the user)
1. **Settled by D13: a standalone Python core built from existing parts.** **Build on existing projects or standalone (D13)?** The research favours building on:
   - acpbridge for the Claude Code foreign harness;
   - OpenCode's own subagents for OpenCode Cloud;
   - a privacy plugin (warden or redact) for detection and placeholders.

   We'd then write only what's missing:
   - the driver skill and triage;
   - guarantees that hold for delegated calls;
   - container isolation;
   - the central profiles config and the cost and disclosure report.

   We could also contribute upstream.
2. **Settled by R2.3: part of consult, not a fourth treatment.** **Is "remote plans, local executes" (Minions) a fourth treatment** in the driver skill?
3. **Settled by R2.12 and R2.13: a running total per task in v1, fixed budgets later.** **Disclosure budgets per task** (PlanTwin), and **leakage checks over the whole transcript** (PrivMeSA): in
   scope for v1?
4. **Settled by R2.14: not in v1.** **A local lesson memory** (PrivMeSA): keep distilled advice from earlier consults, to avoid consulting
   again?
5. **Settled by R3.8: no separate class.** **What counts as "critical", needing the user rather than the driver?** Configurable classes, or the
   harness's `ask` rules?
6. **Settled by D15: a separate MCP server program (option A).** **The hub:** a separate daemon, an OpenCode plugin, or both? A plugin sees OpenCode's permission system
   and prompts directly; a daemon is harness-agnostic.

## Technical: what the first spike (M0) must verify

> Superseded for the current design by §11 of [03-architecture-draft.md](03-architecture-draft.md); kept for the
> background notes.
1. **Subagent enforcement.** On the current OpenCode, do agent permissions and plugin hooks
   (`tool.execute.before`) apply to **subagent** tool calls (#5894, #3808, #4066)? Our guarantees for the OpenCode
   Cloud foreign harness depend on this.
2. **Containerised Claude Code under acpbridge.** Can acpbridge's `command` (claude-agent-acp) be wrapped in
   `docker run -i` with no host mounts? acpbridge's `cwd` defaults to the project directory, and its internal
   MCP server is started with `node` beside it. How do tools reach a containerised agent: a bridged socket, or
   streamable HTTP?
3. **Settled by R9.1: a container.** **The OpenCode Cloud foreign harness in a container.** Is it a subagent inside the driver's OpenCode process
   (no container needed, since tools run in the driver), or a separate `opencode acp` in a container? The first
   is simpler; the second matches decision D9.
4. **Egress:** a sidecar proxy that allows the internet but refuses host, LAN and loopback, with no host
   firewall changes (`--network none` plus a bridged proxy).
5. **Long-running delegation from a slow local driver.** OpenCode's MCP `execution` timeout; the 60-minute
   idle stop; batched decisions so one driver turn settles several requests.
6. **User approval through OpenCode's own prompt:** a tool whose permission is `ask`, or the `question` tool.
7. **Where Claude's WebFetch runs** (inside the container or on Anthropic's side), which matters for egress
   rules.
8. **Local models' tool-calling reliability** as driver: the local models tried. They need small steps and
   short contexts (the Minions finding).
9. **Cost accounting:** usage from ACP per profile; subscription versus API-key pricing.

## Evaluation design (to agree before building)
- **Leakage suite:** canary secrets and personal data, planted prompt injections, the PUPA and Med-PCD style
  sets. Measure disclosure over the whole transcript.
- **Task suite:**
  1. the driver alone;
  2. a foreign harness alone, unrestricted (the ceiling);
  3. the driver plus foreign harnesses.

  Measure task success, wall time, cloud cost and bytes disclosed. Use several repeats; tasks must suit the
  local model.
