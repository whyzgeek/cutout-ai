"""A scripted cloud model API, for direct-API profiles (R11.1): Anthropic's Messages API (streamed, as the SDK
asks for it) and an OpenAI-compatible chat-completions API.

usage: fake_api.py <port> <script.json> <log.jsonl>

The script is a list of steps, one per request: {"text": "..."} or {"tool": name, "args": {...}}, each with an
optional "model" (default: the model the request asked for). {"status": 429} answers with a usage limit
(Retry-After: 30); "cut": true ends a reply at its token limit; "raw": "..." sends tool arguments as is.
Every request body is logged, so tests can check what crossed: the messages (tool results included) and the
tools offered.
"""

from __future__ import annotations

import http.server
import json
import sys
from typing import Any

PORT, SCRIPT, LOG = int(sys.argv[1]), sys.argv[2], sys.argv[3]
state = {"n": 0}


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a: Any) -> None:
        return None

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        with open(LOG, "a") as f:
            f.write(json.dumps({"path": self.path, "body": body}) + "\n")
        with open(SCRIPT) as script:
            steps = json.load(script)
        step = steps[state["n"]] if state["n"] < len(steps) else {"text": "done"}
        state["n"] += 1
        model = step.get("model", body.get("model", "unknown"))
        if "status" in step:
            data = b'{"error": {"type": "rate_limit_error", "message": "usage limit reached"}}'
            self.send_response(int(step["status"]))
            self.send_header("Content-Type", "application/json")
            self.send_header("Retry-After", "30")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        if self.path.endswith("/messages"):
            self.anthropic(step, model)
        else:
            self.openai(step, model)

    def anthropic(self, step: dict[str, Any], model: str) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()

        def event(kind: str, data: dict[str, Any]) -> None:
            self.wfile.write(f"event: {kind}\ndata: {json.dumps({'type': kind, **data})}\n\n".encode())

        message: dict[str, Any] = {"id": f"msg_{state['n']}", "type": "message", "role": "assistant",
                   "model": model,
                   "content": [], "stop_reason": None, "stop_sequence": None,
                   "usage": {"input_tokens": 100, "output_tokens": 1}}  # fmt: skip
        event("message_start", {"message": message})
        if "tool" in step:
            block = {"type": "tool_use", "id": f"toolu_{state['n']}", "name": step["tool"], "input": {}}
            delta = {"type": "input_json_delta", "partial_json": json.dumps(step.get("args", {}))}
            stop = "max_tokens" if step.get("cut") else "tool_use"
        else:
            block, delta, stop = (
                {"type": "text", "text": ""},
                {"type": "text_delta", "text": step["text"]},
                "end_turn",
            )
        event("content_block_start", {"index": 0, "content_block": block})
        event("content_block_delta", {"index": 0, "delta": delta})
        event("content_block_stop", {"index": 0})
        event(
            "message_delta",
            {"delta": {"stop_reason": stop, "stop_sequence": None}, "usage": {"output_tokens": 50}},
        )
        event("message_stop", {})

    def openai(self, step: dict[str, Any], model: str) -> None:
        if "tool" in step:
            arguments = step["raw"] if "raw" in step else json.dumps(step.get("args", {}))
            call = {"id": f"call_{state['n']}", "type": "function",
                    "function": {"name": step["tool"], "arguments": arguments}}  # fmt: skip
            finish = "length" if step.get("cut") else "tool_calls"
            message = {"role": "assistant", "content": None, "tool_calls": [call]}
        else:
            message, finish = {"role": "assistant", "content": step["text"]}, "stop"
        answer = {"id": f"c{state['n']}", "model": model, "choices": [{"index": 0, "message": message,
                  "finish_reason": finish}],
                  "usage": {"prompt_tokens": 100, "completion_tokens": 50}}  # fmt: skip
        data = json.dumps(answer).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


http.server.ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
