# 11 · Spec: Cutout v0.1 (2026-11-30)

> Synthesised from the agreed glossary ([01-problem.md](01-problem.md)), decisions ([02-decisions.md](02-decisions.md)),
> architecture v2 ([03-architecture-draft.md](03-architecture-draft.md)) and requirements
> ([10-requirements.md](10-requirements.md)). Those documents win if anything here disagrees. Not yet filed in an
> issue tracker (none is configured); intended triage label: `ready-for-agent`.

## Problem Statement

I'm a developer with sensitive projects: client code with credentials and customer data, my own tax documents.
I want cloud-level quality and speed on them, but I can't let the data leave my machine freely. Today I have two
bad options:
- **Give the task to a cloud harness** such as Claude Code. It's fast and good, but it reads everything it wants,
  and everything it reads goes to the provider.
- **Use a local model only.** It's private, but slow and much less capable. On hard tasks it often fails after
  spending hours.

Nothing in between lets my local model act as the manager, decide per part what may leave and in what form, and
keep every cloud agent's access to my machine under my control.

## Solution

I work only with my **driver harness**: OpenCode on a local **driver model** I choose and can switch at any time.
It splits each task into parts and treats each one:
- **keep local:** it does the part itself;
- **consult:** it asks a foreign harness about general know-how, with the real data replaced;
- **delegate:** a foreign harness does the part.

**Delegates** run in containers with no access to my machine except **proxied tools**. Those tools are limited
to the part's **scope** and pass through Cutout's **hub**, which enforces hard rules no model can override:
- `secret` content never crosses in raw form;
- `sensitive` content crosses only as **stand-ins**, and a delegate reads a `sensitive` file only after I
  approve it (D22);
- no passage of a `sensitive` or `secret` file crosses in the driver's own words (D22);
- nothing gets more permission than my driver harness has;
- every **crossing** is logged.

Anything outside a delegate's scope comes to me with the hub's own wording, the risk and the driver model's view.
Every delegation can be undone. The promise is best effort, but measured: less sensitive data out than going
straight to the cloud, and more tasks done than the local model alone.

## User Stories

**Setup and configuration**
1. As the user, I want one config file I own that lists my foreign harness profiles (harness, model, tier,
   providers, credential variable name, price or subscription, limits), so that I control every route to the
   cloud in one place.
2. As the user, I want Cutout to refuse to modify its config, and to keep delegates from reading or writing it, so
   that no model can loosen my rules.
3. As the user, I want `cutout init` to create a dedicated OpenCode config for the driver harness with only local
   providers, so that my everyday OpenCode setup stays untouched and the driver can't use cloud models.
4. As the user, I want a `cutout` launcher that starts OpenCode on that dedicated config, so that I don't have to
   remember how to start the driver.
5. As the user, I want Cutout to refuse to work if the driver harness config contains any agent or provider using a
   cloud model, and to name it, so that all cloud use goes through Cutout.
6. As the user, I want `cutout doctor` to check Docker, `bwrap`, the egress proxy, the profiles' credential
   variables and the driver config, so that I find setup problems before a task fails.
7. As the user, I want to set a project's mode to `local-only`, `ask` or `auto`, so that I can forbid the cloud
   entirely for some projects.
8. As the user, I want to restrict which profiles a project may use, so that a client project only uses, for
   example, a no-retention API key.
9. As the user, I want to set a project's default class to `sensitive`, so that a folder like my tax documents is
   protected even where nothing was detected.
10. As the user, I want budgets per task, per day and per profile, in money for API keys and in turns and time for
    subscriptions, so that costs can't run away.

**Sensitivity map**
11. As the user, I want Cutout to assess a project once and show me a short summary of what it classified as
    `secret` and `sensitive`, so that I can correct it before any work starts.
12. As the user, I want unclassified content treated as `normal` unless the project default says otherwise, so that
    ordinary code flows without friction.
13. As the user, I want the stricter class to win whenever the detectors and the driver model disagree, so that a
    mistake errs on the safe side.
14. As the user, I want the driver model able to raise a class but never lower one, so that a tricked model can't
    downgrade protection.
15. As the user, I want to lower a `secret` only by editing my config, and a `sensitive` by answering "always" at a
    prompt, so that the riskiest changes need a deliberate step.
16. As the user, I want files that get real values mapped back into them marked `sensitive` automatically, so that
    the next delegate doesn't receive them as `normal`.

**Treating parts**
17. As the user, I want the driver to decide first whether anything needs to leave the machine, then what, so that
    nothing is sent by default.
18. As the user, I want the driver to do parts itself when they're too sensitive or too easy to hand over, so that
    the local model is a worker, not only a gatekeeper.
19. As the user, I want consults to send only general questions with the data replaced, and to get back advice, a
    plan or a script that the driver applies locally, so that I get cloud know-how on private data.
20. As the user, I want raw documents (images, PDFs, scans) never sent anywhere, so that unreliable image
    anonymisation is never relied on.
21. As the user, I want the driver to tell me plainly when a part is too sensitive to send and too hard to do
    locally, after a bounded attempt, so that I can switch model or do it myself instead of waiting for hours.
22. As the user, I want the driver to ask me whenever it's unsure, so that I stay the final authority.
23. As the user, I want the driver able to get a missing local tool (such as OCR) written by a delegate with no
    private data involved, so that the local side gains capabilities it lacks.
24. As the user, I want cloud-built tools to run on my private data only in a sandbox with no network, so that a
    poisoned tool has nowhere to send my data.
25. As the user, I want cloud-built tools kept per project unless I approve them for all projects after seeing
    their scan, so that untrusted code doesn't spread.

**Delegation and scope**
26. As the user, I want each delegate's scope worked out from the part's dependencies (writable files, readable
    files, tools, commands), so that it can only touch what the part needs.
27. As the user, I want each delegate told its scope at the start, so that it plans within it.
28. As the user, I want any request outside the scope brought to me with what was asked, the delegate's reason,
    what would be exposed to which provider, and the driver model's view, so that I can decide quickly and well.
29. As the user, I want to answer such a request "this once" or "always for this task", so that I'm not asked the
    same thing repeatedly.
30. As the user, I want approval prompts to show the hub's own wording, and the hub to reject approvals with
    altered text, so that a tricked model can't misdescribe what I'm approving.
31. As the user, I want related requests grouped into one prompt, so that I don't approve things without reading.
32. As the user, I want a request that would break a hard rule to be unapprovable at the prompt and to show me the
    config rule I'd need to add, so that loosening it takes a deliberate decision.
33. As the user, I want every refusal returned to the asker with a reason, so that nothing fails silently.
34. As the user, I want delegates' own subagents confined to the same container and scope, so that they don't
    widen access.
35. As the user, I want several delegates to run in parallel, but never two whose write scopes overlap, so that each
    can be undone cleanly.
36. As the user, I want a checkpoint before every delegation and one command to undo it as a whole, so that a bad
    delegation costs me nothing.
37. As the user, I want delegations to wait hours for my approval without failing, so that I can step away.
38. As the user, I want follow-ups to continue the same delegate session, so that the provider's cache is reused
    and costs stay down.
39. As the user, I want a budget hit to pause the delegation and ask me, and a provider usage limit reported with
    its reset time and no retry loop, so that I'm never surprised by cost or silent stalls.
40. As the user, I want Cutout to check that a delegate runs the model its profile names, so that I get what I'm
    paying for.

**Data that crosses**
41. As the user, I want `sensitive` content served to delegates with stand-ins that keep its structure, so that a
    delegate can work with a customer file without seeing real customers.
42. As the user, I want fakes that keep the properties the task depends on (age, region, income band, format), so
    that the delegate's answer is still right for the real person.
43. As the user, I want stand-ins stable within a project and across restarts, so that delegates stay consistent
    and the prompt cache keeps working.
44. As the user, I want a task's `secret` (such as an API key for tests) usable by a delegate through a placeholder
    that the hub swaps for the real value only when the command runs locally, so that the work runs without the
    key ever crossing.
45. As the user, I want each delegate's credential handed to its container at launch and sent only to its own
    provider, so that it can work without other credentials being exposed.
46. As the user, I want fakes to stay in files a delegate writes, except output meant for the real person that the
    driver restores, so that real data doesn't land in test fixtures.
47. As the user, I want the driver able to split work across independent delegates (no provider in common), and the
    hub to verify that independence, so that no single company holds the whole picture.
48. As the user, I want the driver to check what a task has already disclosed before each send, and ask me if
    details would combine to identify someone, so that harmless pieces don't add up.

**After a delegation**
49. As the user, I want no quality review of delegated work, so that Cutout doesn't slow me down where I trust the
    cloud.
50. As the user, I want returned changes scanned for new network calls, new dependencies, credential use and real
    values appearing in files, and flagged to me, so that a poisoned delegate can't quietly plant something.
51. As the user, I want a local, machine-readable crossing log of everything sent, to which profile and providers,
    when, by which driver model, plus requests, answers and flags, so that I can see mistakes afterwards and
    measure leaks.
52. As the user, I want the mapping between stand-ins and real values stored only locally, treated as `secret`, and
    deleted with the project's Cutout state, so that the most sensitive file Cutout creates never leaks.

**Driver model**
53. As the user, I want to use any local model as the driver model and switch it at any time, including mid-task,
    without losing scopes, stand-ins, pending requests or running delegates, so that I can move to a stronger
    model when one struggles.
54. As the driver model, I want few, coarse tools with compact results, so that I can manage delegates within a
    small context.
55. As the driver model, I want one `wait` call to return batched events from several delegates, so that one of my
    slow turns settles several requests.
56. As the driver model, I want each request delivered with the hub's text and the facts I need for my view, so that
    I don't have to reconstruct context.

**Isolation**
57. As the user, I want each delegate in its own container with no host mounts, no network except the internet
    through a proxy that blocks my host, LAN and loopback, and only the proxied-tools channel, so that a delegate
    can't reach my machine any other way.
58. As the user, I want delegates' own local tools turned off in their config as well as by the container, so that
    there are two layers.
59. As the user, I want proxied commands to run in a sandbox that shows only the scope, with no network unless
    scoped and a scrubbed environment, so that scope holds even for what an interpreter does.
60. As the user, I want nothing delegated or consulted when isolation can't be set up, with the reason shown, so
    that Cutout fails closed.

## Implementation Decisions

- **Shape (D13, D15):** a standalone Python program, the **hub**, which the driver harness starts as a local MCP
  server over stdio. The driver model judges and the hub enforces (D10). Foreign harnesses are reached over ACP,
  with the hub as the ACP client.
- **Driver tools (the main interface):** `profiles`, `assess`, `classify` (raise only), `consult`, `delegate`
  (with task, profile, brief, scope, optional independence group), `wait` (batched events), `reply`, `approve`
  (OpenCode permission `ask`; the text must equal the hub's), `deny`, `restore` (`ask`), `disclosed`, `cancel`,
  `undo` (`ask`), `run_offline` (`ask`). Each consult and delegate call carries the driver model's name for the
  log.
- **Scope model:** writable paths, read-only paths, allowed tools (built-in equivalents, the driver's MCP tools,
  plugin tools), allowed commands, and network on or off. "Always" answers extend the scope for that task and are
  stored as project rules the user can see.
- **Per-call check sequence (every proxied call):**
  1. resolve what the call touches;
  2. hard rules (`secret` paths, the config, the project state) → refused, with the rule to add;
  3. the driver harness's `deny` rules → refused, with a reason;
  4. scope → a request to the user;
  5. the driver harness's `ask` rules → an approval request;
  6. execute, with stand-ins mapped back in execution arguments only;
  7. outgoing result: secrets → placeholders, `sensitive` → stand-ins with structure kept, detector hits on
     `normal` content → flagged; then log the crossing and update the task ledger.

  Calls that pass with no request run with no driver model turn. Read-only calls run in parallel.
- **Executors:**
  - file tools: run by the hub;
  - the driver's MCP servers: the hub connects to them itself, with the same commands and environment;
  - commands and cloud-built tools: a `bwrap` sandbox on the host (toolchain read-only, read scope read-only,
    write scope read-write, private home, network only if scoped, scrubbed environment, secrets swapped in only
    there);
  - plugin tools: through the driver, the slow path. The result comes from the thin driver plugin's report of
    the real execution, not from the model's reply (D17).
- **Sensitivity map:** detectors (pluggable: a secret rule set, a personal-data detector, path and glob rules),
  then the driver model's raises, then the user's review. The stricter class wins; only the user can lower.
  Unclassified content uses the project default.
- **Stand-in engine:**
  - typed entities;
  - kind by type: secrets → placeholders, personal data → realistic fakes, identifiers → fakes in the same format;
  - fakes keep default properties per type (age in years, region, money band), plus any the driver model names;
  - one fake per real value per project, in a mapping store that is `secret`, survives restarts and is deleted
    with the project state.
- **Mapping back:**
  - always: execution arguments and consult answers;
  - never by default: content written into files;
  - on `restore`: output meant for the real person, logged, with the file then marked `sensitive`.
- **Delegation lifecycle:**
  1. checks: allowed profile, budget, mode, independence group, write-scope overlap (queue);
  2. checkpoint of the write scope (a private git ref in git repos, a file copy otherwise);
  3. start the container: harness image, own tools off, credential from its variable, socket bridges for the
     proxied-tools MCP (per-session token) and egress;
  4. model check;
  5. ACP session with the scoped proxied-tools MCP server, a boundary preamble, then the brief after the
     stand-in pass;
  6. events for `wait`;
  7. on completion: diff, return scan, and a compact summary for the driver model.
- **Consults:** go through a profile's harness in a container with no proxied tools; web tools are allowed; the
  input is text only.
- **Egress:** a proxy run by the hub, reached through a socket bridge and `HTTPS_PROXY`. It allows the internet and
  refuses private, loopback and link-local addresses, resolving DNS itself. Web services aren't providers.
- **Approvals:** the hub writes each request's text. The driver adds its view and calls `approve` with the hub's
  text, so OpenCode shows its own prompt. If the user rejects it, the request stays pending. An approval counts
  only on a "once" answer for that call, as reported by the thin driver plugin, which also forces OpenCode to ask
  every time, overriding any saved "always". One pending `approve` at a time (D18).
- **Ledger and crossing log:**
  - each task's ledger holds entity types, stand-ins, any real values the user approved, and providers;
  - the crossing log is append-only, machine-readable and local, holding what crossed, to which profile and
    providers, when, under which driver model, plus requests, answers and return-scan flags.
- **Config:** a user config plus an optional project-root config; the hub only reads them. Sections:
  - driver (its config path, which providers count as local);
  - profiles (with providers and `auth_env`);
  - project (mode, default class, allowed profiles);
  - rules;
  - budgets;
  - sandbox.
- **Project state** (hub-written, `secret` to delegates): the map, "always" rules, the mapping store, the crossing
  log, checkpoints, cloud-built tools, task ledgers.
- **Driver harness:** a dedicated OpenCode config with only local providers, plus a launcher. The hub refuses to
  work if that config has any cloud model.
- **Adapters:** Claude Code (through `claude-agent-acp`) and OpenCode Cloud (through `opencode acp`), each an
  isolated config with its own tools off and credentials passed by variable name. API keys are supported.
- **Reuse:** copied and trimmed from earlier code: the ACP client and launch, harness profiles, config discovery, MCP
  relay, the tokened MCP endpoint, the Docker sandbox and socket bridges, config models, and the fake agent.
  Ideas are credited to acpbridge, Dragoman, warden, rehydra and redact, og-local, PlanTwin, PrivMeSA and Minions.

## Testing Decisions

- **What makes a good test:** it drives Cutout from outside, through the interface a real caller uses, and checks
  what is externally visible:
  - tool results;
  - files on disk;
  - the crossing log;
  - what the delegate actually received.

  No assertions on internal structure, and no per-module fakes.
- **Main test entry point: the hub's driver tools.**
  - A test client plays the driver. A **scripted fake delegate** connects through the real proxied-tools channel.
    A temporary project folder sits on disk, and the real `bwrap` sandbox is used.
  - Canary secrets and personal data are planted in the project. A test fails if any canary appears in what the
    fake delegate received or what the log says crossed, unless the scenario approved it.
  - This entry point covers:
    - the check sequence and hard rules;
    - scope requests, grouping, "once" and "always";
    - approval text checking;
    - classes and lowering rules;
    - stand-in kinds, properties, stability across restart, and mapping back;
    - secret placeholders swapped in for commands;
    - checkpoints and undo;
    - queuing of overlapping write scopes;
    - the return scan, including real values in files;
    - the ledger and `disclosed`;
    - budgets and usage-limit handling;
    - independence groups;
    - refusing on a cloud model in the driver config;
    - failing closed;
    - switching the driver model mid-task.
- **Second entry point: the isolation self-test** (`cutout selftest`), with real containers and both real
  harnesses. It checks:
  - the host, LAN and loopback are unreachable, and the internet works;
  - the harness's own tools are off;
  - only the injected MCP is reachable;
  - the model check works;
  - failing closed when Docker or the egress proxy is missing.
- **Third: evaluation runs** (R10), outside the test suite: real OpenCode, real driver models on their vendors'
  recommended sampling settings, at least 3 repeats. Two test families: synthetic tax documents, and a code repo
  with planted credentials and customer names. They measure canaries leaked against going straight to the cloud,
  tasks completed against the local model alone, and time and cost.
- **Prior art:** A scripted fake ACP agent from earlier work and its contract tests.
- **Every subprocess and network call has a timeout,** in tests too.

## Out of Scope

- Teams, organisations, admin-set policy, and a log that shows tampering.
- Any quality review of delegated work.
- A consult memory (later, only if evaluation shows consults repeating), and fixed disclosure budgets (later).
- The per-task report and the live status line per delegate (nice to have, later).
- Resuming delegations after a restart, and detecting stalled or looping delegates (later).
- Running the driver harness in a container (later; same protocols).
- A local sandbox on macOS or Windows (v1 is Linux).
- Foreign harnesses beyond Claude Code and OpenCode Cloud (later, through adapters).

## Further Notes

- **The M0 spike comes first** and may change this spec. Its checks are in §11 of the architecture:
  - containers and own-tools-off for both harnesses;
  - `HTTPS_PROXY` and egress, and where WebFetch runs;
  - how OpenCode's `ask` prompt and its "always" behave, and `OPENCODE_CONFIG`;
  - the driver model running long MCP calls reliably;
  - `bwrap` with real toolchains;
  - the plugin-tool slow path;
  - model checks and usage over ACP.
- **The promise is best effort (R1.3).** The known limits are documented: an interpreter within its scope,
  detector misses, web tools carrying out what a delegate read, ACP unable to prove which model answered, and a
  Linux-only sandbox.
- **Keep personal tool and provider names out of the repo.** Use generic names, e.g. "a local
  llama.cpp server", in examples.
