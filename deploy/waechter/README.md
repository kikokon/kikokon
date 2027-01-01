# Wächter und kikokon doctor

Ein kleines Programm, das KIKokon von außen prüft. Es braucht weder Python noch die Datenbank und hilft deshalb gerade dann,
wenn das Backend nicht startet. Einen Fernzugang bringt es nicht mit.

| Wo | Was es dort kann |
|---|---|
| direkt auf dem Docker-Rechner | prüfen, vollständigen Bericht erstellen, Container starten und neu starten, Datenbank sichern und zurückspielen |
| als Wächter-Container, auch über Portainer | nur prüfen, Bericht ohne Logs erstellen und Messwerte liefern |

Was bei einer Störung zu tun ist, steht im [Runbook](../../docs/betrieb/runbook-kikokon-reagiert-nicht.md).

## Plattformen

„Getestet“ heißt: mit echten Containern ausgeführt. Alles andere ist als ungetestet gekennzeichnet.

| Plattform | Programm auf dem Rechner | Wächter-Container |
|---|---|---|
| Linux ARM64 mit Docker, Raspberry Pi 5 (64 Bit) | prüfen und sichern getestet | getestet |
| Linux x86-64 mit Docker | getestet | getestet |
| Windows | nur in WSL 2 mit Docker, dort getestet; kein eigenes Windows-Programm | in WSL 2 getestet, Docker Desktop ungetestet |
| macOS | kein fertiges Programm | mit Docker Desktop ungetestet |
| Red Hat Enterprise Linux und verwandte mit Docker | ungetestet; das Programm bringt alle Bibliotheken mit | ungetestet, SELinux beachten |
| Red Hat Enterprise Linux und verwandte mit Podman | mit Podman 6 unter Fedora getestet, ohne SELinux | mit Podman 6 getestet, ohne SELinux |
| OpenShift, Kubernetes | nicht vorgesehen, Sicherung mit den Mitteln der Plattform | [Beispiel](#openshift) ohne Docker-Quelle, nicht auf einem Cluster getestet |

32-Bit-Systeme werden nicht unterstützt.

### Podman (Red Hat, Fedora)

Podman bietet eine Docker-kompatible Schnittstelle, die erst eingeschaltet werden muss:

```bash
sudo systemctl enable --now podman.socket
```

- **Programm:** In `/etc/kikokon/doctor.env` `KIKOKON_DOCKER_URL=unix:///run/podman/podman.sock` setzen. Eine Gruppe `docker` gibt
  es nicht: In den Befehlen unten `-g docker` weglassen und den Doctor als root aufrufen, z. B.
  `sudo sh -c 'set -a; . /etc/kikokon/doctor.env; kikokon doctor check'`.
- **Podman ohne root:** `systemctl --user enable --now podman.socket` und
  `KIKOKON_DOCKER_URL=unix:///run/user/<UID>/podman/podman.sock`. Protokoll- und Sicherungsordner müssen diesem Benutzer gehören,
  `/etc/kikokon/doctor.env` muss er lesen können. Das Programm in seinen eigenen Ordner legen statt nach `/usr/local/bin` und
  alle Befehle ohne `sudo` als dieser Benutzer aufrufen. Mit `sudo` lehnt `kikokon doctor update` den Dienst ab, weil es als root
  nur Diensten von root traut:

  ```bash
  mkdir -p -m 0755 ~/.local/bin
  test -e ~/.local/bin/kikokon || install -m 0755 kikokon ~/.local/bin/kikokon   # nur, wenn dort noch keines liegt
  sh -c 'set -a; . /etc/kikokon/doctor.env; exec ~/.local/bin/kikokon doctor update'
  ```

  Ein älteres Programm unter `/usr/local/bin` danach entfernen, damit nicht versehentlich dieses startet.
- **Wächter:** In `/etc/kikokon/waechter.env` `KIKOKON_DOCKER_SOCKET=/run/podman/podman.sock` und `DOCKER_GID=0` setzen und mit
  `podman-compose` starten. Der Wächter ist nur mit Podman als root getestet.
- **Gesundheitsprüfungen** der Container führt Podman nur mit systemd aus. Ohne systemd bleiben sie auf „starting“; der Doctor
  verlässt sich dann auf die Antwort des Dienstes.
- In Anleitungen und Hinweisen `docker` durch `podman` ersetzen.

### SELinux

Ist SELinux aktiv, sperrt es Containern üblicherweise den Zugriff auf den Socket und auf Ordner des Rechners. Dann beim
`docker-proxy` und beim `waechter` unter `security_opt` den Eintrag `"label=disable"` ergänzen. Das hebt die SELinux-Trennung nur für
diese zwei Container auf. Dieser Weg ist ungetestet.

## Auf dem Docker-Rechner

Programm bauen (für den Raspberry Pi `linux/arm64`) und ablegen. Aufruf aus dem Wurzelverzeichnis des Repos:

```bash
docker build -f deploy/waechter/Dockerfile --platform linux/arm64 --build-arg CI_COMMIT_SHA=$(git rev-parse HEAD) \
  -t kikokon-waechter tools/kikokon-doctor
docker create --name kikokon-kopie --platform linux/arm64 kikokon-waechter
docker cp kikokon-kopie:/usr/local/bin/kikokon ./kikokon
docker rm kikokon-kopie
sudo install -m 0755 kikokon /usr/local/bin/kikokon
sudo install -d -m 0750 -g docker /etc/kikokon
sudo install -d -m 2771 -g docker /var/log/kikokon      # der Wächter darf nur hinein, nicht lesen
sudo install -d -m 2770 -g docker /var/backups/kikokon
sudo install -m 0640 -g docker deploy/waechter/doctor.env.example /etc/kikokon/doctor.env   # Werte anpassen
```

```bash
set -a; . /etc/kikokon/doctor.env; set +a
kikokon doctor check
kikokon doctor restart backend --dry-run
```

| Befehl | Wirkung |
|---|---|
| `kikokon doctor check [--json]` | prüft alles, ändert nichts |
| `kikokon doctor db check [--json]` | prüft die Datenbankintegrität lesend, siehe [Runbook](../../docs/betrieb/runbook-kikokon-reagiert-nicht.md#db-integritaet) |
| `kikokon doctor bericht` | gibt Prüfergebnis, Logs und Anleitung geschwärzt als Text aus, z. B. für eine KI; ändert und verschickt nichts |
| `kikokon doctor restart backend\|frontend\|postgres` | startet den Container neu und wartet, bis der Dienst antwortet |
| `kikokon doctor start backend\|frontend\|postgres` | startet einen gestoppten Container |
| `kikokon doctor backup` | legt eine geprüfte Sicherung der Datenbank in `KIKOKON_BACKUP_DIR` ab, dazu Repos und Datenbank eines mitgelieferten Forgejo (steht dabei kurz still) |
| `kikokon doctor restore <Datei>` | spielt eine Sicherung zurück, sichert vorher den jetzigen Stand und stellt ihn bei einem Fehler wieder her |
| `kikokon doctor update` | ersetzt das Programm durch das aus dem Wächter-Container, siehe [Programm aktualisieren](#programm-aktualisieren) |
| `kikokon doctor runs [--abort ID\|--reset ID]` | zeigt hängende Läufe an, bricht einen ab oder setzt ihn zurück |
| `kikokon doctor locks [--release ART:ID]` | zeigt Sperren an oder löst eine Sperre nach Bestätigung |
| `kikokon doctor automation status\|pause\|resume` | zeigt die globale Startsperre an, setzt sie oder hebt sie auf |

Bei `runs`, `locks` und `automation` verarbeitet Django im Backend die Argumente. Das CLI übernimmt den Exit-Code
und protokolliert den Aufruf mit maskierten Werten in `KIKOKON_DOCTOR_LOG`. Im Wächter sind alle drei Befehle gesperrt.
Bei `runs` und `locks` die Rückfrage mit `ja` beantworten. `--yes` überspringt sie bei `runs`. `automation` ändert
die Startsperre direkt. Mit `--dry-run` zeigen die Befehle die geplante Änderung an.

Bei `update`, Container- und Sicherungsbefehlen überspringt `--yes` die Rückfrage. Exit-Codes und Formate:
[contracts/doctor](../../contracts/doctor/README.md).

Wer Docker bedienen darf, hat auf dem Rechner praktisch Administratorrechte. Das Programm braucht dieselben Rechte wie der
Befehl `docker` und gibt niemandem zusätzliche. Alte Sicherungen löscht es nicht.

### Programm aktualisieren

Das Programm auf dem Rechner aktualisiert sich nicht von selbst. `kikokon --version` nennt Commit und Baudatum, bei einem Bau ohne
diese Angaben „unbekannt“. `kikokon doctor check` vergleicht es mit dem Programm im laufenden Wächter-Container und zeigt bei einer
Abweichung einen Hinweis. Exit-Code und Alarme bleiben davon unberührt. Ohne laufenden Wächter oder ohne Zugriff auf Docker steht
dort „nicht vergleichbar“, das ist kein Fehler.

```bash
sudo sh -c 'set -a; . /etc/kikokon/doctor.env; kikokon doctor update --dry-run'   # nur anzeigen
sudo sh -c 'set -a; . /etc/kikokon/doctor.env; kikokon doctor update'
```

- `update` zeigt beide Stände und fragt nach. Das neue Programm muss zuerst auf diesem Rechner starten, sonst bleibt das alte.
  Besitzer und Rechte bleiben gleich, die Einstellungen in `/etc/kikokon/doctor.env` unberührt.
- **Zurück:** Das bisherige Programm liegt als `kikokon.alt` daneben, bis zum nächsten `update`:
  `sudo mv -f /usr/local/bin/kikokon.alt /usr/local/bin/kikokon`
- Heißt der Wächter-Container anders, `KIKOKON_WAECHTER_CONTAINER` setzen. Zuerst den Wächter aktualisieren, `update` übernimmt
  genau dessen Stand.
- Der Ordner des Programms und alle darüber müssen root oder dem aufrufenden Benutzer gehören. Schreibrechte für alle oder für
  eine andere Gruppe als die von root lehnt `update` ab, außer bei gesetztem Sticky-Bit. Abhilfe: `sudo chmod go-w <Ordner>`.
- `update` arbeitet nur über einen Unix-Socket dieses Rechners, an dem ein Dienst von root oder vom aufrufenden Benutzer lauscht. Bei `tcp://` und
  `http://` vergleicht `check` weiter, übernommen wird [von Hand](#programm-von-hand-ersetzen).
- **Docker oder Podman ohne root:** ohne `sudo` und mit dem Programm im eigenen Ordner, siehe [Podman](#podman-red-hat-fedora).
- Hat das Programm eine erweiterte ACL oder Capabilities oder sein Ordner eine Standard-ACL, lehnt `update` ab, weil diese Rechte
  sonst verloren gingen. Ändern sich Besitzer oder Rechte während des Updates, bricht es ab.
- Vergleich und Starttest haben je insgesamt `KIKOKON_TIMEOUT_SECONDS` Zeit. Reicht das auf einem langsamen Rechner nicht, den Wert
  erhöhen.
- Wird `update` hart abgebrochen, kann eine Datei `.kikokon.neu-…` liegen bleiben. Sie darf gelöscht werden.
- Ältere Programme kennen `update` noch nicht. Dann einmal [von Hand](#programm-von-hand-ersetzen) ersetzen.

### Programm von Hand ersetzen

Nötig bei Docker über das Netz, bei nur lesendem Betrieb und bei Programmen, die `update` noch nicht kennen.

1. Auf dem Rechner mit dem Wächter Aufruf und Namen des Containers einmal festlegen und prüfen. Beides gilt auch für Schritt 2:

   ```bash
   docker="docker"              # sonst "sudo docker", "podman" oder für Podman als root "sudo podman"
   waechter="kikokon-waechter"  # Name des eigenen Wächters
   $docker ps
   ```

   Die Liste muss den eigenen Wächter und die übrigen Container dieses Stacks zeigen. Sonst zuerst den Dienst richtigstellen, mit
   `docker context use <Name>` oder über die Variable `DOCKER_HOST`. Ein anderer Dienst kann einen Wächter mit demselben Namen haben.
2. In derselben Sitzung das Programm in einen neuen Ordner holen:

   ```bash
   d=$(mktemp -d)
   $docker cp "$waechter:/usr/local/bin/kikokon" "$d/kikokon"
   ```

3. Einsetzen. Liegt das bisherige Programm auf einem anderen Rechner, die Datei zuerst dorthin übertragen:

   ```bash
   sudo install -m 0755 "$d/kikokon" /usr/local/bin/kikokon
   ```

### Bericht für Kollegen oder eine KI

```bash
kikokon doctor bericht > bericht.md
```

| | direkt auf dem Docker-Rechner | im Wächter-Container |
|---|---|---|
| Prüfergebnis, Images und Versionen, Anleitung, fertige Frage | ja | ja, Datenbank-Erreichbarkeit über HTTP |
| Letzte Logzeilen der betroffenen Container | ja | nein, der Zugriff ist gesperrt |
| Schwärzen von Zugangsdaten und Adressen | bekannte Werte aus den Einstellungen der Container und nach Mustern | nur nach Mustern |

Im Wächter den Befehl in der Konsole ohne `> bericht.md` eingeben und den Text kopieren, dort kann das Programm keine Datei
ablegen. Die Logs zeigt Portainer beim jeweiligen Container, sie sind dann nicht geschwärzt.

Der Bericht ändert und verschickt nichts. **Vor dem Weitergeben durchlesen:** Namen von Personen und Inhalte aus KIKokon erkennt
das Schwärzen nicht. Mehr dazu im [Runbook](../../docs/betrieb/runbook-kikokon-reagiert-nicht.md#bericht).

## Wächter-Container

```bash
docker build -f deploy/waechter/Dockerfile --build-arg CI_COMMIT_SHA=$(git rev-parse HEAD) \
  -t kikokon-waechter tools/kikokon-doctor
sudo install -m 0640 -g docker deploy/waechter/waechter.env.example /etc/kikokon/waechter.env   # Werte anpassen
docker compose --env-file /etc/kikokon/waechter.env -f deploy/waechter/docker-compose.example.yml up -d
docker exec kikokon-waechter kikokon doctor check
```

In Portainer die Datei als eigenen Stack anlegen und die Werte als Umgebungsvariablen eintragen. Zum Prüfen beim Container
`kikokon-waechter` die Konsole mit `/bin/sh` öffnen und `kikokon doctor check` eingeben. Die Erreichbarkeit
der Datenbank prüft der Wächter über `/api/v1/health/ready`. Die Migrationen bleiben dort „nicht prüfbar“,
deshalb endet die Prüfung ohne Befund mit Exit-Code 3. Auch `doctor db check` ist im
lesenden Modus erlaubt. Mit dem voreingestellten Proxy liefert er Exit-Code 3, da der Proxy nur die
Containerliste freigibt. Für die Integritätsprüfung den Befehl auf dem Docker-Rechner aufrufen.

**Zugriff auf Docker:** Der Wächter sieht den Docker-Socket nicht. Ein Zwischen-Container gibt nur die Containerliste frei. Die
Zahl der Neustarts steht in einer Abfrage, die auch die Umgebungsvariablen mit Zugangsdaten enthält, und ist deshalb gesperrt.
Wer sie trotzdem braucht, ergänzt beim `docker-proxy` die Zeile `- -allowGET=/containers/[^/]+/json`. Neustartschleifen meldet der
Alarm auch ohne diese Freigabe. Ist der Zwischen-Container nicht erlaubt, `KIKOKON_DOCKER_URL` leer setzen und ihn weglassen.

**HTTPS mit eigener Zertifizierungsstelle:** Zertifikatsdatei einbinden und `SSL_CERT_FILE` auf sie setzen.

## Prometheus, Alertmanager und Grafana

Beides ist freiwillig und wird einzeln zugeschaltet. Der Wächter muss vorher laufen.

```bash
sudo install -d -m 0700 -o 65534 /etc/kikokon/alertmanager
sudo install -m 0600 -o 65534 deploy/waechter/alertmanager.example.yml /etc/kikokon/alertmanager/alertmanager.yml   # Empfänger einrichten
# Dateien mit Zugangsdaten daneben genauso anlegen (Eigentümer 65534, Rechte 0600)
docker compose --env-file /etc/kikokon/waechter.env -f deploy/waechter/docker-compose.monitoring.example.yml up -d
docker compose --env-file /etc/kikokon/waechter.env -f deploy/waechter/docker-compose.grafana.example.yml up -d
```

- **Schon ein Prometheus vorhanden:** Job `kikokon-waechter` aus `prometheus/scrape.example.yml` und die Regeldatei übernehmen und
  das Prometheus an das Netz `kikokon-metriken` hängen.
- **Datenbankausfall** – `/api/v1/health` prüft den Prozess. `/api/v1/health/ready` meldet die Datenbank mit
  HTTP 200 und `{"database":"ok"}` oder HTTP 503 und `{"database":"down"}`. Der Wächter liefert
  `kikokon_database_up` und Prometheus alarmiert nach zwei Minuten Ausfall. Für eine eigene PostgreSQL
  lässt sich mit `postgres` in `KIKOKON_CONTAINERS` zusätzlich der Container überwachen.
- **Schon ein Grafana vorhanden:** `grafana/kikokon-waechter.json` importieren und eine Prometheus-Datenquelle wählen. Läuft
  Grafana in Docker, erreicht es Prometheus im Netz `kikokon-metriken` unter `http://prometheus:9090`.
- **Werte des Rechners** (CPU, Speicher, Platte) misst der Wächter nicht. Gibt es einen node-exporter, im Dashboard oben dessen
  Datenquelle wählen; sonst bleiben diese zwei Kacheln leer.
- **Portainer:** Die Konfigurationsdateien müssen auf dem Docker-Rechner liegen; `KIKOKON_WAECHTER_DIR` nennt den Ordner.

Regeln nach einer Änderung prüfen:

```bash
docker run --rm -v "$PWD/deploy/waechter/prometheus:/w:ro" -w /w --entrypoint promtool prom/prometheus:v3.13.7 \
  test rules kikokon.rules.test.yml
```

## Messwerte zu KI-Läufen

Das Backend liefert unter `/api/v1/metrics` Zahlen zu Zwischenfällen, Rückfragen der KI, angelegten Folgetasks, KI-Läufen und
Automatikläufen samt Haltegrund. Die Worker-Messwerte tragen den Worker-Namen im Label `worker`.
Ohne eigenen Token ist die Adresse abgeschaltet.

1. Token erzeugen: `python3 -c "import secrets; print(secrets.token_urlsafe(32))"`
2. Beim Backend die Umgebungsvariable `KIKOKON_METRICS_TOKEN` auf diesen Wert setzen und es neu erstellen. In der Compose-Datei
   gehört dazu beim Backend unter `environment` die Zeile `- KIKOKON_METRICS_TOKEN=${KIKOKON_METRICS_TOKEN:-}`.
   Der Token öffnet nur diese eine Adresse.
3. Den auskommentierten Job `kikokon-ki` aus `prometheus/scrape.example.yml` übernehmen. Den Token in eine Datei schreiben, die nur
   der Benutzer von Prometheus lesen darf (UID 65534, Rechte 0600), und sie als `/etc/prometheus/kikokon-metrics-token` einbinden.
4. In Grafana `grafana/kikokon-ki-laeufe.json` importieren. Mit `docker-compose.grafana.example.yml` ist es schon dabei.

In `targets` steht die Adresse des Backends, wie Prometheus sie erreicht; ihr Hostname muss in `DJANGO_ALLOWED_HOSTS` erlaubt sein. Die Zahlen für 24 Stunden, 7 und 30 Tage kommen
aus der Datenbank und sind sofort vollständig; der Verlauf der Haltegründe beginnt mit dem ersten Abruf.

### Worker und Warteschlange überwachen

Das Dashboard „KI-Läufe“ zeigt für jeden ausgewählten Worker ein eigenes Panel. Die Auswahl enthält
auch Worker mit unbekannter Erreichbarkeit. Die Warteschlange im Panel zählt nur zugeteilte Jobs.

**Update einer vorhandenen Installation**

1. Die aktuelle `prometheus/rules/kikokon.rules.yml` übernehmen. Für die Worker-Alarme den Job
   `kikokon-ki` wie oben einrichten, falls er noch fehlt. Ohne die Backend-Messwerte bleiben die
   drei neuen Alarme aus. Die bisherigen Wächter-Alarme laufen weiter.
2. Für die beiden Warteschlangenalarme `prometheus/rules/worker.rules.yml.example` als
   `worker.rules.yml` im selben Regelordner ablegen. Die Beispielwerte in `vector(...)` anpassen.
   `kikokon_queue_length_limit` zählt Jobs (Beispiel 10), `kikokon_queue_oldest_age_limit_seconds`
   misst Sekunden (Beispiel 900). Je Grenzwert genau eine Zeitreihe für alle Backends einrichten.
   Fehlt ein Grenzwert, bleibt der zugehörige Alarm aus.
3. Beide Regeldateien über `rule_files` laden. Das Muster `*.rules.yml` aus `scrape.example.yml`
   erfasst beide. Prometheus neu laden und in Grafana das aktualisierte Dashboard
   `grafana/kikokon-ki-laeufe.json` übernehmen.

Die Warteschlangenalarme greifen erst oberhalb der jeweiligen Grenze. Sie prüfen die Gesamtwerte
je Backend einschließlich unzugeteilter Jobs. Der Erreichbarkeitsalarm löst aus, wenn
`kikokon_worker_up` 10 Minuten lang durchgehend 0 ist und in dieser Zeit stets mindestens
ein Job für den Worker wartet oder offen ist. Die Haltedauer gibt dem Worker Zeit zum Aufwachen.
Ein schlafender Worker ohne Arbeit löst keinen Alarm aus.

Für Worker mit dem Schalter **Läuft dauerhaft** in der Worker-Verwaltung ist jeder Ausfall ein Fehler.
KIKokon fragt sie jede Minute ab, auch ohne Arbeit, und liefert dafür `kikokon_worker_always_on`.
`KIKokonDauerhafterWorkerAusgefallen` meldet jeden dieser Worker einzeln, wenn er 5 Minuten durchgehend
unerreichbar ist. Wartet zugleich Arbeit auf ihn, folgt nach 10 Minuten auch `KIKokonWorkerNichtErreichbar`.

Steht ein Worker in der Worker-Verwaltung auf **Absichtlich aus**, fehlt sein `kikokon_worker_up`, und
`kikokon_worker_always_on` ist 0. Beide Worker-Alarme bleiben dann ohne Änderung an den Regeln aus. Im Normalbetrieb
beginnt die Überwachung mit der nächsten Abfrage neu. Ein Worker, der geleert wird, bleibt überwacht. Wartet ein
gebundener Lauf auf einen ausgeschalteten Worker, melden die Warteschlangenalarme das weiterhin.

Auch ohne den Job `kikokon-ki` meldet der Wächter ausgefallene Worker, dann aber nur als Zahl. `KIKokonWorkerFehlen` löst aus,
wenn bei mindestens zwei eingerichteten Workern 15 Minuten lang einer fehlt. Schlafende Worker ohne Arbeit und absichtlich
ausgeschaltete zählen nicht ([Zählweise](../../contracts/doctor/metrics.md#zahl-der-worker)). `KIKokonWorkerOffline` gilt nur
noch bei einem einzigen Worker und bei älteren Backends. Für den neuen Alarm Wächter, Backend und `kikokon.rules.yml`
aktualisieren. Die Reihenfolge ist egal: Fehlen die Zahlen noch, bleibt es beim bisherigen Alarm.

## OpenShift

`openshift/waechter.example.yaml` enthält Deployment, Service und ServiceMonitor ohne Docker-Quelle. Dieselbe Regeldatei wird als
`PrometheusRule` übernommen. Für die Warteschlangenalarme zusätzlich die angepasste
`worker.rules.yml` als eigene `PrometheusRule` mit eigenem Namen einrichten:

```bash
{ printf 'apiVersion: monitoring.coreos.com/v1\nkind: PrometheusRule\nmetadata:\n  name: kikokon-waechter\nspec:\n'
  sed 's/^/  /' deploy/waechter/prometheus/rules/kikokon.rules.yml; } | oc apply -f -
```

## Einstellungen

| Variable | Standard | Bedeutung |
|---|---|---|
| `KIKOKON_HEALTH_URL` | leer | Health-Adresse des Backends |
| `KIKOKON_UI_URL` | leer | Adresse der Oberfläche |
| `KIKOKON_DOCKER_URL` | `unix:///var/run/docker.sock` | Docker-Schnittstelle; leer schaltet die Quelle ab |
| `KIKOKON_CONTAINER_PREFIX` | `kikokon-` | Anfang der Containernamen |
| `KIKOKON_CONTAINERS` | `backend,frontend` | Dienste, die laufen müssen |
| `KIKOKON_DOCTOR_LOG` | leer | Protokolldatei; ohne sie sind Reparaturen gesperrt |
| `KIKOKON_DOCTOR_LOG_WARN_MIB` | 10 | Warnung ab dieser Größe des Protokolls |
| `KIKOKON_DISK_WARN_PERCENT` | 85 | Warnung ab dieser Belegung, ab 98 % Fehler |
| `KIKOKON_BACKUP_DIR` | leer | Zielordner für Sicherungen |
| `KIKOKON_TIMEOUT_SECONDS` | 5 | Zeitlimit je Abfrage |
| `KIKOKON_PYTHON_TIMEOUT_SECONDS` | 60 | Zeitlimit für die Datenbankprüfung und den Django-Start bei `runs`, `locks` und `automation`. Die Bestätigung hat kein Zeitlimit. |
| `KIKOKON_START_TIMEOUT_SECONDS` | 120 | Wartezeit nach einem Neustart |
| `KIKOKON_DOCTOR_READONLY` | 0 | 1 lehnt ändernde Befehle ab; im Wächter-Image fest auf 1 |
| `KIKOKON_WAECHTER_CONTAINER` | `kikokon-waechter` | Container, mit dessen Programm `check` vergleicht und aus dem `update` es übernimmt |
| `KIKOKON_WAECHTER_LISTEN` | `0.0.0.0:9109` | Adresse von `/metrics` |
