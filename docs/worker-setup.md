# KI-Worker einrichten (beliebiger Linux-Host)

Der **KI-Worker** führt für KIKokon die KI-CLIs (Claude Code, Google Antigravity CLI, Codex CLI,
Gemini CLI), Worktrees, Vorschauen, Builds und Prüfläufe aus. Das kann **jeder Linux-Server** sein:
eine VM, ein Bare-Metal-Server, ein Container-Host oder ein gemieteter Server (z. B. EU-VPS).
Das Backend (Raspberry Pi, Server oder OpenShift) spricht ihn über den Worker-Agenten auf Port
`8099` an.

**Voraussetzungen auf dem Worker-Host:**

- Linux (x86-64 oder arm64) mit systemd, Python 3, Git, Docker und `curl`.
- Ein unprivilegierter Benutzer `runner` (Repos unter `/home/runner/repos`).
- Die gewünschten KI-CLIs, angemeldet mit den jeweiligen Konten des Benutzers `runner`.
- Netzwerkzugang vom Backend zum Agent-Port (`WORKER_PORT`, Standard `8099`).

**Konfiguration im Backend** (Umgebung oder `KIKOKON_CONFIG_FILE`): `WORKER_HOST`, `WORKER_PORT`,
`WORKER_TOKEN` und optional für das Aufwecken `WORKER_MAC` und `WORKER_BROADCAST`.

> **Übergangsnamen (TW-493):** Bis 2027-06-30 werden die alten Variablennamen `IMAC_WORKER_*`
> weiter gelesen (mit Hinweis im Log). Datei-, Skript- und Unit-Namen auf dem Worker-Host
> (`imac-worker-agent.service`, `imac-autosuspend.*`, `/usr/local/bin/imac-*.sh`,
> `scripts/imac-worker/`) bleiben bis zur Host-Umstellung bestehen, weil der root-Installer sie
> unter festen Pfaden liest. Reihenfolge und Rückweg: `docs/TW-493_WORKER_NEUTRAL.md`.

---

## Architektur-Übersicht

```
                         LAN / Rechenzentrum
┌────────────────────────────────────────────────────────┐
│                                                        │
│  [ Backend-Host ] (KIKokon, z. B. Raspberry Pi / VM)   │
│  ├── KIKokon (Portainer-Stack oder OpenShift)          │
│  └── optional: Wake-on-LAN (Magic Packet an Worker)    │
│                           │                            │
│                           │ HTTP :8099 (Bearer-Token)  │
│                           ▼                            │
│  [ Worker-Host ] (Linux, headless)                     │
│  ├── Worker-Agent (systemd, Benutzer `runner`)         │
│  ├── KI-CLIs, Git-Worktrees, Docker-Vorschauen         │
│  └── optional: Energiesparen (Suspend nach Leerlauf)   │
│                                                        │
└────────────────────────────────────────────────────────┘
```

Läuft der Worker dauerhaft (VM, Server), entfallen Wake-on-LAN und Energiesparen: `WORKER_MAC`
leer lassen und die Units `imac-autosuspend.*` nicht installieren.

---

## TEIL 1 (optional): Beispiel „Worker auf eigener Hardware mit Energiesparen“

> **Beispiel aus dem Heimaufbau des Projekts:** Ein Mac (Late 2009) mit Debian als stromsparender
> Worker, den das Backend per Wake-on-LAN weckt und der sich nach Leerlauf schlafen legt. Die
> Schritte sind hardwarespezifisch (Apple-EFI, Display-Abschaltung) und nur als Vorlage gedacht.
> Für andere Hardware gelten sinngemäß: WoL im BIOS/UEFI und am Netzwerkadapter aktivieren,
> Suspend (S3) testen, Leerlauf-Watchdog installieren.

### 1.1 Vorbereitung in macOS (Partition verkleinern, kein Datenverlust)

Damit dein bestehendes macOS mit allen Daten erhalten bleibt:

1. Starte den Mac normal in **macOS**.
2. Öffne das **Festplattendienstprogramm** (`Programme > Dienstprogramme > Festplattendienstprogramm`).
3. Wähle links deine interne Festplatte aus (die oberste Ebene).
4. Klicke auf **"Partitionieren"** und dann auf das **`+`** (Plus-Symbol), um eine neue Partition anzulegen:
   - **Name:** `LINUX`
   - **Format:** `MS-DOS (FAT)` oder `ExFAT` (wird vom Debian-Installer gleich in `ext4` umgewandelt).
   - **Größe:** z. B. **60 bis 100 GB** (je nachdem, wie viel freier Speicher vorhanden ist).
5. Klicke auf **Anwenden**. macOS verkleinert die bestehende Partition im laufenden Betrieb.

---

### 1.2 Installation von Debian 12 (Netinst Minimal)

1. Lade das **Debian 12 "Netinst" ISO** (amd64) herunter: [debian.org/distrib/netinst](https://www.debian.org/distrib/netinst).
2. Erstelle einen bootfähigen USB-Stick (z. B. mit BalenaEtcher oder Rufus im DD-Modus).
3. Stecke den Stick in den Mac, schalte ihn ein und halte die **`Option (Alt)`-Taste** gedrückt, bis das Bootmenü ("EFI Boot") erscheint.
4. Starte den Debian-Installer und folge den Anweisungen:
   - **Festplatten partitionieren (WICHTIG):**
     - Wähle **"Manuell"** (NIEMALS *"Ganze Festplatte verwenden"*!).
     - Wähle die vorhin erstellte 60–100 GB Partition (`LINUX`) aus.
     - Stelle ein: *Benutzen als:* `Ext4-Journaling-Dateisystem`, *Formatieren:* `Ja`, *Einhängepunkt:* `/` (Root).
     - Prüfe die bestehende kleine **EFI-System-Partition** (ca. 200 MB, FAT32): Als EFI einbinden, aber **NICHT** formatieren!
     - Klicke auf *"Partitionierung beenden und Änderungen auf die Festplatte schreiben"*.
   - **Software-Auswahl:**
     - **Kein** Desktop Environment (Häkchen bei GNOME / KDE entfernen)!
     - Nur anhaken: `SSH-Server` und `Standard-Systemwerkzeuge`.
   - **Benutzer anlegen:**
     - Benutzername: `runner` (Passwort notieren).

---

### 1.3 Debian als Standard-Betriebssystem festlegen

Nach der Installation installiert Debian den Bootloader GRUB in die EFI-Partition:

1. Schalte den Mac ein und halte die **`Option (Alt)`-Taste** gedrückt.
2. Fahre mit den Pfeiltasten auf das **Debian-Laufwerk** (oft als *"EFI Boot"* dargestellt).
3. Halte die **`Control (Strg)`-Taste** gedrückt – der Pfeil unter dem Symbol verwandelt sich in ein **Kreis-Symbol (Dauerhafter Standard-Boot)**.
4. Drücke **Enter**.

> **Wie du jederzeit wieder in macOS kommst:**
> Schalte den Mac ein und halte einfach die **`Option (Alt)`-Taste** gedrückt. Wähle **"Macintosh HD"** aus – macOS startet wie gewohnt mit allen alten Programmen und Daten!

---

### 1.4 Bildschirm & Hintergrundbeleuchtung komplett ausschalten

Damit der Mac ohne Display läuft und nicht 80–100 Watt für den Bildschirm verbraucht:

1. **GRUB-Konfiguration anpassen:**
   ```bash
   sudo nano /etc/default/grub
   ```
   Ergänze `GRUB_CMDLINE_LINUX_DEFAULT`:
   ```bash
   GRUB_CMDLINE_LINUX_DEFAULT="quiet consoleblank=60"
   ```
   Aktualisiere GRUB:
   ```bash
   sudo update-grub
   ```

2. **Display-Backlight per Systemd-Dienst beim Booten abschalten:**
   Erstelle den Service:
   ```bash
   sudo nano /etc/systemd/system/turn-off-display.service
   ```
   Inhalt:
   ```ini
   [Unit]
   Description=Turn off Mac Display and Backlight
   After=multi-user.target

   [Service]
   Type=oneshot
   ExecStart=/bin/sh -c 'echo 0 > /sys/class/backlight/*/brightness 2>/dev/null || true; setterm --blank force --powerdown 1 < /dev/tty1 > /dev/tty1'

   [Install]
   WantedBy=multi-user.target
   ```
   Aktivieren:
   ```bash
   sudo systemctl daemon-reload
   sudo systemctl enable turn-off-display.service
   ```
   *Ergebnis:* Der Bildschirm schaltet sich nach dem Bootvorgang ab und bleibt schwarz.

---

### 1.5 Wake-on-LAN (WoL) auf dem Mac aktivieren

1. Installiere `ethtool`:
   ```bash
   sudo apt update && sudo apt install -y ethtool
   ```
2. Finde den Namen der LAN-Schnittstelle (z. B. `enp3s0` oder `eth0`):
   ```bash
   ip link
   ```
3. Ermittle die MAC-Adresse (wichtig für den Pi):
   ```bash
   ip link show enp3s0 | grep link/ether
   # Beispiel: link/ether 00:26:bb:12:34:56
   ```
4. Aktiviere Wake-on-LAN dauerhaft über Systemd:
   ```bash
   sudo nano /etc/systemd/network/50-wol.link
   ```
   Inhalt:
   ```ini
   [Match]
   OriginalName=enp3s0

   [Link]
   WakeOnLan=magic
   ```
   *Hinweis:* Ersetze `enp3s0` durch den echten Namen deiner LAN-Schnittstelle.

---

### 1.6 Auto-Shutdown Skript (Herunterfahren nach 15 Minuten Inaktivität)

Erstelle ein Skript, das prüft, ob der Server noch gebraucht wird:

> **Aktueller Stand:** Live läuft statt des Beispiels unten `scripts/imac-worker/auto-suspend-watchdog.sh` (als `/usr/local/bin/auto-suspend-watchdog.sh`, jede Minute über `imac-autosuspend.timer`, S3-Suspend nach 15 min). Als Aktivität zählen: SSH-Verbindungen, Load ≥ 1, Build-/KI-Prozesse, Forgejo-Runner-Jobs, laufende KI-CLI-Aufträge und offene Browser-Verbindungen zu Penpot (`:9001`, seit 15.12.2026). Die Penpot-Container selbst halten den Mac nicht wach.

1. Datei anlegen:
   ```bash
   sudo nano /usr/local/bin/check-idle-shutdown.sh
   ```
   Inhalt:
   ```bash
   #!/bin/bash
   # Prüft auf aktive SSH-Sitzungen oder laufende Docker-Jobs
   IDLE_FILE="/tmp/imac_idle_counter"
   MAX_IDLE_MINUTES=15

   # Prüfe aktive SSH-Sitzungen (ohne Root/Cron)
   ACTIVE_SSH=$(who | wc -l)

   # Prüfe laufende Docker Container
   ACTIVE_CONTAINERS=0
   if command -v docker &> /dev/null; then
       ACTIVE_CONTAINERS=$(docker ps -q | wc -l)
   fi

   if [ "$ACTIVE_SSH" -eq 0 ] && [ "$ACTIVE_CONTAINERS" -eq 0 ]; then
       # Server ist im Leerlauf
       if [ ! -f "$IDLE_FILE" ]; then
           echo "1" > "$IDLE_FILE"
       else
           COUNT=$(cat "$IDLE_FILE")
           COUNT=$((COUNT + 1))
           echo "$COUNT" > "$IDLE_FILE"
           if [ "$COUNT" -ge "$MAX_IDLE_MINUTES" ]; then
               rm -f "$IDLE_FILE"
               /usr/sbin/shutdown -h now "Auto-Shutdown nach $MAX_IDLE_MINUTES Minuten Inaktivität"
           fi
       fi
   else
       # Nicht im Leerlauf, Counter zurücksetzen
       rm -f "$IDLE_FILE"
   fi
   ```
2. Ausführbar machen:
   ```bash
   sudo chmod +x /usr/local/bin/check-idle-shutdown.sh
   ```
3. Cron-Job (alle 1 Minute) als Root eintragen:
   ```bash
   sudo crontab -e
   ```
   Zeile einfügen:
   ```cron
   * * * * * /usr/local/bin/check-idle-shutdown.sh
   ```

---

### 1.7 Wake-on-LAN vom Backend-Host testen

```bash
sudo apt update
sudo apt install -y wakeonlan
```
Testen (ersetze die MAC mit der deines Macs):
```bash
wakeonlan 00:26:bb:12:34:56
```
*Der Mac sollte nun anlaufen.*


---

## TEIL 2: Backend-Host vorbereiten

---

### 2.1 (optional) Claude Code auf dem Backend-Host installieren

Claude Code benötigt Node.js (v18+) und npm:

1. **Node.js 20 auf dem Pi installieren (falls noch nicht vorhanden):**
   ```bash
   curl -fsSL https://deb.nodesource.com/setup_20.x | sudo -E bash -
   sudo apt install -y nodejs
   ```

2. **Claude Code CLI global installieren:**
   ```bash
   sudo npm install -g @anthropic-ai/claude-code
   ```

3. **Anthropic API-Schlüssel hinterlegen:**
   ```bash
   echo "export ANTHROPIC_API_KEY='dein-anthropic-api-key'" >> ~/.bashrc
   source ~/.bashrc
   ```

4. **Claude Code erstmalig starten:**
   ```bash
   cd ~/kikokon
   claude
   ```

---

### 2.2 SSH-Schlüssel für passwortlosen Zugriff vom Pi auf den Worker

1. Auf dem Pi einen SSH-Key generieren:
   ```bash
   ssh-keygen -t ed25519 -C "pi-orchestrator"
   ```
2. Den Public-Key auf den Worker übertragen:
   ```bash
   ssh-copy-id runner@<WORKER-IP-ADRESSE>
   ```
3. Testen (muss ohne Passwortabfrage funktionieren):
   ```bash
   ssh runner@<WORKER-IP-ADRESSE> "hostname && uptime"
   ```

---
## TEIL 3: KIKokon-Stack auf dem Pi betreiben

Die Produktions-Instanz von KIKokon wird auf dem Raspberry Pi via Portainer oder Docker Compose gestartet:

```bash
cd ~/kikokon/docker
docker compose -f docker-compose.yml up -d
```

- **Frontend:** `http://<RASPBERRY-PI-IP>:80`
- **Backend API:** `http://<RASPBERRY-PI-IP>:80/api/v1/`
- **Health Check:** `http://<RASPBERRY-PI-IP>:80/api/v1/health`

---

## Beispiel: Täglicher Ablauf mit Energiesparen (Heimaufbau)

1. Du erstellst in **KIKokon** ein Ticket mit einem Ziel und wählst z. B. den Skill `test-driven-development`.
2. KIKokon oder Claude Code auf dem Pi weckt den Mac bei Bedarf per `wakeonlan`.
3. Der Mac bootet lautlos und mit pechschwarzem Bildschirm.
4. Claude Code führt den Test/Build isoliert via SSH auf dem Mac aus.
5. Das Ergebnis wird im Ticket protokolliert und nach GitHub synchronisiert.
6. Nach 15 Minuten Inaktivität schaltet sich der Mac automatisch aus (Stromverbrauch im Standby < 1 W).

---

---

## TEIL 4: Automatische Projekt-Repo-Anlage & Worktree-Isolation

Damit neue Projekte **nicht manuell** pro Projekt auf dem Worker geklont werden müssen:

1. **Automatischer Standard-`repo_path` in KIKokon:**
   Wenn beim Anlegen oder Bearbeiten eines Projekts `git_url` gesetzt ist und `repo_path` leer bleibt, setzt KIKokon automatisch `WORKER_REPOS_BASE_DIR/<slug>` (Standard: `/home/runner/repos/<slug>`).
2. **Automatisches Klonen über Worker-Skript (`scripts/ensure-worker-repo.sh`):**
   - Bei Projektanlage ruft KIKokon best-effort `POST /repo/ensure` (`{"git_url", "repo_path"}`) auf dem Worker auf.
   - Falls der Worker zu diesem Zeitpunkt im S3-Ruhezustand ist, schlägt die Projektanlage **nicht** fehl – beim ersten KI-Start (`POST /worktree/prepare`) übergibt KIKokon zusätzlich `git_url`, sodass der Worker das Repo automatisch vor dem Anlegen des Worktrees klont.
3. **Empfohlene Worker-Implementierung für `/repo/ensure` und Auto-Clone in `/worktree/prepare`:**
   ```python
   def ensure_repo_cloned(repo_path: str, git_url: str | None = None) -> None:
       p = Path(repo_path)
       if (p / ".git").is_dir():
           return
       if not git_url:
           raise HTTPException(status_code=400, detail=f"Repo fehlt unter {repo_path} und git_url wurde nicht übergeben.")
       p.parent.mkdir(parents=True, exist_ok=True)
       subprocess.run(["git", "clone", git_url, str(p)], check=True)
   ```
   - `POST /repo/ensure` ruft `ensure_repo_cloned(req.repo_path, req.git_url)` auf (alternativ direkt `./scripts/ensure-worker-repo.sh "$GIT_URL" "$REPO_PATH"`).
   - `POST /worktree/prepare` ruft vor `git worktree add` ebenfalls `ensure_repo_cloned(req.repo_path, req.git_url)` auf.
   - Im Firmen-Fork (`enterprise-openshift`) funktioniert derselbe Vertrag mit einem OpenShift-Worker-Pod/Job und hinterlegtem Git-Secret.

## TEIL 5: Jakarta-EE-/Angular-Builds auf dem Worker (TW-204 / TW-206)

Nach dem Prod-Deploy eines normalen Releases installiert das Worker-Self-Update Temurin **JDK 21**
in `/home/runner/opt/jdk-21` und **Node.js 22.24.0 LTS** samt npm in
`/home/runner/opt/node`. Node.js 22.24.0 erfüllt die Anforderungen von Angular 21 und 22.
Beide Downloads werden vor der Installation per SHA-256 geprüft. Der Worker meldet die
installierten Versionen als `jdk_version` und `node_version` in `/status`.
[Angular-Kompatibilität](https://angular.dev/reference/versions)
[Node.js-Release mit Prüfsummen](https://nodejs.org/en/blog/release/v22.24.0)

Das Repository aktiviert das Profil mit der versionierten Datei `.kikokon/build-profile` (ältere Repos mit dem Ordner aus der Zeit vor TW-491 werden weiter erkannt; der neue Ordner hat Vorrang)
und dem Inhalt `jakarta-angular` auf dem Zielbranch. Das Profil muss auch im freizugebenden
Commit vorliegen. Die Vorlage aus TW-206 versioniert im Repository-Stamm
`gradlew` (ausführbar), `gradle/wrapper/gradle-wrapper.jar` und
`gradle/wrapper/gradle-wrapper.properties` mit fester Distribution von
`services.gradle.org` und `distributionSha256Sum`. Unter `frontend/` liegen
`package.json` und `package-lock.json`. Das npm-Skript `test` läuft einmalig und
headless. Der Gradle-Task `war` übernimmt den statischen Angular-Build.
[Gradle Wrapper](https://docs.gradle.org/current/userguide/gradle_wrapper.html)

Der Forgejo-Actions-Job von TW-206 ruft im Projekt-Checkout auf dem Worker
`/home/runner/bin/tw-verify-jakarta-angular` auf. Derselbe Befehl läuft beim KIKokon-Review
mit der Commit-SHA in einem frischen Checkout. Er führt unter `frontend/` nacheinander
`npm ci --prefer-offline --no-audit --no-fund`, `npm test` und `npm run build` aus, danach im
Repo-Stamm `./gradlew --no-daemon check war`. Die Downloadcaches liegen persistent unter
`~/.cache/kikokon/gradle` und `~/.cache/kikokon/npm`. Ein containerisierter Action-Job
muss den Befehl, die Toolchain und die Caches unter den entsprechenden Pfaden verfügbar machen.
Der anschließende Podman-Build und der Registry-Push gehören zur Forgejo-Action aus TW-206.

Die Vorlage liegt unter `docs/vorlagen/jakarta-angular/` (siehe dortige `README.md`). Ihr
Workflow verlangt einen Runner-Eintrag mit dem Host-Label `imac-host:host` in
`/home/runner/runner-config.yaml` und Rootless Podman für den Benutzer `runner`
(`podman info` muss als `runner` laufen).

„Freigeben“ startet den Check als Worker-Job. Erst bei Erfolg pusht KIKokon den geprüften
Commit und legt den PR an oder aktualisiert ihn. Bei Fehlern oder Änderungen am Worktree
während des Checks bleibt die Freigabe aus. Die Freigabe und der Automatiklauf zeigen bei einem
Buildfehler die Commit-Referenz und einen Auszug der Ausgabe.

### KI-Skill `jakarta-angular` (TW-208)

Im KI-Studio steht der eingebaute Skill „Jakarta EE 11, WildFly 42, Gradle und Angular“
(`jakarta-angular`) zur Auswahl. Er beschreibt Jakarta REST unter `/api`, CDI, JPA mit
JNDI-Datasource (Oracle JDBC Thin), Angular ohne JSF, Gradle Wrapper, npm-Lockfile,
Flyway-Skripte `V<Nummer>__<beschreibung>.sql`, JUnit- und Angular-Tests sowie stabile
`data-testid`-Selektoren. KIKokon übernimmt den Skill automatisch in jeden KI-Prompt eines
Projekts, dessen Prüfbefehle (Projekt → „Prüfbefehle“) eine Zeile mit
`/home/runner/bin/tw-verify-jakarta-angular` enthalten. Der Skill lässt sich wie die anderen
eingebauten Skills im Text anpassen.

## TEIL 6: Python 3.12 für die Codex-Prüfumgebung (TW-317)

Auf Debian-Systemen kann das System-Python (z. B. Python 3.13 unter Debian 13) ohne `ensurepip`
(`python3-venv`) installiert sein. Damit Codex- und Prüfläufe unabhängig vom System-Python eine
vollständige Python-3.12-Umgebung mit `ensurepip` und `venv` erhalten, installiert das
Worker-Self-Update (`scripts/imac-worker-self-update.sh`) über `scripts/install-worker-python.sh`
ohne `sudo` eine per SHA-256 geprüfte Standalone-Python-3.12-Toolchain nach
`/home/runner/opt/python-3.12` (Symlink `/home/runner/opt/python`).
`scripts/imac_worker_preview_routes.py` nutzt diese Toolchain bevorzugt für das Erzeugen der
gecachten Prüf-venvs und den `python`-Shim.

### Sandbox-Prüfläufe (TW-486)

Die KI-Sandbox kann keine lokalen TCP-Server öffnen. Die neun Backend-Tests mit
lokalem HTTP-Server verwenden deshalb `config.test_sockets.sockets_available()`.
Der Test der Fähigkeit bindet ausschließlich an `127.0.0.1:0`, ruft `listen()` auf
und schließt den Socket sofort. Bei einer verweigerten Berechtigung meldet Django
die betroffenen Tests als `skipped`. Andere Socket-Fehler bleiben sichtbar.
Der unabhängige Worker-Prüflauf (`cli=verify`) und die Forgejo-CI setzen
`TW_REQUIRE_TEST_SOCKETS=1`, damit die Server-Tests vollständig ausgeführt werden.

Neu während eines Tasks hinzugefügte Python-Pakete können in der vorbereiteten
venv fehlen. Die KI prüft den Import-Traceback, den `requirements.txt`-Diff zur
Task-Basis, die Zuordnung zwischen Importmodul und Distribution sowie den
Installationsstatus im verwendeten Python. Nur belegte, offline nicht
installierbare neue Abhängigkeiten zählen als `env-limited`. Alle übrigen Tests
werden soweit möglich ausgeführt; echte Fehler behalten ihre Fehlerzählung.
Im Bericht stehen das ursprüngliche Testergebnis und die betroffene Distribution.
Beispiel für einen abschließenden Testnachweis:

```text
TW_TESTS: 120 passed, 9 skipped, 0 failed, 0 errors, env-limited=12 (neues-paket)
```

Blockiert ein belegter Paketmangel bereits den Systemcheck oder die
Test-Discovery, wird `env-limited=unknown` zusammen mit Paket und Prüfschritt
gemeldet, da sich die Zahl der betroffenen Tests nicht ermitteln lässt.
`TESTS_FAILED` wird bei echten Fehlern weiterhin ausgelöst, auch wenn zugleich
`env-limited` gemeldet wird. Worker-Prüflauf und CI installieren die Abhängigkeiten
für den aktuellen Stand und prüfen mit regulären Exit-Codes. Die Sandbox-Regeln
für Netzwerk und Schreibrechte bleiben bestehen.



### Freigabelinks für Web-Vorschauen (TW-308)

Product Owner und Admins verwalten **Freigabelinks** an der Vorschau-Stage oder
neben **Oberfläche ansehen** am offenen Dummy-PR. Der Link wird beim Erstellen
angezeigt und öffnet die Vorschau im Heimnetz. Dort erscheint **Vorschau-Feedback**.
Ablauf und Widerruf sperren die Feedback-Berechtigung des Links. Die normale
Erreichbarkeit der Vorschau im Heimnetz richtet sich weiterhin nach ihrer
Netzkonfiguration.

- **PR-Vorschau.** In der Umgebung von `imac-worker-agent.service`
  `TW_PREVIEW_FEEDBACK_UPSTREAM` auf die interne HTTP(S)-Origin des zentralen
  KIKokon-Backends setzen, beispielsweise `http://kikokon.example.org:8008`.
  Der Worker installiert die Proxy-Konfiguration und das Skript beim nächsten
  Update. Der Proxy steht in neu gebauten PR-Vorschau-Containern zur Verfügung.
- **Anwendungs-Stage.** Die Ziel-URL muss auf den nginx der aktiven TEST-Stage
  mit `dummy_mode=all` zeigen. Dessen Server-Block bindet
  `/etc/nginx/tw-preview/*.conf` ein. Das KIKokon-nginx-Template enthält
  diesen Include bereits. Im Stage-Container das gerenderte Template und das
  Skript aus `scripts/` nach `/etc/nginx/tw-preview/feedback.conf` bzw.
  `/etc/nginx/tw-preview/feedback.js` schreibgeschützt mounten. Beim Rendern
  mit `envsubst '${TW_PREVIEW_SCOPE} ${TW_PREVIEW_FEEDBACK_UPSTREAM}'` nur die
  beiden angegebenen Variablen ersetzen. Der Scope hat das Format
  `stage-<Stage-UUID ohne Bindestriche>`. Der Upstream ist die interne
  Backend-Origin ohne Pfad und ohne abschließenden Schrägstrich.
- Die Vorschau-Hosts müssen in `DEPLOY_ALLOWED_HOSTS` stehen. Der Feedback-Proxy
  leitet POST von `/__tw/feedback` und GET von `/__tw/tw-stories.json` an die
  festen Endpunkte unter `/api/v1/preview-shares/` weiter. Beide benötigen den
  Freigabelink der jeweiligen Vorschau. Das Backend akzeptiert bis zu 16 KiB
  Text und Metadaten plus einen PNG- oder JPEG-Screenshot bis 512 KiB.
  Pro Freigabe lassen sich zehn Rückmeldungen pro Minute senden.
- Bei HTTPS und verfügbarer Browser-Tab-Aufnahme lässt sich der Vorschau-Tab
  nach Auswahl im Browser direkt aufnehmen. In HTTP-Vorschauen kann der Kunde
  einen Screenshot als Bilddatei auswählen. Im Modus **Storys hervorheben**
  stammen die Titel zu `data-tw-story="TW-123"` aus `tw-stories.json`.
  **Passt so** speichert eine Empfehlung, die Freigabe erteilt der Product Owner.

---

## TEIL 7: Token-Absicherung des Worker-Agenten (TW-392, TW-461)

> **TW-491 (neue Pfade):** Diese Anleitung nennt die KIKokon-Pfade (`~/.config/kikokon/`,
> `~/.local/state/kikokon/`, `/usr/local/lib/kikokon/`, `/var/lib/kikokon-worker-install`,
> `/usr/local/sbin/kikokon-install-worker`). Bestehende Installationen mit den bisherigen
> Pfaden aus der Zeit vor TW-491 laufen unverändert weiter: Agent und Skripte nehmen den neuen Pfad,
> sobald es ihn gibt, sonst den alten. Umzug und Rückweg: `docs/TW-491_TECHNISCHE_BEZEICHNER.md`
> (Schritte W1–W4).

Der HTTP-Agent auf dem Worker (Port `8099`) sowie die eingebundenen Vorschau-, Git-, APEX- und Container-Routen verlangen ein gemeinsames Bearer-Token (`Authorization: Bearer <token>`), das in konstanter Zeit (`hmac.compare_digest`) geprüft wird:

- **Backend (Raspberry Pi / OpenShift):** Umgebungsvariable `WORKER_TOKEN` (niemals ins Git-Repository einchecken). Ist sie gesetzt, sendet das Backend das Token bei jedem Worker-Aufruf mit.
- **Worker (Worker):** Token-Datei `/home/runner/.config/kikokon/worker-token` mit Rechten `0600` (über `WORKER_TOKEN_FILE` überschreibbar; alternativ `WORKER_TOKEN` aus der Umgebung).
- **Ausnahme `/status`:** `GET /status` bleibt ohne Token erreichbar und liefert ausschließlich den Worker-Zustand, sodass Healthchecks sowie Wake/Sleep aus KIKokon weiter funktionieren. Alle `POST`-Endpunkte (einschließlich `/sleep`, `/jobs`, `/execute`, `/worktree/*`, `/staging/deploy`, `/worker/self-update`, `/apex/*`, `/container/*`) sowie Job- und Modellabfragen (`GET /jobs/<id>`, `GET /models`) antworten ohne gültiges Token mit HTTP `401`.
- **Fehlende Token-Konfiguration:** Der Agent protokolliert eine deutliche `WARNUNG` im Journal. Alle geschützten Anfragen werden mit HTTP `401` abgelehnt, bis ein Token hinterlegt ist. `GET /status` bleibt erreichbar.

### Verbindliche Ausroll-Reihenfolge: Backend vor Worker

**Voraussetzung für die Ausrollung von TW-461:** Der Betreiber muss vor dem Update bestätigen, dass dasselbe Worker-Token auf dem Pi (Backend), in Forgejo (Secret) und auf dem Worker (Worker) gesetzt ist.

1. **Schritt 1 – Backend zuerst konfigurieren:**
   - Ein starkes zufälliges Token erzeugen (z. B. `python3 -c 'import secrets; print(secrets.token_hex(32))'`).
   - Im KIKokon-Backend (Portainer-Stack / Deployment-Umgebung) die Umgebungsvariable `WORKER_TOKEN` auf diesen Wert setzen und das Backend neu starten.
   - Der Release-Deploy sendet das Token aus dem Backend beim Aufruf von `/worker/self-update`.
   - In Forgejo dasselbe Worker-Token als Secret `WORKER_TOKEN` hinterlegen.

2. **Schritt 2 – Worker danach umstellen:**
   - Erst die einmalige Einrichtung des geschützten Installers aus dem folgenden Abschnitt durchführen. Danach auf dem Worker als Benutzer `runner` den Agenten mit demselben Token installieren (der Wert wird dabei nicht ausgegeben):
     ```bash
     cd /home/runner/repos/kikokon && git pull --ff-only origin main
     WORKER_TOKEN='<gleicher-wert>' bash scripts/install-worker-agent.sh
     ```
   - Wird `scripts/install-worker-agent.sh` ohne `WORKER_TOKEN` und ohne bestehende Token-Datei ausgeführt, legt das Skript automatisch eine neue Datei unter `/home/runner/.config/kikokon/worker-token` mit Rechten `0600` an, ohne den Wert auszugeben.
   - Die systemd-Unit (`imac-worker-agent.service`) wird vom Administrator bei der einmaligen Einrichtung installiert.
   - Danach prüft der Worker-Agent jedes geschützte Kommando mit HTTP `401` bei fehlendem oder falschem Token; `GET /status` antwortet weiterhin ohne Token.

---

### Einmalige Umstellung des Worker-Installers (TW-451)

Agent, Vorschau-Skript und Zusatz-Routen liegen künftig unter `/usr/local/bin/` bzw.
`/usr/local/lib/kikokon/` (`root:root`, ausführbare Dateien und Verzeichnisse `0755`,
Routen und Assets `0644`). Der Dienst selbst läuft weiterhin als `runner`, mit Python
im isolierten Modus. Alte Dateien unter `/home/runner/lib/` werden vom
Agenten nicht mehr importiert.

Die Umstellung während einer Wartung ohne aktive KI-Läufe durchführen. Der Administrator
benötigt eine eigene, vertrauenswürdige Root-Sitzung und einen Lesezugang zum Forgejo-Repository.
`runner` darf keine allgemeinen Root-Rechte besitzen. Insbesondere gewährt Zugriff auf einen
Root-Docker-Daemon faktisch Root-Rechte; für einen vollständigen Schreibschutz muss dieser
Zugriff getrennt oder rootless betrieben werden. Bestehende allgemeine sudoers-Freigaben
für `runner` (z. B. `ALL`, `cp`, `install`, `sh` oder `chown` mit beliebigen Argumenten)
vor der Freigabe mit `sudo -l -U runner` prüfen und entfernen. Die bestehende Freigabe
für `/sleep` auf `NOPASSWD: /usr/local/bin/imac-trigger-suspend.sh ""` begrenzen.

1. Als Administrator in einer Root-Shell ein separates Git-Repository anlegen. `<FORGEJO_REPO_URL>`
   durch die vertrauenswürdige URL von `origin` ersetzen und `<GEPRUEFTER_MAIN_COMMIT>` durch
   den vollständigen SHA des freigegebenen main-Commits mit TW-451 (oder einem neueren geprüften Stand).
   Bei einem privaten Repository die Leseberechtigung ausschließlich für root einrichten,
   beispielsweise mit einem eigenen SSH-Deploy-Key. Keine Zugangsdaten in der Remote-URL ablegen.

   ```bash
   set -e
   umask 077
   install -d -o root -g root -m 0700 /var/lib/kikokon-worker-install
   cd /var/lib/kikokon-worker-install
   git init --bare -b main origin.git
   git --git-dir=origin.git remote add origin '<FORGEJO_REPO_URL>'
   git --git-dir=origin.git fetch --no-tags origin +refs/heads/main:refs/remotes/origin/main
   COMMIT='<GEPRUEFTER_MAIN_COMMIT>'
   git --git-dir=origin.git merge-base --is-ancestor "$COMMIT" refs/remotes/origin/main
   git --git-dir=origin.git config kikokon.minimumCommit "$COMMIT"
   ```

2. Die folgenden Dateien aus diesem geprüften Commit installieren. Dazu in derselben Root-Shell
   bleiben (`origin.git` im aktuellen Verzeichnis). Die bestehende Service-Konfiguration
   inklusive lokaler Bind-Adresse und Token-Umgebung prüfen, bei Bedarf in einem root-eigenen
   systemd-Drop-in erhalten. Vor dem Austausch die Dienste stoppen, damit auch die frühere
   Watchdog-Fassung während der Migration nicht mehr ausgeführt wird.

   ```bash
   set -e
   systemctl stop imac-autosuspend.timer imac-autosuspend.service imac-worker-agent.service
   umask 077
   git --git-dir=origin.git show "$COMMIT:scripts/imac-worker/install-worker-files.py" > installer.py
   git --git-dir=origin.git show "$COMMIT:scripts/imac-worker/kikokon-worker-install.sudoers" > worker.sudoers
   install -o root -g root -m 0755 installer.py /usr/local/sbin/kikokon-install-worker
   for unit in imac-worker-agent.service imac-autosuspend.service imac-autosuspend.timer; do
     git --git-dir=origin.git show "$COMMIT:scripts/imac-worker/$unit" > "$unit"
     install -o root -g root -m 0644 "$unit" "/etc/systemd/system/$unit"
   done
   visudo -cf worker.sudoers
   install -o root -g root -m 0440 worker.sudoers /etc/sudoers.d/kikokon-worker-install
   systemctl daemon-reload
   /usr/local/sbin/kikokon-install-worker "$COMMIT"
   systemctl start imac-autosuspend.timer
   ```

   Die sudoers-Regel benötigt sudo ab Version 1.9.10 (Argument-Regulärausdruck).
   Der privilegierte Befehl nimmt ausschließlich einen vollständigen SHA an. Er holt
   `origin/main` über das root-eigene Repository, prüft die Abstammung vom freigegebenen
   Mindest-Commit und installiert ausschließlich feste Dateipfade aus Git-Blobs. Er
   verwendet keine Quellen, Backups oder Git-Konfiguration aus dem Home von `runner`.
   Bei einem späteren fehlgeschlagenen Neustart stellt er den zuletzt erfolgreich
   installierten Commit wieder her. Beim erstmaligen Wechsel ist bei einem Fehler eine
   Korrektur durch den Administrator erforderlich.

3. Den Schreibschutz kontrollieren. Die folgenden Befehle in der Root-Shell müssen
   alle erfolgreich sein. Der Installer führt die Prüfung zusätzlich bei jedem Update aus.

   ```bash
   for path in /usr/local/bin/imac-worker-agent.py /usr/local/bin/imac-preview-stage.sh \
       /usr/local/lib/kikokon /usr/local/lib/kikokon/*; do
     stat -c '%U:%G %a %n' "$path"
     if runuser -u runner -- test -w "$path"; then
       echo "FEHLER: runner kann $path ändern" >&2
       exit 1
     fi
   done
   sudo -l -U runner
   ```

4. Als `runner` den normalen Checkout auf main aktualisieren und die vorhandene
   Installationsroutine aufrufen, um die bisherige Buildx-Konfiguration und den
   Routen-Status zu prüfen.

   ```bash
   cd /home/runner/repos/kikokon
   git pull --ff-only origin main
   bash scripts/install-worker-preview-routes.sh
   ```

   Danach stößt der Prod-Deploy eines normalen Releases `POST /worker/self-update` mit
   dessen `prod_commit_sha` an. Der Update-Log liegt unter
   `/home/runner/.local/state/kikokon/self-update.log`. Der root-Installer
   vergleicht auch Agent und Dateirechte und startet den Dienst nur bei Änderungen neu.
   Aktive KI-Läufe verschieben das Update weiterhin. Der privilegierte Installer und die
   sudoers-Datei selbst werden bei Bedarf durch den Administrator aus einem geprüften
   main-Commit aktualisiert.

### Release-gebundene Worker-Updates (TW-483)

- Grüne main-Builds aktualisieren nur die Images der isolierten Test-Stage (`:3088`, `:staging`).
  Der gemeinsame Agent auf Port 8099 bedient weiterhin den Pi auf dem Release-Stand.
- Beim normalen Prod-Promote werden die Images unter dem Commit-Tag des grünen Builds
  nach `:latest` und `:prod` gehängt. KIKokon vermerkt diesen SHA am Release und
  fordert den Worker über `/worker/self-update` mit `{"commit": "<prod_commit_sha>"}` an.
  Der Eintrag im Release-Verlauf zeigt den Auftrag und die Bestätigung. Der Prod-Watchdog
  wiederholt offene Aufträge nach einem Neustart, bei aktiven KI-Läufen oder nach einem
  vorübergehenden Verbindungsfehler. Beim ersten Release mit TW-483 übernimmt er auch den
  noch vom Vorgänger-Backend aufgezeichneten Prod-Deploy.
- `GET /status` zeigt `agent_version`, `protocol_version` und `agent_commit`. Letzterer wird
  nach erfolgreichem Aufruf des geschützten Installers im Betriebsmarker
  `/home/runner/.local/state/kikokon/worker-commit` vermerkt. Er dient der Betriebsanzeige;
  der maßgebliche root-geschützte Installationsnachweis bleibt
  `/var/lib/kikokon-worker-install/installed-commit`. Bis zum ersten erfolgreichen Update
  kann `agent_commit` leer sein. Mit `curl http://<worker>:8099/status` lässt sich der gemeldete
  Commit mit dem `prod_commit_sha` im Release vergleichen.
- Hotfix-Checkliste: Das Worker-Protokoll (Header, Felder, Bedeutung und Pflichtfelder zwischen
  Backend und Agent) darf sich in einem Hotfix nicht ändern. Der Agent bleibt beim Hotfix auf
  dem zuletzt installierten main-Release. Der Release-Verlauf zeigt „Worker bleibt auf …, weil
  Hotfix“. Die nächste normale main-Freigabe nach der Rückführung aktualisiert ihn wieder.
- Beim Rollback bleibt der Agent ebenfalls auf seinem aktuellen Stand. Der Release-Verlauf
  dokumentiert den Stand beim Rücksprung. Deshalb muss ein Agent mit dem Backend des vorherigen
  Releases kompatibel bleiben. Neue Pflichtfelder werden zuerst optional eingeführt und vom
  Backend gesendet. Erst nachdem dieses Backend mindestens in einem Release ausgeliefert wurde,
  darf der Agent das Feld verlangen. Kompatible Erweiterungen behalten die Protokoll-Version.
- Das Backend übermittelt `X-KIKokon-Worker-Protocol` (aktuell `1`); der Agent veröffentlicht
  `protocol_version` und prüft neue `/jobs`- und `/execute`-Aufrufe vor der Ausführung. Fehlende
  Versionsangaben des Vorgänger-Backends bzw. -Agents entsprechen dem bisherigen Protokoll 1.
  Bei inkompatiblen Versionen erscheint „Worker und Backend haben unterschiedliche Stände“.
  Die Test-Stage darf main weiter folgen. Ein Test, der zwingend einen neueren Agenten benötigt,
  benötigt eine separate Worker-Instanz mit eigenem Port, Token, Job-Verzeichnis und Installationspfad.
  Der gemeinsame Agent wird dafür nicht aktualisiert.
- Ein administrativer Worker-Rücksprung ist nur als bewusste root-Neuinstallation möglich.
  Der bestehende Installer lehnt einen älteren SHA auch als root ab, solange der neuere
  Installationsmarker vorhanden ist. Falls wirklich nötig, sichert der Administrator die
  root-eigene Installationshistorie außerhalb des Installationsverzeichnisses und initialisiert
  den Installationszustand bewusst neu, analog zur einmaligen Einrichtung aus TW-451. Anschließend
  installiert er den geprüften, auf main liegenden Ziel-Commit mit dem bestehenden Installer und
  prüft `/status` sowie den root-Marker. Bei direkter root-Installation muss der Betriebsmarker
  ebenfalls auf den bestätigten Commit gesetzt werden (für `runner` lesbar). Der Installer, sein Mindest-Commit und
  die sudoers-Regel bleiben dabei unverändert; der Release-Rollback löst keinen solchen Schritt aus.

### Schutzgeländer gegen Befehle außerhalb des eigenen Tasks (TW-506)

Anlass: In einem KI-Lauf hat ein kaputter Shell-Heredoc Zeilen eines README-Textes als Befehle
ausgeführt, darunter `docker exec <fremder Container> python manage.py seed_demo` und `docker compose up`.
Seitdem prüft der Worker-Agent in jedem schreibenden KI-Lauf jede Tool-Anfrage, bevor sie ausgeführt wird.

**Bestandteile**

- `scripts/imac-worker/command-guard.py`, installiert als root-eigenes `/usr/local/bin/tw-command-guard.py`
  durch den Worker-Installer (TW-451). Der Guard liest die Tool-Anfrage (JSON auf stdin) und sperrt:
  - `docker`/`podman`/`nerdctl` `exec`, `run`, `create`, `start`, `stop`, `restart`, `kill`, `rm`, `cp` …
    gegen Container, deren Name den Worktree-Namen (z. B. `kikokon-tw-506`) nicht enthält,
  - `docker compose` / `docker-compose` / `podman-compose` `up`, `down`, `restart`, `run` … ohne eigenen
    Projektnamen (`-p <worktree>-…` bzw. `COMPOSE_PROJECT_NAME`) oder gegen fremde Projekte,
  - globale Eingriffe (`docker system prune`, `docker volume rm`, fremde Daemons per `-H`/`DOCKER_HOST`,
    `--privileged`, Host-Namensräume, eingebundener Container-Socket, fremde Volumes und Bind-Mounts),
  - `manage.py` außerhalb des eigenen Worktrees oder mit eigener Datenbank-Verbindung (`DATABASE_URL`, `PGHOST` …),
  - Schreiben außerhalb des Worktrees (Umleitungen, `rm`, `cp`, `mv`, `tee`, `sed -i`, `git -C <fremd>` …
    sowie Write/Edit-Werkzeuge der CLIs). Temp-Verzeichnisse (`/tmp`, `$TMPDIR`) und übliche Caches
    (`~/.cache`, `~/.npm` …) bleiben beschreibbar.
  - Befehlstext mit unvollständigem Quoting (kaputter Heredoc) wird zeilenweise geprüft.
- Einbindung je CLI (setzt der Agent pro Lauf, keine Handarbeit):
  - **Claude Code:** PreToolUse-Hook per `--settings` (Matcher `*`).
  - **Codex:** `-c features.hooks=true -c hooks.PreToolUse=… --dangerously-bypass-hook-trust`
    (der Hook stammt aus dem root-geschützten Installationspfad).
  - **agy:** Eintrag `kikokon-command-guard` in `~/.gemini/config/hooks.json` (schreibt
    `scripts/install-worker-agent.sh`); er greift nur bei `TW_GUARD=1`, interaktive Sitzungen bleiben unberührt.
  - Zusätzlich legt der Agent PATH-Shims für `docker`, `podman`, `nerdctl`, `docker-compose`, `podman-compose`
    unter `~/.local/state/kikokon/guard-bin` an; sie prüfen auch Aufrufe aus Skripten und rufen danach das echte Programm.
- Ein Treffer sperrt nur diesen einen Befehl. Die CLI erhält eine verständliche Meldung und arbeitet weiter.
  Der Treffer landet in `incidents.jsonl` im Job-Verzeichnis und als Feld `incidents` im Job-Ergebnis.
  KIKokon zeigt ihn im Lauf als Schritt „Zwischenfall: Befehl vom Schutzgeländer gesperrt“ an
  (`type=WARNING`, `code=COMMAND_BLOCKED`, `incident={kind, rule, reason, tool, command, at}`).
- Alle schreibenden Worker-Profile erhalten die Prompt-Regel, Dateiinhalte nur mit dem Editier-/Schreibwerkzeug
  zu erzeugen, nie per Heredoc, `echo` oder `cat <<`.

**Konfiguration** (Einstellungen → „Schutzgeländer für KI-Läufe“, gespeichert in `SystemSettings`):

- *Schutzgeländer aktiv* (Standard an). Nur bei ausdrücklichem Abschalten läuft der Worker ohne Guard.
- *Zusätzlich erlaubte Container/Compose-Projekte*: ein Glob-Muster je Zeile, `{slug}` steht für den
  Worktree-Namen (z. B. `testdb-{slug}`).
- *Zusätzlich beschreibbare Pfade*: ein Pfad je Zeile (z. B. ein gemeinsamer Build-Cache).

**Freigabe/Installation:** Der Guard wird mit dem nächsten Worker-Update aus einem geprüften main-Commit
installiert (`kikokon-install-worker`). Einmalig danach `scripts/install-worker-agent.sh` ausführen, damit der
agy-Hook eingetragen wird. Fehlt `/usr/local/bin/tw-command-guard.py`, meldet der Agent das einmalig im Log und
lässt den Lauf ohne Guard laufen. `GET /status` nennt dann die Fähigkeit `command_guard`; ältere Agenten erhalten
keine Guard-Konfiguration.

**Grenzen:** Der Guard liest den Befehlstext. Er ersetzt keine Sandbox, fängt aber versehentliche Befehle
zuverlässig ab. Unklare Fälle werden gesperrt.

**Zwischenfälle sichtbar machen (TW-507):** Jeder schreibende Worker-Lauf im Repository bekommt die Vorgabe, den
Bericht mit dem Abschnitt `## Zwischenfälle` abzuschließen (`Was:`, `Befehl:`, `Betroffen:`, `Einschätzung:`;
`Keine`, wenn nichts war). Das Backend liest diesen Abschnitt (auch mit leichten Formatabweichungen) und die
Sperrtreffer des Guards und speichert sie gekürzt und maskiert am Lauf (`AgentExecutionRun.incidents`). Task-Dialog,
KI-Ausführungsprotokoll und Automatiklauf zeigen eine deutliche Warnung mit „Folgetask anlegen“ und „Als gesehen
bestätigen“. Der Automatiklauf hält mit dem Code `INCIDENT` (Benachrichtigungsgruppe „fehler“), bis der
Zwischenfall bestätigt ist.

---

## TEIL 8: Erreichbarkeit des Workers eingrenzen (TW-393)

Zusätzlich zur Token-Pflicht aus Teil 7 lässt sich die Netz-Erreichbarkeit des Workers über die Bind-Adresse des Agenten sowie über manuelle Firewall-Regeln auf den KIKokon-Server eingrenzen.

> **Wichtig:** KIKokon nimmt **niemals automatisch** Änderungen an der Firewall vor. Das Setzen, Prüfen und Persistieren der Firewall-Regeln erfolgt ausschließlich manuell durch einen Menschen auf dem Worker.

### 8.1 Bind-Adresse des Worker-Agenten (`WORKER_BIND`)

Der HTTP-Agent (`scripts/imac-worker/imac-worker-agent.py`) liest seine Bind-Adresse aus der Umgebungsvariable `WORKER_BIND`:

- **Standardwert:** `0.0.0.0` (alle Schnittstellen, abwärtskompatibel zur bisherigen Konfiguration).
- **Typische Zielwerte:**
  - `<WORKER_LAN_IP>` – bindet Port `8099` nur an die dedizierte LAN-Schnittstelle des Workers.
  - `127.0.0.1` – ausschließlich lokal erreichbar (z. B. bei Betrieb hinter einem Reverse Proxy oder SSH-Tunnel).
- Interne Aufrufe der eingebundenen Preview-Routen (`_build_job`) sowie die Statusprüfung in `scripts/install-worker-agent.sh` und `scripts/install-worker-preview-routes.sh` berücksichtigen `WORKER_BIND` automatisch (bei `0.0.0.0` oder `::` prüfen sie weiter gegen `127.0.0.1`).

Konfiguration per systemd-Drop-in auf dem Worker (ohne die Repo-Unit direkt zu überschreiben):

```bash
sudo systemctl edit imac-worker-agent.service
```

Inhalt des Drop-ins:

```ini
[Service]
Environment="WORKER_BIND=<WORKER_LAN_IP>"
```

Danach Dienst neu laden und prüfen:

```bash
sudo systemctl daemon-reload
sudo systemctl restart imac-worker-agent.service
ss -tlnp | grep 8099
```

### 8.2 Übersicht der abzusichernden Ports

| Dienst | Port(s) (TCP) | Quelle |
| --- | --- | --- |
| Worker-HTTP-Agent | `8099` (`WORKER_PORT`) | Host-Prozess (`imac-worker-agent.py`) |
| Backend-Vorschau (Frontend) | `3090–3094` | Docker-Container (`imac_worker_preview_slots.py`) |
| Backend-Vorschau (Backend) | `8090–8094` | Docker-Container (`imac_worker_preview_slots.py`) |
| Statische Vorschau-Slots | `3101–3120` | Docker-Container (`imac_worker_preview_slots.py`) |
| Geräte-Simulator (statische Vorschau) | `3201–3220` | Docker-Container (`imac_worker_preview_slots.py`) |
| Staging-Stage (optional) | `3088`, `8088` | Docker-Container (`imac-preview-stage.sh`) |

> **Hinweis zu Docker:** Veröffentlichte Docker-Container-Ports (`-p`) werden über NAT/Forwarding an regulären `ufw`-/`INPUT`-Regeln vorbeigeführt. Daher müssen die Vorschau-Ports zusätzlich in der `iptables`-Chain `DOCKER-USER` (mit `-m conntrack --ctorigdstport`) gefiltert werden.
>
> **Hinweis zu direktem Browser-Zugriff:** Sollen Vorschau-Ports ausschließlich über den KIKokon-Server (z. B. Reverse Proxy / Freigabelink-Proxy) erreichbar sein, genügt `<KIKOKON_SERVER_IP>` als einzige Quelle. Werden Vorschauen direkt aus einem Arbeitsplatz-Browser geöffnet, muss dessen Adresse/Netz ausdrücklich ergänzt oder der Zugriff über den KIKokon-Server geleitet werden. Wake-on-LAN nutzt Layer-2-Magic-Packets und wird durch TCP-Firewall-Regeln nicht beeinträchtigt.

### 8.3 Manuelles Firewall-Skript (mit Dry-Run-Standard)

Im Repository liegt das manuelle Hilfsskript `scripts/imac-worker/setup-worker-firewall.sh` (ohne feste IP-Adressen).

1. **Name der LAN-Schnittstelle ermitteln:**
   ```bash
   ip -br link
   ```
2. **Regeln zuerst im Dry-Run prüfen (ändert nichts an der Firewall):**
   ```bash
   bash scripts/imac-worker/setup-worker-firewall.sh <KIKOKON_SERVER_IP> <LAN_INTERFACE>
   ```
   Optional mit `--include-staging`, falls auch die Staging-Ports `3088` und `8088` eingeschränkt werden sollen.
3. **Erst nach Sichtprüfung manuell als Mensch anwenden:**
   ```bash
   sudo bash scripts/imac-worker/setup-worker-firewall.sh <KIKOKON_SERVER_IP> <LAN_INTERFACE> --apply
   ```
4. **Regeln prüfen und bei Bedarf dauerhaft speichern:**
   ```bash
   sudo ufw status numbered
   sudo iptables -S DOCKER-USER
   sudo iptables -S TW-WORKER-PREVIEW
   # Falls ufw noch nicht aktiv ist (erst prüfen, dass 22/tcp erlaubt ist!):
   sudo ufw enable
   # iptables-Regeln über Neustarts hinweg sichern (Paket iptables-persistent):
   sudo netfilter-persistent save
   ```

### 8.4 Einzelbefehle zur direkten Kontrolle (ohne Skript)

Wer die Regeln lieber Zeile für Zeile selbst setzt, nutzt dieselbe Logik mit den Platzhaltern `<KIKOKON_SERVER_IP>` und `<LAN_INTERFACE>`:

```bash
# Host-Schicht (ufw) – SSH zuerst absichern
sudo ufw allow 22/tcp comment 'SSH erhalten'
sudo ufw allow from <KIKOKON_SERVER_IP> to any port 8099 proto tcp comment 'KIKokon Worker Agent'
sudo ufw deny 8099/tcp comment 'KIKokon Worker Agent Rest sperren'

for range in 3090:3094 8090:8094 3101:3120 3201:3220; do
  sudo ufw allow from <KIKOKON_SERVER_IP> to any port "$range" proto tcp comment 'KIKokon Preview'
  sudo ufw deny "${range}/tcp" comment 'KIKokon Preview Rest sperren'
done

# Docker-Vorschau-Ports (DOCKER-USER -> eigene Chain TW-WORKER-PREVIEW)
sudo iptables -N TW-WORKER-PREVIEW 2>/dev/null || sudo iptables -F TW-WORKER-PREVIEW
sudo iptables -C DOCKER-USER -i <LAN_INTERFACE> -j TW-WORKER-PREVIEW 2>/dev/null \
  || sudo iptables -I DOCKER-USER 1 -i <LAN_INTERFACE> -j TW-WORKER-PREVIEW
sudo iptables -A TW-WORKER-PREVIEW -m conntrack --ctstate ESTABLISHED,RELATED -j RETURN
for range in 3090:3094 8090:8094 3101:3120 3201:3220; do
  sudo iptables -A TW-WORKER-PREVIEW -p tcp -s <KIKOKON_SERVER_IP> -m conntrack --ctorigdstport "$range" -j RETURN
  sudo iptables -A TW-WORKER-PREVIEW -p tcp -m conntrack --ctorigdstport "$range" -j DROP
done
sudo iptables -A TW-WORKER-PREVIEW -j RETURN
```

Rückbau der Docker-Chain bei Bedarf:

```bash
sudo iptables -D DOCKER-USER -i <LAN_INTERFACE> -j TW-WORKER-PREVIEW
sudo iptables -F TW-WORKER-PREVIEW
sudo iptables -X TW-WORKER-PREVIEW
```

### Lokale Freigaben für Git-, Container- und APEX-Smoke-Test-Ziele (TW-455, TW-482)

Die Ziellisten werden auf dem Worker durch den Administrator in einem root-eigenen
systemd-Drop-in konfiguriert (`sudo systemctl edit imac-worker-agent.service`).
Die HTTP-Requests des Backends können diese Freigaben nicht ändern.

```ini
[Service]
Environment="FORGEJO_BASE_URL=https://git.example.org"
Environment="TW_GIT_ALLOWED_HOSTS=https://git.example.org,ssh://git.example.org"
Environment="TW_SMOKE_ALLOWED_HOSTS=git.example.org,stage.example.org"
```

Die Beispielwerte sind durch die tatsächlichen lokalen Hosts zu ersetzen.
Beide optionalen Listen bestehen aus kommagetrennten, exakten Hostnamen oder
IP-Adressen (IPv6 beim Smoke-Test ohne eckige Klammern). Für Git muss je Eintrag
zusätzlich das Schema `https://` oder `ssh://` angegeben sein. Die Freigabe gilt
für die Ports des angegebenen Hosts. Clone-URLs benötigen ein explizites Schema,
auch SSH-Clones (`ssh://git@git.example.org/team/repo.git`). HTTP, lokale Pfade
und Git-Remote-Helper wie `ext::` werden abgewiesen. Bestehende HTTP-Clone-URLs
müssen bei Bedarf auf HTTPS oder SSH umgestellt werden.

Fehlt eine Liste oder ist sie leer, gilt ausschließlich der Host der **lokal**
konfigurierten `FORGEJO_BASE_URL` (Git über HTTPS/SSH, Smoke über HTTP/HTTPS).
Fehlt auch diese Angabe, werden alle neuen Git-Clones bzw. Smoke-Ziele abgewiesen.
Für Smoke-Tests müssen auch die Ziele von Weiterleitungen sowie die Hosts der
benötigten HTTP(S)-Ressourcen freigegeben sein. Container- und APEX-Browser verwenden
hierfür einen lokalen Prüfproxy und brechen beim ersten fremden Ziel ab. APEX
erfordert durchgehend HTTPS, auch für Login, Weiterleitungen und Browser-Ressourcen.
Der APEX-Worker prüft die Browser-Version vor der Übergabe der Testzugangsdaten.
Die Anmelde-Smoke-Route prüft ebenfalls die übergebene Stage-URL vor dem Start des
projektspezifischen Testskripts.

Vor dem ersten Update auf diese Version muss der Administrator wie in der
Einrichtung zu TW-451 beschrieben den root-eigenen `kikokon-install-worker`
aus dem geprüften Commit aktualisieren, damit das neue gemeinsame Prüfmodul
mit den Worker-Routen installiert wird. Der Browser-Installer aktualisiert
auch den Docker-Wrapper und reicht ihm die lokale Smoke-Freigabe durch.
Anschließend `sudo systemctl daemon-reload` und
`sudo systemctl restart imac-worker-agent.service` ausführen.
