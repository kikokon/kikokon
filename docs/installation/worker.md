# KI-Worker anbinden

Der Worker ist ein eigener Container, in dem KI-Agenten Tasks umsetzen. Er klont dein Repository, arbeitet je Task in einem
getrennten Ordner und schiebt das Ergebnis als Zweig auf den Git-Server. Ohne Worker bleiben Planung, Board und Freigaben
nutzbar, nur KI-Läufe gehen nicht.

> **Reifegrad:** Dieser Container-Worker ist neu. Er wurde bisher nur in Proben eingesetzt, nicht im
> Dauerbetrieb. Fange mit einem unwichtigen Repository an.

| Das geht | Das geht noch nicht |
| :--- | :--- |
| Tasks umsetzen und prüfen mit OpenCode und jedem Anbieter mit OpenAI-kompatibler Schnittstelle | Codex, Gemini CLI und andere Agenten |
| Claude Code mit eigenem Abo, in einem selbst gebauten Image | Vorschauen einer Anwendung vor dem Merge |
| Prüfbefehle ausführen, auch mit Python und Node | Builds für WildFly/EAP und Oracle APEX |

Im Profil `organisation` ist der Worker abgeschaltet.

## Was du brauchst

- eine laufende Installation nach [Weg 0 oder Weg A](../INSTALLATION.md#3-profil-heimserver-docker-host-im-eigenen-netz)
- einen Schlüssel für einen Modellanbieter
- ein Konto auf dem Git-Server, das nur auf die nötigen Repositories schreiben darf
- den Klon von KIKokon, denn fertige Images des Workers gibt es noch nicht

Alle Befehle laufen im Wurzelverzeichnis des Klons. Die Dateien mit Geheimnissen liegen eine Ebene höher, außerhalb des Klons.

## 1. Image bauen

```bash
docker build -t kikokon-worker worker
```

Für Prüfläufe mit `pip` oder `npm` gibt es ein größeres Image.

## 2. Modelle eintragen

`../providers.json`:

```json
{"providers": [{
  "id": "gateway",
  "base_url": "https://modelle.example.org/v1",
  "api_key_env": "MODELL_SCHLUESSEL",
  "models": ["modell-klein", "modell-gross"]
}]}
```

In der Datei steht nur der Name der Variable, nicht der Schlüssel selbst.

## 3. Zugangsdaten eintragen

```bash
TOKEN=$(openssl rand -hex 32)
cat > ../worker.env <<EOF
KIKOKON_WORKER_TOKEN=$TOKEN
KIKOKON_WORKER_GIT_HOSTS=https://git.example.org
KIKOKON_WORKER_GIT_USER=kikokon-worker
KIKOKON_WORKER_GIT_TOKEN=<token-des-git-kontos>
KIKOKON_WORKER_PROVIDERS_FILE=/etc/kikokon/providers.json
MODELL_SCHLUESSEL=<schluessel-des-anbieters>
EOF
chmod 600 ../worker.env
```

Setze danach deine eigenen Werte ein.

## 4. Worker starten

Läuft der Worker auf demselben Rechner wie KIKokon, hängst du ihn in dessen Docker-Netz. Es heißt `docker_default`, wenn du den
Schnellstart benutzt hast; `docker network ls` zeigt es an.

```bash
docker run -d --name kikokon-worker --restart unless-stopped --network docker_default \
  --env-file ../worker.env --read-only --tmpfs /tmp:size=1g --cap-drop ALL --security-opt no-new-privileges \
  -v kikokon_worker:/work -v "$PWD/../providers.json:/etc/kikokon/providers.json:ro" kikokon-worker
```

**Auf einem anderen Rechner** entfällt `--network docker_default`, dafür kommt `-p 8099:8099` dazu. Der Worker spricht nur
HTTP. Gib den Port nur im eigenen Netz frei, sonst gehört ein TLS-Proxy davor.

## 5. KIKokon den Worker nennen

Ergänze in deiner Datei mit den Umgebungswerten (`../kikokon.env` im Schnellstart). Als Token gilt der Wert von
`KIKOKON_WORKER_TOKEN` aus Schritt 3:

```dotenv
WORKER_HOST=kikokon-worker
WORKER_TOKEN=<gleiches-token>
```

`WORKER_HOST` ist der Name oder die Adresse ohne `http://` und ohne Port. Danach den Stack neu starten. Liegt deine
Env-Datei woanders, zum Beispiel unter `/opt/kikokon-config/kikokon.env`, den Pfad anpassen:

```bash
docker compose --env-file ../kikokon.env -f docker/docker-compose.yml up -d
```

Oben in KIKokon steht jetzt „Worker: Wach“ mit der Version von OpenCode.

## 6. Profil anlegen

1. *Einstellungen → Worker und Vorschauen → CLI-Profil hinzufügen*
2. Adapter *OpenCode CLI*, Modell aus der Liste wählen, zum Beispiel `gateway/modell-klein`
3. Bei den übrigen Profilen *Aktiv* ausschalten: Diese Agenten hat der Container nicht
4. Unter den Profilen je Einsatzzweck das neue Profil wählen
5. *Änderungen speichern*, danach *Profil testen*. Der Lauf erscheint im *KI-Studio* und antwortet mit „ok“

## Wenn etwas nicht geht

| Anzeige | Ursache und Abhilfe |
| :--- | :--- |
| Worker nicht erreichbar | `WORKER_HOST` prüfen. Beide Container müssen im selben Docker-Netz sein |
| Worker lehnt ab (401) | `WORKER_TOKEN` und `KIKOKON_WORKER_TOKEN` sind verschieden |
| „Dieser Worker führt diesen Agenten nicht aus“ | Ein aktives Profil nutzt einen Agenten, den der Container nicht hat (Schritt 6.3) |
| Der Lauf hängt oder endet mit einem Anbieterfehler | `docker logs kikokon-worker` nennt den Anbieter und den Fehler |
| Klonen scheitert | Der Git-Server fehlt in `KIKOKON_WORKER_GIT_HOSTS`, oder das Token darf nicht auf das Repository |

## Sicherheit

Jobs laufen im Container ohne Root und ohne Docker. An die Schlüssel kommen sie nicht heran, wohl aber an die Klone anderer
Jobs im selben Worker. Repositories, die einander nicht vertrauen, brauchen getrennte Worker. Schütze den Hauptzweig
zusätzlich auf dem Git-Server. Alle Schutzmaßnahmen und Grenzen stehen im Aufbau des Workers.
