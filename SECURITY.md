# Security

Cutout's promise is **best effort, and measured**: less private data out than handing a task straight to a
cloud agent, with every crossing logged so you can see what left. It is not a guarantee that nothing private
ever leaves. This page says what it protects, what it doesn't, how it is built, and how to report a problem.

## The threat model

**What Cutout protects:** your files and your machine, from cloud models and the agents that run them.

**Who it protects them from:**

- **The cloud provider**, which sees everything a delegate is sent. Cutout limits what is sent.
- **A delegate that goes wrong**: a mistake, an over-eager agent, or one taken over by a prompt injection in a
  file or a web page. Cutout limits what it can reach and flags what it changes.
- **A local driver model that is tricked or careless.** The driver decides what to send, but the hub enforces
  the rules whatever it decides.

**What Cutout assumes:** your own machine, your account and the local model server are trustworthy; Docker and
the Linux kernel isolate containers as designed; you read the requests you approve.

## What is protected

- **Secrets never cross in raw form.** A file classed `secret` is never served to a delegate, and a secret
  value anywhere else becomes a placeholder. A command can still use a secret through its placeholder: the hub
  swaps in the real value only when the command runs on your machine, in the sandbox.
- **Known private details cross only as stand-ins.** A value the hub knows, because a detector found it, your
  rules mark it, or the driver raised its file, is replaced by an invented value of the same shape wherever it
  would cross: in a brief, a consult, a tool result or a command's output. That includes some other written
  forms: an amount without its separators, two or more words of a known name, its surname alone.
- **A delegate reads a `sensitive` file only after you approve it,** and the request shows the start of what
  would cross.
- **No passage of a private file crosses.** The quote check refuses a brief, consult, reply or tool result that
  copies six words in a row, or a whole line of four words or more, of a `sensitive` or `secret` file.
- **No access outside the scope.** A delegate reaches your machine only through the hub's proxied tools,
  limited to its scope: the files it may write and read, and the commands and tools it may run. Everything else
  is a request to you.
- **Nothing gets more permission than your driver harness has.** Your driver's OpenCode deny and ask rules
  apply to every proxied call.
- **Every crossing is logged**, locally, in `.cutout/log/crossings.jsonl` in the project.
- **What a delegate changed is checked.** The return scan flags new network calls, new dependencies, use of
  credentials, and real values that appeared in files.
- **Every delegation can be undone.**

## What isn't protected (the known limits)

- **Detectors miss things.** A name the personal-data detector doesn't recognise, in a file classed `normal`,
  crosses as it is. Dates of birth, addresses and place names aren't detected at all. Mark private folders with
  `default_class = "sensitive"` or `[rules] sensitive`, and review the map.
- **Facts restated in new words.** The quote check catches copied passages and the swaps catch known values. A
  private fact the driver restates in its own words ("a woman in her forties who moved in March") isn't caught.
  The driver's role teaches it to describe data by its shape, never by its values, and
  [the evaluation](docs/12-evaluation.md) measures how often that holds.
- **Some known values in other forms.** A first name alone, a four-digit number alone (too often a year), short
  words of a name ("de la"), and an IBAN written without its spaces aren't matched.
- **What a delegate reads, it can send over the web.** Delegates keep their web tools (search and fetch), and
  their container reaches the internet. A delegate taken over by an injection could put what it read into a web
  request. Cutout accepts this risk to keep delegates useful: what a delegate can read is limited to its scope
  and to stand-ins, and the return scan flags network calls it writes into your code.
- **A delegate holds its own credential.** Its container gets the credential its profile names, so a delegate
  taken over could send that credential, too, to any public address.
- **An interpreter within its scope.** A command can do anything its scope allows: the sandbox limits what it
  can reach, not what a program does inside that.
- **Which model answered.** Cutout checks that a harness reports the model its profile names, but ACP (the
  protocol the hub uses to talk to harnesses) can't prove which model really answered.
- **Linux only.** The command sandbox is bubblewrap; there is none for macOS or Windows yet.
- **Raw documents.** Images, PDFs and scans are never sent anywhere, because anonymising them is unreliable;
  the driver must work with their text locally.

## The security design

Each point is described in its place in [How it works](docs/how-it-works.md).

- **The hub enforces, outside every model.** The rules live in a separate program, not in a prompt or a plugin
  hook; the driver's judgement adds protection on top and can't remove any.
- **A driver config with local models only.** The hub refuses to work if the driver's OpenCode config names a
  cloud model, so the cloud is reached only through Cutout.
- **Hub-written approvals, and only "once" counts.** The hub writes each request and refuses an approval whose
  text differs from it beyond whitespace. A saved "always" in OpenCode approves nothing, and one approval waits
  at a time.
- **The plugin channel only OpenCode can use.** The thin plugin reports your answers to the hub over a local
  socket that accepts reports only from the OpenCode process that started the hub, checked by the kernel's peer
  credentials. Neither a delegate nor a command the driver runs can post an answer.
- **Containers with no way home.** No host folders; the harness's own tools off in its config and by the
  container; a network that reaches only the internet, through the hub's proxy, which refuses your host, your
  local network and loopback addresses and resolves names itself.
- **A sandbox that shows only the scope.** Proxied commands and cloud-built tools run in bubblewrap with
  everything outside the scope masked, a private home, a scrubbed environment, and no network unless the scope
  has it. A tool built in the cloud runs on private data only with no network, and stays in its project unless
  you share it after seeing its scan.
- **The config can't be loosened from inside.** No model or delegate can read or write your `cutout.toml`, and a
  project's own `cutout.toml`, which may come with a cloned repo, can only tighten it.
- **Checkpoints and undo.** Each delegation's write scope is checkpointed first; overlapping write scopes never
  run at once.
- **Direct-API profiles.** For the smallest footprint, a profile can skip the harness: the hub drives the
  model's API itself, and the model has only the hub's tools.
- **Credentials by name.** A credential is passed to its container by variable name at launch; nothing writes
  its value into a file or a log.
- **Fail closed.** If isolation can't be set up, or a config is wrong, nothing is delegated or consulted, and
  you see why.

## Reporting a problem

Please report a security problem privately, through GitHub's **Report a vulnerability** button on this
repository's Security tab, not in a public issue. Say what you found, how to reproduce it, and what it lets
someone do.
