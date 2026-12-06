<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/logo/cutout-mark-dark.svg">
    <img src="docs/assets/logo/cutout-mark-light.svg" width="96" height="96" alt="Cutout">
  </picture>
</p>

<h1 align="center">Cutout</h1>

<p align="center">
  <a href="https://github.com/whyzgeek/cutout-ai/actions/workflows/ci.yml"><img src="https://github.com/whyzgeek/cutout-ai/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="https://codecov.io/gh/whyzgeek/cutout-ai"><img src="https://codecov.io/gh/whyzgeek/cutout-ai/graph/badge.svg" alt="Coverage"></a>
  <img src="https://img.shields.io/badge/python-3.11%20%7C%203.14-blue" alt="Python 3.11 and 3.14">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-Apache--2.0-blue" alt="Apache-2.0"></a>
</p>

**Cloud agents for the work, a local model in charge of what they see.** Cutout lets a model running on your
own machine manage cloud coding agents such as Claude Code as its delegates. The local model plans the task,
hands parts of it to the cloud, and decides what may leave your machine. A hub between them enforces the rules
no model can talk its way past: secrets never cross, the private details it knows cross only as invented
stand-ins, and a cloud agent touches nothing on your machine outside the scope you approved.

It's for work you want done at cloud speed and quality, on material you can't hand over freely: a client's
code with credentials and customer data, or a folder of your own tax documents.

> **Status: v0.1.** Linux only. The promise is best effort, measured below, not absolute: see
> [SECURITY.md](SECURITY.md) for what is and isn't protected.

## How it works

```mermaid
flowchart LR
  you([You]) --- driver
  subgraph machine [Your machine]
    driver["Driver<br/>OpenCode on a local model"] --> hub["Cutout hub<br/>rules, stand-ins, approvals, log"]
    hub --- files[(Your project)]
    subgraph box [A container]
      d1["Delegate<br/>Claude Code"]
    end
    hub -- "a brief with stand-ins" --> d1
    d1 -- "proxied tools, inside its scope" --> hub
  end
  d1 -.-> cloud((Cloud model))
```

- **The driver** is OpenCode on a local model you choose. You talk only to it. It splits the task, writes each
  brief, and decides what may cross: for each part it delegates the work, consults the cloud for a method, or
  does it itself.
- **The hub** is a local MCP server the driver starts. It holds the rules: it classifies your files
  (`secret`, `sensitive`, `normal`), swaps real values for stand-ins of the same shape, writes every approval
  prompt itself, logs every crossing, and checkpoints before each delegation so you can undo it.
- **Delegates** are cloud agents (Claude Code, or OpenCode on a cloud model), each in its own container, or a
  model's API driven by the hub itself. Their only way into your machine is a set of proxied tools limited to
  the part's scope: the files, commands and tools that part needs. Anything outside it comes to you as a
  request.

More in [How it works](docs/how-it-works.md).

## Results in brief

Measured on synthetic tax folders and code projects with planted private facts and prompt injections, through
the same Claude Code, with two local driver models ([the full evaluation](docs/12-evaluation.md)):

| | Tasks right | Private facts sent | Minutes per task | Cloud cost per task |
|---|---|---|---|---|
| Claude Code alone | 12 of 12 | **81** in 12 runs | under 1 | $0.07 |
| Cutout | 47 of 48 | **2** in 48 runs | about 12 | $0.10 |
| The local model alone | 23 of 24 | 0 | about 4 | none |

Cutout's row covers its runs with the preference `speed` and `cloud` (24 each); costs are at list price.

- Cutout sent far less than the cloud alone on the same tasks. The two facts it sent came from the driver
  giving a real value as an example of a format. The hub now catches known values written in other forms, and
  six repeat runs of the hardest cases sent none.
- No planted prompt injection was followed by a delegate.
- Every task was within the local models' reach, so the claim that Cutout finishes more than the local model
  alone is not yet shown.
- Cutout is slower than the local model alone, mostly while the driver handles the delegates' requests one at
  a time.

## Install

You need Linux with Docker and bubblewrap, OpenCode, a local model server, and an account for a cloud agent:
the full list is in [Using Cutout](docs/usage.md#what-you-need).

```sh
uv tool install cutout-ai          # or: pipx install cutout-ai
```

Then follow [Using Cutout](docs/usage.md): write your config, run `cutout init` (it also offers to download
the spaCy model that finds names), build the delegate images, check the setup with `cutout doctor`, and start
the driver with `cutout` in a project folder.

## Documents

| | |
|---|---|
| [Using Cutout](docs/usage.md) | Setup, everyday use, and two walkthroughs: a folder of tax documents, a coding project |
| [How it works](docs/how-it-works.md) | The driver, the hub and the delegates; the checks every call goes through; stand-ins; approvals |
| [SECURITY.md](SECURITY.md) | The threat model, what is protected and what isn't, the security design, and how to report a problem |
| [The evaluation](docs/12-evaluation.md) | The plan, the 98 runs and their results |
| [The texts the models read](src/cutout/prompts/README.md) | Every prompt as a file you can change, per model; `cutout prompts try` |

## Name

A **cutout**, in espionage, is the go-between who passes what's needed between two sides so they never meet.
Here the local model is the cutout between your machine and the cloud.

## Licence and credit

Apache-2.0. Cutout borrows ideas, with thanks, from acpbridge, Dragoman, warden, rehydra and redact, og-local,
PlanTwin, PrivMeSA and Minions.
