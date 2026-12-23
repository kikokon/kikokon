# KIKokon installieren (TW-438)

Diese Anleitung führt von einem sauberen Rechner zu einer laufenden KIKokon-Instanz.
Sie deckt die Betriebsprofile **`entwicklung`** (eigener PC) und **`heimserver`**
(Docker-Host im eigenen Netz, z. B. Raspberry Pi 4/5 oder ein beliebiger Linux-Server) vollständig ab
und gibt Hinweise für das Profil **`organisation`**. Als Datenbank stehen **SQLite** (Standard) und
**PostgreSQL** zur Wahl (Abschnitt 3.3); jedes Backend-Image enthält beide Treiber.

Alle Adressen in dieser Anleitung sind Platzhalter (`example.org`). Eigene Werte gehören in private
Dateien **außerhalb** des Repositories, niemals in einen Commit.

| Profil | Einsatz | Anmeldung | Stufe (Standard) |
| :--- | :--- | :--- | :--- |
| `entwicklung` | Lokale Entwicklung am PC, Backend und Frontend direkt aus dem Quellcode | ohne Anmeldung (Komfortmodus) | `test` |
| `heimserver` | Dauerbetrieb im eigenen Netz als Container-Stack | ohne Anmeldung, Schreibschutz per Passwort zuschaltbar | `produktion` |
| `organisation` | Behörden- und Unternehmensbetrieb hinter OAuth-Proxy mit TLS | Pflichtanmeldung (Proxy oder API-Token) | `produktion` |

Die Konfiguration folgt immer derselben Vorrangregel:
**Umgebungsvariable > private YAML-Datei (`KIKOKON_CONFIG_FILE`) > Profil > neutraler Standard.**
Leere Umgebungsvariablen gelten als nicht gesetzt. Die Profilwerte stehen in
[`backend/config/profiles.py`](../backend/config/profiles.py), die Vorlage für die private Datei in
[`deploy/config.example.yaml`](../deploy/config.example.yaml).

---

## 1. Quellcode holen

```bash
git clone https://git.example.org/example-org/kikokon.git
cd kikokon
```

Die Adresse durch die Adresse des Repositories ersetzen, aus dem du KIKokon beziehst.
Alle weiteren Befehle gehen vom Wurzelverzeichnis des Klons aus.

---

## 2. Profil `entwicklung` (eigener PC)

### 2.1 Voraussetzungen

| Werkzeug | Version | Hinweis |
| :--- | :--- | :--- |
| Git | aktuell | |
| Python | **3.12** | Das Lockfile ist für Python 3.12 erzeugt; andere Versionen werden nicht unterstützt. Unter Debian/Ubuntu zusätzlich das Paket `python3.12-venv` installieren. |
| Node.js | **22** (mit npm 10) | |
| Ollama | optional | Nur für lokale KI-Funktionen, Standardadresse `http://127.0.0.1:11434` |

Linux, macOS und Windows werden unterstützt. Unter Windows-PowerShell `npm.cmd` statt `npm`
verwenden, falls die ExecutionPolicy `.ps1`-Skripte blockiert.

### 2.2 Backend einrichten und starten

```bash
cd backend
python3.12 -m venv venv
# Linux/macOS:
source venv/bin/activate
# Windows (PowerShell):
#   py -3.12 -m venv venv
#   .\venv\Scripts\Activate.ps1

python -m pip install --only-binary=:all: --require-hashes -r requirements.lock
python manage.py migrate
python manage.py runserver 127.0.0.1:8000
```

Ohne weitere Angaben gilt das Profil `entwicklung`. Die SQLite-Datenbank entsteht unter
`backend/data/db.sqlite3`, ein zufälliger Django-Schlüssel wird beim ersten Start in `backend/data/.django_secret_key`
abgelegt (beide Pfade sind per `.gitignore` gesperrt).

Prüfen (zweites Terminal):

```bash
curl http://127.0.0.1:8000/api/v1/health
# {"status": "ok", ..., "profile": "entwicklung", "stage": "test", ...}
```

Die Hinweiszeile `WEBHOOK_SECRET ist nicht gesetzt …` beim Start ist im Profil `entwicklung`
erwartbar. Wer eingehende Webhooks lokal testen will, setzt `WEBHOOK_SECRET` oder
`WEBHOOK_SECRET_OPTIONAL=true`.

### 2.3 Frontend einrichten und starten

```bash
cd frontend
npm ci --legacy-peer-deps
npm run dev
```

Das Frontend läuft unter <http://localhost:3000> und leitet `/api` an `127.0.0.1:8000` weiter.
Die API-Dokumentation steht unter <http://localhost:8000/api/v1/docs>.

Unter Windows startet `start-pc-dev.bat` (bzw. `start-pc-dev.ps1`) beide Dienste in eigenen
Fenstern, sobald `backend/venv` mit installierten Abhängigkeiten und `frontend/node_modules` vorhanden sind.

### 2.4 Beispieldaten (optional)

```bash
cd backend
python manage.py seed_demo
```

Legt idempotent ein neutrales Beispielprojekt mit Anwendung, Stages, Feature-Threads,
Beispiel-Aufgaben und Beispielbenutzern an. Ohne diesen Befehl startet KIKokon leer.

### 2.5 Eigene Werte (optional)

Für Forgejo, Ollama auf einem anderen Rechner oder einen Worker:

```bash
mkdir -p ~/.config/kikokon
cp deploy/config.example.yaml ~/.config/kikokon/config.yaml
# Datei bearbeiten: KIKOKON_PROFILE: entwicklung, KIKOKON_STAGE: test, eigene Adressen eintragen
export KIKOKON_CONFIG_FILE=~/.config/kikokon/config.yaml
```

Danach das Backend neu starten. Tokens (`FORGEJO_API_TOKEN` usw.) nur als Umgebungsvariable setzen.

### 2.6 Prüfläufe

```bash
(cd backend && python manage.py check && python manage.py test)
(cd frontend && npm run verify)
```

---

## 3. Profil `heimserver` (Docker-Host im eigenen Netz)

Der Stack besteht aus Backend (Django/Gunicorn), Frontend (nginx) und Watchtower. Die Images laufen
auf `linux/arm64` (Raspberry Pi 4/5 mit 64-Bit-Betriebssystem) und `linux/amd64`.

**Standard für Fremdinstallationen sind die fertigen öffentlichen Images** aus der GitHub Container Registry:

- `ghcr.io/kikokon/kikokon-backend`
- `ghcr.io/kikokon/kikokon-frontend`

Beide gibt es für `linux/amd64` und `linux/arm64`. Sie entstehen bei jedem Versions-Tag im öffentlichen
Repository (`.github/workflows/release-images.yml`), sind vor der Veröffentlichung mit Trivy auf
Schwachstellen und Secrets geprüft und tragen eine SBOM als Attestierung
(`docker buildx imagetools inspect ghcr.io/kikokon/kikokon-backend:latest --format '{{ json .SBOM }}'`).
Die Compose-Vorlagen verwenden sie, solange `KIKOKON_IMAGE_REGISTRY` leer ist oder auf `ghcr.io/kikokon`
steht. `KIKOKON_IMAGE_TAG` ist `latest` (letzte Version) oder eine feste Version wie `1.2.3`.

Es gibt drei Wege:

- **Weg 0 – Fertige Images von ghcr.io** (empfohlen, kein Build und keine eigene Registry nötig, Updates per Watchtower).
- **Weg A – Images direkt auf dem Server bauen** (eigene Änderungen am Quellcode, keine Registry nötig).
- **Weg B – Portainer mit eigener Container-Registry** (Images kommen aus der eigenen CI, Updates per Watchtower).

### 3.1 Voraussetzungen

- 64-Bit-Linux mit Docker Engine und dem Compose-Plugin (`docker compose version` meldet v2.20 oder neuer; ältere Versionen kennen den optionalen PostgreSQL-Dienst nicht).
- Mindestens 4 GB RAM für den Build auf dem Gerät (Raspberry Pi: bei 2 GB eine Auslagerungsdatei anlegen).
- Freie Ports `80` (Frontend) und `8000` (Backend) für Weg A bzw. `3080` und `8008` für Weg B.
- Git.

### 3.2 Private Dateien anlegen

Alle eigenen Werte liegen außerhalb des Klons, z. B. in `/opt/kikokon-config`:

```bash
sudo mkdir -p /opt/kikokon-config
sudo chown "$USER" /opt/kikokon-config
chmod 700 /opt/kikokon-config
cp deploy/compose.env.example  /opt/kikokon-config/kikokon.env
cp deploy/config.example.yaml  /opt/kikokon-config/config.yaml
chmod 600 /opt/kikokon-config/kikokon.env
```

**Geheimnisse erzeugen** und in `kikokon.env` eintragen (jeweils ein eigener Wert):

```bash
python3 -c "import secrets; print(secrets.token_urlsafe(32))"   # WATCHTOWER_API_TOKEN, WEBHOOK_SECRET, KIKOKON_SECRETS_KEY
python3 -c "import secrets; print(secrets.token_urlsafe(50))"   # DJANGO_SECRET_KEY
```

**Beispiel `kikokon.env` (Weg A):**

```dotenv
# Weg 0: öffentliche Images; für den lokalen Build (Weg A) ein beliebiger Name ohne abschließenden
# Schrägstrich, z. B. local/kikokon
KIKOKON_IMAGE_REGISTRY=ghcr.io/kikokon
KIKOKON_IMAGE_TAG=latest

KIKOKON_PROFILE=heimserver
KIKOKON_CONFIG_FILE=/app/data/config.yaml

FORGEJO_BASE_URL=https://git.example.org
FORGEJO_API_TOKEN=

WATCHTOWER_API_TOKEN=<zufallswert>
WEBHOOK_SECRET=<zufallswert>
KIKOKON_SECRETS_KEY=<zufallswert-mind-32-zeichen>
DJANGO_SECRET_KEY=<zufallswert-mind-50-zeichen>
```

Leere Werte (z. B. `FORGEJO_API_TOKEN=`) sind erlaubt; die zugehörige Funktion bleibt dann aus.

**Beispiel `config.yaml` (gekürzt, vollständige Vorlage: `deploy/config.example.yaml`):**

```yaml
KIKOKON_PROFILE: heimserver
KIKOKON_STAGE: produktion

DJANGO_ALLOWED_HOSTS:
  - localhost
  - 127.0.0.1
  - kikokon.example.org          # Name bzw. Adresse, unter der der Server im Netz erreichbar ist

CORS_ALLOWED_ORIGINS:
  - https://kikokon.example.org

FORGEJO_BASE_URL: https://git.example.org
REGISTRY_BASE_URL: ""          # nur für Weg B bzw. Container-Stages
REGISTRY_NAMESPACE: ""

DEPLOY_ALLOWED_HOSTS:
  - watchtower

# Optionaler Worker (siehe docs/worker-setup.md); sonst leer lassen
WORKER_HOST: ""
WORKER_MAC: ""
WORKER_BROADCAST: ""
```

Platzhalter, die du nicht brauchst, leer lassen oder entfernen. Zugangsdaten gehören **nicht** in
`config.yaml`, sondern in `kikokon.env` bzw. die Portainer-Umgebungsvariablen.

### 3.3 Datenbank wählen

Die Wahl wird einmal bei der Installation getroffen; ein späterer Umzug von SQLite nach PostgreSQL ist
möglich (Abschnitt 3.8). Wer unsicher ist, beginnt mit SQLite.

| | **SQLite** (Standard) | **PostgreSQL** |
| :--- | :--- | :--- |
| Geeignet für | Heimserver, eine Person oder ein kleines Team, Raspberry Pi | mehrere gleichzeitig arbeitende Benutzer, Organisationen, große Datenmengen |
| Einrichtung | nichts zu tun | drei Werte in `kikokon.env` |
| Zusätzlicher Dienst | keiner | Container `kikokon-postgres` (`postgres:16`, per Digest gepinnt, ohne Port nach außen) |
| Daten liegen in | `db.sqlite3` im Volume `kikokon_data` | Volume `kikokon_pgdata` (Name über `KIKOKON_PGDATA_VOLUME` änderbar) |
| Sicherung vor Migrationen beim Start | automatisch: Kopie der Datei nach `/app/data/backups/`, bei Fehler Rückspielen | keine Kopie; jede Migration läuft in einer Transaktion, vor Updates selbst `pg_dump` (Abschnitt 3.7) |
| Zusätzlicher Speicherbedarf | – | ein Container, im Leerlauf rund 20–30 MB RAM, unter Last mehr |

Das Profil `heimserver` funktioniert mit beiden Datenbanken; für das Profil `organisation` ist PostgreSQL vorgesehen.
PostgreSQL ist in dieser Anleitung für Weg A (`docker/docker-compose.yml`) beschrieben; die Portainer-Vorlage
von Weg B (`docker-compose.portainer.yml`) nutzt SQLite.

**SQLite:** In `kikokon.env` bleiben `COMPOSE_PROFILES`, `POSTGRES_PASSWORD` und `DATABASE_URL` leer.
Weiter mit Abschnitt 3.4.

**PostgreSQL:** Ein eigenes Passwort erzeugen (nur URL-sichere Zeichen, deshalb `token_urlsafe`):

```bash
python3 -c "import secrets; print(secrets.token_urlsafe(32))"   # POSTGRES_PASSWORD
```

und in `kikokon.env` ergänzen – dasselbe Passwort an beiden Stellen:

```dotenv
COMPOSE_PROFILES=postgres
POSTGRES_PASSWORD=<postgres-passwort>
DATABASE_URL=postgresql://kikokon:<postgres-passwort>@postgres:5432/kikokon
```

`COMPOSE_PROFILES=postgres` schaltet den Dienst `kikokon-postgres` für alle `docker compose`-Befehle mit
dieser Env-Datei zu (gleichwertig zu `docker compose --profile postgres …`). Das Backend wartet beim Start, bis
die Datenbank bereit ist, und legt beim ersten Start alle Tabellen an. Das Passwort wird beim ersten Start in
das leere Volume übernommen; eine spätere Änderung in `kikokon.env` allein ändert es nicht.
Danach weiter mit Abschnitt 3.4 – die Befehle sind für beide Datenbanken gleich.

### 3.4 Weg 0: Fertige Images von ghcr.io

In `kikokon.env` `KIKOKON_IMAGE_REGISTRY=ghcr.io/kikokon` eintragen (Vorgabe der Vorlage) und aus dem
Wurzelverzeichnis des Klons:

```bash
export KIKOKON_COMPOSE="docker compose --env-file /opt/kikokon-config/kikokon.env -f docker/docker-compose.yml"

# 1. Images laden statt bauen
$KIKOKON_COMPOSE pull backend frontend watchtower

# 2.–4. wie in Weg A: Container anlegen, config.yaml kopieren, starten
$KIKOKON_COMPOSE up --no-start
docker cp /opt/kikokon-config/config.yaml kikokon-backend:/app/data/config.yaml
$KIKOKON_COMPOSE up -d
```

Für Portainer gilt Abschnitt 3.5 ohne den Build-Schritt: `KIKOKON_IMAGE_REGISTRY=ghcr.io/kikokon` setzen.
Watchtower lädt neue Versionen unter dem gewählten Tag selbst nach. Prüfen und Hinweise wie in Weg A.

### 3.4a Weg A: Bauen und starten mit Docker Compose

Aus dem Wurzelverzeichnis des Klons:

```bash
export KIKOKON_COMPOSE="docker compose --env-file /opt/kikokon-config/kikokon.env -f docker/docker-compose.yml"

# 1. Images bauen (auf einem Raspberry Pi 10–20 Minuten)
$KIKOKON_COMPOSE build

# 2. Container und Daten-Volume anlegen, ohne zu starten
$KIKOKON_COMPOSE up --no-start

# 3. Private Konfiguration in das Daten-Volume legen
docker cp /opt/kikokon-config/config.yaml kikokon-backend:/app/data/config.yaml

# 4. Starten
$KIKOKON_COMPOSE up -d
```

Schritt 3 ist nötig, weil das Backend mit `KIKOKON_CONFIG_FILE` nicht startet, solange die Datei fehlt
(Fehlermeldung `Konfigurationsdatei KIKOKON_CONFIG_FILE nicht gefunden`). Wer zunächst ohne Datei
starten will, lässt `KIKOKON_CONFIG_FILE` in `kikokon.env` leer.

Beim Start führt das Backend die Migrationen aus. Bei SQLite sichert es vorher die Datenbankdatei nach
`/app/data/backups/` (die sieben neuesten bleiben erhalten). Bei PostgreSQL meldet das Log
`PostgreSQL aktiv: kein Datei-Backup` – Sicherung siehe Abschnitt 3.7.

**Prüfen:**

```bash
curl http://localhost:8000/api/v1/health
# {"status": "ok", ..., "profile": "heimserver", "stage": "produktion", ...}
curl -I http://localhost/
```

Danach im Browser `http://<server>/` öffnen. Optional Beispieldaten anlegen:

```bash
docker exec kikokon-backend python manage.py seed_demo
```

**Hinweise zu Weg A:**

- `docker/docker-compose.yml` setzt `OLLAMA_BASE_URL=http://host.docker.internal:11434` (Ollama auf demselben Host).
  Läuft Ollama woanders, den Wert in der Compose-Datei per eigener Override-Datei ändern; Umgebungswerte
  haben Vorrang vor `config.yaml`.
- Watchtower kann lokal gebaute Images nicht aus einer Registry nachladen. Updates in Weg A:

  ```bash
  git pull --ff-only
  $KIKOKON_COMPOSE up -d --build
  ```

  Bei PostgreSQL vor jedem Update eine Sicherung mit `pg_dump` anlegen (Abschnitt 3.7).

- Konfiguration ändern: `config.yaml` erneut per `docker cp` kopieren und `docker restart kikokon-backend`.

### 3.5 Weg B: Portainer mit eigener Registry

Voraussetzung ist eine Container-Registry (z. B. die Paket-Registry einer eigenen Forgejo-Instanz),
in die die CI (`.forgejo/workflows/ci-cd.yml`) die Images `kikokon-backend` und `kikokon-frontend` für
`linux/arm64` und `linux/amd64` schiebt. Alternativ einmalig selbst bauen und hochladen:

```bash
docker buildx build --platform linux/amd64,linux/arm64 -f docker/backend.Dockerfile \
  -t registry.example.org/example-org/kikokon-backend:latest --push backend
docker buildx build --platform linux/amd64,linux/arm64 -f docker/frontend.Dockerfile \
  -t registry.example.org/example-org/kikokon-frontend:latest --push .
```

Dann:

1. `config.yaml` (Abschnitt 3.2) in das Daten-Volume oder als Read-only-Bind-Mount auf den Host legen.
2. In Portainer **Stacks › Add stack** mit dem Inhalt von `docker-compose.portainer.yml` anlegen.
3. Unter **Environment variables** die Werte aus `kikokon.env` eintragen (oder die Datei über
   „Load variables from .env file“ hochladen). Zusätzlich gilt für Weg B:
   - `KIKOKON_IMAGE_REGISTRY=registry.example.org/example-org`
   - `BACKEND_UPSTREAM=http://kikokon.example.org:8008` (Adresse des Backends aus Sicht des Frontend-Containers;
     das Backend läuft im Host-Netz auf Port `8008`, damit Wake-on-LAN-Pakete das LAN erreichen).
4. **Deploy the stack**. Prüfen mit `curl http://kikokon.example.org:8008/api/v1/health`, Oberfläche unter Port `3080`.

Watchtower prüft dann alle 5 Minuten auf neue Images; der Deploy-Knopf in KIKokon stößt das Update sofort an.
Details zu Variablen und Webhooks: [README.md, Abschnitt 5](../README.md#5-deployment-auf-raspberry-pi-portainer).

### 3.6 Nach der Installation (beide Wege)

1. **Schreibschutz einschalten**, wenn andere Geräte im Netz die Oberfläche erreichen:
   *Einstellungen › Schreibschutz der API* – Schreib-Passwort festlegen und einschalten. Ansehen bleibt ohne
   Anmeldung möglich, jede Änderung braucht danach das Passwort oder einen Token.
   Notausgang bei verlorenem Passwort: `docker exec kikokon-backend python manage.py write_protection --off`.
2. **Webhooks**: Dasselbe `WEBHOOK_SECRET` in Forgejo als Repository-Secret bzw. im Header `X-Webhook-Secret`
   der Webhooks hinterlegen. Ohne Secret beantwortet KIKokon eingehende Webhooks mit HTTP `401`.
3. **Optionaler Worker** für KI-Läufe, Builds und Vorschauen: [docs/worker-setup.md](worker-setup.md).
4. **Sicherung**: siehe Abschnitt 3.7.

### 3.7 Datenbank sichern

Das Volume `kikokon_data` enthält immer `config.yaml`, die Start-Backups und bei SQLite auch die Datenbank.
Es wird in beiden Fällen gesichert:

```bash
docker cp kikokon-backend:/app/data ./kikokon-data-$(date +%F)
```

**SQLite:** Damit ist die Datenbank (`db.sqlite3`) mitgesichert. Für eine garantiert konsistente Kopie vorher
`$KIKOKON_COMPOSE stop backend` und danach `$KIKOKON_COMPOSE start backend`. Zurückspielen: Backend stoppen,
Datei mit `docker cp ./kikokon-data-<datum>/db.sqlite3 kikokon-backend:/app/data/db.sqlite3` zurückkopieren, starten.

**PostgreSQL:** Die Datenbank liegt im Volume `kikokon_pgdata` und wird mit `pg_dump` gesichert
(im laufenden Betrieb konsistent):

```bash
docker exec kikokon-postgres pg_dump -U kikokon -d kikokon --format=custom > kikokon-pg-$(date +%F).dump
```

Zurückspielen (ersetzt den aktuellen Inhalt):

```bash
$KIKOKON_COMPOSE stop backend
docker exec -i kikokon-postgres pg_restore -U kikokon -d kikokon --clean --if-exists --no-owner < kikokon-pg-<datum>.dump
$KIKOKON_COMPOSE start backend
```

**Migrationen beim Start:** Bei SQLite kopiert das Backend die Datei vor jeder Migration und spielt die Kopie
zurück, wenn eine Migration scheitert. Bei PostgreSQL gibt es diese Kopie nicht: Jede Migration läuft in einer
eigenen Transaktion, eine fehlgeschlagene Migration wird vollständig zurückgerollt; bereits erfolgreiche
Migrationen desselben Laufs bleiben bestehen. Deshalb vor jedem Update eine `pg_dump`-Sicherung anlegen und bei
Bedarf zusammen mit dem vorherigen Image-Stand zurückspielen.

### 3.8 Umzug von SQLite nach PostgreSQL

Übernimmt alle Daten einer bestehenden SQLite-Installation (Weg A) in einen neuen PostgreSQL-Dienst. Die
SQLite-Datei bleibt dabei unverändert und dient als Rückweg. Dauer bei kleinen Installationen: wenige Minuten.
Export und Import müssen mit demselben Programmstand laufen; deshalb vorher **nicht** aktualisieren.

`KIKOKON_COMPOSE` wie in Abschnitt 3.4 setzen. Die Prüfzählung wird zweimal gebraucht:

```bash
ZAEHLUNG='from django.apps import apps; skip = {"contenttypes.ContentType", "auth.Permission", "sessions.Session"}; [print(m._meta.label, m._base_manager.count()) for m in apps.get_models() if m._meta.label not in skip]'
```

1. **Anhalten und sichern** (`kikokon.env` ist noch unverändert, also SQLite):

   ```bash
   $KIKOKON_COMPOSE stop frontend backend
   docker cp kikokon-backend:/app/data ./kikokon-data-vor-umzug-$(date +%F)
   ```

2. **Exportieren und zählen.** Inhaltstypen, Berechtigungen und Sitzungen legt Django in der neuen Datenbank
   selbst an; sie werden ausgelassen (alle Anmeldesitzungen enden dadurch):

   ```bash
   $KIKOKON_COMPOSE run --rm -T --no-deps --entrypoint python backend manage.py dumpdata \
     --natural-foreign --natural-primary \
     --exclude contenttypes --exclude auth.permission --exclude sessions \
     --output /app/data/umzug-sqlite.json
   $KIKOKON_COMPOSE run --rm -T --no-deps --entrypoint python backend manage.py shell --no-imports -c "$ZAEHLUNG" > zaehlung-sqlite.txt
   ```

3. **PostgreSQL einschalten:** `COMPOSE_PROFILES`, `POSTGRES_PASSWORD` und `DATABASE_URL` in `kikokon.env`
   setzen wie in Abschnitt 3.3 beschrieben.

4. **Datenbank anlegen und Daten einspielen:**

   ```bash
   $KIKOKON_COMPOSE up -d --wait postgres
   $KIKOKON_COMPOSE run --rm -T --entrypoint python backend manage.py migrate --noinput
   $KIKOKON_COMPOSE run --rm -T --entrypoint python backend manage.py loaddata /app/data/umzug-sqlite.json
   ```

   `loaddata` meldet am Ende `Installed <n> object(s) from 1 fixture(s)`.

5. **Prüfen**, bevor der Stack wieder freigegeben wird:

   ```bash
   $KIKOKON_COMPOSE run --rm -T --entrypoint python backend manage.py shell --no-imports -c "$ZAEHLUNG" > zaehlung-postgres.txt
   diff zaehlung-sqlite.txt zaehlung-postgres.txt && echo "Anzahl gleich"
   $KIKOKON_COMPOSE up -d
   curl http://localhost:8000/api/v1/health                 # HTTP 200, "status": "ok"
   docker logs kikokon-backend 2>&1 | grep "PostgreSQL aktiv"
   ```

   `diff` darf keine Unterschiede zeigen (u. a. Zeilen `projects.Project …`, `tasks.Task …`, `auth.User …`).
   Danach im Browser anmelden bzw. bei eingeschaltetem Schreibschutz mit dem bisherigen Schreib-Passwort eine
   Änderung speichern – Passwörter, Tokens und gespeicherte Zugangsdaten werden unverändert übernommen
   (gleicher `KIKOKON_SECRETS_KEY` vorausgesetzt).

6. **Aufräumen:** Die Exportdatei enthält alle Daten im Klartext-JSON. Nach erfolgreicher Prüfung löschen und
   eine erste PostgreSQL-Sicherung anlegen (Abschnitt 3.7):

   ```bash
   docker exec kikokon-backend rm /app/data/umzug-sqlite.json
   ```

**Rückweg:** Solange nach dem Umzug nicht weitergearbeitet wurde, genügt es, die drei Werte in `kikokon.env`
wieder zu leeren, `$KIKOKON_COMPOSE up -d` auszuführen und `docker stop kikokon-postgres`; das Backend nutzt dann
wieder die unveränderte SQLite-Datei. Änderungen, die inzwischen in PostgreSQL gemacht wurden, sind dort nicht enthalten.

---

## 4. Hinweise für das Profil `organisation`

Das Profil `organisation` ist für den Betrieb in Behörden und Unternehmen gedacht und startet nur mit
vollständiger, sicherer Konfiguration. Fehlt ein Pflichtwert, bricht der Start mit `ImproperlyConfigured`
und einer Liste aller Mängel ab. Die verbindlichen Vorgaben stehen in
[docs/ORGANISATION_BETRIEB.md](ORGANISATION_BETRIEB.md), die Manifeste in [openshift/README.md](../openshift/README.md).

Das Wichtigste vorab:

- **Datenbank:** PostgreSQL über `DATABASE_URL` (eigener Server oder der Dienst aus Abschnitt 3.3). Der Treiber
  ist in jedem Backend-Image aus `requirements.lock` enthalten; ein eigener Build ist nicht nötig.
- **Anmeldung:** Pflicht (`STRICT_AUTH`). Benutzer kommen über einen OAuth-/Reverse-Proxy, dessen Adressen in
  `KIKOKON_TRUSTED_PROXIES` stehen, oder über einen festen `KIKOKON_API_TOKEN` (mind. 32 Zeichen).
  Rollen aus Headern werden nicht akzeptiert.
- **TLS:** Erreichbar nur per HTTPS hinter dem Proxy; sichere Cookies und HSTS sind fest aktiv,
  `CORS_ALLOWED_ORIGINS` nur mit `https://`.
- **Geheimnisse:** `DJANGO_SECRET_KEY` und `WEBHOOK_SECRET` (je mind. 32 Zeichen) aus einem Secret;
  der Schlüssel für gespeicherte Zugangsdaten nur als Datei über `KIKOKON_SECRETS_KEY_FILE`.
- **Abgeschaltet:** automatischer Merge, CLI-Worker und Wake-on-LAN.
- **Ticketsystem:** Anbindung über `backend/apps/servicedesk/` (Adapter je System).
- `DJANGO_ALLOWED_HOSTS` ohne `*` und nicht nur `localhost`.

Für eine erste Probe ohne Cluster lässt sich das Profil lokal starten, indem die Werte aus der Tabelle in
`docs/ORGANISATION_BETRIEB.md` als Umgebungsvariablen gesetzt werden; `python manage.py check` meldet
fehlende Werte vollständig.

---

## 5. Fehlerbehebung

| Meldung / Verhalten | Ursache und Abhilfe |
| :--- | :--- |
| `pip install` bricht mit `No matching distribution` oder Hash-Fehlern ab | Falsche Python-Version. Python 3.12 verwenden (`python --version` im aktivierten venv). |
| `ensurepip is not available` beim Anlegen des venv | Paket `python3.12-venv` (Debian/Ubuntu) installieren. |
| `npm ci` meldet Peer-Konflikte | `--legacy-peer-deps` mitgeben. |
| `Konfigurationsdatei KIKOKON_CONFIG_FILE nicht gefunden` | Pfad in `KIKOKON_CONFIG_FILE` prüfen; im Container muss die Datei unter diesem Pfad liegen (Abschnitt 3.4a, Schritt 3). |
| `required variable WATCHTOWER_API_TOKEN is missing a value` | `--env-file` fehlt oder Wert in `kikokon.env` leer. |
| `No such image: kikokon-backend:latest` oder `invalid reference format` beim Compose-Start | `KIKOKON_IMAGE_REGISTRY` endet auf `/` oder `--env-file` fehlt. |
| `manifest unknown` beim `pull` von `ghcr.io/kikokon/…` | `KIKOKON_IMAGE_TAG` nennt keine veröffentlichte Version; `latest` oder eine Version ohne führendes `v` (z. B. `1.2.3`) verwenden. |
| `Bad Request (400)` im Browser | Hostname fehlt in `DJANGO_ALLOWED_HOSTS` (Profil `organisation`; die Compose-Vorlagen erlauben alle Hosts). |
| Webhooks antworten mit `401` | `WEBHOOK_SECRET` fehlt oder stimmt nicht mit Forgejo überein. |
| Backend startet nach Update nicht, Log zeigt `Django-Migration fehlgeschlagen` | SQLite: Das Backend hat das letzte Backup bereits zurückgespielt. PostgreSQL: Die fehlgeschlagene Migration ist zurückgerollt; bei Bedarf die letzte `pg_dump`-Sicherung einspielen (Abschnitt 3.7). In beiden Fällen den vorherigen Image-Stand starten und den Fehler melden. |
| `container kikokon-postgres is unhealthy`, Log von `kikokon-postgres` zeigt `POSTGRES_PASSWORD ist leer` | `POSTGRES_PASSWORD` in `kikokon.env` setzen (Abschnitt 3.3). |
| Backend-Log zeigt `could not translate host name "postgres"` oder `Connection refused` | `DATABASE_URL` zeigt auf den Dienst `postgres`, aber das Profil ist nicht aktiv: `COMPOSE_PROFILES=postgres` in `kikokon.env` setzen. |
| Backend-Log zeigt `password authentication failed for user "kikokon"` | Passwort in `DATABASE_URL` weicht von dem ab, mit dem das Volume `kikokon_pgdata` angelegt wurde. |
| `Error loading the 'postgresql' module` bzw. `No module named 'psycopg'` | Altes, selbst gebautes Image ohne Treiber: Image mit aktuellem Stand neu bauen (`$KIKOKON_COMPOSE build`). |

---

## 6. Entfernen

```bash
$KIKOKON_COMPOSE down        # Container entfernen, Daten bleiben im Volume
```

Das Daten-Volume (Standardname `kikokon_data`, änderbar über `KIKOKON_DATA_VOLUME`) und bei PostgreSQL das
Volume `kikokon_pgdata` (änderbar über `KIKOKON_PGDATA_VOLUME`) erst löschen, wenn eine Sicherung vorliegt;
`docker compose … down -v` löscht sie unwiderruflich.
