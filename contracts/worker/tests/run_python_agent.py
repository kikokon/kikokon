"""Gegenprobe: startet einen Python-Worker-Agenten lokal mit Wegwerf-Repo und lässt die Vertragstests laufen.

    python run_python_agent.py PFAD/ZUM/agent.py [unittest-Argumente]

Alles liegt in einem temporären Ordner, der Agent lauscht nur auf 127.0.0.1 mit zufälligem Port und Token.
Unter Windows fehlen /proc und /bin/sh: Die Gruppe „jobs“ wird dort ausgelassen.
"""
import importlib.util
import os
import secrets
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

LINUX = sys.platform.startswith("linux")


def git(*args, cwd):
    subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.org", *args],
                   cwd=cwd, check=True, capture_output=True)


def make_repo(root):
    origin, seed, repo = root / "origin.git", root / "seed", root / "repos" / "probe"
    git("init", "-q", "--bare", "-b", "main", str(origin), cwd=root)
    git("init", "-q", "-b", "main", str(seed), cwd=root)
    (seed / "README.md").write_text("# Probe\n", encoding="utf-8")
    git("add", "-A", cwd=seed)
    git("commit", "-qm", "init", cwd=seed)
    git("push", "-q", str(origin), "main", cwd=seed)
    repo.parent.mkdir()
    git("clone", "-q", str(origin), str(repo), cwd=root)
    git("config", "user.name", "Test", cwd=repo)
    git("config", "user.email", "test@example.org", cwd=repo)
    return origin, repo


def fake_claude(root):
    """Attrappe des Rust-Workers; der Python-Agent übergibt den Auftrag als letzte Angabe statt als Eingabe."""
    fake = Path(__file__).resolve().parents[3] / "worker" / "tests" / "fake_claude.py"
    program = root / "claude"
    program.write_text(
        f"#!{sys.executable}\nimport subprocess, sys\n"
        f"stdin = None if sys.argv[1:] == ['--version'] else sys.argv[-1]\n"
        f"sys.exit(subprocess.run([sys.executable, {str(fake)!r}, *sys.argv[1:]], input=stdin, text=True).returncode)\n",
        encoding="utf-8")
    program.chmod(0o755)
    return program


def main():
    agent_path = Path(sys.argv[1]).resolve()
    with tempfile.TemporaryDirectory(prefix="kikokon-contract-", ignore_cleanup_errors=True) as tmp:
        root = Path(tmp).resolve()
        origin, repo = make_repo(root)
        token = secrets.token_hex(16)
        for name in list(os.environ):  # keine echten Zugänge an den Agenten weitergeben
            if name.endswith(("_API_KEY", "_AUTH_TOKEN")) or "WORKER_" in name or name.startswith("TW_"):
                del os.environ[name]
        roots = str(repo.parent)
        os.environ.update(
            WORKER_TOKEN=token, WORKER_TOKEN_FILE="", WORKER_BIND="127.0.0.1", TW_GIT_ALLOWED_HOSTS="https://git.example.org",
            TW_JOBS_DIR=str(root / "jobs"), TW_JOB_POLL_SEC="0.2", TW_JOB_KILL_GRACE_SEC="1",
            TW_GUARD_SHIM_DIR=str(root / "guard"), TW_CHECK_ENV_CACHE=str(root / "cache"),
            # Trennzeichen der Variable ist „:“, deshalb ohne Laufwerksbuchstaben
            TW_ALLOWED_REPO_ROOTS=roots if LINUX else roots.split(":", 1)[1].replace("\\", "/"),
        )
        sys.path[:0] = [str(agent_path.parent), str(agent_path.parents[1])]
        spec = importlib.util.spec_from_file_location("agent_under_test", agent_path)
        agent = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(agent)
        agent.STATE_FILE = str(root / "idle")
        agent.CLI_BINARIES["claude"] = str(fake_claude(root))
        # Der Agent vergleicht mit „/“; unter Windows greift deshalb nur der exakte Pfad.
        agent.ALLOWED_REPO_ROOTS = (roots,) if LINUX else (str(repo),)
        server = agent.create_http_server("127.0.0.1", 0)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        os.environ.update(
            CONTRACT_BASE_URL=f"http://127.0.0.1:{server.server_address[1]}", CONTRACT_TOKEN=token,
            CONTRACT_REPO_PATH=str(repo), CONTRACT_ORIGIN=str(origin), CONTRACT_SAME_HOST="1",
            CONTRACT_IDLE_FILE=agent.STATE_FILE,
            CONTRACT_KNOWN_DEVIATIONS="status-ohne-token,unbekannter-agent,discard-fremder-branch,"
                                      "faehigkeit-abbrechen,push-ohne-scan",
            CONTRACT_SKIP="" if LINUX else "jobs",
        )
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        result = unittest.main(module="test_contract", argv=["contract", *sys.argv[2:]], exit=False).result
        server.shutdown()
        server.server_close()
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(main())
