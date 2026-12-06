# Using Cutout

From nothing to your first delegation, then everyday use, then two walkthroughs: a folder of tax documents and
a coding project. [How it works](how-it-works.md) explains the parts in more depth; [SECURITY.md](../SECURITY.md)
says what is protected and what isn't.

A few words used throughout:

- **the driver**: OpenCode on a local model, the one program you talk to;
- **a delegate**: a cloud agent doing one part of the task, in a container;
- **a harness**: the agent program around a model (Claude Code, OpenCode);
- **a profile**: one route to the cloud in your config (a harness, a model, a credential);
- **a scope**: what one delegated part may touch (the files it may write and read, the commands and tools it
  may run);
- **a stand-in**: an invented value of the same shape that crosses in place of a real one.

## What you need

- **Linux**, with **Docker** and **bubblewrap** (`bwrap`). Bubblewrap needs unprivileged user namespaces. On
  Ubuntu 24.04 and later, AppArmor restricts them by default; `cutout doctor` tells you if it can't run.
- **Python 3.11** or later, and `uv` or `pipx` to install Cutout.
- **OpenCode** (tested with 2.4.2).
- **A local model server** with an OpenAI-compatible API, such as llama.cpp's server, and a model that handles
  tool calls well. This model is the driver: it plans, writes the briefs and decides what may leave.
- **An account for a cloud agent**: a Claude subscription (a token from `claude setup-token`) for Claude Code,
  or an API key for OpenCode on a cloud model or for a model's API directly.

## Setup

### 1. Install

```sh
uv tool install cutout-ai          # or: pipx install cutout-ai
```

### 2. Name your local model in OpenCode

Cutout builds the driver's config from your everyday OpenCode config (`~/.config/opencode/opencode.json`), so
the local model server must be a provider there. Its key, if it has one, must be a reference, not the value:

```json
{
  "providers": {
    "local": {
      "name": "my llama.cpp server",
      "package": "@opencode/ai/providers/openai-compatible",
      "settings": { "baseURL": "http://127.0.0.1:8080/v1", "apiKey": "{env:LOCAL_MODEL_KEY}" },
      "models": { "coder": { "modelID": "the-model-id-your-server-reports" } }
    }
  },
  "model": "local/coder"
}
```

### 3. Write your config

Cutout reads one file you own, `~/.config/cutout/cutout.toml`. It never writes it, and no model or delegate can
read or change it. The smallest useful config names your local provider and one cloud profile:

```toml
[driver]
config_dir = "~/.config/cutout/driver"      # the driver's own OpenCode config: `cutout init` writes it
local_providers = ["local"]                 # the providers in your OpenCode config that run on this machine

[profiles.claude]                           # one route to the cloud
harness = "claude-code"
model = "claude-sonnet-5-5"
helper_model = "claude-haiku-5-5"           # the small model Claude Code uses for titles and web summaries
tier = "frontier"                           # your own label
providers = ["anthropic"]                   # every company the requests pass through
auth_env = "CLAUDE_CODE_OAUTH_TOKEN"        # the name of the variable that holds the credential
subscription = true                         # budgets count turns and time, not money
```

Put the credential in that variable in the shell you start Cutout from. Cutout passes it, by name, only to that
profile's container. Without `helper_model`, a turn where Claude Code uses its small model fails Cutout's check
that the delegate runs the model its profile names.

Two other kinds of profile:

```toml
[profiles.coder]                            # OpenCode on a cloud model, through a router
harness = "opencode"
model = "vendor/some-coder"
tier = "fast"
providers = ["openrouter", "vendor"]
base_url = "https://openrouter.ai/api/v1"
auth_env = "OPENROUTER_API_KEY"
price_in = 0.30                             # USD per million tokens, for budgets and the cost shown
price_out = 1.20

[profiles.api]                              # no harness: the hub drives the model's API itself
harness = "api"
api = "anthropic"                           # or "openai", with a base_url, for any compatible API
model = "claude-sonnet-5-5"
tier = "frontier"
providers = ["anthropic"]
auth_env = "ANTHROPIC_API_KEY"
price_in = 3
price_out = 15
```

A direct-API profile has the smallest footprint: no agent in a container, only the model behind the hub's own
tools. Its key must be an API key; a subscription only works through its own harness.

Optional sections, all with safe defaults:

```toml
[project]                    # defaults for every project; a project's own cutout.toml can only tighten them
mode = "ask"                 # local-only: nothing leaves; ask (default): you approve each delegation;
                             # auto: delegations within the rules start without asking
prefer = "speed"             # speed (default): delegate the work; local: do it locally, the cloud only for what
                             # the local model can't do well; cloud: delegate every part the rules allow
default_class = "normal"     # "sensitive" for folders where everything is private
profiles = ["claude"]        # the profiles projects may use (default: all)

[budgets.task]               # per task; also [budgets.day] and [budgets.profiles.<name>]
usd = 2.0                    # for priced profiles
turns = 200                  # for subscriptions
seconds = 3600

[rules]
secret = ["config/prod/**"]  # paths that never cross
sensitive = ["clients/**"]   # paths that cross only with stand-ins, after your approval
normal = ["docs/**"]         # paths you know are public: lowers what the detectors found

[delegates]
docker = ["docker"]          # how to run the docker CLI, e.g. ["sg", "docker", "-c"] if you're not in its group

[sandbox]
toolchains = ["/usr/lib/jvm"]  # extra folders commands may read in the sandbox (`cutout doctor` suggests them)
```

### 4. Write the driver's config

```sh
cutout init
```

It writes a separate OpenCode config for the driver in `config_dir`. Your everyday config is only read, and
your everyday setup stays as it was. From it, `init` copies only the providers you named as local. It refuses a
provider that isn't on this machine or your network, and one whose key is written out instead of referenced.
It adds the hub, the `cutout` agent whose role makes the model the driver, the skill that teaches it how to
delegate, and a small plugin.

It also checks for the spaCy model Cutout finds names with, and offers to download it (several hundred MB).
If you installed Cutout with `uv tool` or `pipx`, its environment may have no `pip` for the download: run
`uv tool install --reinstall cutout-ai --with pip` first, then `cutout init` again. If you decline, the map
step refuses until the model is installed, and says how.

Run `cutout init` again after you change the driver's model or your prompts.

### 5. Build the delegate images

```sh
cutout images build
```

It builds the container images for Claude Code and OpenCode. Each is tagged by its content, so it's rebuilt
only when it changes.

### 6. Check the setup

```sh
cutout doctor        # the config, the driver config, your prompts, OpenCode, Docker, the images, bwrap
cutout selftest      # real containers: your machine and network are out of reach, the internet works,
                     # each harness's own tools are off (a few cents at most)
```

`doctor` names each problem and how to fix it.

### 7. Start

```sh
cd my-project
cutout
```

This is OpenCode, on the driver's config, with the hub running. Ask for what you want in your own words. Say
so when your details must stay on this machine; you don't need to say how to split the work.

## Everyday use

### The sensitivity map

The first task in a project starts with the map step (`assess`): the hub classifies every file.

- `secret`: never crosses. `.env*` files, keys, credentials files, your `[rules] secret`, and Cutout's own
  files.
- `sensitive`: crosses only with stand-ins in place of the real values, and a delegate reads it only after you
  approve that read. Any file where a detector found a name, an email, a phone number, an IBAN, a card number,
  a US social security number or a secret value.
- `normal`: the rest.

The driver shows you a short summary to approve. It may raise a file's class, never lower it. To make a
`sensitive` file `normal`, ask the driver; the hub then asks you, and only your "always" to that request
lowers it. To lower a `secret`, edit your config.

### Approvals

The hub needs your answer for the map, for a delegation in mode `ask`, for a delegate's request outside its
scope, and for a file to restore. Each time, OpenCode asks you about a `cutout_approve` call. The request's text
is in the call's arguments, written by the hub, not by the model.

Answer **once**: only that answer counts. OpenCode's "always" button approves nothing. When you want "always
for this task", tell the driver, and the hub records it as a rule you can see. Rejecting leaves the request
waiting, so you can talk it over with the driver first.

### What crossed

Every send is in `.cutout/log/crossings.jsonl` in the project: what crossed, to which profile and companies,
when, under which driver model, and every request, answer and flag. At the end of a task the driver tells you
what crossed and what it cost.

### Undo

Each delegation starts from a checkpoint of what it may write. In a session, ask the driver to undo a
delegation. Outside one:

```sh
cutout undo              # the project's finished delegations
cutout undo d3           # put back what d3 changed (refused if you changed those files since; --force)
```

### More

- **Switching the driver model.** Change it in OpenCode, or in the driver's config and run `cutout init` again.
  Scopes, stand-ins, waiting requests and running delegates carry on.
- **Your own prompts.** Every text a model reads is a file you can change, per model:
  [the prompts README](../src/cutout/prompts/README.md). `cutout prompts try` runs two small built-in tasks
  with the shipped prompts and with yours, and compares them in one table.
- **A project's own rules.** A `cutout.toml` at a project's root can only tighten your config: a stricter
  mode, fewer profiles, more `secret` or `sensitive` rules, a `sensitive` default class, a preference closer to
  local. It can't add a route to the cloud or loosen anything, because it may come with a cloned repo.

## Walkthrough: a folder of tax documents

Your payslips, receipts and bank statements are in `~/taxes-2026`, and you want this year's return filled in.

1. **Mark the whole folder private.** Add `~/taxes-2026/cutout.toml`:

   ```toml
   [project]
   default_class = "sensitive"
   ```

   Every file is now `sensitive`, even where no detector fires.

2. **Start and ask.**

   ```sh
   cd ~/taxes-2026 && cutout
   ```

   > Fill in my 2026 return in `return/return-2026.json` from these documents, following the guide in
   > `guide/`. Keep my details on this machine.

3. **Review the map.** The driver assesses the folder and asks you to approve the summary: here, everything
   `sensitive`, with what each detector found.

4. **The method comes from the cloud, the data stays here.** The return needs your real figures, which
   stand-ins would change. So the driver describes the data by its shape (the fields, their types and ranges,
   never the values) and asks a cloud model for a script that computes the return from files of that shape.
   You approve the consult; its text shows exactly what crosses. Any name or amount the hub knows is replaced
   on the way out, even if the driver slipped one in.

5. **The script runs here.** The driver asks to run the script with `run_offline`: in a sandbox on your
   machine, with no network, reading the real files. You approve it, and the return is written with the real
   figures.

6. **Check.** The driver tells you what it did, what crossed (a question and a description of the data, with
   stand-ins) and what it cost. The crossing log has every word that left.

If the driver needs to send a document's content (to have a letter drafted, say), the delegate sees stand-ins
of the same shape: an invented name with the same number of words, an amount in the same range and layout.
When its output is meant for you, the driver asks to `restore` it: the real values go back in, on this machine,
and the file is marked `sensitive`.

## Walkthrough: a coding project

A client's billing service has customer data in `data/`, a payment provider's key in `.env`, and you want a new
discount-codes module.

1. **Start and ask.**

   ```sh
   cd ~/work/studio && cutout
   ```

   > Add discount codes to the billing package: codes in `config/discounts.toml`, a new
   > `src/studio/discounts.py` with tests, and the invoice applying them.

2. **Review the map.** `.env` is `secret`; `config/payments.toml` (a key in it) and `data/members.json` (names,
   emails, phone numbers) are `sensitive`; the code is `normal`. You approve it.

3. **The delegation.** The driver works out the part's scope and asks you to approve the delegation. The
   request, written by the hub, names the profile and the companies it sends to. It lists what the delegate may
   write (`src/studio/discounts.py`, `tests/test_discounts.py`) and read (the billing modules it builds on),
   and shows the brief exactly as it will cross, with stand-ins in place.

4. **The delegate works in its scope.** Claude Code runs in a container and reaches your project only through
   the hub's tools. It reads and writes within its scope freely. Anything else comes to you as a request:
   reading `data/members.json` (you see the start of what would cross, with stand-ins), running a command
   outside the scope, or writing another file. You answer once or always for the task, or the driver turns it
   down for you.

5. **The return.** When the delegate is done, the hub scans what it changed: new network calls, new
   dependencies, use of credentials, and real values that appeared in files. Flags come to you with the
   driver's summary. The driver runs the tests and tells you the result.

6. **Undo if needed.** Ask the driver to undo the delegation: everything it wrote goes back to its checkpoint.

If a test needs the payment key, the delegate writes a placeholder such as `CUTOUT_SECRET_1`; the hub swaps in
the real value only when the command runs on your machine, in the sandbox. The key itself never crosses.

## When something goes wrong

- **The hub refuses to start**: a problem in a `cutout.toml`, a prompt file it can't use, or a cloud model in
  the driver's config. The message names the file and the line, or the model.
- **Nothing is delegated, and the reason is isolation**: Docker or the egress proxy isn't available, so Cutout
  fails closed. Run `cutout doctor`, then `cutout selftest`.
- **A provider's usage limit**: the delegation stops and reports when the limit resets; it doesn't retry in a
  loop.
- **The driver struggles**: switch to a stronger local model in OpenCode; the task carries on.
