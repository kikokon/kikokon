<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/brand/01-Logo/KIKokon-mit-Claim-dark.svg">
    <img src="docs/brand/01-Logo/KIKokon-mit-Claim-light.svg" alt="KIKokon – Viele Fäden. Ein Ergebnis." width="420">
  </picture>
</p>

<p align="center"><strong>Viele Fäden. Ein Ergebnis.</strong></p>

<p align="center"><a href="README.md">English</a> · <b>Deutsch</b></p>

KIKokon ist eine selbst gehostete Plattform für den gesamten Software-Lebenszyklus, von der ersten Idee bis zum Release.
KI-Agenten setzen Tasks in einer abgeschotteten Sandbox um und öffnen Pull-Requests; Menschen behalten die Hoheit
und entscheiden über Code-Review, CI und Release-Freigabe, was tatsächlich ausgeliefert wird.

<p align="center">
  <img src="docs/screenshots/kikokon/readme-taskboard.png" alt="KIKokon-Aufgabenboard mit neutralen Beispieldaten" width="900">
</p>

## Schnellstart

Voraussetzungen: ein 64-Bit-Linux- oder macOS-Rechner (unter Windows: WSL 2) mit Docker Engine und Compose-Plugin
(`docker compose version` v2.20 oder neuer), freie Ports `80` und `8000` sowie `git` und `openssl`.
Der Stack nutzt SQLite; weitere Software ist nicht nötig.

```bash
git clone https://github.com/kikokon/kikokon.git
cd kikokon

# Geheimnisse liegen außerhalb des Klons und werden nie eingecheckt.
cat > ../kikokon.env <<EOF
WATCHTOWER_API_TOKEN=$(openssl rand -hex 32)
WEBHOOK_SECRET=$(openssl rand -hex 32)
DJANGO_SECRET_KEY=$(openssl rand -hex 50)
EOF

docker compose --env-file ../kikokon.env -f docker/docker-compose.yml up -d
```

Damit werden die Multi-Arch-Images (`linux/amd64`, `linux/arm64`) von `ghcr.io/kikokon` geladen. Wer die Images
stattdessen aus dem Quellcode bauen will, hängt an den letzten Befehl `--build` an (auf einem Raspberry Pi 10–20 Minuten).

Prüfen, neutrales Beispielprojekt anlegen und [http://localhost/](http://localhost/) öffnen:

```bash
curl http://localhost:8000/api/v1/health          # {"status": "ok", ...}
docker exec kikokon-backend python manage.py seed_demo
```

Die API-Dokumentation liegt unter [http://localhost:8000/api/v1/docs](http://localhost:8000/api/v1/docs).
Bevor andere Geräte im Netz die Instanz erreichen, unter *Einstellungen › Schreibschutz der API* den Schreibschutz einschalten.

**Weiter:** [docs/INSTALLATION.md](docs/INSTALLATION.md) beschreibt PostgreSQL, die private Konfigurationsdatei,
Raspberry Pi 4/5, Portainer, Updates per Watchtower, Sicherung und die lokale Entwicklung ohne Docker.
Den optionalen KI-Worker für Agentenläufe, Builds und Vorschauen beschreibt [docs/worker-setup.md](docs/worker-setup.md).

## Funktionen

- **Projekte, Threads und Tasks:** Feature-Threads bündeln User Stories und Tasks; Projektziele und
  Architekturregeln werden an jeden Task und jeden KI-Lauf weitergegeben.
- **KI-Agenten in der Sandbox:** Claude Code, Codex, Gemini oder lokale Modelle über Ollama arbeiten in einem
  eigenen Git-Worktree auf einem getrennten Worker-Host und öffnen einen Pull-Request. Läufe sind asynchron und
  mit Prompt-Historie protokolliert.
- **Menschen entscheiden:** Review, CI-Ergebnisse und Testmetriken stehen am Task; gemergte Pull-Requests
  bleiben im Review, bis der Product Owner ein Release für eine Stage freigibt.
- **Releases und Stages:** Releasepläne, Test- und Produktions-Stage, Rückweg auf ein früheres Release
  und ein leicht lesbarer Änderungsbericht für Endanwender.
- **Code-Karte und Spezifikationen:** Repository-Überblick, Spezifikationen, Whiteboard und Dokumentation
  direkt bei den zugehörigen Tasks.
- **Qualität und Compliance:** SBOM- und Schwachstellenübersicht, Verarbeitungsverzeichnis und Service Desk, an den sich beliebige Ticketsysteme per Webhook anbinden lassen.
- **Selbst gehostet und offen:** Django und React, SQLite oder PostgreSQL, läuft auf einem Raspberry Pi ebenso
  wie auf einem Server; angebunden an Forgejo und Forgejo Actions.

### Ticketsysteme per Webhook anbinden

Jedes Ticketsystem bzw. jeder Service Desk kann per Webhook mit KIKokon reden. Eingehende Tickets
landen unter `/servicedesk`; KIKokon legt daraus einen Entwicklungs-Task an und erkennt wiederholte
Zustellungen derselben Ticket-ID (kein doppelter Task). Standard ist der generische JSON-Adapter:

```bash
curl -X POST https://kikokon.example.org/api/v1/servicedesk/webhook/generic \
  -H "Content-Type: application/json" \
  -H "X-Webhook-Secret: $WEBHOOK_SECRET" \
  -d '{
        "external_ticket_id": "TICKET-2026-0042",
        "title": "Export schlägt bei Umlauten fehl",
        "description": "Beim CSV-Export bricht der Download mit HTTP 500 ab.",
        "reporter": {"email": "melder@example.org"},
        "priority": "high",
        "type": "incident"
      }'
```

- Endpunkt: `POST /api/v1/servicedesk/webhook/{adapter}`, abgesichert über den Header `X-Webhook-Secret`
  (gleicher Wert wie `WEBHOOK_SECRET`).
- Der generische Adapter versteht auch `ticket_id`/`id`, `subject`/`summary`, `body`/`message`,
  `severity`/`priority` und `metadata` als vorbefüllten Kontext; die Feldnamen lassen sich damit
  meist direkt in der Webhook-Konfiguration des Ticketsystems abbilden.
- Weitere Adapter für ein bestimmtes Format lassen sich als Modul in
  `backend/apps/servicedesk/adapters/optional/` ergänzen (Liste `ADAPTERS`); sie sind dann unter
  `/api/v1/servicedesk/webhook/<kennung>` erreichbar. `GET /api/v1/servicedesk/adapters` listet alle
  registrierten Adapter mit Beispiel-Nutzdaten.

## Dokumentation

| Thema | Dokument |
| :--- | :--- |
| Installation (SQLite, PostgreSQL, Raspberry Pi, Portainer) | [docs/INSTALLATION.md](docs/INSTALLATION.md) |
| KI-Worker | [docs/worker-setup.md](docs/worker-setup.md) |
| Betrieb, CI, öffentlicher Export und Pflege | [Abschnitt „Betrieb und Pflege“](#betrieb-und-pflege) |
| Container-Vorlagen und Umgebungsvariablen | [deploy/compose.env.example](deploy/compose.env.example), [openshift/README.md](openshift/README.md) |
| Brandkit | [docs/brand/README.md](docs/brand/README.md) |
| Architekturentscheidungen (ADRs) | [docs/entscheidungen/](docs/entscheidungen/README.md) |

## Mitwirken

Beiträge sind willkommen: Fehlermeldungen, Doku-Verbesserungen und Pull-Requests. Ablauf, Code-Stil, Tests und
DCO-Sign-off stehen in [CONTRIBUTING.md](CONTRIBUTING.md) (English/Deutsch), die Arbeit von Hand in der IDE in
[docs/CONTRIBUTING-manuell.md](docs/CONTRIBUTING-manuell.md). Vorlagen für [Issues](.github/ISSUE_TEMPLATE/) und
[Pull-Requests](.github/pull_request_template.md) sowie die Pflicht-Reviewer in [CODEOWNERS](.github/CODEOWNERS)
liegen unter `.github/`. Wie Fremd-PRs geprüft und übernommen werden, beschreibt
[docs/BEITRAEGE_UEBERNEHMEN.md](docs/BEITRAEGE_UEBERNEHMEN.md).
Für alle Beteiligten gilt der [Verhaltenskodex](CODE_OF_CONDUCT.md). Fragen und Ideen sind in den
[GitHub Discussions](https://github.com/kikokon/kikokon/discussions) willkommen; die Änderungen je Release stehen in
[CHANGELOG.md](CHANGELOG.md).

## Sicherheit

Sicherheitslücken bitte vertraulich über den in [SECURITY.md](SECURITY.md) beschriebenen Meldeweg melden, nie als
öffentliches Issue. Tokens und Secrets gehören ausschließlich in Umgebungsvariablen; die Vorlagen unter `deploy/`
enthalten nur Platzhalter.

## Lizenz

Der Quellcode steht unter der [EUPL 1.2](LICENSE). Name, Logo und Markenassets sind gemäß [NOTICE](NOTICE) und der
[Markenrichtlinie](TRADEMARKS.md) von der EUPL ausgenommen. Das freigegebene [Brandkit](docs/brand/README.md) enthält
die Markenassets und Schriftlizenz. Die Lizenzen der Drittanbieter stehen in [THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md).

---

## Betrieb und Pflege

### Lokale Entwicklung ohne Docker

Die ausführliche Anleitung für das Profil `entwicklung` steht in [docs/INSTALLATION.md](docs/INSTALLATION.md). Kurzfassung:

#### Backend aus dem Quellcode (Python 3.12)
```bash
cd backend
python -m venv venv
# Windows:
venv\Scripts\activate
# Linux/macOS:
source venv/bin/activate

python -m pip install --only-binary=:all: --require-hashes -r requirements.lock
python manage.py migrate
python manage.py runserver 0.0.0.0:8000
```

Die direkten Python-Abhängigkeiten stehen in `backend/requirements.txt`.
Bei einer Änderung beide Lockfiles mit uv unter Python 3.12 aktualisieren und gemeinsam einchecken:

```bash
cd backend
uv pip compile --python-version 3.12 --universal --generate-hashes --only-binary=:all: requirements.txt -o requirements.lock
uv pip compile --python-version 3.12 --universal --generate-hashes --only-binary=:all: requirements-organisation.in -o requirements-organisation.lock
```

Seit TW-497 enthält `requirements.txt` den PostgreSQL-Treiber `psycopg[binary]`; `requirements.lock` und
`requirements-organisation.lock` sind damit inhaltsgleich (das zweite bleibt für bestehende Build-Aufrufe).
Die Wahl zwischen SQLite und PostgreSQL samt Umzug beschreibt
[docs/INSTALLATION.md](docs/INSTALLATION.md#33-datenbank-wählen), das Profil `organisation`
[docs/ORGANISATION_BETRIEB.md](docs/ORGANISATION_BETRIEB.md).
- **OpenAPI / Swagger Dokumentation:** [http://localhost:8000/api/v1/docs](http://localhost:8000/api/v1/docs)
- **Health Check:** [http://localhost:8000/api/v1/health](http://localhost:8000/api/v1/health)

#### Frontend aus dem Quellcode (React 19 + PrimeReact)
```bash
cd frontend
npm ci --legacy-peer-deps
npm run dev
```
Das Frontend ist erreichbar unter [http://localhost:3000](http://localhost:3000).

### Bildquellen und Content-Security-Policy (TW-463)

Markdown-Bilder von der eigenen Herkunft (gleiches Schema, Host und Port), etwa Anhänge und Entwurfsbilder, werden direkt angezeigt. Externe HTTP(S)-Bilder erscheinen als Link „externes Bild laden“, der das Ziel erst beim Anklicken in einem neuen Tab ohne Referrer öffnet.
Die Content-Security-Policy `img-src 'self' data:` in [frontend/index.html](frontend/index.html) gilt für die Vite-Entwicklungsumgebung sowie die ausgelieferte SPA in allen Betriebsprofilen. Sie beschränkt Bildanfragen auf die eigene Herkunft und eingebettete `data:`-URLs, etwa für lokale Screenshot-Vorschauen und Branding.

### CI/CD und GitHub-Mirror

GitHub dient ausschließlich als Repository-Spiegel; gemergt wird nur auf Forgejo.
Auf GitHub läuft einzig [pr-check.yml](.github/workflows/pr-check.yml) für Pull-Requests (auch aus Forks):
DCO-Sign-off, Backend- und Frontend-Prüfung auf von GitHub gehosteten Runnern, ohne Secrets und nur mit Leserechten (TW-488).
Wie Fremd-PRs geprüft und übernommen werden, beschreibt [docs/BEITRAEGE_UEBERNEHMEN.md](docs/BEITRAEGE_UEBERNEHMEN.md).
Die CI/CD läuft über Forgejo Actions:

- `ci-cd.yml` (nur im privaten Repository) führt Backend- und Frontend-Prüfungen sowie Security-Audits aus (Pull-Requests nur aus dem eigenen Repository, nie aus Forks), baut Container-Images für `main` und Hotfix-Branches und aktualisiert bei Builds auf `main` die isolierte Test-Stage.
- `.forgejo/workflows/secret-history.yml` prüft im privaten Repository wöchentlich die Git-Historie auf Secrets.
- `.forgejo/workflows/public-export.yml` prüft im privaten Repository bei manuellem Aufruf den öffentlichen Export auf private Bezüge.

#### Öffentlicher Export (TW-439)

```bash
bash scripts/export-public.sh /pfad/zum/leeren/ziel                # exportiert main, Archiv /pfad/zum/leeren/ziel.tar.gz
bash scripts/export-public.sh --ref HEAD --no-archive /tmp/export   # wie in der CI
bash scripts/export-public.sh --run-tests /pfad/zum/leeren/ziel     # zusätzlich Backend-Tests und npm run verify im Exportbaum
bash scripts/export-public.sh --roadmap-veraltet-ok /tmp/export     # veraltete docs/ROADMAP.md nur als Warnung melden
```

Das Skript exportiert den eingecheckten Stand ohne Git-Historie und ohne die Pfade aus `scripts/public-exclude.txt`. Danach prüft es den Baum mit `scripts/ci_public_scan.py` und bricht bei privaten Bezügen ohne Archiv ab. Das reproduzierbare `.tar.gz` dient als Inhalt des ersten Commits im öffentlichen Repository. Das Skript pusht nichts, ändert keine Remotes und legt kein Repository an.

Vor dem Export prüft das Skript die Themen-Roadmap (TW-510): Das Stand-Datum in `docs/ROADMAP.md` (*Last updated*) und `docs/ROADMAP.de.md` (*Stand*) muss in beiden Dateien gleich sein, darf nicht vor dem letzten Release-Tag `vX.Y.Z` im exportierten Stand liegen und höchstens 60 Tage vor dem Commit-Datum des Export-Refs. Sonst bricht der Export mit Hinweis ab; `--roadmap-veraltet-ok` lässt ihn bewusst mit Warnung weiterlaufen. Das Skript erzeugt den Roadmap-Text nicht selbst, es arbeitet offline auf dem Git-Stand. Der Inhalt der Roadmap läuft wie jede andere Datei durch den Export-Scan.

#### Build-Pins aktualisieren (TW-467)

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
   docker buildx build --platform linux/amd64,linux/arm64 -f docker/backend.Dockerfile backend
   docker buildx build --platform linux/amd64,linux/arm64 -f docker/frontend.Dockerfile .
   ```

### Drittanbieter-Lizenzen (TW-468)

[THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md) enthält das Lizenzverzeichnis der gesperrten Backend- und Frontend-Abhängigkeiten, die Lizenzentscheidungen und die Schriftlizenzen. Aktualisieren und prüfen mit Python 3 und npm 10 (ohne Netzwerk):

```bash
python3 scripts/generate_third_party_licenses.py
python3 scripts/generate_third_party_licenses.py --check
```

Die Frontend-SBOM wird aus `package-lock.json` erzeugt. Die Backend-SBOM `scripts/third-party-backend.cdx.json` enthält die geprüften Lizenzmetadaten beider Python-Lockfiles (einschließlich der optionalen Organisationsabhängigkeiten). Bei Backend-Updates die SBOM mit `cyclonedx-py requirements backend/requirements-organisation.lock --of JSON -o /tmp/sbom-backend.cdx.json` aktualisieren und die Lizenzfelder anhand der jeweiligen Wheel-`METADATA` und Lizenzdateien ergänzen. Unbekannte Lizenzen und Abweichungen zwischen SBOM und Lockfiles führen zum Abbruch. Alternativ können beide CycloneDX-Dateien mit `--sbom-backend` und `--sbom-frontend` übergeben werden. Änderungen an Lizenzentscheidungen und Schriften in `scripts/third-party-license-decisions.md` und `frontend/public/third-party-font-licenses.md` pflegen.

`scripts/export-public.sh` erzeugt das Verzeichnis erneut aus dem exportierten Commit. Der Export enthält außerdem die Schriftlizenzdatei, die Vite bei jedem Frontend-Build als statische Datei ausliefert.

### Themen-Roadmap `docs/ROADMAP.md` (TW-510)

[docs/ROADMAP.de.md](docs/ROADMAP.de.md) und die englische Fassung [docs/ROADMAP.md](docs/ROADMAP.md) beschreiben die Vorhaben in vier Abschnitten (*Jetzt*, *Als Nächstes*, *Später*, *Ideen und Konzepte*) mit je ein bis zwei Sätzen zum Nutzen, ohne Taskdetails, Sprints oder Termine. Gepflegt wird von Hand; beim Release-Abschluss gehört „Roadmap prüfen und Stand-Datum aktualisieren“ zur Checkliste in [CONTRIBUTING.md](CONTRIBUTING.md).

Einen Entwurf erzeugt KIKokon aus offenen Releases (*Jetzt*), Backlog-Themen (Threads und Tasks ohne offenes Release; Priorität hoch oder kritisch → *Als Nächstes*, sonst *Später*) und offenen Konzept-Threads (*Ideen und Konzepte*). Verwendet werden nur Titel bzw. der öffentliche Titel und das Feld „Öffentliche Kurzbeschreibung“ an Thread, Task oder Release, nie Beschreibungen, Ziele, Task-Schlüssel oder Versionen. Jede Zeile läuft durch den Filter der öffentlichen Roadmap; ein Treffer verhindert Schreiben und Pull-Request.

```bash
cd backend && python manage.py roadmap_entwurf --project KIKokon --output-dir ..   # schreibt docs/ROADMAP.md und docs/ROADMAP.de.md
cd backend && python manage.py roadmap_entwurf --pull-request                       # eigener Zweig mit Pull-Request nach main (eigene Instanz)
```

In der Oberfläche: *Einstellungen → Öffentliche Roadmap → Roadmap-Entwurf* (aktives Projekt, nur PRODUCT_OWNER und ADMIN) zeigt den Entwurf und schlägt ihn auf Knopfdruck als Pull-Request vor. Gemergt wird nie automatisch: Ein Mensch prüft, fasst Themen zusammen, übersetzt die englische Fassung und mergt.

### Öffentliche Roadmap (TW-479)

Die Datei `ROADMAP.md` zeigt der Community, woran gearbeitet wird. Sie entsteht nur aus freigegebenen Einträgen:

1. **Anwendung freigeben:** In *Anwendungen → Bearbeiten* die Einstellung „Öffentliche Roadmap“ setzen (Standard aus). Tasks und Releases anderer Anwendungen sind technisch ausgeschlossen, auch wenn sie als öffentlich markiert wären. Ihre Namen gelten zusätzlich als Sperrwörter.
2. **Text freigeben:** Nur bei freigegebenen Anwendungen zeigen Task-Dialog und Releaseplan den Bereich „Öffentliche Roadmap“ mit öffentlichem Titel, Kurzbeschreibung (1–3 Sätze, höchstens 600 Zeichen) und „Öffentlich“. „Öffentlichen Text vorschlagen“ startet einen KI-Lauf im Hintergrund (unter KI-Läufe sichtbar). Der Vorschlag wird nur auf Klick übernommen. Ohne „Öffentlich“ und Kurzbeschreibung erscheint ein Eintrag nicht. „Öffentlich“ setzen dürfen nur PRODUCT_OWNER und ADMIN.
3. **Aufbau:** Releases in Planungsreihenfolge (Reihenfolge, Zieldatum, Anlage) mit Status *Geplant*, *In Arbeit* oder *Ausgeliefert am …*. Darunter stehen die freigegebenen Tasks des Releases mit Titel und Kurztext, ohne Task-Nummern, Links oder Story Points. Öffentliche Tasks ohne öffentliches Release stehen unter „Weitere Vorhaben“.
4. **Sicherheitsnetz:** Vor dem Schreiben prüft ein Filter jede Zeile auf private IP-Adressen, interne Hostnamen (z. B. `*.local`, `*.lan`, `localhost` sowie Forgejo-, Registry-, Worker-, LiteLLM-, Stage- und `DEPLOY_ALLOWED_HOSTS`-Adressen) und auf die Sperrwortliste unter *Einstellungen → Öffentliche Roadmap*. Ein Treffer bricht ab und nennt Zeile, Spalte und Quelle.
5. **Vorschau und Export:** *Einstellungen → Öffentliche Roadmap → Vorschau erzeugen* zeigt die Datei samt Treffern (Download nur ohne Treffer). Für den öffentlichen Export die Datei auf dem System mit der Datenbank erzeugen und an das Exportskript übergeben:

```bash
cd backend && python manage.py export_roadmap --output /tmp/ROADMAP.md   # bricht bei Treffern mit Exit-Code 1 ab
ROADMAP_FILE=/tmp/ROADMAP.md bash scripts/export-public.sh /pfad/zum/leeren/ziel
```

Stage-Deployments von verwalteten Projekten werden explizit durch den PO über ProjectRelease freigegeben.


### Deployment mit Portainer (z. B. Raspberry Pi)

#### Schritt 0 (vor dem Update): Konfiguration auf den Pi legen

Das Backend bringt ausschließlich neutrale Standardwerte ohne Heimnetz-Adressen, MAC-Adresse oder Kontonamen mit. **Vor dem ersten Start oder vor einem Update** muss deshalb die private Heimserver-Konfiguration auf dem Pi liegen:

1. **Vorlage übernehmen:** Kopiere [deploy/config.example.yaml](deploy/config.example.yaml) in eine private Datei außerhalb des Git-Repositories (z. B. `config.yaml` im persistenten Daten-Volume `/app/data/config.yaml` oder als Read-only-Bind-Mount `/etc/kikokon/config.yaml`).
2. **Eigene Werte eintragen:** Trage dort Profil (`KIKOKON_PROFILE: heimserver`), Stufe (`KIKOKON_STAGE: produktion`), `DJANGO_ALLOWED_HOSTS`, `CORS_ALLOWED_ORIGINS`, `FORGEJO_BASE_URL`, `REGISTRY_BASE_URL`, `REGISTRY_NAMESPACE`, `OLLAMA_BASE_URL`, `DEPLOY_ALLOWED_HOSTS` sowie ggf. `WORKER_HOST`, `WORKER_MAC` und `WORKER_BROADCAST` ein (frühere Variablennamen werden übergangsweise noch gelesen, siehe [docs/TW-493_WORKER_NEUTRAL.md](docs/TW-493_WORKER_NEUTRAL.md)).
3. **Secrets getrennt halten:** Zugangsdaten und Tokens (`FORGEJO_API_TOKEN`, `WEBHOOK_SECRET`, `WATCHTOWER_API_TOKEN`, `WORKER_TOKEN`, `KIKOKON_SECRETS_KEY`) bleiben ausschließlich in den Portainer-Umgebungsvariablen und werden niemals ins Git-Repository eingecheckt.
4. **Pfad im Stack hinterlegen:** Setze in Portainer beim Backend `KIKOKON_PROFILE=heimserver` und `KIKOKON_CONFIG_FILE=/app/data/config.yaml` (bzw. deinen gewählten Pfad). Die Vorrangregel lautet: **Umgebung > Datei > Profil > neutraler Standard**.

#### Stack in Portainer anlegen bzw. aktualisieren

1. Stelle sicher, dass die Konfiguration wie oben beschrieben auf dem Pi liegt (**Konfiguration auf den Pi legen** vor dem Update).
2. Navigiere in Portainer zu **Stacks** > **Add stack** (bzw. öffne den bestehenden Stack).
3. Referenziere `docker-compose.portainer.yml` (bzw. `docker/docker-compose.yml`). Beide sind allgemeine Vorlagen ohne Hostnamen, Adressen und Kontonamen (TW-430); die Images kommen über `KIKOKON_IMAGE_REGISTRY` (Registry inkl. Namespace; Standard `ghcr.io/kikokon` mit den öffentlichen Multi-Arch-Images `kikokon-backend` und `kikokon-frontend`, eigene Registry z. B. `registry.example.org/example-org`) und `KIKOKON_IMAGE_TAG` (Standard `latest`). Die öffentlichen Images baut `.github/workflows/release-images.yml` bei jedem Versions-Tag für `linux/amd64` und `linux/arm64`, prüft sie mit Trivy und hängt eine SBOM an (TW-500).
4. Lege unter **Environment variables** die Werte nach Vorlage [deploy/compose.env.example](deploy/compose.env.example) an: `KIKOKON_IMAGE_REGISTRY`, `BACKEND_UPSTREAM` (Adresse des Backends aus Sicht des Frontend-Containers), `FORGEJO_BASE_URL`, `OLLAMA_BASE_URL`, `KIKOKON_PROFILE=heimserver`, `KIKOKON_CONFIG_FILE` sowie die Geheimnisse `WATCHTOWER_API_TOKEN` und `WEBHOOK_SECRET` jeweils mit einem langen Zufallswert. Eine ausgefüllte `.env`-Kopie liegt nur außerhalb des Repos (bzw. ist als `deploy/*.env` per `.gitignore` gesperrt). Für OpenShift siehe [openshift/README.md](openshift/README.md).
5. Klicke auf **Deploy the stack** / **Update the stack**.

> **Wichtig vor dem Ausrollen (Webhooks):** Eingehende Webhooks (`/api/v1/cicd/forgejo-webhook`, `/api/v1/cicd/webhook`, `/api/v1/projects/test-metrics`, `/api/v1/projects/sbom-metrics`, `/api/v1/projects/sbom-upload`, `/api/v1/servicedesk/webhook/{adapter}`) werden mit HTTP `401` abgelehnt, solange kein `WEBHOOK_SECRET` gesetzt ist (beim Start erscheint eine Warnung im Log). Vor dem Ausrollen das gemeinsame Secret sowohl in **Portainer** (Stack-Umgebungsvariable `WEBHOOK_SECRET`) als auch in **Forgejo** (Repository-Secret `WEBHOOK_SECRET` für die CI-Aufrufe sowie im Header `X-Webhook-Secret` konfigurierter Forgejo- und Ticketsystem-Webhooks) setzen. Nur für die lokale Entwicklung lässt sich die Prüfung über `WEBHOOK_SECRET_OPTIONAL=true` abschalten.

#### Updates einspielen (Watchtower statt Portainer-Webhook)

Stack-Webhooks gibt es nur in der Portainer Business Edition. Das Update übernimmt deshalb
[Watchtower](https://github.com/nicholas-fedor/watchtower) im selben Stack:

- **Deploy-Knopf im Dashboard:** Das Backend ruft `POST http://watchtower:8080/v1/update` mit dem Token auf.
  Watchtower lädt neue Images aus der konfigurierten Registry und startet Backend und Frontend neu. Die Seite ist dabei kurz nicht erreichbar.
- **Automatisch:** Im Portainer-Stack prüft Watchtower zusätzlich alle 5 Minuten auf neue Images.
- Aktualisiert werden nur Container mit dem Label `com.centurylinklabs.watchtower.enable=true`.

| Variable (Backend) | Bedeutung |
| :--- | :--- |
| `KIKOKON_PROFILE` | Betriebsprofil (`entwicklung`, `heimserver` oder `organisation`) |
| `KIKOKON_STAGE` | Betriebsstufe (`test`, `staging` oder `produktion`) |
| `KIKOKON_CONFIG_FILE` | Pfad zur privaten YAML-Konfigurationsdatei außerhalb des Repos (Vorlage: `deploy/config.example.yaml`) |
| `FORGEJO_BASE_URL` | Basis-URL der eigenen Forgejo-Instanz (SSRF-Schutz; Standard: leer) |
| `REGISTRY_BASE_URL` / `REGISTRY_NAMESPACE` | Basis-URL und Namensraum der Container-Registry (Standard: leer) |
| `WORKER_HOST` / `WORKER_MAC` / `WORKER_BROADCAST` | Host, MAC-Adresse und Broadcast-Adresse eines optionalen WoL-/CLI-Workers (Standard: leer) |
| `WORKER_TOKEN` | Gemeinsames Bearer-Token für den Worker-Agenten (nur als Umgebungsvariable) |
| `WATCHTOWER_API_URL` | Adresse der Watchtower-API, im Stack `http://watchtower:8080` |
| `WATCHTOWER_API_TOKEN` | Gemeinsames Token von Backend und Watchtower |
| `WATCHTOWER_IMAGES` | Kommagetrennte Images, die der Knopf aktualisiert (Standard: Backend und Frontend) |
| `DEPLOY_ALLOWED_HOSTS` | Zusätzliche Hosts, die als Deploy-Trigger einer Stage erlaubt sind |
| `WEBHOOK_SECRET` | Gemeinsames Secret für alle eingehenden Webhooks (`X-Webhook-Secret`); ohne Secret antworten Webhooks mit `401` |
| `WEBHOOK_SECRET_OPTIONAL` | Nur für lokale Entwicklung (`true`): erlaubt eingehende Webhooks ohne `WEBHOOK_SECRET` (Standard: `false`) |


### KI-Worker (Execution-Sandbox auf einem Linux-Host)

Für ressourcen- und sicherheitskritische Task-Ausführungen (Builds, Tests, Claude Code Agentenläufe) läuft ein KI-Worker auf einem beliebigen Linux-Host (VM, Bare Metal, Container-Host oder Server). Anleitung:
👉 **[docs/worker-setup.md](docs/worker-setup.md)**

- **Worker-Agent:** HTTP-Agent mit Bearer-Token für KI-CLIs, Worktrees, Vorschauen und Builds.
- **Optional Energiesparen:** Aufwecken per Wake-on-LAN nur bei Bedarf und Suspend nach 15 Minuten Leerlauf.
- **Superpowers Skills:** Token-optimierte Typisierung von Tickets (`test-driven-development`, `systematic-debugging`, etc.).


---

## KIKokon unterstützen

KIKokon wird in der Freizeit entwickelt. Wer das Projekt finanziell unterstützen möchte, kann das
bald über GitHub Sponsors tun (der Sponsor-Link folgt, sobald das Profil freigeschaltet ist, und
erscheint dann als Schaltfläche „Sponsor“ im Repository). Das Geld fließt in

- KI-Kontingente für die Umsetzung und Prüfung von Tasks,
- Testhardware (z. B. ARM64-Einplatinenrechner),
- Entwicklungszeit für Pflege, Sicherheitsupdates und Doku.

Genauso wertvoll sind Fehlermeldungen, Verbesserungen an der Doku und Pull-Requests, siehe
[CONTRIBUTING.md](CONTRIBUTING.md).
