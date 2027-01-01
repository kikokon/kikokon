"""Erzeugt die Komponentenliste sbom.cdx.json (CycloneDX) und die Pakettabelle in THIRD_PARTY.md aus Cargo.lock.

    python3 tests/sbom.py            # nach jeder Änderung an Cargo.lock oder den Dockerfiles
    python3 tests/sbom.py --check    # schlägt fehl, wenn etwas davon veraltet ist
"""
import json
import re
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

WORKER = Path(__file__).resolve().parents[1]
TARGETS = ("x86_64-unknown-linux-gnu", "aarch64-unknown-linux-gnu")
HEAD = "| Lizenz | Pakete |\n|---|---|\n"


def packages():
    found = {}
    for target in TARGETS:
        call = ["cargo", "metadata", "--locked", "--format-version", "1", "--filter-platform", target]
        data = json.loads(subprocess.run(call, cwd=WORKER, check=True, capture_output=True).stdout)
        used = {node["id"] for node in data["resolve"]["nodes"]}
        found.update({(p["name"], p["version"]): p for p in data["packages"] if p["id"] in used and p["source"]})
    return [found[key] for key in sorted(found)]


def programs():
    """OpenCode und gitleaks laut Dockerfile; Debian-Pakete führt das Image selbst auf."""
    text = (WORKER / "Dockerfile").read_text(encoding="utf-8")
    for project, version in re.findall(r"\$github/([\w-]+/[\w-]+)/releases/download/v([\d.]+)/", text):
        yield {"type": "application", "name": project.split("/")[1], "version": version, "purl": f"pkg:github/{project}@v{version}",
               "licenses": [{"license": {"id": "MIT"}}]}


def main():
    rows, components = defaultdict(list), list(programs())
    for package in packages():
        name, version, terms = package["name"], package["version"], package["license"].replace("/", " OR ")
        rows[terms].append(f"{name} {version}")
        terms = {"expression": terms} if " " in terms else {"license": {"id": terms}}
        components.append({"type": "library", "name": name, "version": version, "purl": f"pkg:cargo/{name}@{version}", "licenses": [terms]})
    bom = json.dumps({"bomFormat": "CycloneDX", "specVersion": "1.5", "version": 1, "components": components}, indent=2) + "\n"
    notes = (WORKER / "THIRD_PARTY.md").read_text(encoding="utf-8")
    start = notes.index(HEAD) + len(HEAD)
    table = "".join(f"| {terms} | {', '.join(rows[terms])} |\n" for terms in sorted(rows))
    wanted = {"sbom.cdx.json": bom, "THIRD_PARTY.md": notes[:start] + table}
    if sys.argv[1:] != ["--check"]:
        for name, text in wanted.items():
            (WORKER / name).write_text(text, encoding="utf-8", newline="\n")
        return 0
    old = [name for name, text in wanted.items() if not (WORKER / name).exists() or (WORKER / name).read_text(encoding="utf-8") != text]
    if old:
        print(f"Veraltet: {', '.join(old)}. Bitte python3 tests/sbom.py ausführen.", file=sys.stderr)
    return 1 if old else 0


if __name__ == "__main__":
    sys.exit(main())
