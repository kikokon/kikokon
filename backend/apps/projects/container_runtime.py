"""TW-205: Docker/Podman auf dem Stage-Host über SSH ansprechen.

- SSH nur mit fest hinterlegtem Hostschlüssel (`StrictHostKeyChecking=yes`, eigene known_hosts-Datei),
  ohne Agent, ohne Passwort-Abfrage, ohne ~/.ssh/config des Backends.
- Der private Deploy-Schlüssel liegt nur für die Dauer eines Aufrufs in einem 0700-tmp-Verzeichnis.
- Docker und Podman teilen sich die verwendeten Unterbefehle; jeder Kommandoteil wird mit `shlex.quote`
  gequotet. Secrets gehen nie über die Kommandozeile, sondern als Env-Datei über stdin.
"""
import json
import os
import shlex
import subprocess
import tempfile
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional

SSH_BIN = os.getenv("TW_SSH_BIN", "ssh")
# TW-491: Env-Dateien und Wallets entstehen bei jedem Deploy neu; der alte Ordner
# ~/.cache/threadweaver/container wird nicht mehr beschrieben (Aufräumen siehe docs/TW-491_TECHNISCHE_BEZEICHNER.md).
REMOTE_DIR = "$HOME/.cache/kikokon/container"
HOST_KEY_FAILED = "Hostschlüssel des Ziels passt nicht zum hinterlegten Schlüssel (oder fehlt) – Verbindung abgebrochen."

q = shlex.quote


@dataclass
class RemoteResult:
    code: int
    stdout: str = ""
    stderr: str = ""

    @property
    def ok(self) -> bool:
        return self.code == 0

    @property
    def text(self) -> str:
        return "\n".join(p for p in (self.stdout.strip(), self.stderr.strip()) if p)


@dataclass
class SshTarget:
    host: str
    port: int
    user: str
    host_key: str
    private_key: str


class RemoteError(RuntimeError):
    pass


Runner = Callable[..., RemoteResult]


def ssh_argv(target: SshTarget, key_path: str, known_hosts: str) -> List[str]:
    return [
        SSH_BIN, "-F", "/dev/null", "-i", key_path, "-p", str(int(target.port)),
        "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes", "-o", "IdentityAgent=none",
        "-o", "StrictHostKeyChecking=yes", "-o", f"UserKnownHostsFile={known_hosts}",
        "-o", "GlobalKnownHostsFile=/dev/null", "-o", "UpdateHostKeys=no", "-o", "ConnectTimeout=10",
        "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=4", "-o", "LogLevel=ERROR",
        "-o", "PasswordAuthentication=no", "-o", "KbdInteractiveAuthentication=no",
        "--", f"{target.user}@{target.host}",
    ]


def ssh_runner(target: SshTarget) -> Runner:
    """Liefert `run(command, stdin=None, timeout=60) -> RemoteResult` für genau dieses Ziel."""

    def run(command: str, stdin: Optional[str] = None, timeout: int = 60) -> RemoteResult:
        with tempfile.TemporaryDirectory(prefix="tw-ssh-") as tmp:
            os.chmod(tmp, 0o700)
            key_path = os.path.join(tmp, "id")
            known_hosts = os.path.join(tmp, "known_hosts")
            fd = os.open(key_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w") as fh:
                fh.write(target.private_key)
            with open(known_hosts, "w") as fh:
                fh.write(target.host_key.strip() + "\n")
            try:
                res = subprocess.run(
                    [*ssh_argv(target, key_path, known_hosts), command], input=stdin or "", capture_output=True,
                    text=True, timeout=timeout, env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": tmp},
                )
            except subprocess.TimeoutExpired:
                return RemoteResult(124, "", f"Zeitüberschreitung nach {timeout} s")
            except FileNotFoundError:
                raise RemoteError("Im Backend fehlt der SSH-Client (openssh-client).")
        if res.returncode == 255 and "Host key verification failed" in (res.stderr or ""):
            raise RemoteError(HOST_KEY_FAILED)
        if res.returncode == 255:
            raise RemoteError("SSH-Verbindung fehlgeschlagen: " + (res.stderr or "").strip()[-300:])
        return RemoteResult(res.returncode, res.stdout or "", res.stderr or "")

    return run


_HEALTH_PY = (
    "import sys,urllib.request,urllib.error\n"
    "try:\n r=urllib.request.urlopen(sys.argv[1],timeout=5);print(r.status)\n"
    "except urllib.error.HTTPError as e:\n print(e.code)\n"
    "except Exception:\n print(0)\n"
)


class ContainerRuntime:
    """Gemeinsame Befehle für Docker und Rootless Podman auf dem Ziel."""

    def __init__(self, runtime: str, run: Runner):
        if runtime not in ("docker", "podman"):
            raise ValueError("Unbekannte Laufzeit.")
        self.runtime = runtime
        self.bin = runtime
        self.run = run

    def _cmd(self, *parts: str) -> str:
        return " ".join([self.bin, *(q(p) for p in parts)])

    # ------------------------------------------------------------------ Prüfen
    def info(self) -> Dict[str, str]:
        res = self.run(self._cmd("version", "--format", "{{json .}}"), timeout=30)
        if not res.ok:
            raise RemoteError(f"{self.runtime} ist auf dem Ziel nicht nutzbar: {res.text[-300:]}")
        out = {"runtime": self.runtime, "version": ""}
        try:
            data = json.loads(res.stdout.strip().splitlines()[-1])
            out["version"] = str(((data.get("Server") or data.get("Client") or {}).get("Version")) or "")
        except (ValueError, IndexError, AttributeError):
            pass
        if self.runtime == "podman":
            rootless = self.run(self._cmd("info", "--format", "{{.Host.Security.Rootless}}"), timeout=30)
            out["rootless"] = rootless.stdout.strip()
            if rootless.stdout.strip() != "true":
                raise RemoteError("Podman läuft auf dem Ziel nicht rootless – abgebrochen.")
        return out

    # ------------------------------------------------------------------ Images
    def pull(self, image_ref: str, tls_verify: bool = True) -> RemoteResult:
        extra = [] if tls_verify or self.runtime != "podman" else ["--tls-verify=false"]
        return self.run(self._cmd("pull", *extra, image_ref), timeout=900)

    def repo_digests(self, image: str) -> List[str]:
        res = self.run(self._cmd("image", "inspect", "--format", "{{json .RepoDigests}}", image), timeout=30)
        if not res.ok:
            return []
        try:
            data = json.loads(res.stdout.strip().splitlines()[-1] or "[]")
        except (ValueError, IndexError):
            return []
        return [str(d) for d in data or []]

    # ------------------------------------------------------------------ Container
    def exists(self, name: str) -> bool:
        return self.run(self._cmd("container", "inspect", "--format", "{{.Id}}", name), timeout=30).ok

    def is_running(self, name: str) -> bool:
        res = self.run(self._cmd("container", "inspect", "--format", "{{.State.Running}}", name), timeout=30)
        return res.ok and res.stdout.strip() == "true"

    def image_id(self, name: str) -> str:
        res = self.run(self._cmd("container", "inspect", "--format", "{{.Image}}", name), timeout=30)
        return res.stdout.strip() if res.ok else ""

    def running_digest(self, name: str) -> str:
        """sha256-Digest des Images, das der Container gerade wirklich nutzt (aus RepoDigests)."""
        image = self.image_id(name)
        if not image:
            return ""
        for ref in self.repo_digests(image):
            _, _, digest = ref.partition("@")
            if digest.startswith("sha256:"):
                return digest
        return ""

    def ensure_network(self, network: str) -> RemoteResult:
        inspect = self._cmd("network", "inspect", network)
        create = self._cmd("network", "create", network)
        return self.run(f"{inspect} >/dev/null 2>&1 || {create}", timeout=60)

    def stop(self, name: str) -> RemoteResult:
        return self.run(self._cmd("stop", "--time", "20", name), timeout=90)

    def start_existing(self, name: str) -> RemoteResult:
        return self.run(self._cmd("start", name), timeout=90)

    def rename(self, old: str, new: str) -> RemoteResult:
        return self.run(self._cmd("rename", old, new), timeout=30)

    def remove(self, name: str) -> RemoteResult:
        return self.run(f"{self._cmd('rm', '--force', name)} >/dev/null 2>&1 || true", timeout=90)

    def logs(self, name: str, tail: int = 200) -> str:
        res = self.run(f"{self._cmd('logs', '--tail', str(int(tail)), name)} 2>&1", timeout=60)
        return res.stdout

    # ------------------------------------------------------------------ Dateien auf dem Ziel
    def write_env_file(self, name: str, content: str) -> str:
        path = f"{REMOTE_DIR}/{name}.env"
        res = self.run(f'umask 077 && mkdir -p "{REMOTE_DIR}" && cat > "{path}"', stdin=content, timeout=30)
        if not res.ok:
            raise RemoteError(f"Env-Datei auf dem Ziel nicht schreibbar: {res.text[-200:]}")
        return path

    def remove_file(self, path: str) -> None:
        self.run(f'rm -f "{path}"', timeout=30)

    def write_wallet(self, name: str, zip_b64: str) -> str:
        """Wallet-ZIP (ATP/mTLS) nach ~/.cache/kikokon/container/<name>-wallet entpacken (0700)."""
        target = f"{REMOTE_DIR}/{name}-wallet"
        script = (
            f'umask 077 && rm -rf "{target}" && mkdir -p "{target}" && base64 -d > "{target}/wallet.zip" '
            f'&& python3 -m zipfile -e "{target}/wallet.zip" "{target}" && rm -f "{target}/wallet.zip"'
        )
        res = self.run(script, stdin=zip_b64, timeout=60)
        if not res.ok:
            raise RemoteError(f"Wallet auf dem Ziel nicht entpackbar: {res.text[-200:]}")
        return target

    # ------------------------------------------------------------------ Starten
    def run_once(self, image_ref: str, *, network: str = "", env_file: str = "", env: Optional[Dict[str, str]] = None,
                 entrypoint: str = "", args: Optional[List[str]] = None, volumes: Optional[List[str]] = None,
                 timeout: int = 600, stdin: Optional[str] = None) -> RemoteResult:
        """Einmal-Container; `stdin` (z. B. ein SQL-Skript mit Zugangsdaten) geht per SSH-stdin an `run -i`."""
        parts = ["run", "--rm", "-i"] if stdin is not None else ["run", "--rm"]
        if network:
            parts += ["--network", network]
        if env_file:
            parts += ["--env-file", "__ENV_FILE__"]
        for key, val in (env or {}).items():
            parts += ["--env", f"{key}={val}"]
        for vol in volumes or []:
            parts += ["--volume", vol]
        if entrypoint:
            parts += ["--entrypoint", entrypoint]
        parts.append(image_ref)
        parts += list(args or [])
        cmd = self._cmd(*parts).replace(q("__ENV_FILE__"), f'"{env_file}"')
        if stdin is not None:
            return self.run(f"{cmd} 2>&1", stdin=stdin, timeout=timeout)
        return self.run(f"{cmd} 2>&1", timeout=timeout)

    def start(self, name: str, image_ref: str, *, host_port: int, container_port: int, network: str = "",
              env_file: str = "", labels: Optional[Dict[str, str]] = None, volumes: Optional[List[str]] = None,
              bind_localhost: bool = False) -> RemoteResult:
        """`bind_localhost` (TW-269): Port nur auf 127.0.0.1 veröffentlichen – erreichbar nur über einen Proxy (Caddy)."""
        publish = f"{int(host_port)}:{int(container_port)}"
        parts = ["run", "--detach", "--name", name, "--restart", "unless-stopped",
                 "--publish", f"127.0.0.1:{publish}" if bind_localhost else publish]
        if network:
            parts += ["--network", network]
        if env_file:
            parts += ["--env-file", "__ENV_FILE__"]
        for key, val in (labels or {}).items():
            parts += ["--label", f"{key}={val}"]
        for vol in volumes or []:
            parts += ["--volume", vol]
        parts.append(image_ref)
        cmd = self._cmd(*parts).replace(q("__ENV_FILE__"), f'"{env_file}"')
        return self.run(f"{cmd} 2>&1", timeout=300)

    def http_status(self, url: str) -> int:
        """HTTP-Status einer URL vom Ziel aus (python3 auf dem Ziel, 0 = nicht erreichbar)."""
        res = self.run(f"python3 -c {q(_HEALTH_PY)} {q(url)}", timeout=30)
        try:
            return int(res.stdout.strip().splitlines()[-1])
        except (ValueError, IndexError):
            return 0
