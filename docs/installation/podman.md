# KIKokon mit Podman installieren

**Deutsch** · [English](podman.en.md)

Diese Anleitung führt auf macOS, Windows oder Linux nur mit Podman von null bis zur ersten Anmeldung und, wenn du willst, bis zum
ersten KI-Lauf. Alles läuft ohne Root-Rechte. Docker, Compose und Watchtower brauchst du nicht. Die Arbeit macht das Skript
`deploy/podman/kikokon.sh`, es ruft nur `podman` auf.

> **Was geprüft ist:** der ganze Ablauf mit Podman 5.4 unter Debian 13 auf x86-64, auch über die Podman-Schnittstelle, die macOS
> verwendet. Auf macOS ist das Aktualisieren von 0.2.1 auf 1.2.0 bestanden. **Die übrigen Schritte auf macOS sowie Windows, ARM64 und
> SELinux haben wir noch nicht geprüft.** Sie folgen den Unterlagen von Podman. Wenn etwas hakt, schreib uns bitte das Betriebssystem, `podman version` und die Meldung.

## 1. Podman vorbereiten

Für den Bau der Images brauchst du rund 20 GB freien Platz und für Podman etwa 6 GB Arbeitsspeicher.

### macOS

1. Podman ab Version 5.6 mit dem Installationspaket von [podman.io](https://podman.io/docs/installation) einrichten. Ältere Versionen
   können auf dem Mac die Images nicht bauen.
2. Im Terminal die virtuelle Maschine anlegen, in der Podman am Mac arbeitet:

```bash
podman machine init --cpus 4 --memory 6144 --disk-size 60
podman machine start
podman version
```

Gibt es schon eine Maschine, vergrößere sie stattdessen: `podman machine stop`, dann
`podman machine set --memory 6144 --disk-size 60` und `podman machine start`.

`git` bringt macOS mit den Entwicklerwerkzeugen mit. Fehlen sie, bietet der erste Aufruf von `git` die Installation an.

### Windows

1. Podman nach der Anleitung auf [podman.io](https://podman.io/docs/installation) einrichten, es nutzt WSL 2.
2. In der PowerShell die Maschine anlegen und hineinwechseln:

```powershell
podman machine init --disk-size 60
podman machine start
podman machine ssh
```

Alle Befehle ab Abschnitt 2 gibst du in dieser Linux-Umgebung ein. Fehlen dort `git` oder `openssl`, hilft
`sudo dnf install -y git openssl`.

### Linux

```bash
podman --version
uname -r
grep "^$USER:" /etc/subuid /etc/subgid
```

Empfohlen sind Podman ab 5.0 und ein Kernel ab 5.13. Podman 4.9, etwa in Ubuntu 24.04, sollte gehen, ist aber nicht geprüft. Der
dritte Befehl muss zwei Zeilen zeigen. Fehlen sie, hilft
`sudo usermod --add-subuids 200000-265535 --add-subgids 200000-265535 "$USER"`, danach `podman system migrate`.

Melde dich direkt als der Benutzer an, unter dem KIKokon laufen soll, nicht mit `su` oder `sudo -i`. Du brauchst außerdem `git`
und `openssl`.

## 2. Images bauen

Fertige Images für diese Version gibt es noch nicht. Du baust sie aus dem Quellcode, passend für deinen Prozessor:

```bash
git clone https://github.com/kikokon/kikokon.git
cd kikokon
sh deploy/podman/kikokon.sh build
```

Das dauert beim ersten Mal einige Minuten. Alle weiteren Befehle laufen ebenfalls im Ordner `kikokon`.

## 3. Starten und anmelden

```bash
sh deploy/podman/kikokon.sh start
```

Am Ende zeigt das Skript einen einmaligen Einrichtungscode. Öffne `http://localhost:8080/` und lege damit das Admin-Konto an.
Wer vorher Beispieldaten sehen will:

```bash
podman exec kikokon-backend python manage.py seed_demo
```

Das Skript legt neben dem Klon den Ordner `kikokon-config` an. In `kikokon.env` stehen dort die erzeugten Schlüssel und deine
Einstellungen. Bewahre eine Kopie getrennt von den Sicherungen auf: Ohne `KIKOKON_SECRETS_KEY` sind gespeicherte Zugangsdaten
nicht mehr lesbar. Nach jeder Änderung an der Datei `start` noch einmal ausführen.

Ist Port 8080 belegt, trage bei `KIKOKON_PORT` einen anderen ein. Ports unter 1024 sind ohne Root gesperrt.

**Für andere Geräte im Netz öffnen**, erst nach dem Anlegen des Admin-Kontos: in `kikokon.env` `KIKOKON_BIND_HOST=0.0.0.0` setzen,
bei `DJANGO_ALLOWED_HOSTS` den Namen oder die Adresse des Rechners ergänzen und den Port in der Firewall freigeben. KIKokon spricht
dort unverschlüsseltes HTTP. Außerhalb des eigenen Netzes gehört ein [HTTPS-Proxy](../installation.md#310-eigener-https-proxy) davor.

## 4. Nach einem Neustart des Rechners

**macOS und Windows:** zuerst die Maschine starten, dann die Container. In der PowerShell gelten dieselben Befehle.

```bash
podman machine start
podman start --all --filter restart-policy=always
```

**Linux:** einmal einrichten, danach startet alles von selbst, auch ohne Anmeldung:

```bash
systemctl --user enable podman-restart
sudo loginctl enable-linger "$USER"
```

Beides startet alle Container dieses Benutzers, die immer laufen sollen, nicht nur die von KIKokon.

## 5. Forgejo und Worker anbinden (optional)

### Forgejo

Pull Requests und KI-Läufe brauchen einen [Forgejo](https://forgejo.org/)-Server. Planung, Board und Releases gehen auch ohne. Hast
du schon einen, trage `FORGEJO_BASE_URL` und `FORGEJO_API_TOKEN` in `kikokon.env` ein und führe `start` aus.

Sonst richtet das Skript einen eigenen ein. Browser, KIKokon und Worker müssen ihn unter demselben Namen erreichen. Trage den Namen
deshalb einmal auf deinem Rechner ein, am Mac und unter Linux so:

```bash
echo "127.0.0.1 kikokon-forgejo" | sudo tee -a /etc/hosts
```

Unter Windows ergänzt du dieselbe Zeile `127.0.0.1 kikokon-forgejo` mit einem als Administrator gestarteten Editor in
`C:\Windows\System32\drivers\etc\hosts`. Danach:

```bash
sh deploy/podman/kikokon.sh forgejo
```

Notiere das angezeigte Startpasswort und melde dich damit unter `http://kikokon-forgejo:3000/` als `kikokon-admin` an. Forgejo
verlangt dann ein neues Passwort. Lege dort ein Repository mit einer ersten Datei an und trage seine Adresse in KIKokon beim Projekt
als Git-Adresse ein. Die Zugänge für KIKokon und den Worker hat das Skript schon eingerichtet.

Die Verbindung läuft unverschlüsselt, aber nur auf deinem Rechner. Prüfungen mit Forgejo Actions brauchen zusätzlich einen
[Runner](https://forgejo.org/docs/latest/admin/actions/). Den richtet das Skript nicht ein.

### Worker

Der Worker führt KI-Läufe aus. Ohne ihn bleiben Planung, Board und Releases nutzbar. Was er kann und was noch nicht, steht unter
[KI-Worker anbinden](worker.md). Du brauchst einen Schlüssel für einen Modellanbieter.

Lege `../kikokon-config/providers.json` mit deinem Anbieter und deinen Modellen an. Dort steht nur der Name der Variable, nie der
Schlüssel selbst. Lass `MODELL_SCHLUESSEL` so stehen:

```json
{"providers": [{
  "id": "gateway",
  "base_url": "https://modelle.example.org/v1",
  "api_key_env": "MODELL_SCHLUESSEL",
  "models": ["modell-klein", "modell-gross"]
}]}
```

```bash
sh deploy/podman/kikokon.sh worker
```

Das Skript fragt beim ersten Mal nach dem Modellschlüssel, bei einem eigenen Git-Server vorher nach dessen Adresse, dem Konto des
Workers und dem Git-Token. Token und Schlüssel bleiben bei der Eingabe unsichtbar. Danach baut es den Worker, verbindet ihn mit KIKokon und startet beide.

Nach etwa einer halben Minute steht oben in KIKokon „Worker: Wach“. Zwei Schritte bleiben in der Oberfläche:

1. Trage den Worker ein, damit er deine Repositories klonen kann: *Einstellungen → Worker und Vorschauen → Worker hinzufügen*, Adresse
   `http://kikokon-worker:8099`, Repo-Wurzel `/work/repos`. Schalte *Fehlende Repos automatisch anlegen* und *Läuft dauerhaft* ein und
   wähle deine Projekte. Das Token zeigt dieser Befehl:

```bash
grep '^WORKER_TOKEN=' ../kikokon-config/kikokon.env
```

Den Repo-Pfad im Projekt kannst du leer lassen. KIKokon trägt ihn dann unter der Repo-Wurzel ein, zum Beispiel `/work/repos/beispiel`.

2. Lege das Profil an, wie unter [KI-Worker anbinden, Schritt 6](worker.md#6-profil-anlegen) beschrieben, und klicke auf
   *Profil testen*.

**Später ändern:** Modelle in `providers.json` ändern, dann `worker` noch einmal ausführen. Für einen neuen Modellschlüssel vorher
`podman secret rm kikokon_modell_schluessel` ausführen, dann fragt das Skript wieder.

Podman speichert diese Werte unverschlüsselt. Auf einem Rechner mit mehreren Personen nimm einen eigenen Benutzer für KIKokon.

## 6. Aktualisieren

```bash
sh deploy/podman/kikokon.sh backup
git pull --ff-only
sh deploy/podman/kikokon.sh build
sh deploy/podman/kikokon.sh start
```

Mit Worker danach auch `sh deploy/podman/kikokon.sh worker`. Automatische Updates gibt es mit Podman
nicht.

**Zurück zum alten Stand:** `build` hebt die bisherigen Images als `vorher` auf. Setze für `DATEI` die Sicherung von vor dem
Aktualisieren ein:

```bash
podman tag localhost/kikokon-backend:vorher localhost/kikokon-backend:latest
podman tag localhost/kikokon-frontend:vorher localhost/kikokon-frontend:latest
sh deploy/podman/kikokon.sh start
sh deploy/podman/kikokon.sh restore DATEI
```

## 7. Sichern und zurückspielen

Die Datenbank und alle Dateien liegen im Podman-Volume `kikokon_data`, am Mac und unter Windows also in der Maschine.
`podman machine rm` löscht sie mit. Diese Sicherung legt eine Kopie in `kikokon-config` ab und hält das Backend dafür kurz an:

```bash
sh deploy/podman/kikokon.sh backup
```

Kopiere die Datei auch auf ein anderes Gerät. Unter Windows liegt sie noch in der Maschine. Kopiere sie dort
mit `cp` in einen Ordner unter `/mnt/c`, das ist Laufwerk C.

Zurückspielen ersetzt den aktuellen Inhalt. Das Skript sichert ihn vorher:

```bash
sh deploy/podman/kikokon.sh restore DATEI
```

Für eine Sicherung auf einem neuen Rechner zuerst `kikokon.env` nach `kikokon-config` kopieren und die Images bauen, dann
zurückspielen. Kopiere die Datei deshalb auch unter Windows mit aus der Maschine heraus.

**Forgejo** liegt in einem eigenen Volume und wird getrennt gesichert:

```bash
podman stop kikokon-forgejo
podman volume export kikokon_forgejo --output ../kikokon-config/forgejo.tar
podman start kikokon-forgejo
```

Zurück geht es bei angehaltenem Container mit `podman volume import kikokon_forgejo ../kikokon-config/forgejo.tar`.

## 8. Wenn etwas nicht geht

| Anzeige | Ursache und Abhilfe |
| :--- | :--- |
| `Cannot connect to Podman` | Am Mac und unter Windows läuft die Maschine nicht: `podman machine start` |
| Der Bau bricht mit `Killed` oder `signal: 9` ab | Zu wenig Arbeitsspeicher: der Maschine mehr geben, siehe Abschnitt 1 |
| `no space left on device` | Der Maschine mehr Platz geben, siehe Abschnitt 1 |
| Das Backend antwortet nicht | `podman logs kikokon-backend` zeigt den Grund |
| `HTTP 400` im Browser | Der Name in der Adresszeile fehlt in `DJANGO_ALLOWED_HOSTS` |
| `address already in use` | Den Port bei `KIKOKON_PORT` ändern |
| Im Browser öffnet sich `kikokon-forgejo` nicht | Die Zeile in der hosts-Datei fehlt |
| `subnet ... is already used` | In `deploy/podman/kikokon.sh` bei `subnet` und `backend_ip` einen anderen Bereich eintragen |
| Der Worker ist nicht erreichbar | `podman logs kikokon-worker` zeigt den Grund |

**SELinux**, etwa unter Fedora, Red Hat Enterprise Linux und in der Maschine am Mac, braucht hier keine Einstellung: Das Skript
verwendet nur benannte Volumes und Secrets und bindet keine Ordner des Rechners ein. Geprüft ist das noch nicht.

## 9. Entfernen

Das löscht auch alle Daten, aber nicht den Ordner `kikokon-config`:

```bash
podman rm -f kikokon-frontend kikokon-backend
podman volume rm kikokon_data
podman network rm kikokon
```

Mit Worker zuerst `podman rm -f kikokon-worker`, danach zusätzlich `podman volume rm kikokon_worker` und
`podman secret rm kikokon_worker_token kikokon_git_token kikokon_modell_schluessel kikokon_providers`. Mit Forgejo zuerst
`podman rm -f kikokon-forgejo`, danach `podman volume rm kikokon_forgejo`. Das löscht auch deine Repositories.
