# Umstieg auf Version 0.2.1

Nur für bestehende Installationen vor 0.2.1. Neue Installationen brauchen diese Seite nicht.

Diese Anleitung beschreibt den sicheren Umstieg bestehender KIKokon-Installationen auf Version **0.2.1**
ohne Aussperren bestehender Nutzer, Skripte oder Worker-Tokens.

## Was sich in 0.2.1 ändert

### 1. Erster Start: Admin-Konto, lokaler Schutz und Schreibschutz als Standard

- **Kein offener Schreibzugriff vor der Einrichtung:** Solange kein Admin-Konto mit Passwort eingerichtet
  ist, nimmt das Backend schreibende API-Aufrufe nur noch direkt von `127.0.0.1` / `::1` an (ohne fremde
  `X-Forwarded-For`-/`X-Real-IP`-Header).
- **Einmaliger Einrichtungscode im Container-Log:** Für die erstmalige Einrichtung über Proxy oder Netzwerk
  erzeugt das Backend beim Start einen einmaligen Einrichtungscode und gibt ihn ausschließlich im
  Container-Log (`docker logs kikokon-backend`) aus – nie im Anwendungs-Logfile (`kikokon.log`) und nie in einer
  API-Antwort. Nach Abschluss der Einrichtung verfällt der Code sofort.
- **API-Tokens nie anonym:** `POST /api/v1/auth/tokens` und `DELETE /api/v1/auth/tokens/{id}` verlangen immer eine
  echte Anmeldung (Sitzung, gültiger Token mit Rolle `ADMIN` oder vertrauter Proxy mit dieser Rolle) – auch auf
  `127.0.0.1` und auch bei ausgeschaltetem Schreibschutz.
- **Ersteinrichtung in der Oberfläche:** Beim ersten Aufruf einer noch uneingerichteten Instanz öffnet sich der
  Dialog *Ersteinrichtung: Admin-Konto anlegen*. Nach Festlegen von Admin-Name und Passwort ist der Schreibschutz
  automatisch eingeschaltet (Standard ist ab 0.2.1 **ein**, nicht mehr aus).

### 2. Eigene Benutzerkonten mit fester Rolle und Fail-Closed-Schreibschutz

- **Anmeldung nur mit eigenem Konto:** `POST /api/v1/auth/login` prüft Benutzername und eigenes gehashtes Passwort
  eines aktiven Kontos. Die Rolle kommt fest aus dem Benutzerkonto (`UserProfile`) und ist in der Anmeldemaske
  nicht mehr wählbar. Unbekannte Benutzernamen sowie Demo-Konten ohne eigenes Passwort werden mit HTTP 401 abgelehnt.
- **Gemeinsames Schreib-Passwort entfällt (automatische Überführung):** Beim Update überführt die Migration
  `0060_migrate_write_password_to_admin_account` ein bestehendes gemeinsames Schreib-Passwort automatisch als
  vorhandenen Passwort-Hash in ein aktives `ADMIN`-Konto (`admin_username`, Standard `admin`) und leert
  anschließend `write_password_hash`. Niemand, der vorher schreiben durfte, wird ausgesperrt.
- **Kontenverwaltung nur für `ADMIN`:** Konten anlegen, Rollen ändern, Passwörter setzen sowie Konten sperren oder
  entsperren darf ausschließlich ein angemeldetes `ADMIN`-Konto unter *Einstellungen › Benutzerkonten*
  (`GET/POST /api/v1/auth/accounts`, `PATCH /api/v1/auth/accounts/{id}`). Rollenänderungen und Sperren wirken
  sofort auf laufende Browser-Sitzungen; das letzte aktive `ADMIN`-Konto kann nicht gesperrt oder herabgestuft werden.
- **Bestehende API-Tokens bleiben funktionsfähig:** Vorhandene API-Tokens in der Datenbank behalten ihre
  gespeicherte Rolle (Alt-Tokens ohne Rollenfeld aus Versionen vor 0.2.0 erhielten per Migration
  `0043_api_token_roles` bereits die Rolle `ARCHITECT`; explizit angelegte Tokens behalten ihre gewählte Rolle)
  und funktionieren sofort nach dem Update ohne Unterbrechung weiter.
- **Fail-Closed bei Datenbankfehler:** Ist die Datenbank nicht lesbar, werden schreibende Aufrufe vorsorglich
  abgelehnt (HTTP 401 bzw. HTTP 503 bei der Anmeldung), statt den Schreibschutz als ausgeschaltet zu behandeln.
  Der Notausgang `KIKOKON_WRITE_PROTECTION=off` wirkt ausschließlich als bewusst gesetzte Umgebungsvariable und
  schreibt eine deutliche Warnung (`SICHERHEITSHINWEIS`) ins Backend-Log.

### 3. Rollenprüfung an jedem schreibenden Endpunkt mit Default-Deny

- **Default-Deny (HTTP 403) für alle schreibenden Endpunkte:** Jeder schreibende API-Endpunkt (`POST`, `PUT`, `PATCH`, `DELETE`) deklariert seine erlaubten Rollen ausdrücklich (`@allow_roles(...)`); schreibende Endpunkte ohne Rollenangabe werden von `RoleEnforcingNinjaAPI` automatisch mit HTTP 403 abgelehnt.
- **Verbindliche Rollentabelle in [Rollen und Rechte](../bedienung/rollen.md):**
  - **Nur `ADMIN`:** Systemeinstellungen, Rollenprofile, Benachrichtigungskanäle, Benutzerkonten, API-Tokens (`POST/DELETE /api/v1/auth/tokens`), Schreibschutz-Schalter (`POST /api/v1/auth/protection`), APEX-Zugangsdaten (`POST/DELETE /api/v1/apex/stages/{id}/credentials`), Container-Konfiguration & -Secrets, Warteschlangen-Steuerung und Prompt-Cleanup.
  - **Nur `ADMIN` oder `PRODUCT_OWNER`:** Löschen von Projekten, Feature-Threads, Stages, Releases und Konzepten; Deploy, Promote (Test/Prod) und Rollback; Release-Merge und Einzel-PR-Merge; APEX-DB-Skripte/Schema/Export; Hotfix/Urgent-Änderungen; Vorschau-Freigaben und Öffentliche Roadmap.
  - **`DEVELOPER` und übrige Rollen:** Operative Aufgaben (Tasks, Snippets, Anhänge, Kommentare, Whiteboards, Mockups, Brainstorming, KI-Studio, Worktree-Preview/Verify/PR-Anlage) bleiben wie gewohnt erlaubt.
- **Oberfläche blendet unzulässige Aktionen aus:** Nicht erlaubte Schaltflächen (z. B. Projekt/Thread löschen, Merge, Deploy/Promote, Rollback, APEX-/Container-Zugangsdaten, Token-Verwaltung, Einstellungen speichern, Logs leeren) werden abhängig von der angemeldeten Rolle ausgeblendet.
- **Kein Aussperren bestehender Instanzen und Tokens:**
  - Das per Migration `0060` überführte Admin-Konto hat die Rolle `ADMIN` und behält Vollzugriff auf alle Aktionen.
  - Vorhandene API-Tokens behalten ihre gespeicherte Rolle (Alt-Tokens ohne Rollenfeld aus Versionen vor 0.2.0 bleiben `ARCHITECT`; explizit angelegte Tokens behalten ihre gewählte Rolle).
  - Eingehende CI-/Forgejo-Webhooks (`X-Webhook-Secret`) sowie Lesezugriffe des Workers bleiben unverändert funktionsfähig.
  - Skripte, die bisher mit einem `DEVELOPER`- oder `ARCHITECT`-Token schreibend auf nun eingeschränkte Endpunkte zugegriffen haben (z. B. Deploy, Release-Merge, Projekt/Thread löschen, Token-Verwaltung, Einstellungen), benötigen nach dem Update einen dedizierten `PRODUCT_OWNER`- bzw. `ADMIN`-Token.

### 4. Prüfbefehle des Workers nur durch `ADMIN` änderbar und im Audit-Log

- **Alle Worker-Befehlsfelder ausschließlich für angemeldete `ADMIN`:** Alle Felder, aus denen der KI-Worker
  Prüf- oder Schutzgeländer-Befehle bildet, verlangen immer eine echte Anmeldung (Sitzung, gültiger Token oder
  vertrauter Proxy) mit der Rolle `ADMIN` – auch wenn der Schreibschutz vorübergehend abgeschaltet ist:
  - **Systemeinstellungen** (`PUT /api/v1/settings/`, `POST /api/v1/settings/reset`): `worker_check_allowed_commands`,
    `worker_command_guard_enabled`, `worker_command_guard_allowed_containers`, `worker_command_guard_write_paths`.
  - **Projekt** (`POST /api/v1/projects/`, `PUT /api/v1/projects/{id}`): `verify_commands`.
  - **Anwendung / Build-Profil** (`POST /api/v1/projects/applications/`, `PUT /api/v1/projects/applications/{id}`):
    `eap_build`, `dummy_profile`, `simulator_ha_url`.
  - **APEX-Stage** (`POST/PUT /api/v1/projects/{id}/stages/*`, `POST/PUT /api/v1/projects/applications/{id}/stages/*`):
    `deploy_kind=apex`, `apex_source_dir` sowie Aktivieren/Deaktivieren von APEX-Stages.
  - Alle anderen Rollen (`DEVELOPER`, `ARCHITECT`, `PRODUCT_OWNER`, `OPERATOR`, `SECURITY`) erhalten bei einer
    Änderung dieser Felder **HTTP 403**, anonyme Aufrufe **HTTP 401**. Normale Metadatenänderungen an Projekten,
    Anwendungen und Docker-Stages bleiben für `PRODUCT_OWNER` und `ARCHITECT` wie bisher erlaubt, solange die
    Befehlsfelder unverändert bleiben.
- **Unveränderliches Audit-Log:** Jede Änderung an diesen Feldern wird über die neue Migration
  `0061_worker_command_audit_log` persistent in der Datenbank (`WorkerCommandAuditLog`) sowie im System-Log
  (`kikokon.log`, Präfix `[AUDIT]`) mit altem Wert, neuem Wert, Zielobjekt und angemeldetem Benutzer protokolliert.
  Angemeldete `ADMIN`-Konten können den Verlauf unter `GET /api/v1/settings/worker-command-audit` abrufen.
- **Keine Befehle aus Prompts oder Task-Texten:** Prüfläufe (`POST /api/v1/ai/worker/worktree/{task_id}/verify`)
  und Prüfaufgaben (`PRUEFUNG`) beziehen ihre Befehle ausschließlich aus diesen geschützten Feldern. Zusätzliche
  Befehlsfelder in Request-Bodies, Prompts, Task-Beschreibungen oder Kommentaren werden ignoriert; `cli=verify` über
  `/api/v1/ai/worker/execute` wird abgelehnt.
- **Kein Aussperren bestehender Instanzen und Tokens:**
  - Bestehende API-Tokens behalten beim Update ihre gespeicherte Rolle (Alt-Tokens ohne Rollenfeld bleiben
    `ARCHITECT`; explizit erzeugte Tokens behalten ihre gewählte Rolle).
  - Das per Migration `0060` überführte Admin-Konto besitzt die Rolle `ADMIN` und darf alle Prüfbefehle und
    Build-Profile unmittelbar weiter pflegen.
  - Vorhandene Prüfbefehle an Projekten, Anwendungen, Stages und Einstellungen bleiben unverändert erhalten und
    werden von bestehenden `DEVELOPER`-/`PO`-/`ARCHITECT`-Workflows weiterhin ausgeführt (nur das **Ändern** der
    Befehlsfelder ist auf `ADMIN` beschränkt).

### 5. Schreibzugriffe aus dem Browser

**Vor dem Update** die tatsächlich verwendete Browseradresse einschließlich Schema und Port prüfen.
Bei der Portainer-Vorlage (Port `3080`, z. B. `http://app.example.org:3080`) leitet der mitgelieferte Proxy den Host samt Port
weiter. Für diese gemeinsame Adresse von Oberfläche und API bleibt `CSRF_TRUSTED_ORIGINS` leer.
Eigene Proxys müssen den öffentlichen `Host` weiterreichen. Bei abweichender Browseradresse
die genaue Origin in der Stack-Umgebung oder der Konfigurationsdatei eintragen. Mehrere
Origins in der Umgebung mit Kommas trennen. Bei getrennten Hosts zusätzlich die passende
`CORS_ALLOWED_ORIGINS`-Freigabe einrichten. Die Oberfläche verwendet den gemeinsamen Pfad
`/api/v1` und liest das CSRF-Cookie auf ihrem eigenen Host.

Bei HTTPS am vorgeschalteten Proxy vor dem Update `SESSION_COOKIE_SECURE=true` und
`CSRF_COOKIE_SECURE=true` setzen. Wenn der Proxy HTTPS vor dem internen HTTP-Proxy beendet,
auch die externe Adresse, etwa `https://app.example.org`, in `CSRF_TRUSTED_ORIGINS` aufnehmen.
`SECURE_PROXY_SSL_HEADER_ENABLED=true` nur verwenden, wenn der vertrauenswürdige Proxy
`X-Forwarded-Proto` selbst setzt und direkte Zugriffe auf das Backend ausgeschlossen sind.
Für einen reinen HTTP-Zugang die Cookie-Optionen auf dem Profilstandard belassen.

**Nach dem Update** Backend und Frontend gemeinsam aktualisieren, offene Tabs neu laden und
eine Änderung mit dem bisherigen Konto speichern. Die Oberfläche holt das Cookie über
`GET /api/v1/auth/status` und sendet bei Schreibzugriffen `X-CSRFToken`. Die Sitzung
braucht zusätzlich eine erlaubte `Origin` oder einen passenden `Referer`. Bei HTTPS
tragen beide Cookies `Secure`, das Sitzungscookie hat außerdem `HttpOnly` und `SameSite=Lax`.

Bestehende API-Tokens behalten ihre Rolle. Alt-Tokens aus der Migration `0043_api_token_roles`
bleiben `ARCHITECT`. Skripte senden den bisherigen Token als `Authorization: Bearer …`
oder `X-API-Key` ohne CSRF. Für Schreibzugriffe `Content-Type: application/json` setzen,
bei leeren POST-Aufrufen beispielsweise `{}` senden. Ein DELETE ohne Body funktioniert
auch ohne Content-Type. Nur die ausgewiesenen Datei-Uploads akzeptieren Multipart.

**Prüfbefehl** über die Browseradresse ausführen. Die drei erwarteten Statuscodes sind
`200`, `403` und `415`. Der Test verwendet keine Zugangsdaten und schreibt keine Fachdaten.

```bash
base=http://app.example.org:3080
curl -sS -o /dev/null -w '%{http_code}\n' "$base/api/v1/auth/status"
curl -sS -o /dev/null -w '%{http_code}\n' "$base/api/v1/auth/logout" \
  -H 'Origin: https://foreign.example.org' -H 'Content-Type: application/json' -d '{}'
curl -sS -o /dev/null -w '%{http_code}\n' "$base/api/v1/auth/logout" \
  -H "Origin: $base" -d 'check=1'
```

**Notausgang** bei HTTP 403 die öffentliche Adresse samt Port und HTTPS-Schema prüfen,
die exakte Origin ergänzen, das Backend neu starten und den Browser neu laden.
Bei HTTP 415 den Content-Type des Skripts korrigieren. Bis zur Korrektur stehen
vorhandene API-Tokens mit ihrer bisherigen Rolle für die API bereit. Der Schalter
`KIKOKON_WRITE_PROTECTION=off` hebt die Herkunfts-, CSRF- und JSON-Prüfungen nicht auf.

### 6. Anmeldung zum Lesen

Ab 0.2.1 brauchen GET und HEAD eine Sitzung, einen API-Token oder eine bestätigte Identität
vom vertrauten Proxy. Das gilt auch bei abgeschaltetem Schreibschutz. Ohne Anmeldung antwortet
die API mit HTTP 401. Mit einer unzureichenden Rolle antwortet sie mit HTTP 403.
Die Oberfläche öffnet beim Start und nach Ablauf der Sitzung die Anmeldung.

Nur `ADMIN` darf die System- und Audit-Logs, Konten, Token-Liste, Prompt-Historie einschließlich
Suche und Einzelansicht, Sicherheitsmeldungen, Service-Desk-Tickets, Systemeinstellungen und
Benachrichtigungskanäle einschließlich Teststatus und Zustellungen lesen.

Die öffentlichen Lesezugriffe sind auf `/api/v1/health`, `/api/v1/health/ready` und
`/api/v1/health/operations` für Betriebsprüfungen und
`/api/v1/auth/status` für Anmeldestatus, CSRF-Cookie, Produktname und Logo begrenzt.
Anmeldung, Abmeldung und Ersteinrichtung verwenden die dafür vorgesehenen POST-Routen.
CI-, Forgejo- und Service-Desk-Webhooks prüfen das Webhook-Secret. Metriken und
Vorschau-Freigaben verlangen jeweils ihren eigenen zweckgebundenen Bearer-Token.

**Vor dem Update anonyme Leser finden:** Skripte, Dashboards und andere Dienste, die KIKokon bisher ohne Anmeldung
gelesen haben, brauchen danach einen API-Token mit passender Rolle.

- Betriebsprüfungen auf `/api/v1/health` kommen weiterhin ohne Token aus.
- API-Tokens mit der Rolle `DEVELOPER` lesen weiterhin Projekte und Aufgaben. Logs, Token-Liste und
  Prompt-Historie benötigen einen `ADMIN`-Token.
- Nach dem Update einen CI-Lauf auslösen und prüfen, ob das Backend den CI-Webhook und die Test-Metriken annimmt.

Welche Dienste in den letzten drei Tagen gelesen haben, zeigt das Zugriffslog des Backends:

```bash
docker logs --since 72h kikokon-backend 2>&1 | awk '
  $1 ~ /^[0-9a-fA-F:.]+$/ && $6 ~ /^"(GET|HEAD)$/ && $7 ~ /^\/api\/v1\// {
    split($7, path, "?")
    print $1, $6, path[1], $9
  }' | sort | uniq -c
```

Die Ausgabe zählt Aufrufe nach Quelladresse, Methode, Pfad ohne Parameter und HTTP-Status.
Das Gunicorn-Standardlog enthält weder Cookie noch Token. Deshalb alle erfolgreichen Aufrufe
außer Health und Anmeldestatus als mögliche anonyme Leser prüfen. Bei Proxy-Zugriffen die
Quelladresse mit dem Proxy-Log abgleichen. Für jeden aufrufenden Dienst die Konfiguration auf
Sitzung oder Token prüfen und bisher anonyme Leser vor dem Update auf einen passenden Token umstellen.

### 7. Öffentliche Compose-Datei (`docker/docker-compose.yml`)

- **Port `8000` ist nicht mehr veröffentlicht:** Das Backend ist nur noch innerhalb des Compose-Netzes über den
  nginx-Proxy des Frontends (`/api/...`) erreichbar.
- **Standard-Bindung `127.0.0.1:80`:** Das Frontend bindet standardmäßig nur an `127.0.0.1:80`. Erst die Variable
  `KIKOKON_BIND_HOST=0.0.0.0` (oder eine konkrete LAN-IP) in `kikokon.env` öffnet die Oberfläche bewusst für
  andere Geräte im Netz.

### 8. Abweichungen für `docker-compose.portainer.yml` (Portainer / Raspberry Pi)

Die Portainer-Vorlage `docker-compose.portainer.yml` bleibt für bestehende
Portainer-/Raspberry-Pi-Installationen voll funktionsfähig und weicht bewusst an zwei Stellen von
`docker/docker-compose.yml` ab:

1. **Backend im `network_mode: host` (Port `8008`):** Bleibt nötig, damit Wake-on-LAN-Broadcasts die Netzwerkkarte
   des Hosts erreichen. Deshalb ist Port `8008` im Host-Netz aktiv – der Schreibschutz schützt alle schreibenden
   Endpunkte und verhindert anonyme Token- oder Konto-Anlagen.
2. **Frontend auf `3080:80`:** Bleibt für den bestehenden Zugriff im LAN unverändert (Proxy über
   `BACKEND_UPSTREAM`, z. B. `http://kikokon.example.org:8008`).

Beide Compose-Dateien reichen zusätzlich die optionale Notausgangs-Variable `KIKOKON_WRITE_PROTECTION` durch
(Standard: leer).

---

## Vor dem Update

1. **Sicherung anlegen:**

   ```bash
   kikokon doctor backup
   # oder ohne kikokon doctor (SQLite):
   docker cp kikokon-backend:/app/data ./kikokon-data-vor-0.2.1-$(date +%F)
   ```

   Bei PostgreSQL zusätzlich eine `pg_dump`-Sicherung erstellen (siehe [docs/INSTALLATION.md](../INSTALLATION.md#37-datenbank-sichern)).

2. **Aktuellen Anmelde- und Schreibschutz-Status prüfen:**

   ```bash
   curl -s http://localhost/api/v1/auth/status
   # bzw. bei docker-compose.portainer.yml:
   curl -s http://kikokon.example.org:3080/api/v1/auth/status
   ```

   - Ist `"write_protection": true` und `"password_set": true`: Das Update überführt das bisherige Schreib-Passwort
     automatisch in das aktive `ADMIN`-Konto (`admin` bzw. den gesetzten `admin_username`). Alle bestehenden
     API-Tokens laufen mit ihrer gespeicherten Rolle unverändert weiter.
   - Ist `"password_set": false`: Empfohlen ist, bereits vor dem Update ein Schreib-Passwort zu setzen und den Schutz
     einzuschalten – oder SSH-/Portainer-Zugriff bereitzuhalten, um nach dem Update den einmaligen Einrichtungscode
     aus `docker logs kikokon-backend` abzulesen.

3. **Vorhandene API-Tokens und Skripte gegen [Rollen und Rechte](../bedienung/rollen.md) abgleichen:**

   ```bash
   curl -fsS http://localhost/api/v1/auth/tokens
   # bzw. bei docker-compose.portainer.yml:
   curl -fsS http://kikokon.example.org:3080/api/v1/auth/tokens
   ```

   - Prüfen, welche Rollen die bestehenden Tokens tragen (`DEVELOPER`, `ARCHITECT`, `PRODUCT_OWNER`, `ADMIN`, …).
   - Alle bestehenden Tokens behalten beim Update ihre gespeicherte Rolle; normale Task-, Kommentar-, Worktree- und Webhook-Aufrufe laufen ohne Unterbrechung weiter.
   - Falls ein externes Skript mit einem `DEVELOPER`- oder `ARCHITECT`-Token Endpunkte für Deploy, Promote, Release-Merge, Löschen, Prüfbefehle/Build-Profile oder Token-/Einstellungsverwaltung aufruft, nach dem Update als `ADMIN` einen passenden Token (`PRODUCT_OWNER` bzw. `ADMIN`) anlegen.
   - Bestehende Projekt-Prüfbefehle (`verify_commands`), Build-Profile (`eap_build`, `dummy_profile`), APEX-Ordner (`apex_source_dir`) und `worker_check_allowed_commands` bleiben beim Update unverändert in der Datenbank erhalten und müssen nicht neu eingetragen werden.

4. **Nur bei `docker/docker-compose.yml`:**
   - Prüfen, ob Monitoring, Webhooks oder Skripte bisher direkt Port `8000` (`http://kikokon.example.org:8000/api/v1/...`)
     angesprochen haben, und diese Ziele auf Port `80` (`http://kikokon.example.org/api/v1/...`) umstellen.
   - Falls andere Geräte im Netz KIKokon weiterhin erreichen sollen, in `kikokon.env` ausdrücklich
     `KIKOKON_BIND_HOST=0.0.0.0` eintragen (sonst ist nach dem Update nur `127.0.0.1:80` erreichbar).

---

## Nach dem Update

1. **Stack aktualisieren:**
   - Docker Compose (`docker/docker-compose.yml`):

     ```bash
     export KIKOKON_COMPOSE="docker compose --env-file /opt/kikokon-config/kikokon.env -f docker/docker-compose.yml"
     $KIKOKON_COMPOSE pull backend frontend watchtower
     $KIKOKON_COMPOSE up -d
     ```

   - Portainer (`docker-compose.portainer.yml`): Neue Images über Watchtower / Deploy-Knopf oder *Stacks › Update the stack* ausrollen.

2. **Bei bestehender Instanz mit bisherigem Schreib-Passwort (automatische Migration `0060`):**
   - Beim Öffnen der Oberfläche mit dem Benutzernamen **`admin`** oder dem vor dem Update
     ermittelten `admin_username` und dem bisherigen Schreib-Passwort anmelden.
   - Die Sitzung erhält automatisch die Rolle `ADMIN`.
   - Unter *Einstellungen › Benutzerkonten* für weitere Teammitglieder eigene Konten mit jeweils eigenem Passwort
     und fester Rolle (`PRODUCT_OWNER`, `ARCHITECT`, `DEVELOPER`, `OPERATOR`, `SECURITY` oder `ADMIN`) anlegen.

3. **Falls noch kein Admin-Konto eingerichtet war (`"setup_required": true`):**
   - Einmaligen Einrichtungscode aus dem Container-Log lesen (oder jederzeit neu ausgeben):

     ```bash
     docker logs kikokon-backend | grep -A 3 "KIKokon Ersteinrichtung"
     # oder frischen Code erzeugen:
     docker exec kikokon-backend python manage.py write_protection --setup-code
     ```

   - Oberfläche im Browser öffnen, im Dialog *Ersteinrichtung: Admin-Konto anlegen* den Einrichtungscode, den
     gewünschten Admin-Benutzernamen und ein Passwort (mind. 8 Zeichen) eingeben und bestätigen.

4. **Optional – Rollen-Tokens für Automatisierungsskripte nachziehen:**
   - Falls Skripte nach dem Update `HTTP 403` erhalten, als `ADMIN` unter *Einstellungen › Schreibschutz der API* einen neuen API-Token mit der laut [Rollen und Rechte](../bedienung/rollen.md) benötigten Rolle (`PRODUCT_OWNER` für Deploy/Merge/Löschen, `ADMIN` für Einstellungen, Prüfbefehle/Build-Profile, Zugangsdaten und Tokens) erzeugen und im Skript hinterlegen.
5. **Migration `0061_worker_command_audit_log` & Prüfbefehls-Audit prüfen:**
   - Beim Container-Start läuft `manage.py migrate` automatisch und legt die Audit-Tabelle `WorkerCommandAuditLog` an (SQLite und PostgreSQL).
   - Prüfbefehle bestehender Projekte/Anwendungen bleiben aktiv; jede künftige Änderung durch ein `ADMIN`-Konto erscheint im Audit-Log (`GET /api/v1/settings/worker-command-audit` sowie `[AUDIT]` in `kikokon.log`).

---

## Prüfbefehl

Alle Prüfungen sollten nach dem Update das erwartete Ergebnis liefern (Host/Port für Portainer ggf. auf
`http://kikokon.example.org:3080` anpassen):

```bash
# 1. Dienst gesund (über Frontend-Proxy, ohne Port 8000)
curl -fsS http://localhost/api/v1/health

# 2. Einrichtung abgeschlossen & Schreibschutz aktiv
# Erwartet: "setup_required": false, "write_protection": true, "password_set": true, "authenticated": false
curl -fsS http://localhost/api/v1/auth/status

# 3. Unbekannter Benutzer mit gewählter Rolle ADMIN wird abgelehnt (Erwartet: HTTP 401)
curl -s -o /dev/null -w "HTTP %{http_code}\n" \
  -X POST http://localhost/api/v1/auth/login \
  -H "Content-Type: application/json" \
  -d "{\"username\":\"unbekannt-pruefung\",\"role\":\"ADMIN\",\"password\":\"$(date +%s%N)\"}"

# 4. Anonyme Konten- und Token-Verwaltung wird sicher abgelehnt (Erwartet: jeweils HTTP 401)
curl -s -o /dev/null -w "HTTP %{http_code}\n" http://localhost/api/v1/auth/accounts
curl -s -o /dev/null -w "HTTP %{http_code}\n" \
  -X POST http://localhost/api/v1/auth/tokens \
  -H "Content-Type: application/json" \
  -d '{"name":"pruefung","role":"ADMIN"}'

# 5. Bestehender API-Token bleibt gültig (Erwartet: "authenticated": true, "via": "token", bekannte Rolle)
curl -fsS http://localhost/api/v1/auth/status \
  -H "Authorization: Bearer $KIKOKON_EXISTING_TOKEN"

# 6. Rollenprüfung an schreibenden Endpunkten: DEVELOPER-Token erhält HTTP 403 auf Admin-/PO-Endpunkten
curl -s -o /dev/null -w "HTTP %{http_code}\n" \
  -X POST http://localhost/api/v1/cicd/deploy \
  -H "Authorization: Bearer $KIKOKON_DEV_TOKEN" \
  -H "Content-Type: application/json" -d '{}'
curl -s -o /dev/null -w "HTTP %{http_code}\n" \
  -X PUT http://localhost/api/v1/settings/ \
  -H "Authorization: Bearer $KIKOKON_DEV_TOKEN" \
  -H "Content-Type: application/json" -d '{"ui_polling_seconds":30}'
curl -s -o /dev/null -w "HTTP %{http_code}\n" \
  -X POST http://localhost/api/v1/auth/tokens \
  -H "Authorization: Bearer $KIKOKON_DEV_TOKEN" \
  -H "Content-Type: application/json" -d '{"name":"eskalation","role":"ADMIN"}'

# 7. Prüfbefehle des Workers nur durch ADMIN änderbar & Audit-Log
# Erwartet: anonym -> HTTP 401, DEVELOPER-Token -> HTTP 403, ADMIN-Token auf Audit-Log -> HTTP 200
curl -s -o /dev/null -w "HTTP %{http_code}\n" \
  -X POST http://localhost/api/v1/projects/ \
  -H "Content-Type: application/json" \
  -d '{"name":"pruefung-anon","verify_commands":"id"}'
curl -s -o /dev/null -w "HTTP %{http_code}\n" \
  -X POST http://localhost/api/v1/projects/ \
  -H "Authorization: Bearer $KIKOKON_DEV_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"name":"pruefung-dev","verify_commands":"id"}'
curl -s -o /dev/null -w "HTTP %{http_code}\n" \
  -X GET http://localhost/api/v1/settings/worker-command-audit \
  -H "Authorization: Bearer $KIKOKON_DEV_TOKEN"
curl -fsS http://localhost/api/v1/settings/worker-command-audit \
  -H "Authorization: Bearer $KIKOKON_ADMIN_TOKEN"

# 8. Lesezugriffe – anonym jeweils HTTP 401, mit DEVELOPER-Token 200 für Projekte und sonst 403
for path in projects/ auth/tokens settings/logs settings/ ai/prompts ai/prompts/search compliance/security-alerts servicedesk/tickets
do
  curl -s -o /dev/null -w "$path GET %{http_code}\n" "http://localhost/api/v1/$path"
  curl -s -I -o /dev/null -w "$path HEAD %{http_code}\n" "http://localhost/api/v1/$path"
  curl -s -o /dev/null -w "$path DEVELOPER %{http_code}\n" "http://localhost/api/v1/$path" \
    -H "Authorization: Bearer $KIKOKON_DEV_TOKEN"
done
```

---

## Notausgang

Falls das Admin-Passwort verloren ging, ein Konto versehentlich gesperrt wurde oder nach dem Update kein Zugriff
über die Oberfläche möglich ist:

1. **Schnellster Weg im Container (Konten und Tokens bleiben erhalten):**

   ```bash
   # Aktuellen Stand anzeigen
   docker exec kikokon-backend python manage.py write_protection

   # Gesperrtes Konto wieder entsperren
   docker exec kikokon-backend python manage.py write_protection --unlock admin

   # Neues Passwort für das Admin-Konto setzen (interaktiv, ohne Klartext in der Befehlszeile)
   docker exec -it kikokon-backend python manage.py changepassword admin

   # Schreibschutz vorübergehend abschalten
   docker exec kikokon-backend python manage.py write_protection --off

   # Falls die Ersteinrichtung noch offen ist und der Log-Code fehlt: neuen Einmal-Code erzeugen
   docker exec kikokon-backend python manage.py write_protection --setup-code
   ```

2. **Per Umgebungsvariable (ohne Container-Shell, z. B. direkt in Portainer oder `kikokon.env`):**
   - `KIKOKON_WRITE_PROTECTION=off` in den Stack-Umgebungsvariablen setzen und den Backend-Container neu starten.
   - Das Backend schreibt eine deutliche Warnung (`SICHERHEITSHINWEIS: KIKOKON_WRITE_PROTECTION=off ist aktiv`) ins Log.
   - Über einen bestehenden `ADMIN`-Token oder nach Passwort-Rücksetzung per `changepassword` wieder anmelden.
   - `KIKOKON_WRITE_PROTECTION=off` anschließend sofort wieder entfernen (oder leeren) und das Backend neu starten,
     damit der Schreibschutz (und das Fail-Closed-Verhalten bei Datenbankfehlern) wieder aktiv greift.

> Hinweis: Auch bei aktivem Notausgang `KIKOKON_WRITE_PROTECTION=off` bleiben das anonyme Anlegen von API-Tokens,
> die anonyme Kontenverwaltung sowie das anonyme Ändern von Worker-Prüfbefehlen und Build-/Prüfprofilen gesperrt
> (HTTP 401) – Änderungen an diesen Feldern entstehen erst nach Anmeldung als `ADMIN` und werden im Audit-Log
> festgehalten. Die Rollenprüfung nach [Rollen und Rechte](../bedienung/rollen.md) bleibt ebenfalls aktiv; über das `ADMIN`-Konto
> (bzw. nach Passwort-Rücksetzung per `manage.py changepassword admin`) lassen sich Kontorollen jederzeit anpassen,
> Prüfbefehle pflegen und neue Rollen-Tokens anlegen.
