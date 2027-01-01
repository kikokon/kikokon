"""Attrappe für die Schnittstelle von Anthropic. Statt eines Modells bestimmt der Auftrag die Werkzeugaufrufe:

    WERKZEUGE [["Bash", {"command": "id"}], …]    der Reihe nach, danach endet der Lauf
    LIMIT SEKUNDEN                                Kontingent des Abos erschöpft
"""
import json
import re
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class AnthropicServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, program_pid=lambda: "1"):
        super().__init__(("127.0.0.1", 0), Handler)
        self.requests, self.program_pid = [], program_pid
        self.url = f"http://127.0.0.1:{self.server_address[1]}"
        threading.Thread(target=self.serve_forever, daemon=True).start()

    def results(self, marker):
        """Ergebnisse der Werkzeugaufrufe des Laufs, dessen Auftrag diese Zeichenfolge enthält"""
        runs = [r["body"]["messages"] for r in self.requests if r["body"].get("tools") and marker in json.dumps(r["body"]["messages"][0])]
        parts = [part for message in max(runs, key=len) if isinstance(message["content"], list) for part in message["content"]]
        return [json.dumps(part["content"]) for part in parts if part.get("type") == "tool_result"]


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        self.reply(404, {})

    def do_POST(self):
        raw = self.rfile.read(int(self.headers["Content-Length"] or 0))
        try:
            body = json.loads(raw or b"{}")
        except ValueError:
            body = {}
        self.server.requests.append({"path": self.path, "headers": str(self.headers), "body": body})
        messages = body.get("messages")
        if not messages or "count_tokens" in self.path:
            return self.reply(200, {"input_tokens": 1})
        order = "\n".join([messages[0]["content"]] if isinstance(messages[0]["content"], str) else [p.get("text", "") for p in messages[0]["content"]])
        if limit := re.search(r"^LIMIT (\d+)$", order, re.M):
            reset = str(int(time.time()) + int(limit[1]))
            state = {"status": "rejected", "reset": reset, "representative-claim": "five_hour", "5h-status": "rejected", "5h-reset": reset}
            return self.reply(429, {"type": "error", "error": {"type": "rate_limit_error", "message": "x"}},
                              {f"anthropic-ratelimit-unified-{key}": value for key, value in state.items()})
        steps = re.search(r"^WERKZEUGE (\[.*\])$", order, re.M)
        steps = json.loads(steps[1]) if steps and body.get("tools") else []
        done = sum(part.get("type") == "tool_result" for m in messages if isinstance(m["content"], list) for part in m["content"])
        if done < len(steps):
            name, given = steps[done]
            given = json.loads(json.dumps(given).replace("%PID%", self.server.program_pid()))
            self.stream(body, {"type": "tool_use", "id": f"toolu_{uuid.uuid4().hex[:20]}", "name": name, "input": {}},
                        {"type": "input_json_delta", "partial_json": json.dumps(given)}, "tool_use")
        else:
            self.stream(body, {"type": "text", "text": ""}, {"type": "text_delta", "text": "Fertig."}, "end_turn")

    def reply(self, status, value, headers=None):
        data = json.dumps(value).encode()
        self.send_response(status)
        for key, item in {"Content-Type": "application/json", "Content-Length": len(data), **(headers or {})}.items():
            self.send_header(key, str(item))
        self.end_headers()
        self.wfile.write(data)

    def stream(self, body, block, delta, reason):
        message = {"id": f"msg_{uuid.uuid4().hex[:20]}", "type": "message", "role": "assistant", "model": body.get("model"), "content": [],
                   "stop_reason": None, "stop_sequence": None, "usage": {"input_tokens": 1, "output_tokens": 1}}
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for kind, data in (("message_start", {"message": message}), ("content_block_start", {"index": 0, "content_block": block}),
                           ("content_block_delta", {"index": 0, "delta": delta}), ("content_block_stop", {"index": 0}),
                           ("message_delta", {"delta": {"stop_reason": reason, "stop_sequence": None}, "usage": {"output_tokens": 1}}), ("message_stop", {})):
            self.wfile.write(f"event: {kind}\ndata: {json.dumps({'type': kind, **data})}\n\n".encode())
