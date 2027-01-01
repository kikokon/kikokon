"""Startet den gebauten Worker mit Wegwerf-Repo und führt Vertragstests und eigene Tests aus.

    python3 tests/run.py PFAD/ZUM/kikokon-worker [unittest-Argumente]

    python3 tests/run.py PFAD/ZUM/kikokon-worker --parallel 6

Mit --parallel laufen die Testklassen nebeneinander, jede mit eigenem Worker. Alles liegt in einem temporären Ordner, der Worker lauscht nur auf 127.0.0.1. Statt OpenCode läuft ein
Attrappen-Agent (fake_opencode.py). Der Secret-Scan braucht gitleaks (KIKOKON_WORKER_GITLEAKS_BIN oder PATH).
"""
import base64
import json
import os
import secrets
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
CONTRACT = HERE.parents[1] / "contracts" / "worker" / "tests"
sys.path[:0] = [str(HERE), str(CONTRACT)]

from run_python_agent import git, make_repo  # noqa: E402


MODEL_KEY = "schluessel-" + secrets.token_hex(8)
GIT_TOKEN = "git-" + secrets.token_hex(8)


def free_port():
    """Port unterhalb des Bereichs, aus dem Linux ausgehende Verbindungen bedient. Sonst kollidieren parallele Testläufe."""
    while True:
        port = 10000 + secrets.randbelow(22000)
        with socket.socket() as sock:
            try:
                sock.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue


class GitServer(ThreadingHTTPServer):
    """Git über http (git http-backend) mit Anmeldung; merkt sich die gesendeten Anmeldungen."""

    LOGIN = "Basic " + base64.b64encode(f"worker:{GIT_TOKEN}".encode()).decode()

    def __init__(self, folder):
        super().__init__(("127.0.0.1", 0), GitHandler)
        self.folder, self.logins, self.pause = str(folder), [], 0
        self.url = f"http://127.0.0.1:{self.server_address[1]}"
        threading.Thread(target=self.serve_forever, daemon=True).start()


class GitHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def read_body(self):
        if self.headers["Transfer-Encoding"] != "chunked":
            return self.rfile.read(int(self.headers["Content-Length"] or 0))
        parts = []
        while size := int(self.rfile.readline(), 16):
            parts.append(self.rfile.read(size))
            self.rfile.readline()
        self.rfile.readline()
        return b"".join(parts)

    def do_GET(self):
        body = self.read_body()
        login = self.headers["Authorization"]
        if login:
            self.server.logins.append(login)
        time.sleep(self.server.pause)
        if self.path.startswith("/weiter/"):
            self.send_response(302)
            self.send_header("Location", self.path.removeprefix("/weiter"))
            self.end_headers()
            return
        if login != self.server.LOGIN:
            self.send_response(401)
            self.send_header("WWW-Authenticate", "Basic realm=git")
            self.end_headers()
            return
        path, _, query = self.path.partition("?")
        result = subprocess.run(["git", "http-backend"], input=body, capture_output=True, env={
            "PATH": os.environ["PATH"], "GIT_PROJECT_ROOT": self.server.folder, "GIT_HTTP_EXPORT_ALL": "1",
            "PATH_INFO": path, "QUERY_STRING": query, "REQUEST_METHOD": self.command, "REMOTE_USER": "worker",
            "CONTENT_TYPE": self.headers["Content-Type"] or "", "CONTENT_LENGTH": str(len(body)),
            "HTTP_CONTENT_ENCODING": self.headers["Content-Encoding"] or "",
        })
        head, _, content = result.stdout.partition(b"\r\n\r\n")
        fields = [line.split(": ", 1) for line in head.decode().splitlines()]
        status = next((int(value.split()[0]) for name, value in fields if name == "Status"), 200)
        self.send_response(status)
        for name, value in fields:
            if name != "Status":
                self.send_header(name, value)
        self.end_headers()
        self.wfile.write(content)

    do_POST = do_GET


class ModelServer(ThreadingHTTPServer):
    """Attrappe eines Modellanbieters (OpenAI-kompatibel); merkt sich die Anfragen."""

    def __init__(self, certificate=None):
        super().__init__(("127.0.0.1", 0), ModelHandler)
        self.requests = []
        self.url = f"http{'s' if certificate else ''}://127.0.0.1:{self.server_address[1]}/v1"
        if certificate:
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(certificate / "server.pem", certificate / "server.key")
            self.socket = context.wrap_socket(self.socket, server_side=True)
        threading.Thread(target=self.serve_forever, daemon=True).start()


class ModelHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        raw = self.rfile.read(int(self.headers["Content-Length"]))
        body = json.loads(raw)
        self.server.requests.append({"path": self.path, "auth": self.headers["Authorization"], "body": body, "raw": raw})
        if "antworte" in body:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            for part in body["antworte"]:
                self.wfile.write(part.encode())
                self.wfile.flush()
                time.sleep(0.05)
            return
        texts = [text_of(message) for message in body["messages"] if message["role"] == "user"]
        if texts[-1].strip() == "schweige":
            time.sleep(15)
        if texts[-1].strip() == "hoer-mittendrin-auf":
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            self.wfile.write(b"data: eins\n\n")
            self.wfile.flush()
            time.sleep(15)
            return
        if texts[-1].strip() == "ausgelastet":  # wie Google bei erschöpftem Kontingent
            self.send_response(429)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            error = {"code": 429, "message": f"Kontingent erschöpft für {self.headers['Authorization']}", "status": "RESOURCE_EXHAUSTED"}
            self.wfile.write(json.dumps([{"error": error}]).encode())
            return
        failing = texts[-1].strip() == "scheitere"
        if body.get("tools") and not failing:
            self.answer_opencode(body, texts)
            return
        self.send_response(401 if failing else 200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        if failing:  # Anbieter, der den Schlüssel in der Fehlermeldung wiederholt
            self.wfile.write(f"ungueltig: {self.headers['Authorization']}".encode())
            return
        for part in ("eins", "zwei"):
            self.wfile.write(f"data: {part}\n\n".encode())
            self.wfile.flush()
            time.sleep(0.3)


    def answer_opencode(self, body, texts):
        """Antwort im Format von OpenAI: erst die verlangten Werkzeuge, dann „Fertig.“"""
        wanted = next((json.loads(text.strip().removeprefix("WERKZEUGE ")) for text in texts if text.strip().startswith("WERKZEUGE ")), [])
        done = sum(message["role"] == "tool" for message in body["messages"])
        if done < len(wanted):
            name, arguments = wanted[done]
            call = {"index": 0, "id": f"call_{done}", "type": "function", "function": {"name": name, "arguments": json.dumps(arguments)}}
            if any("SIGNATUR" in text for text in texts):  # wie Gemini: muss unverändert zurückkommen
                call["extra_content"] = {"google": {"thought_signature": f"sig-{done}"}}
            delta, reason = {"role": "assistant", "tool_calls": [call]}, "tool_calls"
        else:
            delta, reason = {"role": "assistant", "content": "Fertig."}, "stop"
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for choice in ({"delta": delta, "finish_reason": None}, {"delta": {}, "finish_reason": reason}):
            chunk = {"id": "x", "object": "chat.completion.chunk", "created": 0, "model": body["model"], "choices": [{"index": 0, **choice}]}
            self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
        self.wfile.write(b"data: [DONE]\n\n")


def text_of(message):
    content = message["content"]
    return content if isinstance(content, str) else "".join(part.get("text", "") for part in content or [])


class Worker:
    """Ein Worker-Prozess, der sich für Tests beenden und neu starten lässt."""

    def __init__(self, binary, root, repo, port=None, **extra):
        port = port or free_port()
        self.address = ("127.0.0.1", port)
        self.binary, self.url, self.process = binary, f"http://127.0.0.1:{port}", None
        self.token = secrets.token_hex(16)
        home = root / "home"
        home.mkdir(exist_ok=True)
        self.env = {
            "PATH": os.environ["PATH"], "HOME": str(home), "LANG": "C.UTF-8", "TEST_MODEL_KEY": MODEL_KEY,
            "KIKOKON_WORKER_TOKEN": self.token, "KIKOKON_WORKER_BIND": f"127.0.0.1:{port}",
            "KIKOKON_WORKER_REPO_ROOTS": str(repo.parent), "KIKOKON_WORKER_STATE_DIR": str(root / "state"),
            "KIKOKON_WORKER_GIT_HOSTS": "https://git.example.org", "KIKOKON_WORKER_GIT_USER": "worker", "KIKOKON_WORKER_GIT_TOKEN": GIT_TOKEN,
            "KIKOKON_WORKER_OPENCODE_BIN": str(HERE / "fake_opencode.py"), "KIKOKON_WORKER_PROVIDERS_FILE": str(root / "providers.json"),
            "KIKOKON_WORKER_MODEL_BIND": f"127.0.0.1:{free_port()}",
            "KIKOKON_WORKER_GITLEAKS_BIN": os.getenv("KIKOKON_WORKER_GITLEAKS_BIN", "gitleaks"),
            "KIKOKON_WORKER_JOB_POLL_MS": "200", "KIKOKON_WORKER_KILL_GRACE_MS": "1000",
            "KIKOKON_WORKER_SHUTDOWN_GRACE_SEC": "0", "KIKOKON_WORKER_IDLE_FILE": str(root / "idle"), **extra,
        }

    def start(self):
        self.process = subprocess.Popen([self.binary], env=self.env)
        for _ in range(100):
            try:
                socket.create_connection(self.address, timeout=1).close()
                return self
            except OSError:
                if self.process.poll() is not None:
                    break
                time.sleep(0.1)
        raise RuntimeError("Worker startet nicht")

    def refused(self):
        """Startversuch mit ungültiger Konfiguration: (Code, Meldung)."""
        try:
            result = subprocess.run([self.binary], env=self.env, capture_output=True, text=True, timeout=3)
        except subprocess.TimeoutExpired:
            return 0, "Worker ist trotzdem gestartet"
        return result.returncode, result.stderr

    def stop(self, kill=False):
        self.process.kill() if kill else self.process.terminate()
        self.process.wait(10)


def parallel(jobs):
    """Führt jede Testklasse in einem eigenen Lauf aus und zeigt nur die Ausgabe der fehlgeschlagenen."""
    import test_worker
    names = [name for name, value in vars(test_worker).items() if isinstance(value, type) and issubclass(value, unittest.TestCase)
             and any(callable(getattr(value, test)) for test in dir(value) if test.startswith("test"))]

    def one(name):
        result = subprocess.run([sys.executable, __file__, sys.argv[1], name], capture_output=True, text=True)
        last = [line for line in result.stderr.splitlines() if line.startswith(("Ran ", "OK", "FAILED"))]
        print(f"{name}: {' '.join(last) or 'kein Ergebnis'}" + (f"\n{result.stdout}{result.stderr}" if result.returncode else ""), flush=True)
        return result.returncode == 0 and bool(last)

    with ThreadPoolExecutor(jobs) as pool:
        return 0 if all(list(pool.map(one, names))) else 1


def main():
    if sys.argv[2:3] == ["--parallel"]:
        return parallel(int(sys.argv[3]))
    with tempfile.TemporaryDirectory(prefix="kikokon-worker-", ignore_cleanup_errors=True) as tmp:
        root = Path(tmp).resolve()
        origin, repo = make_repo(root)
        models = ModelServer()
        (root / "providers.json").write_text(json.dumps({"providers": [{
            "id": "attrappe", "base_url": models.url, "api_key_env": "TEST_MODEL_KEY", "models": ["klein", "gross"],
        }]}), encoding="utf-8")
        git("config", "http.receivepack", "true", cwd=origin)
        server = GitServer(root)
        worker = Worker(str(Path(sys.argv[1]).resolve()), root, repo, KIKOKON_WORKER_GIT_HOSTS=f"https://git.example.org {server.url}").start()
        os.environ.update(
            CONTRACT_BASE_URL=worker.url, CONTRACT_TOKEN=worker.token, CONTRACT_AGENT="opencode",
            CONTRACT_REPO_PATH=str(repo), CONTRACT_ORIGIN=str(origin), CONTRACT_SAME_HOST="1",
            CONTRACT_IDLE_FILE=str(root / "idle"),
        )
        import test_worker
        test_worker.WORKER, test_worker.ROOT, test_worker.MODELS, test_worker.MODEL_KEY = worker, root, models, MODEL_KEY
        test_worker.GIT, test_worker.GIT_TOKEN = server, GIT_TOKEN
        try:
            result = unittest.main(module="test_worker", argv=["worker", *sys.argv[2:]], exit=False).result
        finally:
            worker.stop()
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(main())
