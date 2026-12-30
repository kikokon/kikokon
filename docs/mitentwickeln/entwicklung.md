# Entwicklung und Pflege

KIKokon ohne Docker starten beschreibt die [Installation, Abschnitt 2](../installation.md#2-profil-entwicklung-eigener-pc).
Hier steht, was beim Ändern von Abhängigkeiten und Images zu tun ist. Ablauf und Stil für Beiträge stehen in
[CONTRIBUTING.md](../../CONTRIBUTING.md).

## Prüfen

```bash
(cd backend && python manage.py check && python manage.py test)
(cd frontend && npm run verify)
```

## Dateinamen in der Doku

Markdown-Dateien im ganzen Repository und Ordner unter `docs/` heißen klein, Wörter mit Bindestrich, ohne Unterstriche und mit
umschriebenen Umlauten, die Sprache steht vor der Endung: `docs/betrieb/log-weiterleitung.md`, `docs/installation.en.md`. Groß bleiben übliche Namen wie
`README.md` oder `CHANGELOG.md`. Ein Test (`backend/config/tests_public_docs.py`) prüft das und nennt den richtigen Namen.

## Python-Abhängigkeiten ändern

Direkte Abhängigkeiten stehen in `backend/requirements.txt`. Nach einer Änderung beide Lockfiles mit uv unter Python 3.12
erneuern und gemeinsam einchecken:

```bash
cd backend
uv pip compile --python-version 3.12 --universal --generate-hashes --only-binary=:all: requirements.txt -o requirements.lock
uv pip compile --python-version 3.12 --universal --generate-hashes --only-binary=:all: --constraint requirements.lock requirements-organisation.in -o requirements-organisation.lock
```

Beide Lockfiles sind inhaltsgleich. Das zweite bleibt für bestehende Build-Aufrufe.

## Bilder und Content-Security-Policy

Die Regel `img-src 'self' data:` in frontend/index.html erlaubt nur Bilder der eigenen Adresse und
eingebettete Bilder. Fremde Bilder in Markdown erscheinen als Link „externes Bild laden“ und werden erst nach einem Klick in
einem neuen Tab geöffnet.

## Build-Pins aktualisieren

Pin-Updates erfolgen gemeinsam in einem Pull-Request. Die CI prüft die Referenzen
mit `python3 scripts/ci_build_pins.py` auch vor dem Image-Build.

1. Für ein neues Basis- oder CI-Image den gewünschten Tag mit `docker buildx imagetools inspect <image:tag>` auflösen. Den Digest des **Manifest-Index** mit `linux/amd64` und `linux/arm64` als `image:tag@sha256:…` in den Dockerfiles, Forgejo-Workflows bzw. beiden Compose-Dateien übernehmen. Das gilt auch für Watchtower, QEMU/binfmt und BuildKit. Die Anwendungstags für Stage und Prod werden weiterhin über die Release-Freigabe gesteuert.
2. Beim Backend-Image den Debian-Snapshot und die expliziten Paketversionen in `docker/backend.Dockerfile` gemeinsam aktualisieren. Die Paketversionen für beide Architekturen gegen den datierten Debian- und Security-Snapshot prüfen (`apt-cache policy`). Die APT-Signaturprüfung bleibt aktiv.
3. Actions auf den vollständigen Commit-SHA des gewählten Releases setzen (`git ls-remote <Action-Repository> 'refs/tags/<Version>*'`, bei annotierten Tags den dereferenzierten Commit verwenden). Alle Workflows und CI-Vorlagen aktualisieren. Für Python in der CI, Docker CLI, Buildx und gitleaks stehen Release-Version und architekturspezifische SHA256-Prüfsummen in `scripts/install-worker-python.sh`, `scripts/ci_docker_tools.sh` und `scripts/ci_secret_scan.sh`. Beide Linux-Archive anhand der jeweiligen offiziellen Release-Quellen prüfen und die Pins gemeinsam ändern.
4. Die Python-Audit-Werkzeuge über `.forgejo/requirements-audit.in` pflegen und das Lockfile mit `uv pip compile --python-version 3.12 --universal --generate-hashes --only-binary=:all: .forgejo/requirements-audit.in -o .forgejo/requirements-audit.lock` neu erzeugen. Das npm-SBOM-Werkzeug in `.forgejo/audit-npm/package.json` exakt versionieren und mit `npm install --prefix .forgejo/audit-npm --package-lock-only --ignore-scripts` das Lockfile aktualisieren. Bei Frontend-Abhängigkeitsänderungen das Lockfile mit `npm install --package-lock-only --legacy-peer-deps` im Frontend-Ordner aktualisieren. CI und Docker verwenden `npm ci`; die Peer-Option berücksichtigt die bestehenden React/Excalidraw-Peer-Konflikte.
5. Pins, Backend- und Frontend-Prüfungen ausführen und die beiden Images für beide Architekturen bauen, bevor der PR freigegeben wird:

   ```bash
   python3 scripts/ci_build_pins.py
   (cd backend && python manage.py check && python manage.py test)
   (cd frontend && npm run verify)
   docker buildx build --platform linux/amd64,linux/arm64 --build-context doctor=tools/kikokon-doctor -f docker/backend.Dockerfile backend
   docker buildx build --platform linux/amd64,linux/arm64 -f docker/frontend.Dockerfile .
   ```

## Drittanbieter-Lizenzen

THIRD_PARTY_LICENSES.md enthält das Lizenzverzeichnis der gesperrten Backend- und Frontend-Abhängigkeiten, die Lizenzentscheidungen und die Schriftlizenzen. Aktualisieren und prüfen mit Python 3 und npm 10 (ohne Netzwerk):

```bash
python3 scripts/generate_third_party_licenses.py
python3 scripts/generate_third_party_licenses.py --check
```

Die Frontend-SBOM wird aus `package-lock.json` erzeugt. Die Backend-SBOM `scripts/third-party-backend.cdx.json` enthält die geprüften Lizenzmetadaten beider Python-Lockfiles (einschließlich der optionalen Organisationsabhängigkeiten). Bei Backend-Updates die SBOM mit `cyclonedx-py requirements backend/requirements-organisation.lock --of JSON -o /tmp/sbom-backend.cdx.json` aktualisieren und die Lizenzfelder anhand der jeweiligen Wheel-`METADATA` und Lizenzdateien ergänzen. Unbekannte Lizenzen und Abweichungen zwischen SBOM und Lockfiles führen zum Abbruch. Alternativ können beide CycloneDX-Dateien mit `--sbom-backend` und `--sbom-frontend` übergeben werden. Änderungen an Lizenzentscheidungen und Schriften in `scripts/third-party-license-decisions.md` und `frontend/public/third-party-font-licenses.md` pflegen.

`scripts/export-public.sh` erzeugt das Verzeichnis erneut aus dem exportierten Commit. Der Export enthält außerdem die Schriftlizenzdatei, die Vite bei jedem Frontend-Build als statische Datei ausliefert.
