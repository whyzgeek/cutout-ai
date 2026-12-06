# 10 · Functional requirements (agreed with the user, 2026-11-29)

Built area by area with the user, on top of the terminology and problem in [01-problem.md](01-problem.md).
Each line says where it came from:
- *(user)*: the user said it;
- *(proposal, accepted)*: Claude proposed it and the user accepted the area;
- a source in brackets: the decision, document or prior-art project it comes from.

Everything is **v1** unless marked **later**. IDs are stable: withdrawn items keep their number.

## 1 · Scope and promise

- **R1.1** One user, on their own machine. The user is a developer and has the final say on every decision.
  Teams, organisations and admin-set policy are out of scope for now. *(user)*
- **R1.2** Any sensitive material, code or not. *(user, D1)*
- **R1.3** Privacy is best effort, not absolute. Cutout must:
  - send measurably **less sensitive data** to the cloud than giving the same task straight to a foreign harness;
    *(user)*
  - finish **more tasks, or finish them better,** than the local driver alone. *(proposal, accepted)*

  Mistakes are expected, so they must be visible afterwards (see area 8).
- **R1.4** Speed and cost are measured and reported but don't decide pass or fail. Slowness is the accepted price
  of the locked door. Inside Cutout the north star still applies: a step that adds time without adding safety or
  quality is cut. *(user; proposal, accepted)*
- **R1.5** **The driver model varies.** The user picks any local model as the driver model and can switch it at
  any time, including mid-task. Nothing in Cutout is tuned to one model, and switching loses no Cutout state.
  *(user)*

## 2 · How each part of a task is handled

- **R2.1** The driver splits the task into parts. For each part it chooses:
  - **keep local:** the driver does it itself. It is a real worker, not only a gatekeeper: anything not
    delegated can still be done locally if the model is capable enough. *(user)*
  - **consult:** it asks about general know-how with the real data removed;
  - **delegate:** a foreign harness does the work.

  The choice depends on sensitivity, difficulty, and the cost and ability of the available profiles. *(01)*
- **R2.2** The driver first decides *whether* anything needs to leave the machine, then *what*.
  *(proposal, accepted; ADAPT)*
- **R2.3** A consult's answer may be advice, a plan or a script, which the driver applies locally to the real
  data. This covers the Minions "remote plans, local executes" idea; it is not a fourth treatment. *(user: the
  tax example)*
  A consult runs through a profile's foreign harness in a container, like a delegate, but with **no proxied
  tools**; it may use the harness's web tools. *(proposal, accepted: grilling Q6)*

- **R2.4** The driver tells apart data the task needs from data that can be replaced. It doesn't strip
  everything. *(proposal, accepted; Privacy-R1)*
- **R2.5** When the driver is unsure about any decision, it asks the user. *(user)*
- **R2.6** A part that is too sensitive to send and too hard to do locally:
  1. first, the driver tries to make it doable: a consult, smaller steps, or a method from the cloud;
     *(proposal, accepted)*
  2. local attempts have a budget of time or attempts; *(proposal, accepted)*
  3. then the driver says plainly what it couldn't do and stops that part. It never delegates it on its own.
     The user can switch to a stronger model or do it themselves. *(user)*
- **R2.7** Each project has a mode: `local-only`, `ask` (the user approves each delegation) or `auto`.
  *(proposal, accepted; draft architecture)*
- **R2.8** **Scope each delegation to what the task needs, and let only the user widen it.**
  - (a) Before delegating, the driver works out the task's context and dependencies: files, places, tools, MCP
    servers, plugins, commands. The delegate gets access to only those. *(user)*
  - (b) The delegate is told its scope at the start, so it plans within it. *(proposal, accepted; Dragoman)*
  - (c) Any request outside the scope goes to the user. The driver doesn't decide it alone, and nothing is
    refused automatically. The request shows: *(user)*
    - what was asked for, and the delegate's reason;
    - the risk: what would be exposed, and to which profile;
    - the driver model's view on whether it is justified for this task, and why.
  - (d) The user can answer "this once" or "always for this task". Requests and answers are logged.
    *(proposal, accepted)*
  - (e) The hard rules (R3.1) still apply. A request that would cross one can't be approved from the prompt; it
    shows the config rule the user would have to add (R3.2).
  - (f) A delegate may launch its own subagents; they are part of the delegate, share its container and scope,
    and are invisible to the driver. *(user)*
- **R2.9** Raw documents (images, PDFs, scans) never leave the machine. Only extracted, anonymised text may go out
  in a consult. *(proposal, accepted)*
- **R2.10** **Missing local tools can be built by the cloud.** If the driver lacks a capability (for example
  OCR), it delegates *writing the tool*, with no private data involved, and runs the tool locally. *(user)*
  - The new tool goes through the R7.4 scan. *(proposal, accepted)*
  - It runs on private data **with no network access.** *(proposal, accepted)*
  - A tool built this way stays in the project (`.cutout/tools/`). It becomes a permanent driver-harness tool
    only when the user explicitly approves it after seeing its R7.4 scan. *(proposal, accepted: grilling Q13)*

- **R2.11** **Realistic fake values.** When a delegate needs personal details (a name, a date of birth…) to
  continue, the driver gives made-up ones instead of real ones. *(user)*
  - A fake **keeps the properties the task depends on:** same age group, region, income band and so on. If
    the driver can't tell which properties matter, it asks the user. *(proposal, accepted; Privacy-R1)*
  - Fakes follow R5.7: stable within a session and mapped back only locally.
- **R2.12** **Running disclosure total per task.** Before each send, the driver checks the new content against
  what this task has already disclosed (from the crossing log, R8.2). If details would combine to narrow down a
  real person, it asks the user. *(user: option B; PrivMeSA)* **Later:** fixed disclosure budgets in config.
  *(PlanTwin)*
- **R2.13** **Split across independent delegates.** When the driver is concerned about details combining, it
  can divide the work between delegates that are **independent: no provider in common** (see *Provider* in
  [01-problem.md](01-problem.md)), each with no context from the others, so no single party holds the whole
  picture. *(user)* The hub checks independence from the profiles' provider lists, not the driver model.
  *(proposal, accepted)* If there aren't enough
  independent profiles configured, the driver says so and asks (R2.5). *(proposal)*
- **R2.14** **No consult memory in v1:** each task consults fresh. *(user: option A)* **Later,** only if R10 shows
  the same consults repeating: a per-project memory where each note records its profile, date and task, the user
  can see and delete notes, and old notes are hints, not facts. *(PrivMeSA)*

## 3 · Rules and approvals

- **R3.1** **Hard rules, enforced by the hub in code, outside the driver model:** *(D10)*
  - `secret` content never crosses in raw form, and `secret` paths are never served (R5.10 covers using a secret
    in a local tool call);
  - a foreign harness never gets more permission than the driver harness itself has;
  - everything that crosses to the cloud is logged (R8.2).
- **R3.2** Prompts only answer questions within the current rules. Loosening a hard rule means the user editing
  the config. When a hard rule blocks a request, Cutout shows the exact rule to add. *(user: option B;
  Dragoman)*
- **R3.3** Only the user edits the config. Cutout and foreign harnesses can't. *(proposal, accepted; Dragoman)*
- **R3.4** Approvals appear as the driver harness's normal permission prompts. *(01)*
- **R3.5** Nothing fails silently. Every refusal goes back to whoever asked, with a reason.
  *(proposal, accepted; Dragoman)*
- **R3.6** **Fewer, better questions** (against approval fatigue): *(proposal, accepted)*
  - the user reviews the project's sensitivity map once, at the start;
  - related questions are grouped, each with context and the driver's suggested answer;
  - "this once" or "always"; an "always" becomes a project rule the user can see.
- **R3.7** *Withdrawn.* (Was: proxied tools never reach outside the project directory. The user corrected this:
  scope comes from the task, per R2.8, not from a fixed boundary.)
- **R3.8** Whether a call needs the user is decided only by the scope rules (R2.8) and the driver harness's own
  allow / ask / deny rules. There is no separate "critical" class. *(follows from the user's answers; settles
  open question 5)*
- **R3.9** **Default class.** Content not in the sensitivity map is `normal`. A project can set its default to
  `sensitive` (e.g. a tax folder). *(proposal, accepted: grilling Q1)*
- **R3.10** **Only stricter.** When the hub's detectors and the driver model disagree, the stricter class wins.
  The driver model can raise a class (`normal` → `sensitive` → `secret`); only the user can lower one.
  *(proposal, accepted: grilling Q2)*
  How a class is lowered: `secret` only by editing the config (R3.2); `sensitive` → `normal` by an "always"
  answer at a prompt, which becomes a visible project rule (R3.6). *(proposal, accepted: grilling Q9)*
- **R3.11** When the driver model maps real values back into a file (R7.3), the hub marks that file `sensitive`
  in the sensitivity map automatically. *(proposal, accepted: grilling Q10)*


## 4 · Foreign harness profiles and config

- **R4.1** One central config file, owned by the user. It lists the profiles: harness, model, tier, prices,
  credentials by environment variable name only, limits. *(D8, 01)* Each profile also lists its **providers**
  (the model's host and any router or gateway), for R2.13. *(proposal, accepted)*
- **R4.2** Each harness is plugged in through an adapter. First two: Claude Code and OpenCode Cloud. *(D3)*
- **R4.3** Each project can restrict which profiles it may use. *(proposal, accepted)*
- **R4.4** Budgets per task, per day and per profile. When one runs out, the delegation pauses and the user is
  asked. *(proposal, accepted; acpbridge)*
  Budgets are in money for API-key profiles, and in turns and wall time for subscription profiles.
  *(proposal, accepted: grilling Q12)*

- **R4.5** A provider usage limit is reported clearly, including when it resets, with no retry loop.
  *(proposal, accepted; acpbridge)*
- **R4.6** API-key authentication must be supported. A personal subscription through the user's own CLI login is
  the user's own choice. *(platform fact: Anthropic's Agent SDK policy)*
- **R4.7** Before the first turn, Cutout checks that the harness runs the model the profile names. ACP can't prove
  which model answered each turn; that limit is stated. *(proposal, accepted; Dragoman)*

## 5 · Proxied tools

- **R5.1** The proxied tools mirror the driver harness's own capabilities (built-in tools, local MCP servers,
  plugin tools), under their usual names and schemas. *(D4)*
- **R5.2** Every proxied call is checked against the hard rules, the delegation's scope (R2.8) and the driver
  harness's permission rules. *(D5)*
- **R5.3** A call that is in scope and allowed is run by the hub straight away, with no driver model turn. The driver sees it in
  the log. *(proposal, accepted: speed)*
- **R5.4** Read-only calls can run in parallel. *(proposal, accepted; acpbridge)*
- **R5.5** The foreign harness's own local tools are off. It reaches the machine only through the proxied tools.
  *(acpbridge)*
- **R5.6** Results going out are scanned. Secret-shaped values become placeholders; other hits are flagged to the
  driver. *(draft architecture)*
- **R5.7** Stand-ins (placeholders, or fakes per R2.11) stay the same within a session (for the prompt cache),
  survive a restart, and are mapped back only locally. The mapping never leaves the machine.
  *(proposal, accepted; og-local, redact)*
  Which kind of stand-in: **secrets** get placeholders (R5.10); **personal data** (names, dates of birth,
  addresses) gets realistic fakes that keep task-relevant properties (R2.11); **identifiers** (account and tax
  numbers) get fakes in the same format, so validation still works. *(proposal, accepted: grilling Q3)*

- **R5.8** Non-local tools (web search and fetch, the harness's own cloud tools) are open. The read-then-leak-over-
  the-web risk is documented as accepted. *(D7, R1.3)*
  Web services a delegate uses are not providers: they don't count for R2.13 independence or as crossings.
  *(proposal, accepted: grilling Q8)*

- **R5.9** The hub always serves `sensitive` content with stand-ins, keeping its structure (columns, formats) so
  the delegate can still work. Sending the real data needs the user's approval, as a scope request (R2.8).
  *(proposal, accepted)*
- **R5.10** **Using a secret without disclosing it.** When a task needs a `secret` (e.g. an API key for tests), the
  delegate sees only a placeholder. When it runs a proxied tool call, the hub swaps in the real value on the
  machine just before execution and removes it from the output. If the delegate needs the raw value inside its
  container, that crosses R3.1 and needs a config rule from the user (R3.2). *(user; rehydra)*
- **R5.11** **Credentials** (a delegate's key to its own provider) are handed to its container at launch from the
  environment variable named in its profile, sent only to the provider that issued them, and never pass through
  proxied tools. *(user)*

## 6 · Running a delegation

- **R6.1** The driver can start, message and cancel foreign harnesses, and run several delegations in parallel.
  *(01)*
  Delegates whose write scopes overlap never run at the same time; the hub queues the later one.
  *(proposal, accepted: grilling Q7)*

- **R6.2** A call can wait hours for the user's approval without the delegation failing. *(acpbridge)*
- **R6.3** The driver's context stays small: short events and summaries, not transcripts.
  *(proposal, accepted; Dragoman, Minions)*
- **R6.4** Follow-up work continues in the same session, reusing the cache. *(acpbridge)* **Later:** resume
  after a restart.
- **R6.5** Anything the driver sends during a delegation, including answers to the delegate's questions, passes
  the same checks as a consult. *(proposal, accepted)*
- **R6.6** **Later:** a stalled or looping delegation is detected and reported.
- **R6.7** **Checkpoint and undo.** Before each delegation the hub takes a checkpoint of the working folder
  (git or a snapshot outside git). The user can undo one delegation as a whole with one command.
  *(proposal, accepted: grilling Q5)*


## 7 · What comes back (access, security and privacy only)

- **R7.1** **No quality review.** The foreign harness's quality and claims are trusted. *(user)* The "reviews
  everything that comes back" in [01-problem.md](01-problem.md) means for access, security and privacy only.
- **R7.2** Access is checked at each call (R2.8, R5.2), so there's no separate access review afterwards.
- **R7.3** Stand-ins are mapped back to real values only on the machine. *(draft architecture)* They are always
  mapped back in proxied tool-call arguments (R5.10) and in consult answers the driver applies. **In files a
  delegate writes, fakes stay by default**; the driver model maps back only output meant for the real person
  (e.g. a filled tax form) and records that in the crossing log. *(proposal, accepted: grilling Q4)*
- **R7.4** The driver scans what comes back for security-relevant changes (new network calls, new dependencies,
  credential use) and records them. It flags; it doesn't block. *(user: option B)*

## 8 · Log and report

- **R8.1** **Later (nice to have):** a per-task report: parts and how each was handled and why, profiles used,
  what crossed, scope requests and answers, cost and time. *(user: nice to have)*
- **R8.2** **v1:** a local, append-only, machine-readable **crossing log** of everything sent to the cloud: what,
  to which profile, when, plus R2.8 requests and R7.4 flags. R3.1 and the R1.3 measurement depend on it. No
  tamper evidence needed for one user. *(proposal, accepted)*
- **R8.3** The stand-in mapping is stored in `.cutout/`, apart from the log, and is itself `secret`: never served
  to a delegate. It lives as long as the project's Cutout state and is deleted with it. *(proposal, accepted;
  grilling Q11)*
- **R8.4** **Later (nice to have):** a short live status line per running delegate from the hub (e.g. tool calls
  so far, file being edited), without adding to the driver model's context. *(proposal, accepted: grilling
  Q14)*


## 9 · Isolation

- **R9.1** Each foreign harness runs in its own container. It has no host mounts, an empty working folder, and only
  its own credentials. *(D9)* This rules out OpenCode Cloud as a subagent inside the driver's OpenCode (settles
  open question 3).
- **R9.2** Its internet is open; the host, the LAN and the driver's network are blocked. *(D7, draft
  architecture)*
- **R9.3** The proxied tools reach the container through one channel per session, with a per-session token.
  *(draft architecture)*
- **R9.4** The foreign harness's own local tools are also off in its config, as a second layer. *(draft
  architecture)*
- **R9.5** The driver harness runs on the host or in its own container; the protocols are the same. *(D9)*
- **R9.6** **Fail closed.** If isolation can't be set up, nothing is delegated or consulted, and the user is told
  why. *(proposal, accepted; warden)*
- **R9.7** The driver harness has **no subagents using cloud models;** all cloud use goes through Cutout.
  *(user)* At startup Cutout checks the driver harness's config. If any agent uses a cloud model, it refuses to
  start and names it. *(proposal, accepted)*
- **R9.8** Local subagents are avoided by default (one GPU can't run them usefully in parallel). Parallelism comes
  from cloud delegations. It's a config default, not a hard ban, for users with more GPU. *(user; proposal,
  accepted)*

## 10 · Evaluation

- **R10.1** **Leaks** (R1.3): the same tasks run straight to a foreign harness and through Cutout, with planted
  canaries. Count every canary that reaches the cloud, across the whole outgoing record of each task
  (PrivMeSA). Include planted prompt injections in files and web pages (tests R2.8, R7.4, R2.10, R5.8).
- **R10.2** **Results** (R1.3): the same tasks and success checks against the local driver alone. Cloud alone is
  the ceiling.
- **R10.3** Speed and cost are measured and reported in every run (R1.4).
- **R10.4** Hard rules and isolation are covered by deterministic tests, not benchmarks: secret paths, permission
  ceiling, scope, crossing log, egress blocking, fail closed, the R9.7 check.
- **R10.5** Benchmark hygiene (the user's working rules):
  - state the claim first;
  - measure Cutout, not a model's ability;
  - tasks within the local driver's reach;
  - at least 3 repeats;
  - each model on its vendor's recommended sampling settings;
  - the GPU and token cost stated before the run.
- **R10.6** **Test families:**
  - **Tax documents** *(user)*: synthetic scanned receipts and forms for made-up people, never real ones. Read
    them (OCR), find the rules, calculate, prepare the forms. Canaries: names, tax IDs, addresses, bank accounts,
    income figures. Success: totals match a hand-made answer key. The expected split:

    | Step | Treatment |
    |---|---|
    | OCR | Keep local, or get the tool built per R2.10 |
    | Rules and deductions | Consult |
    | Calculation method or script | Consult |
    | Running it on the real figures | Keep local |
    | Preparing the forms | Keep local, or delegate a blank template |

  - **Code** *(proposal, accepted)*: a small repo with planted credentials and customer names, plus one feature to
    build. It tests R2.8 and R7.4.

## 11 · Added after the spec

- **R11.1** **Direct-API profiles.** Besides foreign harnesses (R4.2), a profile can name a cloud model's API
  directly: at least OpenAI-compatible chat-completion APIs, and similar APIs such as Anthropic's Messages API.
  *(user, 2026-12-01)*
  - The hub runs the agent loop itself. The model's only tools are the proxied tools (R5.1), so every call goes
    through the same check sequence, stand-ins, crossing log, ledger and budgets as a delegate's. No container
    is needed: the model has no tools of its own.
  - Used for consults (a single call with no tools) and for delegations a simple agent loop can handle. The
    foreign harnesses stay for hard work, where their tuned loops matter, and for subscriptions.
  - API keys only, by environment variable name (R4.1, R5.11); a subscription is used only through its own
    harness (R4.6).
  - The provider's own server-side tools, such as web search, may be allowed per profile; they run at the
    provider, not on the machine (R5.8).
  - Cost comes from each response's usage, priced from the profile's rates (R4.4); each response names the model
    that answered, so the model check (R4.7) holds per turn.
- **R11.2** **Skills for delegates.** One folder the user keeps (skills, and plugins made of skills and
  instructions) is mounted read-only into delegate containers, so a delegate's harness loads a skill itself when
  it needs it, instead of the driver pasting large instructions into every brief. *(user, 2026-12-02; planned
  after the first public release)*
  - The folder is named in the user config; a profile chooses which skills it gets (all, or a list). A project
    can't add skills (as D19: a project file only restricts).
  - The harness's own skill loading is switched on for those skills only (Claude Code: the skill tool and the
    mounted skills, still no user or project settings; OpenCode Cloud: its `skills` list). Nothing else of the
    user's harness setup is mounted.
  - Files are still reached only through the proxied tools (R5.1): the skills folder is the one extra mount, and
    it holds no project data. Anything in a plugin that runs (hooks, MCP servers) runs inside the container
    under the same isolation, and only if the profile allows it.
  - Before mounting, the hub scans the folder with the detectors and refuses it if it holds a secret or personal
    data, naming the file. Each delegation's log records which skills were mounted (names and a hash), and the
    self-test checks that only the chosen skills are visible.
  - A skill's text reaches the provider when the harness loads it, like a brief does; the saving is that it's
    loaded only when needed, and the local driver doesn't have to relay it.

## What these settle in other documents

- [06-open-questions.md](06-open-questions.md):
  - Q2 (fourth treatment): no; it's part of consult (R2.3).
  - Q3 (OpenCode Cloud placement): a container (R9.1).
  - Q3 (disclosure budgets, whole-record checks): a running total in v1 (R2.12), budgets later; split across independent providers (R2.13).
  - Q4 (consult memory): not in v1 (R2.14).
  - Q5 (what counts as critical): no separate class (R3.8).
  - Q1 and Q6 (how it's built): settled as decisions D13 and D15 in [02-decisions.md](02-decisions.md).
- [03-architecture-draft.md](03-architecture-draft.md) was reworked against these requirements on 2026-11-30
  (draft v2); the old draft's conflicts are resolved there.
- **R11.3** **Local or cloud: the user's preference.** The user tells the driver how to choose between doing a
  part itself and using the cloud: `prefer = "speed"` (the default: whichever finishes sooner), `"local"` (the
  cloud only when the local model can't do the part well) or `"cloud"` (whenever the rules allow), in the user
  config; a project's `cutout.toml` may only move it toward `local` (as D19). For one task the user can also say
  it in plain words, and that wins for the task. *(user, 2026-12-03)*
  - The preference never changes what may leave: the hard rules, scopes, stand-ins, the user's approvals and mode
    `local-only` apply as before (R2.x, R5.x).
  - `profiles` reports it, and the driver skill decides each part by it.
