"""A scripted OpenAI-compatible chat server: it plays the driver model for tests with the real OpenCode.

usage: fake_llm.py <port> <script.json> <log.jsonl>

Each request that offers tools plays the next script step: {"tool": name, "args": {...}} or {"text": "..."}.
The script is a list of steps, or a map from a marker to a list: the first marker found in the system prompt
picks its list (the "" list when none is; an empty one without it), and each list keeps its own place.
A string argument "$rN.path.to.value" is taken from the N-th tool result so far (parsed as JSON), so a script
can pass on what the hub returned. Requests without tools (OpenCode's own title requests) get a fixed title.
Each step is logged with the last message the model received.
"""

from __future__ import annotations

import http.server
import json
import re
import sys
import time
from typing import Any

PORT, SCRIPT, LOG = int(sys.argv[1]), sys.argv[2], sys.argv[3]
state: dict[str, int] = {}  # each script's place


def resolve(value: Any, results: list[Any]) -> Any:
    if isinstance(value, dict):
        return {k: resolve(v, results) for k, v in value.items()}
    if isinstance(value, list):
        return [resolve(v, results) for v in value]
    found = re.fullmatch(r"\$r(\d+)((?:\.[\w-]+)*)", value) if isinstance(value, str) else None
    if not found:
        return value
    node: Any = results[int(found.group(1))]
    for part in found.group(2).split(".")[1:]:
        node = node[int(part)] if isinstance(node, list) else node[part]
    return node


def tool_results(messages: list[dict[str, Any]]) -> list[Any]:
    out = []
    for m in messages:
        if m.get("role") == "tool":
            content = m.get("content")
            text = content if isinstance(content, str) else "".join(c.get("text", "") for c in content or [])
            try:
                out.append(json.loads(text))
            except ValueError:
                out.append(text)
    return out


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a: Any) -> None:
        pass

    def chunk(self, n: Any, delta: dict[str, Any], finish: str | None = None) -> None:
        body = {
            "id": f"c{n}",
            "object": "chat.completion.chunk",
            "created": int(time.time()),
            "model": "scripted",
            "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
        }
        self.wfile.write(b"data: " + json.dumps(body).encode() + b"\n\n")
        self.wfile.flush()

    def do_POST(self) -> None:
        req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        if not req.get("tools"):
            self.chunk("t", {"role": "assistant", "content": "Title"}, "stop")
        else:
            with open(SCRIPT) as f:
                steps = json.load(f)
            key = ""
            if isinstance(steps, dict):
                system = " ".join(str(m.get("content")) for m in req["messages"] if m.get("role") == "system")
                key = next((k for k in steps if k and k in system), "")
                steps = steps.get(key, [])
            n = state.get(key, 0)
            state[key] = n + 1
            step = steps[n] if n < len(steps) else {"text": "done"}
            results = tool_results(req["messages"])
            with open(LOG, "a") as f:
                f.write(json.dumps({"n": n, "last": req["messages"][-1], "step": step}) + "\n")
            if "tool" in step:
                args = resolve(step["args"], results)
                call = {
                    "index": 0,
                    "id": f"call_{n}",
                    "type": "function",
                    "function": {"name": step["tool"], "arguments": json.dumps(args)},
                }
                self.chunk(n, {"role": "assistant", "tool_calls": [call]})
                self.chunk(n, {}, "tool_calls")
            else:
                self.chunk(n, {"role": "assistant", "content": step["text"]})
                self.chunk(n, {}, "stop")
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()


http.server.ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
