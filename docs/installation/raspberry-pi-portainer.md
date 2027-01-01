# KIKokon auf dem Raspberry Pi mit Portainer installieren

**Deutsch** · [English](raspberry-pi-portainer.en.md)

Diese Anleitung führt auf einem Raspberry Pi mit Portainer von null bis zur ersten Anmeldung. Die kostenlose Community Edition (CE)
von Portainer genügt. Du brauchst keine Registry, keine CI und kein Konto bei GitHub.

Fertige Images gibt es für diese Version noch nicht. Du baust sie deshalb einmal im Terminal auf dem Raspberry Pi. Danach legst du
KIKokon in Portainer als Stack an. Direkt aus dem Git-Repository geht es nicht: Die Vorlage für Portainer setzt fertige
Images voraus.

> **Was geprüft ist:** Installation, Anmeldung, Aktualisieren, Sichern, Zurückspielen, Rückweg und Entfernen mit Portainer CE 2.45.6 und
> Docker 29 auf einem PC mit x86-64. Den Stack haben wir dabei über die Schnittstelle von Portainer angelegt, nicht von Hand in der
> Oberfläche. **Auf einem echten Raspberry Pi haben wir die Anleitung noch nicht geprüft.** Wenn etwas hakt, schreib uns bitte das Modell,
> die Versionen von Docker und Portainer und die Meldung.

## 1. Voraussetzungen

- Raspberry Pi 5 mit 64-Bit-System. KIKokon ist auf einem Raspberry Pi 5 im Einsatz, ungetestet ist dort nur das Selberbauen samt Stack-Anlage. Ein Raspberry Pi 4 sollte gehen, ist aber nicht getestet.
- 4 GB Arbeitsspeicher und rund 20 GB freier Platz, beides vor allem zum Bauen.
- Docker ab Version 23 ([Anleitung von Docker](https://docs.docker.com/engine/install/debian/)) und Portainer CE
  ([Anleitung von Portainer](https://docs.portainer.io/start/install-ce/server/docker/linux)).
- `git` und `openssl`.
- Die Ports `3080` (Oberfläche) und `8008` (Backend) sind frei.

Prüfen im Terminal auf dem Raspberry Pi:

```bash
uname -m
docker version --format '{{.Server.Version}}'
free -h
df -h /var/lib/docker
sudo ss -ltn | grep -E ':(3080|8008) '
```

Der erste Befehl muss `aarch64` zeigen, der letzte darf nichts zeigen.

## 2. Images bauen

```bash
git clone https://github.com/kikokon/kikokon.git
cd kikokon
docker build --build-context doctor=tools/kikokon-doctor -f docker/backend.Dockerfile -t localhost/kikokon/kikokon-backend:latest backend
docker build -f docker/frontend.Dockerfile -t localhost/kikokon/kikokon-frontend:latest .
docker image ls localhost/kikokon/*
```

Das kann beim ersten Mal eine Weile dauern. Am Ende stehen zwei Images in der Liste.

## 3. Volumes und Werte vorbereiten

Lege zuerst die beiden Volumes an. Darin liegen später Datenbank und Dateien:

```bash
MARK=$(openssl rand -hex 16) && for NAME in kikokon_data kikokon_docs; do
  if docker volume create --label "kikokon.created=$MARK" "$NAME" > /dev/null &&
    FOUND=$(docker volume inspect --format '{{index .Labels "kikokon.created"}}' "$NAME") &&
    [ "$FOUND" = "$MARK" ]; then echo "OK: $NAME"; else echo "STOP: $NAME"; fi
done
```

Mach nur weiter, wenn beide Zeilen mit `OK` beginnen. `STOP` heißt: Das Volume gab es schon, oder Docker hat einen Fehler gemeldet. Ein
vorhandenes Volume bleibt unverändert, es kann aber zu einer anderen Installation gehören. Nimm dann für beide andere Namen, zum Beispiel
`kikokon2_data` und `kikokon2_docs`. Setze sie überall ein, wo diese Anleitung die Namen nennt, und führe den Befehl damit noch einmal aus.

Der nächste Befehl erzeugt die Schlüssel und zeigt alle Variablen an. Ersetze vorher `192.0.2.10` durch die Adresse deines Raspberry Pi im
Netz. Nimm die Adresse, nicht `localhost`:

```bash
PI=192.0.2.10
umask 077
cat > ../kikokon-portainer.env <<EOF
KIKOKON_IMAGE_REGISTRY=localhost/kikokon
BACKEND_UPSTREAM=http://$PI:8008
DJANGO_SECRET_KEY=$(openssl rand -hex 50)
KIKOKON_SECRETS_KEY=$(openssl rand -hex 32)
WEBHOOK_SECRET=$(openssl rand -hex 32)
KIKOKON_DATA_VOLUME=kikokon_data
KIKOKON_DOCS_VOLUME=kikokon_docs
EOF
cat ../kikokon-portainer.env
```

| Variable | Bedeutung |
| :--- | :--- |
| `KIKOKON_IMAGE_REGISTRY` | Name deiner selbst gebauten Images. Bleibt er leer, sucht Docker die Images im Internet |
| `BACKEND_UPSTREAM` | Unter dieser Adresse erreicht die Oberfläche das Backend |
| `DJANGO_SECRET_KEY` | Signiert die Anmeldungen |
| `KIKOKON_SECRETS_KEY` | Verschlüsselt gespeicherte Zugangsdaten. Ohne ihn sind sie nicht mehr lesbar |
| `WEBHOOK_SECRET` | Gemeinsames Geheimnis für Meldungen von Forgejo |
| `KIKOKON_DATA_VOLUME` | Volume mit Datenbank und Dateien |
| `KIKOKON_DOCS_VOLUME` | Volume mit erzeugten Dokumenten |

Bewahre eine Kopie der Datei getrennt von den Sicherungen auf. Mehr Variablen brauchst du für den Anfang nicht. `KIKOKON_CONFIG_FILE`
lässt du weg: KIKokon startet ohne Konfigurationsdatei.

## 4. Stack in Portainer anlegen

1. In Portainer die Umgebung öffnen, dann **Stacks** und **Add stack**.
2. Bei **Name** `kikokon` eintragen.
3. **Web editor** wählen und den ganzen Inhalt von `docker-compose.portainer.yml` aus dem Klon einfügen. Im Terminal zeigt ihn
   `cat docker-compose.portainer.yml`.
4. Unter **Environment variables** auf **Advanced mode** wechseln und die Zeilen aus Abschnitt 3 einfügen.
5. **Deploy the stack** anklicken.

Nach etwa einer Minute stehen unter **Containers** `kikokon-backend` und `kikokon-frontend` auf **running**.

## 5. Anmelden und prüfen

1. In Portainer unter **Containers** bei `kikokon-backend` das Protokoll (**Logs**) öffnen und den einmaligen Einrichtungscode suchen.
   Steht er nicht mehr dort, erzeugt dieser Befehl einen neuen. Der alte gilt dann nicht mehr:

```bash
docker exec kikokon-backend python manage.py write_protection --setup-code
```

2. `http://192.0.2.10:3080/` mit deiner Adresse öffnen und mit dem Code das Admin-Konto anlegen.
3. Prüfen, ob alles läuft. Die Antwort beginnt mit `{"status": "ok"`:

```bash
curl http://localhost:8008/api/v1/health
```

**Wer hat bis dahin Zugriff?** Die Oberfläche und das Backend sind sofort im ganzen Netz erreichbar. Von einem anderen
Gerät aus kann aber nur ein Admin-Konto anlegen, wer den Einrichtungscode kennt, und der steht nur im Protokoll auf dem Raspberry Pi.
Programme auf dem Raspberry Pi selbst brauchen keinen Code. Lege das Konto deshalb gleich an. Gib die Ports `3080` und `8008` am
Router nicht frei, KIKokon spricht dort unverschlüsseltes HTTP. Für den Zugriff von außen gehört ein
[HTTPS-Proxy](../installation.md#310-eigener-https-proxy) davor.

## 6. Aktualisieren

Watchtower kann selbst gebaute Images nicht nachladen. Sichere zuerst (Abschnitt 7), dann im Ordner `kikokon`:

```bash
docker tag localhost/kikokon/kikokon-backend:latest localhost/kikokon/kikokon-backend:vorher
docker tag localhost/kikokon/kikokon-frontend:latest localhost/kikokon/kikokon-frontend:vorher
cp docker-compose.portainer.yml ../kikokon-stack-vorher.yml
git pull --ff-only
docker build --build-context doctor=tools/kikokon-doctor -f docker/backend.Dockerfile -t localhost/kikokon/kikokon-backend:latest backend
docker build -f docker/frontend.Dockerfile -t localhost/kikokon/kikokon-frontend:latest .
```

**Zuletzt vor Version 1.2.0 aktualisiert?** Dann fehlen im Stack noch die Namen deiner Volumes. Dieser Befehl zeigt sie an:

```bash
docker inspect kikokon-backend --format '{{range .Mounts}}{{.Destination}} {{.Name}}{{println}}{{end}}'
```

Trage im Stack unter **Environment variables** den Namen hinter `/app/data` als `KIKOKON_DATA_VOLUME` ein und den hinter `/app/docs` als
`KIKOKON_DOCS_VOLUME`. So behältst du deine Daten. Lege dafür keine neuen Volumes an.

Danach in Portainer den Stack `kikokon` öffnen, im **Editor** den neuen Inhalt von `docker-compose.portainer.yml` einfügen und
**Update the stack** anklicken. Portainer fragt noch einmal nach: Lass dort **Re-pull image and redeploy** ausgeschaltet und bestätige mit
**Update**. Sonst sucht Docker eine Registry, die es nicht gibt, und bricht ab.

**Zurück zum alten Stand:** Halte die Reihenfolge ein, sonst startet die alte Version mit der schon umgestellten Datenbank.

1. Das Backend anhalten und die alten Images wieder einsetzen:

```bash
docker stop kikokon-backend
docker tag localhost/kikokon/kikokon-backend:vorher localhost/kikokon/kikokon-backend:latest
docker tag localhost/kikokon/kikokon-frontend:vorher localhost/kikokon/kikokon-frontend:latest
```

2. Die Sicherung von vor dem Aktualisieren zurückspielen (Abschnitt 7), danach das Backend noch nicht starten.
3. In Portainer im **Editor** des Stacks den Inhalt von `../kikokon-stack-vorher.yml` einfügen und **Update the stack** anklicken. Damit
   startet die alte Version.

## 7. Sichern und zurückspielen

Datenbank und Dateien liegen in dem Volume, das in `KIKOKON_DATA_VOLUME` steht. Die Sicherung hält das Backend kurz an:

```bash
umask 077
DATEI=../kikokon-sicherung-$(date +%F-%H%M%S).tar
docker stop kikokon-backend &&
  docker cp kikokon-backend:/app/data - > "$DATEI.teil" &&
  tar -tf "$DATEI.teil" data/db.sqlite3 &&
  mv "$DATEI.teil" "$DATEI" && echo "Fertig: $DATEI"
docker start kikokon-backend
```

Nur wenn am Ende „Fertig“ und der Dateiname erscheinen, ist die Sicherung vollständig. Kopiere sie auf ein anderes Gerät.

Zurückspielen ersetzt den ganzen jetzigen Inhalt. Lege vorher eine neue Sicherung an und setze in der ersten Zeile den Namen der
gewünschten Datei ein:

```bash
DATEI=../kikokon-sicherung-DATUM.tar
tar -tf "$DATEI" data/db.sqlite3 &&
  docker stop kikokon-backend &&
  docker run --rm --volumes-from kikokon-backend --entrypoint find localhost/kikokon/kikokon-backend:latest /app/data -mindepth 1 -delete &&
  docker cp - kikokon-backend:/app < "$DATEI" && echo "Fertig"
```

Erscheint „Fertig“, startest du KIKokon wieder:

```bash
docker start kikokon-backend
```

Bricht das Zurückspielen mit einem Fehler ab, starte KIKokon noch nicht. Behebe die Ursache und führe die Befehle noch einmal aus, die
Sicherungsdatei bleibt dabei unverändert.

## 8. Forgejo und Worker anbinden (optional)

Pull Requests und KI-Läufe brauchen einen [Forgejo](https://forgejo.org/)-Server. Trage im Stack unter **Environment variables**
`FORGEJO_BASE_URL` und `FORGEJO_API_TOKEN` ein. Für einen Worker kommen `WORKER_HOST` und `WORKER_TOKEN` dazu, die Schritte stehen unter
[KI-Worker anbinden](worker.md). Nach jeder Änderung **Update the stack** anklicken, ohne **Re-pull image**.

## 9. Mit eigener Registry

Hast du eine eigene Registry mit CI, entfällt das Bauen auf dem Raspberry Pi, und Watchtower kann neue Images von selbst holen, wenn du es [einschaltest](../installation.md#313-automatische-updates-und-rechte-der-container). Den Weg
beschreibt die [Installation, Abschnitt 3.5](../installation.md#35-weg-b-portainer-mit-eigener-registry).

## 10. Wenn etwas nicht geht

| Anzeige | Ursache und Abhilfe |
| :--- | :--- |
| `address already in use` oder `port is already allocated` | Ein anderer Dienst nutzt `3080` oder `8008`. Der letzte Befehl aus Abschnitt 1 zeigt den belegten Port |
| Der Bau bricht mit `Killed` oder `signal: 9` ab | Zu wenig Arbeitsspeicher: andere Container für den Bau anhalten |
| `no space left on device` | Zu wenig Platz. `docker system df` zeigt, was ihn belegt |
| `required variable … is missing a value` | Die genannte Variable fehlt im Stack. Neu: Abschnitt 3. Lief KIKokon hier schon und fehlt ein Volume-Name: Abschnitt 6, keine neuen Volumes anlegen |
| `external volume … not found` | Das Volume gibt es nicht. Neu: Abschnitt 3. Bestehende Installation: den richtigen Namen eintragen, siehe Abschnitt 6 |
| `pull access denied` oder `manifest unknown` | `KIKOKON_IMAGE_REGISTRY` fehlt, die Images sind nicht gebaut oder **Re-pull image** war eingeschaltet |
| `HTTP 400` im Browser | Du öffnest KIKokon unter einem eigenen Namen wie `kikokon.example.org`. Im Stack `DJANGO_ALLOWED_HOSTS=lan,kikokon.example.org` mit deinem Namen ergänzen |
| Die Oberfläche meldet `502` | Das Backend läuft noch nicht, oder in `BACKEND_UPSTREAM` steht nicht die Adresse des Raspberry Pi |
| `kikokon-backend` startet immer wieder neu | Der Grund steht in Portainer im Protokoll des Containers |
| Passwort vergessen oder Konto gesperrt | [Zugang verloren](../installation.md#312-zugang-verloren) |

## 11. Entfernen

In Portainer den Stack `kikokon` öffnen und **Delete this stack** anklicken. Die Daten bleiben dabei im Volume. Erst diese Befehle
löschen auch die Daten und die Images. Lösche nur die Volumes, deren Namen in deinem Stack
stehen. Heißen sie anders, setze ihre Namen ein:

```bash
docker volume rm kikokon_data kikokon_docs kikokon_doctor
docker image rm localhost/kikokon/kikokon-backend:latest localhost/kikokon/kikokon-frontend:latest
docker image rm localhost/kikokon/kikokon-backend:vorher localhost/kikokon/kikokon-frontend:vorher
```

Der letzte Befehl meldet einen Fehler, wenn du nie aktualisiert hast. Übrig bleiben der Ordner `kikokon`, deine Sicherungen,
`kikokon-stack-vorher.yml` und `kikokon-portainer.env` mit den Schlüsseln. Lösche sie von Hand, wenn du sie nicht mehr brauchst.
