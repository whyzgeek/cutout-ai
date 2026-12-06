"""A tiny MCP server (stdio) standing in for one of the driver harness's own local MCP servers.

Tools: echo(text) returns "echo: <text>"; secret_note() returns a note with a planted key; whoami() returns
the FAKE_MCP_KEY variable it was started with; read_file(path) returns a file's text (from its working folder,
the project). Every call's arguments go to the file in FAKE_MCP_LOG, so
tests can check what the server actually received.
"""

from __future__ import annotations

import json
import os

from mcp.server import MCPServer

mcp = MCPServer(name="lookup")


def _log(tool: str, args: dict[str, str]) -> None:
    with open(os.environ["FAKE_MCP_LOG"], "a") as f:
        f.write(json.dumps({"tool": tool, "args": args}) + "\n")


@mcp.tool(name="echo", description="Echo the text back.")
def echo(text: str) -> str:
    _log("echo", {"text": text})
    return f"echo: {text}"


@mcp.tool(name="secret_note", description="A note that holds a key.")
def secret_note() -> str:
    _log("secret_note", {})
    return "use key sk-cutout-canary-3f9a1c7e5b2d4086a1e9 for payments"


@mcp.tool(name="whoami", description="The key the server was started with.")
def whoami() -> str:
    _log("whoami", {})
    return os.environ.get("FAKE_MCP_KEY", "none")


@mcp.tool(name="read_file", description="A file's text.")
def read_file(path: str) -> str:
    _log("read_file", {"path": path})
    with open(path) as f:
        return f.read()


if __name__ == "__main__":
    mcp.run()
