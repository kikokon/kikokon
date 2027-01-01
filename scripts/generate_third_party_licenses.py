#!/usr/bin/env python3
"""Erzeugt das Lizenzverzeichnis aus CycloneDX-SBOMs des aktuellen Lockfile-Stands."""

import argparse
import json
from pathlib import Path
import re
import subprocess
from urllib.parse import quote, unquote

ROOT = Path(__file__).resolve().parents[1]
# In den npm-Metadaten dieser Versionen fehlt das aktuelle license-Feld.
REVIEWED_LICENSES = {
    ("fuzzy", "0.1.3"): "MIT",
    ("khroma", "2.1.0"): "MIT",
}


def canonical(name):
    return re.sub(r"[-_.]+", "-", name).lower()


def load_components(sbom, ecosystem):
    if sbom.get("bomFormat") != "CycloneDX":
        raise ValueError(f"{ecosystem}: CycloneDX-SBOM erwartet")
    rows = {}
    for component in sbom["components"]:
        name = component["name"]
        if ecosystem == "npm":
            # cyclonedx-npm verwendet group, npm sbom den vollständigen Namen.
            purl = component.get("purl", "")
            if purl.startswith("pkg:npm/"):
                name = unquote(purl.removeprefix("pkg:npm/").rsplit("@", 1)[0])
            elif component.get("group") and not name.startswith("@"):
                name = f'{component["group"]}/{name}'
        else:
            name = canonical(name)
        version = component["version"]
        key = (name, version)
        licenses = []
        for entry in component.get("licenses") or []:
            license_info = entry.get("license") or {}
            value = entry.get("expression") or license_info.get("id") or license_info.get("name")
            if value:
                licenses.append(value)
        license_name = REVIEWED_LICENSES.get(key) if ecosystem == "npm" else None
        if not license_name:
            license_name = " / ".join(sorted(set(licenses)))
        if ecosystem == "npm":
            source = f"https://www.npmjs.com/package/{quote(name, safe='@/')}/v/{quote(version)}"
        else:
            source = f"https://pypi.org/project/{quote(name)}/{quote(version)}/"
        if key in rows and rows[key] != (license_name, source):
            raise ValueError(f"Widersprüchliche Lizenzangaben: {name} {version}")
        rows[key] = (license_name, source)
    return rows


def backend_lock(root):
    pairs = set()
    for filename in ("requirements.lock", "requirements-organisation.lock"):
        for line in (root / "backend" / filename).read_text().splitlines():
            match = re.match(r"^([\w.-]+)(?:\[[^]]+\])?==([^\s;\\]+)", line)
            if match:
                pairs.add((canonical(match[1]), match[2]))
    return pairs


def frontend_lock(root):
    lock = json.loads((root / "frontend/package-lock.json").read_text())
    return {
        (entry.get("name", path.rsplit("node_modules/", 1)[-1]), entry["version"])
        for path, entry in lock["packages"].items() if path
    }


def npm_sbom(root):
    sbom = json.loads(subprocess.check_output(
        ["npm", "sbom", "--sbom-format", "cyclonedx", "--package-lock-only", "--legacy-peer-deps"],
        cwd=root / "frontend", text=True,
    ))
    # npm sbom muss wegen der Excalidraw/React-Peer-Konflikte mit --legacy-peer-deps
    # laufen. npm lässt dabei reine Peer-Pakete aus. Ihre Lockfile-Metadaten ergänzen.
    lock = json.loads((root / "frontend/package-lock.json").read_text())
    present = load_components(sbom, "npm")
    for path, entry in lock["packages"].items():
        if not entry.get("peer"):
            continue
        name = entry.get("name", path.rsplit("node_modules/", 1)[-1])
        version = entry["version"]
        if (name, version) not in present:
            sbom["components"].append({
                "type": "library", "name": name, "version": version,
                "purl": f"pkg:npm/{quote(name, safe='/')}@{version}",
                "licenses": [{"license": {"name": entry.get("license")}}],
            })
    return sbom


def check_rows(rows, expected, label):
    if not expected or set(rows) != expected:
        raise ValueError(f"{label}: SBOM und Lockfile weichen ab. "
                         f"Fehlend: {sorted(expected - rows.keys())}; "
                         f"zusätzlich: {sorted(rows.keys() - expected)}")
    for key, (license_name, _) in rows.items():
        if not license_name or license_name.upper() in {"UNKNOWN", "NOASSERTION", "NONE", "UNLICENSED"}:
            raise ValueError(f"{label}: Lizenz für {key} klären")


def render_table(rows, title):
    lines = [f"## {title}", "", "| Paket | Version | Lizenz | Quelle |",
             "|---|---|---|---|"]
    for (name, version), (license_name, source) in sorted(rows.items()):
        lines.append(f"| {name} | {version} | {license_name.replace('|', '&#124;')} | [Paketquelle]({source}) |")
    return "\n".join(lines)


def generate(root, backend_sbom, frontend_sbom):
    backend = load_components(backend_sbom, "pypi")
    frontend = load_components(frontend_sbom, "npm")
    # cyclonedx-py requirements kennt keine Lizenzmetadaten. Die geprüfte
    # Backend-SBOM ergänzt diese ausschließlich für die exakt gleiche Version.
    reviewed = load_components(json.loads(
        (root / "scripts/third-party-backend.cdx.json").read_text()
    ), "pypi")
    for key, (license_name, source) in backend.items():
        if not license_name and key in reviewed:
            backend[key] = (reviewed[key][0], source)
    check_rows(backend, backend_lock(root), "Backend")
    check_rows(frontend, frontend_lock(root), "Frontend")
    decisions = (root / "scripts/third-party-license-decisions.md").read_text().strip()
    fonts = (root / "frontend/public/third-party-font-licenses.md").read_text().strip()
    return "\n\n".join([
        "# Drittanbieter-Lizenzen / Third-party licenses",
        "Automatisch mit `scripts/generate_third_party_licenses.py` aus den CycloneDX-SBOMs erzeugt. "
        "Erfasst direkte und transitive Abhängigkeiten einschließlich Entwicklungs- und optionaler "
        "Plattformpakete sowie des Organisationsprofils. Drittanbieter behalten ihre jeweiligen "
        "Lizenzen. Die Paketquellen führen zur jeweiligen Version mit den Originalhinweisen.",
        decisions,
        fonts,
        render_table(backend, "Backend (PyPI)"),
        render_table(frontend, "Frontend (npm)"),
    ]) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sbom-backend", type=Path, default=ROOT / "scripts/third-party-backend.cdx.json")
    parser.add_argument("--sbom-frontend", type=Path)
    parser.add_argument("--output", type=Path, default=ROOT / "THIRD_PARTY_LICENSES.md")
    parser.add_argument("--check", action="store_true", help="Prüft das eingecheckte Verzeichnis")
    args = parser.parse_args()
    try:
        backend = json.loads(args.sbom_backend.read_text())
        if args.sbom_frontend:
            frontend = json.loads(args.sbom_frontend.read_text())
        else:
            frontend = npm_sbom(ROOT)
        report = generate(ROOT, backend, frontend)
        if args.check:
            if args.output.read_text() != report:
                raise ValueError("Lizenzverzeichnis veraltet. Skript erneut ausführen.")
        else:
            args.output.write_text(report, encoding="utf-8")
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as exc:
        parser.exit(1, f"Lizenzverzeichnis: {exc}\n")


if __name__ == "__main__":
    main()
