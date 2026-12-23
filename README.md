# KIKokon • Home-Lab & Enterprise AI Feature & Task Hub

**Viele Fäden. Ein Ergebnis.**

Der Quellcode steht unter der [EUPL 1.2](LICENSE). Name, Logo und Markenassets sind gemäß [NOTICE](NOTICE) und der [Markenrichtlinie](TRADEMARKS.md) von der EUPL ausgenommen. Das freigegebene [Brandkit](docs/brand/README.md) enthält die Markenassets und Schriftlizenz.

Sicherheitslücken bitte vertraulich über den in [SECURITY.md](SECURITY.md) beschriebenen Meldeweg melden.

**Mitwirken:** Beiträge sind willkommen. Ablauf, Code-Stil, Tests und DCO-Sign-off stehen in [CONTRIBUTING.md](CONTRIBUTING.md) (Deutsch/English), die Arbeit von Hand in der IDE in [docs/CONTRIBUTING-manuell.md](docs/CONTRIBUTING-manuell.md). Vorlagen für [Issues](.github/ISSUE_TEMPLATE/) und [Pull-Requests](.github/pull_request_template.md) sowie die Pflicht-Reviewer in [CODEOWNERS](.github/CODEOWNERS) liegen unter `.github/`.

**Installation:** Schritt-für-Schritt-Anleitung für die Profile `entwicklung` und `heimserver` mit Beispielkonfiguration sowie Hinweisen für `organisation`: [docs/INSTALLATION.md](docs/INSTALLATION.md).


Ein zweistufiger, sovereigner Feature-Thread- und Task-Manager für Smart-Home-Entwickler und Enterprise-Architekturen.

- **Projekte & Feature-Threads:** Thematische Streams bündeln User Stories und Tasks; KI-Ziele werden automatisch an alle Tasks vererbt.
- **Sovereign KI & Superpowers:** Token-optimierte Skills (TDD, Debugging, Audit) für lokale Ollama LLMs und Claude Code.
- **Zweistufiger Betrieb:** Stufe 1 lokal am Entwickler-PC, Stufe 2 auf Raspberry Pi (ARM64) via Portainer & optionalem KI-Worker (beliebiger Linux-Host).

---

## 1. Zweistufiges Architektur-Konzept

1. **Mikro-Ebene (Home-Lab Prototyp):**
   - Leichtgewichtiger, containerisierter Multi-Container-Stack für **Raspberry Pi 4 / 5 (ARM64)** unter **Portainer**.
   - Verwaltung von Home Assistant Automations (YAML), ESPHome Node-Configs und MicroPython Scripts.
   - Lokale KI-Anbindung via **Ollama** zur automatischen YAML-Generierung und Prompt-Historisierung.
   - **Team-Pulse Modul:** Kontinuierliche Erfassung von Entwicklungs- und Reibungspunkten in KI-Workflows.

2. **Makro-Ebene (Enterprise Blueprint - Land Musterland, Abt. 1):**
   - Sovereign AI-Native IT & Value Stream Manager auf **Red Hat OpenShift**.
   - Ablösung von Jira/Confluence durch zentralen Anforderungs- und Code-Graphen.
   - Bidirektionaler REST-Adapter zum **BMF Helix** Ticketsystem.
   - Event-gesteuerte CI/CD mit **Tekton Pipelines** und **ArgoCD** (GitOps nach BSI/NIS-2).
   - Schrittweiser Ersatz veralteter JSF/PrimeFaces Frontends durch moderne React 19 / PrimeReact Webkomponenten.

---

## 2. Technologiestack (Home-Lab Prototyp)

| Schicht | Technologien |
| :--- | :--- |
| **Backend** | Python 3.12, Django 5.2, Django Ninja (REST / OpenAPI 3.1) |
| **Datenbank** | SQLite3 (Dateibasiert, transaktional unter `/data/db.sqlite3`) |
| **Dokumentation & Export** | PyYAML, WeasyPrint, pypdf |
| **Frontend** | React 19, TypeScript 5.9, PrimeReact 10 (MIT), React Router 7, Vite |
| **Testing & Linting** | Vitest, Testing Library, Django Testrunner, oxlint |
| **Deployment** | Docker & Portainer auf Raspberry Pi (ARM64) |
| **Lokale KI** | Ollama HTTP REST API (`http://host.docker.internal:11434`) |

---

## 3. Projektstruktur

```
kikokon/                    # KIKokon-Repository
├── backend/
│   ├── apps/
│   │   ├── tasks/          # Tasks, CodeSnippets, YAML-Validierung
│   │   ├── ai_assistant/   # Ollama Service, PromptLog Modell & API
│   │   └── pulse/          # Team-Pulse Reibungs-Tracking
│   ├── config/             # Django Settings, URLs & Django Ninja API
│   ├── manage.py
│   ├── requirements.txt
│   └── requirements.lock
├── frontend/
│   ├── src/
│   │   ├── api/            # Typsicherer API-Client für Django Ninja
│   │   ├── components/     # PrimeReact Modals & Komponenten
│   │   ├── pages/          # Dashboard, Tasks, AI Studio, Pulse
│   │   ├── types/          # TypeScript Domain Interfaces
│   │   ├── App.tsx         # React Router 7 Routing
│   │   └── main.tsx
│   ├── package.json
│   ├── vite.config.ts
│   └── tsconfig.json
├── docker/
│   ├── docker-compose.yml  # Multi-Container Stack für Portainer (Pi ARM64)
│   ├── backend.Dockerfile  # Python 3.12 Slim ARM64 Image
│   ├── frontend.Dockerfile # Multi-stage React 19 Build + Nginx Alpine
│   └── nginx.conf          # Reverse Proxy & SPA Routing
├── .gitignore
└── README.md
```

---

## 4. Schnellstart & Lokale Entwicklung

### Backend (Python 3.12)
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

### Frontend (React 19 + PrimeReact)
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
```

Das Skript exportiert den eingecheckten Stand ohne Git-Historie und ohne die Pfade aus `scripts/public-exclude.txt`. Danach prüft es den Baum mit `scripts/ci_public_scan.py` und bricht bei privaten Bezügen ohne Archiv ab. Das reproduzierbare `.tar.gz` dient als Inhalt des ersten Commits im öffentlichen Repository. Das Skript pusht nichts, ändert keine Remotes und legt kein Repository an.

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

---

## 5. Deployment auf Raspberry Pi (Portainer)

### Schritt 0 (vor dem Update): Konfiguration auf den Pi legen

Das Backend bringt ausschließlich neutrale Standardwerte ohne Heimnetz-Adressen, MAC-Adresse oder Kontonamen mit. **Vor dem ersten Start oder vor einem Update** muss deshalb die private Heimserver-Konfiguration auf dem Pi liegen:

1. **Vorlage übernehmen:** Kopiere [deploy/config.example.yaml](deploy/config.example.yaml) in eine private Datei außerhalb des Git-Repositories (z. B. `config.yaml` im persistenten Daten-Volume `/app/data/config.yaml` oder als Read-only-Bind-Mount `/etc/kikokon/config.yaml`).
2. **Eigene Werte eintragen:** Trage dort Profil (`KIKOKON_PROFILE: heimserver`), Stufe (`KIKOKON_STAGE: produktion`), `DJANGO_ALLOWED_HOSTS`, `CORS_ALLOWED_ORIGINS`, `FORGEJO_BASE_URL`, `REGISTRY_BASE_URL`, `REGISTRY_NAMESPACE`, `OLLAMA_BASE_URL`, `DEPLOY_ALLOWED_HOSTS` sowie ggf. `WORKER_HOST`, `WORKER_MAC` und `WORKER_BROADCAST` ein (bis 2027-06-30 werden auch die alten Namen `IMAC_WORKER_*` gelesen, siehe [docs/TW-493_WORKER_NEUTRAL.md](docs/TW-493_WORKER_NEUTRAL.md)).
3. **Secrets getrennt halten:** Zugangsdaten und Tokens (`FORGEJO_API_TOKEN`, `WEBHOOK_SECRET`, `WATCHTOWER_API_TOKEN`, `WORKER_TOKEN`, `KIKOKON_SECRETS_KEY`) bleiben ausschließlich in den Portainer-Umgebungsvariablen und werden niemals ins Git-Repository eingecheckt.
4. **Pfad im Stack hinterlegen:** Setze in Portainer beim Backend `KIKOKON_PROFILE=heimserver` und `KIKOKON_CONFIG_FILE=/app/data/config.yaml` (bzw. deinen gewählten Pfad). Die Vorrangregel lautet: **Umgebung > Datei > Profil > neutraler Standard**.

### Stack in Portainer anlegen bzw. aktualisieren

1. Stelle sicher, dass die Konfiguration wie oben beschrieben auf dem Pi liegt (**Konfiguration auf den Pi legen** vor dem Update).
2. Navigiere in Portainer zu **Stacks** > **Add stack** (bzw. öffne den bestehenden Stack).
3. Referenziere `docker-compose.portainer.yml` (bzw. `docker/docker-compose.yml`). Beide sind allgemeine Vorlagen ohne Hostnamen, Adressen und Kontonamen (TW-430); die Images kommen über `KIKOKON_IMAGE_REGISTRY` (Registry inkl. Namespace, z. B. `registry.example.org/example-org`) und `KIKOKON_IMAGE_TAG` (Standard `latest`).
4. Lege unter **Environment variables** die Werte nach Vorlage [deploy/compose.env.example](deploy/compose.env.example) an: `KIKOKON_IMAGE_REGISTRY`, `BACKEND_UPSTREAM` (Adresse des Backends aus Sicht des Frontend-Containers), `FORGEJO_BASE_URL`, `OLLAMA_BASE_URL`, `KIKOKON_PROFILE=heimserver`, `KIKOKON_CONFIG_FILE` sowie die Geheimnisse `WATCHTOWER_API_TOKEN` und `WEBHOOK_SECRET` jeweils mit einem langen Zufallswert. Eine ausgefüllte `.env`-Kopie liegt nur außerhalb des Repos (bzw. ist als `deploy/*.env` per `.gitignore` gesperrt). Für OpenShift siehe [openshift/README.md](openshift/README.md).
5. Klicke auf **Deploy the stack** / **Update the stack**.

> **Wichtig vor dem Ausrollen (Webhooks):** Eingehende Webhooks (`/api/v1/cicd/forgejo-webhook`, `/api/v1/cicd/webhook`, `/api/v1/projects/test-metrics`, `/api/v1/projects/sbom-metrics`, `/api/v1/servicedesk/webhook/helix`) werden mit HTTP `401` abgelehnt, solange kein `WEBHOOK_SECRET` gesetzt ist (beim Start erscheint eine Warnung im Log). Vor dem Ausrollen das gemeinsame Secret sowohl in **Portainer** (Stack-Umgebungsvariable `WEBHOOK_SECRET`) als auch in **Forgejo** (Repository-Secret `WEBHOOK_SECRET` für die CI-Aufrufe sowie im Header `X-Webhook-Secret` konfigurierter Forgejo-/Helix-Webhooks) setzen. Nur für die lokale Entwicklung lässt sich die Prüfung über `WEBHOOK_SECRET_OPTIONAL=true` abschalten.

### Updates einspielen (Watchtower statt Portainer-Webhook)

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
| `WORKER_HOST` / `WORKER_MAC` / `WORKER_BROADCAST` | Host, MAC-Adresse und Broadcast-Adresse eines optionalen WoL-/CLI-Workers (Standard: leer; alte Namen `IMAC_WORKER_*` gelten bis 2027-06-30) |
| `WORKER_TOKEN` | Gemeinsames Bearer-Token für den Worker-Agenten (nur als Umgebungsvariable) |
| `WATCHTOWER_API_URL` | Adresse der Watchtower-API, im Stack `http://watchtower:8080` |
| `WATCHTOWER_API_TOKEN` | Gemeinsames Token von Backend und Watchtower |
| `WATCHTOWER_IMAGES` | Kommagetrennte Images, die der Knopf aktualisiert (Standard: Backend und Frontend) |
| `DEPLOY_ALLOWED_HOSTS` | Zusätzliche Hosts, die als Deploy-Trigger einer Stage erlaubt sind |
| `WEBHOOK_SECRET` | Gemeinsames Secret für alle eingehenden Webhooks (`X-Webhook-Secret`); ohne Secret antworten Webhooks mit `401` |
| `WEBHOOK_SECRET_OPTIONAL` | Nur für lokale Entwicklung (`true`): erlaubt eingehende Webhooks ohne `WEBHOOK_SECRET` (Standard: `false`) |

---

## 6. KI-Worker (Execution-Sandbox auf einem Linux-Host)

Für ressourcen- und sicherheitskritische Task-Ausführungen (Builds, Tests, Claude Code Agentenläufe) läuft ein KI-Worker auf einem beliebigen Linux-Host (VM, Bare Metal, Container-Host oder Server). Anleitung:
👉 **[docs/worker-setup.md](docs/worker-setup.md)**

- **Worker-Agent:** HTTP-Agent mit Bearer-Token für KI-CLIs, Worktrees, Vorschauen und Builds.
- **Optional Energiesparen:** Aufwecken per Wake-on-LAN nur bei Bedarf und Suspend nach 15 Minuten Leerlauf (Beispiel im Guide: Heimaufbau mit iMac 2009).
- **Superpowers Skills:** Token-optimierte Typisierung von Tickets (`test-driven-development`, `systematic-debugging`, etc.).

---

## KIKokon unterstützen

KIKokon wird in der Freizeit entwickelt. Wer das Projekt finanziell unterstützen möchte, kann das
bald über GitHub Sponsors tun (der Sponsor-Link folgt, sobald das Profil freigeschaltet ist, und
erscheint dann als Schaltfläche „Sponsor“ im Repository). Das Geld fließt in

- KI-Kontingente für die Umsetzung und Prüfung von Tasks,
- Testhardware (z. B. ARM64-Einplatinenrechner für die Heimserver-Stufe),
- Entwicklungszeit für Pflege, Sicherheitsupdates und Doku.

Genauso wertvoll sind Fehlermeldungen, Verbesserungen an der Doku und Pull-Requests, siehe
[CONTRIBUTING.md](CONTRIBUTING.md).
