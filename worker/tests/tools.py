"""Lädt OpenCode, gitleaks und Claude Code in den Versionen und mit den Prüfsummen aus den Dockerfiles, nur für x86-64.

    python3 tests/tools.py ZIELORDNER

Damit laufen die Tests mit den echten Programmen auch ohne Docker, etwa in der CI.
"""
import hashlib
import io
import re
import sys
import tarfile
from pathlib import Path
from urllib.request import urlopen

WORKER = Path(__file__).resolve().parents[1]


def download(url, checksum):
    with urlopen(url, timeout=300) as answer:
        data = answer.read()
    if hashlib.sha256(data).hexdigest() != checksum:
        sys.exit(f"Falsche Prüfsumme: {url}")
    return data


def main():
    target = Path(sys.argv[1])
    target.mkdir(parents=True, exist_ok=True)
    for file, names in (("Dockerfile", ("opencode", "gitleaks")), ("Dockerfile.claude", ("claude",))):
        text = (WORKER / file).read_text(encoding="utf-8").replace("$github", "https://github.com").replace("$arch", "x64")
        # Auch andere Schritte unterscheiden die Architektur. Gesucht ist der Block mit der Prüfsumme.
        blocks = "\n".join(re.findall(r"\bamd64\)(.*?);;", text, re.DOTALL))
        for name in names:
            checksum = re.search(rf"\b(?:{name}|sum)=([0-9a-f]{{64}})", blocks)[1]
            url = re.search(rf'"(https://[^"]+/{name}[^"/]*)"', text)[1]
            data = download(url, checksum)
            if url.endswith(".tar.gz"):
                with tarfile.open(fileobj=io.BytesIO(data)) as archive:
                    data = archive.extractfile(name).read()
            (target / name).write_bytes(data)
            (target / name).chmod(0o755)
            print(f"{name}: {url}")


if __name__ == "__main__":
    main()
