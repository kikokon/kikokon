# KIKokon installieren

**Deutsch** · [English](installation.en.md)

Diese Anleitung führt von einem sauberen Rechner zu einer laufenden KIKokon-Instanz.
Sie deckt die Betriebsprofile **`entwicklung`** (eigener PC) und **`heimserver`**
(Docker-Host im eigenen Netz, z. B. Raspberry Pi 5 oder ein beliebiger Linux-Server) vollständig ab
und gibt Hinweise für das Profil **`organisation`**. Als Datenbank stehen **SQLite** (Standard) und
**PostgreSQL** zur Wahl (Abschnitt 3.3); jedes Backend-Image enthält beide Treiber.

Alle Adressen in dieser Anleitung sind Platzhalter (`example.org`). Eigene Werte gehören in private
Dateien **außerhalb** des Repositories, niemals in einen Commit.

| Profil | Einsatz | Anmeldung | Stufe (Standard) |
| :--- | :--- | :--- | :--- |
| `entwicklung` | Lokale Entwicklung am PC, Backend und Frontend direkt aus dem Quellcode | Anmeldung oder API-Token zum Lesen | `test` |
| `heimserver` | Dauerbetrieb im eigenen Netz als Container-Stack | Ersteinrichtung legt Admin-Konto an, danach Schreibschutz an (Standard) | `produktion` |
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

Der Stack besteht aus Backend (Django/Gunicorn), Frontend (nginx) und auf Wunsch Watchtower. Die Images laufen
auf `linux/arm64` (mit 64-Bit-Betriebssystem) und `linux/amd64`. Getestet ist KIKokon auf einem Raspberry Pi 5.
Ein Raspberry Pi 4 mit 64-Bit-System sollte funktionieren, ist aber nicht getestet.

**Empfohlen ist zurzeit Weg A:** Du baust die Images selbst aus dem Quellcode, das geht auf `linux/amd64` und `linux/arm64`.

- **Weg A – Images direkt auf dem Server bauen** (empfohlen, keine Registry nötig).
- **Weg B – Portainer mit eigener Container-Registry** (Images kommen aus der eigenen CI, Updates per Watchtower).
- **Weg 0 – Fertige Images** (kein Build, Updates per Watchtower). Nur möglich, wenn es sie
  in der Version aus `backend/VERSION` gibt. Für die Image-Prüfung und den Installer direkt zu
  [Abschnitt 3.4](#34-weg-0-fertige-images-von-ghcrio) gehen.

`KIKOKON_IMAGE_REGISTRY` legt fest, woher die Images kommen, `KIKOKON_IMAGE_TAG` die Version. **Ist `KIKOKON_IMAGE_REGISTRY` leer, gilt
`ghcr.io/kikokon`, also Weg 0.** Trage für Weg A deshalb immer einen eigenen Namen ein, sonst kann Watchtower deine Images durch
ältere ersetzen.

**Git-Server:** Du kannst ein eigenes Forgejo, das mitgelieferte Forgejo oder GitHub nutzen. Abschnitt 3.4 beschreibt den Installer und die Grenzen der Varianten. Planung, Board und Releases funktionieren auch ohne Git-Server.

**Podman statt Docker:** Dafür gibt es eine [eigene Anleitung](installation/podman.md), ohne Root-Rechte und ohne Compose.

**Portainer ohne Registry, etwa auf dem Raspberry Pi:** siehe [Raspberry Pi mit Portainer](installation/raspberry-pi-portainer.md).

### 3.1 Voraussetzungen

- 64-Bit-Linux mit Docker Engine und dem Compose-Plugin (`docker compose version` meldet v2.20 oder neuer; ältere Versionen kennen den optionalen PostgreSQL-Dienst nicht).
- Mindestens 4 GB RAM für den Build auf dem Gerät (Raspberry Pi: bei 2 GB eine Auslagerungsdatei anlegen).
- Freier Port `80` (Frontend, standardmäßig nur an `127.0.0.1` gebunden; das Backend ist nur über den Frontend-Proxy erreichbar) für Weg 0/A bzw. `3080` und `8008` für Weg B.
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
python3 -c "import secrets; print(secrets.token_urlsafe(32))"   # WEBHOOK_SECRET, KIKOKON_SECRETS_KEY
python3 -c "import secrets; print(secrets.token_urlsafe(50))"   # DJANGO_SECRET_KEY
```

**Beispiel `kikokon.env` (Weg A):**

```dotenv
# Weg A: beliebiger eigener Name ohne abschließenden Schrägstrich. In der Vorlage steht ghcr.io/kikokon, das gilt nur für Weg 0.
KIKOKON_IMAGE_REGISTRY=local/kikokon
KIKOKON_IMAGE_TAG=latest

KIKOKON_PROFILE=heimserver
KIKOKON_CONFIG_FILE=/app/data/config.yaml

# Standard: nur lokal (127.0.0.1:80). Erst nach der Ersteinrichtung bewusst auf 0.0.0.0 stellen,
# damit andere Geräte im Netz die Oberfläche erreichen.
KIKOKON_BIND_HOST=127.0.0.1

FORGEJO_BASE_URL=https://git.example.org
FORGEJO_API_TOKEN=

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

# Optionaler Worker (siehe docs/installation/worker.md); sonst leer lassen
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

**SQLite:** In `kikokon.env` bleiben `POSTGRES_PASSWORD` und `DATABASE_URL` leer.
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
dieser Env-Datei zu (gleichwertig zu `docker compose --profile postgres …`). Mit automatischen Updates (Abschnitt 3.13)
steht dort `COMPOSE_PROFILES=postgres,updates`. Das Backend wartet beim Start, bis
die Datenbank bereit ist, und legt beim ersten Start alle Tabellen an. Das Passwort wird beim ersten Start in
das leere Volume übernommen; eine spätere Änderung in `kikokon.env` allein ändert es nicht.
Danach weiter mit Abschnitt 3.4 – die Befehle sind für beide Datenbanken gleich.

**Eigener PostgreSQL-Server:** Zusatzangaben stehen hinter dem Datenbanknamen, zum Beispiel
`?sslmode=verify-full&sslrootcert=/app/data/db-ca.pem&connect_timeout=10`. Andere Angaben brechen den Start mit einer
Meldung ab. `sslmode` kennt `disable`, `allow`, `prefer`, `require`, `verify-ca` und `verify-full`; nur `verify-full`
prüft Zertifikat und Hostnamen. `connect_timeout` ist eine ganze Zahl in Sekunden.
Sonderzeichen in Benutzer und Passwort in URL-Schreibweise angeben, zum Beispiel `%40` für `@`, `%23` für `#` und `%25`
für `%`. Übersetzt wird nur, wenn der ganze Wert gültig kodiert ist; ein Passwort wie `50%wort` gilt unverändert.

### 3.4 Weg 0: Fertige Images von ghcr.io

**Zuerst prüfen**, ob es beide Images zu deiner Version gibt. Scheitert einer der Befehle, weiter mit Weg A. Ältere Images passen nicht
zu dieser Anleitung.

```bash
docker manifest inspect "ghcr.io/kikokon/kikokon-backend:$(cat backend/VERSION)" > /dev/null && echo Backend: ok
docker manifest inspect "ghcr.io/kikokon/kikokon-frontend:$(cat backend/VERSION)" > /dev/null && echo Frontend: ok
```

Die Images baut `.github/workflows/release-images.yml` bei einem Versions-Tag im öffentlichen Repository, geprüft mit Trivy.

#### Installer für eine Neuinstallation

Der Installer verwendet die Version aus `backend/VERSION`. Die Schritte 3.2 und 3.3 übernimmt er selbst.

Für eine neue Installation mit fertigen Images genügt ein Skript. Es braucht nur Docker mit Compose (ab v2.20)
und `openssl`:

```bash
deploy/install.sh
```

Das Skript

1. prüft die Voraussetzungen und bricht ab, bevor es etwas ändert, wenn etwas fehlt,
2. fragt, ob es ein eigenes Forgejo mitinstallieren soll. Ohne Eingabe nutzt es deinen vorhandenen Server und fragt nach
   Adresse und Token (beides darf leer bleiben und lässt sich später eintragen). Danach wählst du die Datenbank, ohne Eingabe
   SQLite,
3. erzeugt alle Geheimnisse und schreibt sie nach `kikokon.env` neben dem Klon, lesbar nur für dich,
4. lädt die Images, startet KIKokon, wartet auf die erste Antwort und nennt den nächsten Schritt.

Automatische Updates schaltet das Skript nicht ein, das geht danach mit Abschnitt 3.13.

Findet es eine bestehende Installation (Env-Datei, Daten-Volume oder Container), ändert es nichts. Scheitert der Start, etwa weil
Port `80` belegt ist, die Ursache beheben und das Skript erneut starten: Es macht mit denselben Geheimnissen weiter.

Für das mitgelieferte Forgejo (Compose ab v2.29) fragt das Skript nach Name oder Adresse des Rechners, Port, Admin-Konto und Organisation. Es legt
beides samt Zugangstoken an und verbindet KIKokon damit. Das Startpasswort erscheint einmal am Bildschirm. Forgejo ist danach im
ganzen Netz über HTTP erreichbar, also ohne Verschlüsselung; die Registrierung ist aus. Scheitert die Einrichtung, entfernt das
Skript das neue Forgejo wieder. Webhooks und die CI richtest du danach selbst ein; im Webhook ist die Adresse von KIKokon
`http://backend:8000/api/v1/cicd/forgejo-webhook`. Ist das Passwort verloren, setzt dieser Befehl ein neues, das der Admin beim Anmelden ändert:

```bash
docker exec -it kikokon-forgejo forgejo admin user change-password --username <name> --password <neues-passwort>
```

Bei PostgreSQL gibt es zwei Wege. Mitgeliefert startet das Skript den Dienst `kikokon-postgres` und erzeugt die Passwörter. Für
einen vorhandenen Server ab Version 14 legst du dort vorher eine leere Datenbank in UTF-8 mit eigenem Benutzer als Eigentümer an.
Namen dürfen Buchstaben, Ziffern, `_` und `-` enthalten, das Passwort außerdem `. ~ ! * + =`. Läuft der Server auf demselben
Rechner, muss er Verbindungen aus den Netzen von Docker annehmen.
Das Skript prüft die Verbindung, bevor es etwas einrichtet, und ändert am Server selbst nichts. Das mitgelieferte Forgejo nutzt
dieselbe Datenbankart, immer mit eigener Datenbank und eigenem Benutzer. Scheitert die Einrichtung von Forgejo auf einem
vorhandenen Server, leere dessen Datenbank vor dem nächsten Versuch.

Mit `--env-file DATEI` legst du einen anderen Ablageort fest, mit `--registry ADRESSE` und `--tag VERSION` andere Images.
Für alle späteren Befehle dieser Anleitung, etwa um KIKokon fürs Netz zu öffnen, diese Zeile im Klon ausführen:

```bash
export KIKOKON_COMPOSE="docker compose --env-file ../kikokon.env -f docker/docker-compose.yml"
```

##### Git-Server wählen

| Weg | Für wen | Wahl im Installer |
| :--- | :--- | :--- |
| Vorhandenes Forgejo | Es läuft schon ein Forgejo | keine Eingabe, danach Adresse und Token |
| Mitgeliefertes Forgejo | Es gibt noch keinen Git-Server | Forgejo mitinstallieren |
| GitHub | Repos verbinden, Issues und Meilensteine abgleichen, KI-Läufe gesperrt | manuell mit `GIT_SERVER=github` einrichten |

- **Eine Adresse für alle:** Browser, KIKokon und Worker erreichen das mitgelieferte Forgejo unter derselben Adresse
  (`FORGEJO_BASE_URL`), deshalb nicht `localhost`. Es ist nur für das eigene Netz gedacht. Soll es auch von außen erreichbar sein,
  richtest du Router, Proxy und HTTPS selbst ein.
- **CI ist freiwillig:** Ein Runner für Forgejo gehört nicht dazu. Ohne CI führt der Worker vor jedem Merge die Prüfbefehle des
  Projekts aus. Dafür brauchst du einen [Worker](installation/worker.md), den der Installer nicht einrichtet. Trage die
  Prüfbefehle gleich beim Anlegen des Projekts ein: [Prüflauf ohne CI](betrieb/prueflauf-ohne-ci.md).
- **Webhooks:** Das `WEBHOOK_SECRET` steht in `kikokon.env`, das Eintragen in Forgejo beschreibt Abschnitt 3.6. Im Profil
  `organisation` startet KIKokon ohne `WEBHOOK_SECRET` nicht: [Vorgaben](installation/organisation.md).
- **Neue Version:** Forgejo wird nie von selbst aktualisiert. Den Wechsel beschreibt das
  [Runbook](betrieb/runbook-kikokon-reagiert-nicht.md#forgejo-version).

##### Vorhandenes PostgreSQL vorbereiten

Als Verwalter auf dem Datenbankserver, mit eigenen Passwörtern:

```sql
CREATE ROLE kikokon LOGIN PASSWORD '<passwort>';
CREATE DATABASE kikokon OWNER kikokon ENCODING 'UTF8' TEMPLATE template0;
REVOKE ALL ON DATABASE kikokon FROM PUBLIC;
```

Mit mitgeliefertem Forgejo dieselben drei Befehle noch einmal mit dem Namen `forgejo` und einem anderen Passwort ausführen.

Weiter geht es mit Abschnitt 3.6.

#### Manuelle Einrichtung

In `kikokon.env` `KIKOKON_IMAGE_REGISTRY=ghcr.io/kikokon` eintragen (Vorgabe der Vorlage) und aus dem
Wurzelverzeichnis des Klons:

```bash
export KIKOKON_COMPOSE="docker compose --env-file /opt/kikokon-config/kikokon.env -f docker/docker-compose.yml"

# 1. Images laden statt bauen
$KIKOKON_COMPOSE pull backend frontend

# 2.–4. wie in Weg A: Container anlegen, config.yaml kopieren, starten
$KIKOKON_COMPOSE up --no-start
docker cp /opt/kikokon-config/config.yaml kikokon-backend:/app/data/config.yaml
$KIKOKON_COMPOSE up -d
```

Für Portainer gilt Abschnitt 3.5 ohne den Build-Schritt: `KIKOKON_IMAGE_REGISTRY=ghcr.io/kikokon` setzen.
Neue Versionen holst du mit `$KIKOKON_COMPOSE pull` und `$KIKOKON_COMPOSE up -d` oder automatisch nach Abschnitt 3.13. Prüfen und Hinweise wie in Weg A.

### 3.4a Weg A: Bauen und starten mit Docker Compose

In `kikokon.env` muss `KIKOKON_IMAGE_REGISTRY=local/kikokon` stehen. Dann aus dem Wurzelverzeichnis des Klons:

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
curl http://localhost/api/v1/health
# {"status": "ok", ..., "profile": "heimserver", "stage": "produktion", ...}
curl -I http://localhost/
docker logs kikokon-backend   # einmaliger Einrichtungscode für den ersten Start
```

Danach im Browser `http://localhost/` öffnen und im Einrichtungsdialog das Admin-Konto samt Passwort (mit dem
einmaligen Einrichtungscode aus dem Backend-Log) anlegen. Erst danach bei Bedarf `KIKOKON_BIND_HOST=0.0.0.0` in
`kikokon.env` setzen und `$KIKOKON_COMPOSE up -d` erneut ausführen, um die Oberfläche fürs Netz zu öffnen.
Optional Beispieldaten anlegen:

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

Ohne Registry hilft die Anleitung [Raspberry Pi mit Portainer](installation/raspberry-pi-portainer.md).

Voraussetzung ist eine Container-Registry (z. B. die Paket-Registry einer eigenen Forgejo-Instanz),
in die die CI (`.forgejo/workflows/ci-cd.yml`) die Images `kikokon-backend` und `kikokon-frontend` für
`linux/arm64` und `linux/amd64` schiebt. Alternativ einmalig selbst bauen und hochladen:

```bash
docker buildx build --platform linux/amd64,linux/arm64 --build-context doctor=tools/kikokon-doctor -f docker/backend.Dockerfile \
  -t registry.example.org/example-org/kikokon-backend:latest --push backend
docker buildx build --platform linux/amd64,linux/arm64 -f docker/frontend.Dockerfile \
  -t registry.example.org/example-org/kikokon-frontend:latest --push .
```

Dann:

1. `config.yaml` (Abschnitt 3.2) in das Daten-Volume oder als Read-only-Bind-Mount auf den Host legen. Das muss **vor dem
   ersten Start und vor einem Update** geschehen: Ist `KIKOKON_CONFIG_FILE` gesetzt und fehlt die Datei, startet das Backend nicht.
   Die beiden Volumes legst du vorher selbst an, wie in [Raspberry Pi mit Portainer, Abschnitt 3](installation/raspberry-pi-portainer.md#3-volumes-und-werte-vorbereiten).
2. In Portainer **Stacks › Add stack** mit dem Inhalt von `docker-compose.portainer.yml` anlegen.
3. Unter **Environment variables** die Werte aus `kikokon.env` eintragen (oder die Datei über
   „Load variables from .env file“ hochladen). Zusätzlich gilt für Weg B:
   - `KIKOKON_IMAGE_REGISTRY=registry.example.org/example-org`
   - `KIKOKON_DATA_VOLUME` und `KIKOKON_DOCS_VOLUME` mit genau den Namen, die du in Schritt 1 angelegt hast. Bestehende Stacks tragen hier ihre
     [bisherigen Namen](installation/raspberry-pi-portainer.md#6-aktualisieren) ein und behalten so ihre Daten
   - für automatische Updates `COMPOSE_PROFILES=updates` und `WATCHTOWER_API_TOKEN` (Abschnitt 3.13)
   - `BACKEND_UPSTREAM=http://kikokon.example.org:8008` (Adresse des Backends aus Sicht des Frontend-Containers;
     das Backend läuft im Host-Netz auf Port `8008`, damit Wake-on-LAN-Pakete das LAN erreichen).
4. **Deploy the stack**. Prüfen mit `curl http://kikokon.example.org:8008/api/v1/health`, Oberfläche unter Port `3080`.

Mit `COMPOSE_PROFILES=updates` prüft Watchtower alle 5 Minuten auf neue Images und installiert sie. Dabei
startet KIKokon neu und ist kurz nicht erreichbar. Aktualisiert werden nur Container mit dem Label
`com.centurylinklabs.watchtower.enable=true`.

**Die wichtigsten Variablen des Backends:**

| Variable | Bedeutung |
| :--- | :--- |
| `KIKOKON_PROFILE` | Betriebsprofil: `entwicklung`, `heimserver` oder `organisation` |
| `KIKOKON_STAGE` | Betriebsstufe: `test`, `staging` oder `produktion` |
| `KIKOKON_CONFIG_FILE` | Pfad zur privaten YAML-Datei |
| `GIT_SERVER` | `forgejo` (Standard). Bei einem falschen Wert startet KIKokon trotzdem, nur die Git-Funktionen lehnen mit Grund ab. Mit `github` lassen sich bisher nur Repos verbinden sowie Issues und Meilensteine abgleichen. Server, Grund und gesetzte Werte zeigt „Einstellungen“ unter „Verbindungen“ |
| `GITHUB_API_BASE_URL`, `GITHUB_API_TOKEN` | Nur mit `GIT_SERVER=github`: https-Adresse der GitHub-API (bei GitHub Enterprise mit `/api/v3` am Ende) und ein Fine-grained Token mit Zugriff auf die Repos. Rechte: Metadata lesen, Contents, Pull requests und Issues schreiben, Actions und Commit statuses lesen |
| `FORGEJO_BASE_URL` | Adresse der eigenen Forgejo-Instanz |
| `REGISTRY_BASE_URL`, `REGISTRY_NAMESPACE` | Adresse und Namensraum der Container-Registry |
| `REGISTRY_USERNAME`, `REGISTRY_TOKEN` | Anmeldung an dieser Registry. Leer: der Namensraum und bei der Registry von Forgejo `FORGEJO_API_TOKEN`. Eine andere Registry braucht ein eigenes Token |
| `REGISTRY_ALLOWED_HOSTS` | weitere Rechner, von denen Images kommen dürfen |
| `WORKER_HOST`, `WORKER_TOKEN` | Adresse und Token des KI-Workers |
| `WORKER_ALLOWED_URLS` | Adressen weiterer Worker, die KIKokon ansprechen darf, durch Komma getrennt, z. B. `http://worker-1.example.org:8100`. Leer: die Liste aus der YAML-Datei (`KIKOKON_CONFIG_FILE`), ohne sie nur der Worker aus `WORKER_HOST` ([Einzelheiten](installation/worker.md#5-kikokon-den-worker-nennen)) |
| `WORKER_MAC`, `WORKER_BROADCAST` | nur für einen Worker, der per Wake-on-LAN geweckt wird |
| `WATCHTOWER_API_URL`, `WATCHTOWER_API_TOKEN` | Adresse und Token von Watchtower |
| `WATCHTOWER_IMAGES` | Nur für Test-Stages mit eigenem Watchtower: Images, die KIKokon dort aktualisieren lässt, durch Komma getrennt. Auf die automatischen Updates von KIKokon wirkt der Wert nicht |
| `DEPLOY_ALLOWED_HOSTS` | weitere Rechner, die eine Stage ausrollen dürfen |
| `CORS_ALLOWED_ORIGINS` | fremde Web-Adressen, die die API im Browser aufrufen dürfen. Meist leer |
| `KIKOKON_METRICS_TOKEN` | Lese-Token, mit dem eine Überwachung die Kennzahlen unter `/api/v1/health/operations` abfragt |
| `PI_DIAGNOSE_URL`, `PI_DIAGNOSE_TOKEN` | Adresse und Token der lesenden Diagnose des Rechners (`deploy/pi-diagnose/README.md`) |
| `WEBHOOK_SECRET` | gemeinsames Geheimnis für alle eingehenden Webhooks |
| `WEBHOOK_SECRET_OPTIONAL` | `true` erlaubt Webhooks ohne Geheimnis, nur für die lokale Entwicklung. Wirkt nicht über die Compose-Vorlagen |

Alle Variablen der Compose-Vorlagen stehen mit Erklärung in `deploy/compose.env.example`. Leere Werte gelten als nicht gesetzt:
Dann zählen die YAML-Datei, das Profil und die Vorgaben.

### 3.6 Nach der Installation (alle Wege)

1. **Ersteinrichtung & Schreibschutz (Standard an):** Beim ersten Aufruf der Oberfläche führt ein Dialog durch
   das Anlegen des Admin-Kontos (Benutzername, Passwort und bei Zugriff über Proxy/Netz der einmalige
   Einrichtungscode aus `docker logs kikokon-backend` bzw. `docker exec kikokon-backend python manage.py write_protection --setup-code`).
   Danach ist der Schreibschutz automatisch eingeschaltet. Zum Lesen und Ändern ist eine Anmeldung oder ein
   API-Token erforderlich. Die Anmeldepflicht zum Lesen gilt auch bei abgeschaltetem Schreibschutz.
   Für Weg 0/A öffnet erst `KIKOKON_BIND_HOST=0.0.0.0` in `kikokon.env` (nach der Einrichtung) Port `80` für das
   eigene Netz; das Backend (Port `8000`) bleibt intern hinter dem Frontend-Proxy.
   Passwort verloren oder Konto gesperrt: Abschnitt 3.12.
2. **Webhooks**: Dasselbe `WEBHOOK_SECRET` an drei Stellen hinterlegen: in `kikokon.env` bzw. den Portainer-Variablen, in
   Forgejo als Repository-Secret `WEBHOOK_SECRET` für die CI und im Header `X-Webhook-Secret` der Webhooks von Forgejo und
   Ticketsystemen. Am besten vor dem Ausrollen: Ohne Secret beantwortet KIKokon eingehende Webhooks mit HTTP `401`, und beim
   Start erscheint eine Warnung im Log.
   Die Webhooks unter `/api/v1/cicd/` nehmen statt des Headers auch eine Signatur an: `X-Hub-Signature-256` mit
   HMAC-SHA256 über den Inhalt und `WEBHOOK_SECRET` als Schlüssel. Ein gültiger Nachweis genügt.
   Damit der Automatiklauf bei roter CI die gescheiterten Tests kennt, kann die CI sie selbst melden:
   [docs/betrieb/ci-fehler-melden.md](betrieb/ci-fehler-melden.md).
3. **Optionaler Worker** für KI-Läufe: [KI-Worker anbinden](installation/worker.md).
4. **Sicherung**: siehe Abschnitt 3.7.

#### Fehlversuche bei der lokalen Anmeldung

Unter **Einstellungen → Anwendung → Sicherheit und Konten** ändern Admins die Grenzen.
Pro festem Zeitfenster von 15 Sekunden sind 30 Fehlversuche je Adresse und davon höchstens
5 je Konto und Adresse möglich. Für den Einrichtungscode gelten eigene Zähler, unabhängig
vom gewählten Kontonamen. HTTP 429 nennt die verbleibende Zeit in Sekunden (`Retry-After`).
Abgewiesene Versuche verlängern das Fenster nicht.

In der Standardinstallation zählt KIKokon alle Aufrufer unter der Adresse des mitgelieferten
nginx. Bei IPv6 zählt jeweils das /64-Netz. Nach erfolgreicher Anmeldung oder Ersteinrichtung
erkennt KIKokon den Browser für dieses Konto ein Jahr lang an einem signierten Cookie.
Für ihn gilt nur ein eigener Zähler mit derselben Grenze wie für Konto und Adresse.
Ein neuer Browser muss bei einem laufenden Angriff warten, bis wieder Versuche frei sind.

Nur bei einem bereits vertrauenswürdigen Proxy aus
`KIKOKON_TRUSTED_PROXIES` zählt die letzte Adresse in `X-Forwarded-For`. Der Proxy muss
die tatsächliche Gegenstelle dort selbst eintragen. Keine zusätzlichen Proxys allein
für die Begrenzung als Anmelde-Proxy freigeben.

### 3.7 Datenbank sichern

**Am einfachsten mit `kikokon doctor`** ([Einrichtung](../deploy/waechter/README.md#auf-dem-docker-rechner),
[unterstützte Plattformen](../deploy/waechter/README.md#plattformen) einschließlich Podman):

```bash
kikokon doctor backup
```

Der Befehl sichert SQLite oder die mitgelieferte PostgreSQL im laufenden Betrieb in den Ordner `KIKOKON_BACKUP_DIR`. Die Datei
enthält alle Daten von KIKokon, aber nicht `config.yaml`; diese zusätzlich wie unten sichern. Alte Sicherungen löscht er nicht.
Kopien gehören auch auf ein anderes Gerät, sonst sind sie bei einem Plattenausfall mit verloren.

Ein mitgeliefertes Forgejo sichert der Befehl gleich mit und hält es dafür kurz an. Diese Dateien heißen `forgejo-<datum>…`. Das
Zurückspielen beschreibt das [Runbook](betrieb/runbook-kikokon-reagiert-nicht.md#forgejo-zurueckspielen).

Zurückspielen (ersetzt den aktuellen Inhalt, sichert ihn aber vorher und stellt ihn bei einem Fehler wieder her):

```bash
kikokon doctor restore kikokon-<datum>.sqlite3
```

Einzelheiten stehen im [Runbook](betrieb/runbook-kikokon-reagiert-nicht.md#zurueckspielen).

**Ohne `kikokon doctor`:**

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
docker exec kikokon-postgres psql -U kikokon -d kikokon -c "DROP SCHEMA public CASCADE" \
  -c "CREATE SCHEMA public AUTHORIZATION pg_database_owner" -c "GRANT USAGE ON SCHEMA public TO PUBLIC"
docker exec -i kikokon-postgres pg_restore -U kikokon -d kikokon --no-owner < kikokon-pg-<datum>.dump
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
   curl http://localhost/api/v1/health                      # HTTP 200, "status": "ok"
   docker logs kikokon-backend 2>&1 | grep "PostgreSQL aktiv"
   ```

   `diff` darf keine Unterschiede zeigen (u. a. Zeilen `projects.Project …`, `tasks.Task …`, `auth.User …`).
   Danach im Browser anmelden bzw. bei eingeschaltetem Schreibschutz eine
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

### 3.9 Django-Schlüssel wechseln

Mit `DJANGO_SECRET_KEY` signiert KIKokon Anmeldungen und verschlüsselt die Startangaben wartender KI-Läufe. Ist kein eigener
Wert gesetzt, liegt der Schlüssel in der Datei `.django_secret_key` im Daten-Volume, und beim Start steht ein Hinweis im Log.

**Folgen:** Alle müssen sich einmal neu anmelden, und wartende KI-Läufe scheitern. Gespeicherte Zugangsdaten bleiben lesbar,
sie hängen nur an `KIKOKON_SECRETS_KEY`. Diesen Wert dabei nicht ändern.

1. **Sichern:** wie in Abschnitt 3.7.
2. **Keine laufenden oder wartenden KI-Läufe:** Die letzte Zeile der Ausgabe muss `0` sein, sonst abwarten.

   ```bash
   docker exec kikokon-backend python manage.py shell --no-imports -c "from apps.ai_assistant.models import AgentExecutionRun as R; print(R.objects.filter(status='PENDING').count())"
   ```

3. **Neuen Wert erzeugen** und als `DJANGO_SECRET_KEY` in `kikokon.env` bzw. in den Portainer-Variablen des Stacks eintragen.
   Der Portainer-Stack braucht dafür in seiner Compose-Datei die Zeile `DJANGO_SECRET_KEY` aus der aktuellen Vorlage.

   ```bash
   python3 -c "import secrets; print(secrets.token_urlsafe(50))"
   ```

4. **Backend neu anlegen:** ein bloßer Neustart übernimmt den Wert nicht. In Portainer den Stack aktualisieren, sonst:

   ```bash
   $KIKOKON_COMPOSE up -d backend
   ```

5. **Prüfen:** neu anmelden. Der Hinweis auf `.django_secret_key` steht nicht mehr im Log.

**Rückweg:** `DJANGO_SECRET_KEY` wieder leeren und Schritt 4 wiederholen. KIKokon benutzt dann erneut die Datei im Daten-Volume.

### 3.10 Eigener HTTPS-Proxy

Oberfläche und API liegen unter derselben Adresse. Im reinen HTTP-Zugang ohne eigenen Proxy ist nichts einzustellen. Steht ein
eigener Reverse-Proxy mit HTTPS davor:

1. Der Proxy reicht den öffentlichen `Host` unverändert weiter.
2. In `kikokon.env` bzw. den Portainer-Variablen die öffentliche Adresse samt Schema und Port eintragen, mehrere durch Komma
   getrennt, und die Cookies auf HTTPS beschränken:

   ```dotenv
   CSRF_TRUSTED_ORIGINS=https://kikokon.example.org
   SESSION_COOKIE_SECURE=true
   CSRF_COOKIE_SECURE=true
   ```

3. `SECURE_PROXY_SSL_HEADER_ENABLED` leer lassen, wenn dein Proxy wie üblich auf das mitgelieferte Frontend zeigt. `true` wirkt nur,
   wenn ein vertrauenswürdiger Proxy das Backend direkt anspricht, `X-Forwarded-Proto` selbst setzt und sonst niemand das Backend
   erreicht.
4. Backend neu anlegen, anmelden und eine Änderung speichern.

Antwortet KIKokon beim Speichern im Browser mit HTTP `403`, stimmt meist die eingetragene Adresse nicht: Schema, Name und Port
müssen genau der Adresse im Browser entsprechen.

### 3.11 Skripte und Statusabfragen

Ohne Anmeldung lesbar sind `/api/v1/health`, `/api/v1/health/ready` und `/api/v1/health/operations` für Betriebsprüfungen und
`/api/v1/auth/status` für den Anmeldestatus. Metriken und Vorschau-Freigaben verlangen jeweils ihren eigenen Token,
Webhooks das Webhook-Secret. Alles andere braucht eine Sitzung oder einen API-Token: ohne Anmeldung HTTP `401`, mit zu wenig Rechten HTTP `403`.

Einen API-Token legt ein Admin unter *Einstellungen › Schreibschutz der API* an, mit der kleinsten passenden Rolle
([Rollen und Rechte](bedienung/rollen.md)). Beim Schreiben verlangt die API `Content-Type: application/json`, sonst antwortet sie
mit HTTP `415`. Bei leeren Aufrufen `{}` senden.

```bash
curl -fsS http://localhost/api/v1/health
curl -fsS http://localhost/api/v1/tasks -H "Authorization: Bearer $TOKEN"
curl -fsS -X POST http://localhost/api/v1/tasks -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" -d '{"title":"Test"}'
```

### 3.12 Zugang verloren

Konten, Tokens und Daten bleiben bei allen Schritten erhalten. `admin` durch den eigenen Benutzernamen ersetzen.

```bash
# Stand anzeigen
docker exec kikokon-backend python manage.py write_protection
# Gesperrtes Konto entsperren
docker exec kikokon-backend python manage.py write_protection --unlock admin
# Neues Passwort setzen (fragt danach)
docker exec -it kikokon-backend python manage.py changepassword admin
```

Ohne Zugriff auf den Docker-Host geht dasselbe über die Container-Konsole in Portainer.

`KIKOKON_WRITE_PROTECTION=off` stellt einen verlorenen Zugang nicht wieder her: Lesen, Konten, Tokens und Prüfbefehle des Workers
verlangen weiter eine Anmeldung. Der Wert erlaubt nur allen, die KIKokon erreichen, das übrige Schreiben ohne Anmeldung. Er ist für
Störungen des Schreibschutzes gedacht, danach sofort wieder leeren und das Backend neu anlegen.

---

### 3.13 Automatische Updates und Rechte der Container

**Automatische Updates** übernimmt Watchtower. Es braucht den Docker-Socket und hat damit volle Rechte auf dem Rechner. Deshalb
startet es nur, wenn du es in `kikokon.env` (bei Portainer unter **Environment variables**) einschaltest:

```dotenv
# Weitere Profile bleiben stehen, z. B. postgres,updates oder postgres,forgejo,updates
COMPOSE_PROFILES=updates
WATCHTOWER_API_TOKEN=<zufallswert>
```

Watchtower sucht dann alle 5 Minuten nach neuen Images. Danach `$KIKOKON_COMPOSE up -d` ausführen oder den Stack in Portainer aktualisieren. Lief Watchtower schon bisher, trage
`COMPOSE_PROFILES=updates` **vor** dem nächsten Update ein. Ohne den Eintrag bleibt ein laufendes Watchtower zwar zunächst stehen, startet nach
`docker compose down` aber nicht mehr. Ist ein Token gesetzt und Watchtower nicht erreichbar, steht das eine Minute nach dem Start im
Log des Backends. Liegen die Images in einer privaten Registry, trage den Benutzernamen in `REPO_USER` und ein Lese-Token in `REPO_PASS` ein.
Für die öffentlichen Images bleiben beide leer. Ausschalten: den Eintrag entfernen und `docker rm -f kikokon-watchtower` ausführen (Portainer: `watchtower`).

**Rechte:** Backend und Frontend arbeiten ohne root, das Backend als Benutzer `10001`, das Frontend als `101`. Beim ersten Start gehen
die Dateien im Daten-Volume an den Benutzer `10001` über. Ein Rücksprung auf eine ältere Version ist weiter möglich. Jeder weitere
Start passt nur an, was neu dazugekommen ist, etwa mit `docker cp` kopierte Dateien.

- Lassen sich die Rechte nicht ändern, startet KIKokon trotzdem, aber als root, und meldet das im Log. Abhilfe bei einem eigenen
  Datenordner auf dem Host: `sudo chown -R 10001:0 <ordner>`.
- Dateien aus `KIKOKON_CONFIG_FILE`, `KIKOKON_PROXY_SECRET_FILE` und `KIKOKON_SECRETS_KEY_FILE` dürfen weiter nur für root lesbar sein,
  wenn der Pfad als Umgebungsvariable gesetzt ist. Nach einer Änderung an so einer Datei das Backend neu starten.
- Auf OpenShift ändert sich nichts, dort läuft KIKokon schon immer mit einer zugewiesenen Benutzer-ID.

## 4. Hinweise für das Profil `organisation`

Das Profil `organisation` ist für den Betrieb in Behörden und Unternehmen gedacht und startet nur mit
vollständiger, sicherer Konfiguration. Fehlt ein Pflichtwert, bricht der Start mit `ImproperlyConfigured`
und einer Liste aller Mängel ab. Die verbindlichen Vorgaben stehen in
[docs/installation/organisation.md](installation/organisation.md), die Manifeste in [openshift/README.md](../openshift/README.md).

Das Wichtigste vorab:

- **Datenbank:** PostgreSQL über `DATABASE_URL` (eigener Server oder der Dienst aus Abschnitt 3.3). Der Treiber
  ist in jedem Backend-Image aus `requirements.lock` enthalten; ein eigener Build ist nicht nötig.
- **Anmeldung:** Pflicht (`STRICT_AUTH`). Benutzer kommen über einen OAuth-/Reverse-Proxy, dessen Adressen in
  `KIKOKON_TRUSTED_PROXIES` stehen, oder über einen festen `KIKOKON_API_TOKEN` (mind. 32 Zeichen).
  Mit Proxy ist zusätzlich ein gemeinsames Geheimnis Pflicht, als Datei über `KIKOKON_PROXY_SECRET_FILE`
  ([Sicherer Weg](installation/organisation.md#6-sicherer-weg-vom-anmelde-proxy-zum-backend)).
  Rollen aus Headern werden nicht akzeptiert. Ohne zugeordnete Gruppe oder eigenes Konto gibt es keinen Zugang
  ([Zugang und Rolle](installation/organisation.md#5-zugang-und-rolle-bei-der-anmeldung-über-den-proxy)).
- **TLS:** Erreichbar nur per HTTPS hinter dem Proxy; sichere Cookies sind fest aktiv,
  `CORS_ALLOWED_ORIGINS` nur mit `https://`.
- **Geheimnisse:** `DJANGO_SECRET_KEY` und `WEBHOOK_SECRET` (je mind. 32 Zeichen) aus einem Secret;
  der Schlüssel für gespeicherte Zugangsdaten nur als Datei über `KIKOKON_SECRETS_KEY_FILE`.
- **Abgeschaltet:** automatischer Merge und Wake-on-LAN. CLI-Worker sind aus, bis sie
  [bewusst eingeschaltet](installation/organisation.md#4-worker-bewusst-einschalten) werden.
- **Ticketsystem:** Anbindung über `backend/apps/servicedesk/` (Adapter je System).
- `DJANGO_ALLOWED_HOSTS` ohne `*` und nicht nur `localhost`.

Für eine erste Probe ohne Cluster lässt sich das Profil lokal starten, indem die Werte aus der Tabelle in
`docs/installation/organisation.md` als Umgebungsvariablen gesetzt werden; `python manage.py check` meldet
fehlende Werte vollständig.

---

## 5. Fehlerbehebung

| Meldung / Verhalten | Ursache und Abhilfe |
| :--- | :--- |
| `pip install` bricht mit `No matching distribution` oder Hash-Fehlern ab | Falsche Python-Version. Python 3.12 verwenden (`python --version` im aktivierten venv). |
| `ensurepip is not available` beim Anlegen des venv | Paket `python3.12-venv` (Debian/Ubuntu) installieren. |
| `npm ci` meldet Peer-Konflikte | `--legacy-peer-deps` mitgeben. |
| `Konfigurationsdatei KIKOKON_CONFIG_FILE nicht gefunden` | Pfad in `KIKOKON_CONFIG_FILE` prüfen; im Container muss die Datei unter diesem Pfad liegen (Abschnitt 3.4a, Schritt 3). |
| `Watchtower antwortet nicht` im Log des Backends | Watchtower läuft nicht, Updates kommen nicht von selbst: Abschnitt 3.13. Ohne automatische Updates `WATCHTOWER_API_TOKEN` leeren. |
| `KIKokon läuft weiter als root` im Log des Backends | Die Rechte im Datenordner ließen sich nicht ändern, etwa bei einer Netzwerkfreigabe: Abschnitt 3.13. |
| `No such image: kikokon-backend:latest` oder `invalid reference format` beim Compose-Start | `KIKOKON_IMAGE_REGISTRY` endet auf `/` oder `--env-file` fehlt. |
| `manifest unknown` beim `pull` von `ghcr.io/kikokon/…` | `KIKOKON_IMAGE_TAG` nennt keine veröffentlichte Version; `latest` oder eine Version ohne führendes `v` (z. B. `1.2.3`) verwenden. |
| `Bad Request (400)` im Browser | Hostname fehlt in `DJANGO_ALLOWED_HOSTS`. Die Compose-Vorlagen erlauben ohne eigenen Wert IP-Adressen, Namen ohne Punkt, `.local`, `.lan`, `.internal`, `.home.arpa` und die Adressen aus `CSRF_TRUSTED_ORIGINS`. Andere Namen so ergänzen: `DJANGO_ALLOWED_HOSTS=lan,kikokon.example.org`. |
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
