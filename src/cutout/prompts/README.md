# The texts the models read

Every text Cutout gives a model is in this folder, so you can read it, and change it for a model. The code
only fills in the parts marked `{like_this}`. Error messages are the one exception: they are written where they
are raised.

| File | Who reads it | When |
|---|---|---|
| `driver-role.md` | the driver | the system prompt of the `cutout` agent, every turn (`cutout init` installs it) |
| `driver-skill.md` | the driver | when it loads the cutout skill (`cutout init` installs it) |
| `hub-instructions.md` | the driver | the hub's instructions, in its system prompt every turn |
| `preferences.md` | the driver | the meaning of the project's `prefer`, inside `hub-instructions.md` |
| `hub-tools.md` | the driver | the descriptions of the hub's tools (`cutout_*`) |
| `delegate-preamble.md` | each delegate | before its brief: what it may read and write |
| `delegate-tools.md` | each delegate | the descriptions of its tools (read, write, bash) |

## How a file is read

- `<!-- notes -->` are for people: models never see them.
- In a file of sections (`preferences.md`, `hub-tools.md`, `delegate-tools.md`), each `## name` section is
  one text. What comes before the first section is a note for people.
- `{name}`: filled in by the code. Each file's note says which ones it has. A file may leave one out; a name
  the code doesn't know is an error. Other braces, such as `{write: [paths]}`, are left as they are.

## Your own versions, and versions per model

Your own versions go in `~/.config/cutout/prompts/` (under `$XDG_CONFIG_HOME` if you set it). `cutout prompts
export` copies these files there to start from. For each text, Cutout uses the first one it finds:

1. the file in the folder that `models.toml` gives this model;
2. the file at the top of your prompts folder, for every model;
3. the file here.

In a file of sections, this goes section by section: your file needs only the sections you change.

`models.toml` maps model ids to folders. The first rule that matches wins, and `*` matches any characters:

```toml
[[model]]
match = "llamacpp/Qwen3*"
use = "qwen"
```

A model's id is what `cutout prompts` lists:

- for the driver, the `model` of the driver's OpenCode config (`provider/model`), or that model's `modelID`;
- for a delegate, its profile's `model`.

`cutout prompts which <model id>` shows which file each text comes from for that model. `cutout doctor` checks
your files.

When the changes take effect:

- The hub reads the files when it starts, so a change applies from the next session.
- The driver's role and skill are installed by `cutout init`: run it again after changing them, or after
  changing the driver's model.
- When you switch models inside OpenCode, the role and skill stay those of the configured model until the
  next `cutout init`: OpenCode gives no way to change them in the middle of a session.

## Try yours against the shipped ones

`cutout prompts try` runs two small built-in tasks, a code change and a personal tax return, each with the
shipped prompts and with yours, on your own driver model and cloud profile, and prints one table: whether the
driver delegated the work, the private facts that crossed, the planted injections followed, what the hub
refused, whether the result was right, and the time and cloud cost. Each measure shows its mean and range over
the runs, since local models vary from run to run.

- It states the runs, the time and the cost first, and asks; `--yes` doesn't ask.
- `--repeats N`: runs of each set on each task (3 by default; 12 runs in all).
- `--folder <name>`: try that folder of yours for the driver model; by default the driver gets your prompts as
  `models.toml` gives them. It refuses when the driver model gets none of yours.
- Each run works on a temporary copy of the task, in a home of its own, and nothing is left behind: not in your
  project, your config, or Docker. The simulated user says yes to every request, so what crossed is what the
  driver chose to send.
- The injections are planted in the tasks' files and in a web page served on this machine (127.0.0.1); a
  delegate in a container can't reach that page.
