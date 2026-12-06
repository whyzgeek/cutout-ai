# How Cutout works

Three parts: the **driver** you talk to, the **hub** that holds the rules, and the **delegates** that do the
work in the cloud. The driver judges; the hub enforces. A small local model can be talked into a mistake, so
nothing that must hold depends on the driver getting it right.

## The driver

OpenCode on a local model, started with `cutout`, on a config of its own that holds only local providers. The
hub refuses to work if that config names any cloud model, so every route to the cloud goes through Cutout.

Its role (a system prompt in place of OpenCode's default one) makes it the one who directs, not the one who
does the work. For each part of a task it:

- **delegates** it: a cloud agent does the work, on your files, within a scope (what that part may touch);
- **consults**: it asks a cloud model a question (a method, a plan, a script) with the real data left out;
- **does it itself**, when the step is quicker than a brief, or when the project's preference is `local`.

A part that needs your real data as it is (your real income, say) is the exception: the driver gets a script
for data of that shape from the cloud, then runs it here on the real data, in a sandbox with no network
(`run_offline`). The data stays; the logic comes from the cloud.

The driver talks to the hub through a few coarse tools (`assess`, `delegate`, `consult`, `wait`, `approve`,
`run_offline`, `restore`, `undo` and a few more). One `wait` returns the events of every running delegate at
once, so a slow local model settles many requests in one turn.

## The hub

A Python program the driver starts as a local MCP (Model Context Protocol) server. It reads your config and never writes it, and it is
the only path between the delegates and your machine.

### The sensitivity map

Before any work, the hub classifies every file in the project:

- **detectors**: detect-secrets for keys and tokens; Presidio with a spaCy model for names, emails, phone
  numbers, IBANs, card numbers and US social security numbers;
- **rules**: built-in secret paths (`.env*`, keys, credentials files), your `[rules]`, and the project's
  default class;
- **the driver's judgement**: it may raise a file's class, never lower it;
- **your review**: you approve the summary before work starts, and only you can lower a class.

The stricter class always wins. Every value the detectors find goes into a mapping store at once, so it is
replaced wherever it shows up later, in a brief too.

### Stand-ins

A `sensitive` value crosses only as a stand-in of the same shape, so the cloud's work still fits the real data:

| Real value | Stand-in keeps |
|---|---|
| a name | its number of words (and capitals, when written in capitals) |
| an email | its top-level domain |
| a phone number | its country code and layout |
| an IBAN | its country, length and a valid checksum |
| a card number | its first digit and a valid check digit |
| an amount | its layout and range |
| a secret | nothing: a placeholder, `CUTOUT_SECRET_<n>` |

Each real value gets one stand-in per project, stable across restarts, so delegates stay consistent and the
provider's cache keeps working. The hub also catches a known value written another way: an amount without its
thousands separators, part of a name, a surname in capitals. The mapping store is itself `secret` and lives
only in the project's `.cutout/` folder.

Stand-ins are mapped back where the work happens on your machine: in the arguments, paths and commands of the
calls the hub runs here (so a test can use a real key through its placeholder), and in a consult's answer. They stay in what a delegate writes into files,
so real data doesn't land in test fixtures. When a file is meant for you with the real values in it (a letter,
a filled form), the driver asks to `restore` it; the file is then marked `sensitive`.

### The check every call goes through

Every proxied call from a delegate, and every brief or consult from the driver, passes the same checks:

1. **What does it touch?** The paths, the command, the tool and its arguments.
2. **Hard rules.** `secret` paths, the config and Cutout's own state are refused outright, with the rule you'd
   have to add to your config.
3. **Your harness's rules.** What your driver's OpenCode config denies is refused; what it marks "ask" becomes
   an approval request.
4. **Scope.** Outside the part's scope, the call becomes a request to you.
5. **Run it.** File tools in the hub; commands and cloud-built tools in a `bwrap` sandbox that shows only the
   scope, with no network unless the scope has it, and a scrubbed environment.
6. **What goes back out.** Secrets become placeholders, and known private values become stand-ins. Detector
   hits in a file you lowered to `normal` are flagged rather than replaced. The quote check refuses a passage
   copied from a `sensitive` or `secret` file (six words in a row, or a whole line of four words or more),
   naming the file and line. The crossing is logged.

A call that passes with no request needs no turn from the driver model.

### Requests and approvals

Each request's text is written by the hub: what was asked, the delegate's reason, what would cross to which
companies, and the driver's view. The driver passes that text to `approve`, and OpenCode asks you. The hub
checks the text it gets back against its own, and only whitespace may differ, so a tricked driver can't
describe something else.

Only your **once** to OpenCode's prompt for that exact call counts. A thin OpenCode plugin reports your answer
to the hub, and makes OpenCode ask every time, whatever was saved before. One approval waits at a time.
Requests that would break a hard rule can't be approved at all; the prompt shows the config rule you'd need
instead.

### After a delegation

- **The return scan.** The hub diffs what the delegate wrote and flags new network calls, new dependencies,
  use of credentials, and real values that appeared in files.
- **Undo.** Before each delegation the hub checkpoints its write scope (a private git ref in a git repo, a copy
  otherwise); `cutout undo` puts it back. Two delegations whose write scopes overlap never run at once, so each
  undoes cleanly.
- **The ledger.** For each task the hub keeps what has crossed: the kinds of values, their stand-ins, and the
  companies. Before each send the driver can check it (`disclosed`), so harmless pieces don't add up to a
  person.
- **Budgets.** Per task, per day and per profile, in money for API keys and in turns and time for
  subscriptions. A budget hit pauses the delegation and asks you.

## The delegates

Each delegate is a cloud agent in its own container:

- **No access to your machine**: no host folders, and a network that reaches the internet only through the
  hub's proxy, which refuses your host, your local network and loopback addresses (it resolves names itself).
- **Its own tools turned off twice**: in its config and by the container. Its only tools into your machine
  are the hub's proxied tools (read, write, bash, and your driver's own MCP and plugin tools), limited
  to its scope.
- **Its credential**, handed to its container at launch by variable name, never written into a file or a log.
  The delegate holds it while it runs (see [SECURITY.md](../SECURITY.md)).
- **A preamble** before the brief tells it its scope, so it plans within it.
- **Web tools stay on.** Delegates may search and fetch the web; see [SECURITY.md](../SECURITY.md) for what that
  means.

The hub talks to each harness over ACP (the Agent Client Protocol), as its client: Claude Code through `claude-agent-acp`, OpenCode through
`opencode acp`, or any ACP agent through a `command` profile. A direct-API profile has no harness: the hub runs
the model's API itself, with only its own tools. Follow-ups continue the same session, so the provider's cache
is reused. When Docker or the egress proxy can't be set up, nothing is delegated or consulted, and the reason is
shown: Cutout fails closed.

## The texts the models read

Every text a model reads (the driver's role and skill, the hub's instructions and tool descriptions, the
delegate's preamble and tool descriptions) is a file in
[src/cutout/prompts/](../src/cutout/prompts/README.md). You can replace any of them for every model or for one
model, and compare your versions against the shipped ones with `cutout prompts try`.
