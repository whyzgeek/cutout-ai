The descriptions of the hub's tools, as the driver sees them (OpenCode names them `cutout_<name>`). One section
per tool; the argument names and types come from the code. {max_wait}: the longest `wait`, in seconds.

## profiles
The foreign harness profiles this project may use: harness, model, tier, providers, price (USD per million
tokens) or subscription, and the budget left (null: no budget set); the mode; and the user's preference
between local work and the cloud (`prefer`: speed, local or cloud).

## assess
Run the detectors over the project (or these paths) and return a short summary of what is `secret` and
`sensitive`, for the user to review once.

## classify
Raise the class of files or folders to `to` (a folder covers its contents): normal < sensitive < secret.
Lowering `sensitive` to `normal` returns a request for the user (pass it to `approve`); lowering `secret` is
refused: only the user's config can.

## approve
Grant a pending request (from `wait`, or `assess`'s review) after the user agreed. choice: once (this call
only) or always (later matching calls of this task). text: all of the request's text, from its first line to
its end (the user reads it in this call).

## deny
Refuse a pending request; the reason goes back to the delegate.

## delegate
Start a delegate on one part of a task; returns its id at once, then use `wait`. task: the user's task this
part belongs to. profile: a profile id from `profiles`. brief: what the delegate should do. scope: {write:
[paths it may change], read: [paths it may only read]}, relative to the project; a folder covers its
contents. driver_model: your model name. group: optional; delegations in one group must share no provider
(independent parts).

## consult
Ask a cloud profile a general question, with real data replaced by stand-ins; the answer comes back with the
real values in, for you to apply locally. Text only: files lists project text files to send along (no
images, PDFs or scans); a sensitive one makes it a request for the user first. driver_model: your model name.

## restore
Put the real values back in a file meant for the real person (e.g. a filled form): stand-ins become real
values; the file becomes `sensitive`. Only for output the user will use.

## run_offline
Run a cloud-built tool (a project file a delegate wrote, or a tool kept before, by name) on private data
here: in the sandbox with no network, reading only the paths in `read`. Its output comes back to you and
stays on this machine. The result includes the tool's scan.

## share_tool
Ask the user to share a kept cloud-built tool with all their projects: returns a request with the tool's
scan; pass it to `approve` after the user agreed.

## disclosed
What a task has sent so far: providers, crossings, stand-ins by type, and real values the user let cross, by
type. Check it before each send: would the details add up to identify someone?

## reply
Answer a delegate that is done (its question, or a follow-up task) in the same session; then `wait` for its
events. The text crosses like a brief, with stand-ins; in mode `ask` the user approves it first (a request
comes through `wait`). driver_model: your model name.

## cancel
Stop a running delegation and its held calls.

## undo
Undo a finished delegation as a whole: its write scope goes back to the checkpoint taken before it started.
Refused if that would also throw away later work; force=true (only after asking the user) undoes anyway.

## wait
Wait for events from delegations: returns as soon as there are some, or at the timeout (seconds, at most
{max_wait}). ids: the delegations to wait for (empty: all). Returns {events, running, waiting}: waiting lists
requests shown before and still unanswered. Call again while delegations are running. driver_model: your
model name (pass it every time).
