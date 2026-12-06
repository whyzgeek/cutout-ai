The descriptions of the tools the hub gives every delegate, as the delegate sees them. One section per tool;
the argument names and types come from the code. A delegate also gets the driver's MCP tools and plugin tools
its scope names, with those tools' own descriptions.

## read
Read a text file. filePath: relative to the project root. reason: why you need it, if it's outside your scope
(the user is asked).

## write
Write a text file, replacing it. filePath: relative to the project root. reason: why you need it, if it's
outside your scope (the user is asked).

## bash
Run a shell command in the project's sandbox: only your scope is there, network off unless your scope grants
it. timeout: milliseconds (optional). workdir: a folder in your scope (default: the project root). reason: why
you need it, if it's outside your scope (the user is asked).
