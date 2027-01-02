# KI-Worker anbinden

Der Worker ist ein eigener Container, in dem KI-Agenten Tasks umsetzen. Er klont dein Repository, arbeitet je Task in einem
getrennten Ordner und schiebt das Ergebnis als Zweig auf den Git-Server. Ohne Worker bleiben Planung, Board und Freigaben
nutzbar, nur KI-Läufe gehen nicht.

> **Reifegrad:** Dieser Container-Worker ist neu. Er wurde bisher nur in Proben eingesetzt, nicht im
> Dauerbetrieb. Fange mit einem unwichtigen Repository an.

| Das geht | Das geht noch nicht |
| :--- | :--- |
| Tasks umsetzen und prüfen mit OpenCode und jedem Anbieter mit OpenAI-kompatibler Schnittstelle | Codex, Gemini CLI und andere Agenten |
| Claude Code mit eigenem Abo, in einem [selbst gebauten Image](../../worker/README.md#claude-code-mit-eigenem-abo) | Vorschauen einer Anwendung vor dem Merge |
| Prüfbefehle ausführen, auch mit Python und Node | Builds für WildFly/EAP und Oracle APEX |

Im Profil `organisation` ist der Worker abgeschaltet, bis er dort
[bewusst eingeschaltet](organisation.md#4-worker-bewusst-einschalten) wird. Auch dann startet dort kein KI-Lauf auf einem Worker mit
Abo-Anmeldung, etwa mit `KIKOKON_WORKER_CLAUDE_TOKEN`.

**Mit Podman statt Docker** folge [KIKokon mit Podman installieren, Abschnitt 5](podman.md#5-forgejo-und-worker-anbinden-optional). Nur das Anlegen
des Profils steht dann hier, in [Schritt 6](#6-profil-anlegen).

## Was du brauchst

- eine laufende Installation nach [Weg A](../installation.md#3-profil-heimserver-docker-host-im-eigenen-netz)
- einen Schlüssel für einen Modellanbieter
- ein Konto auf dem Git-Server, das nur auf die nötigen Repositories schreiben darf
- den Klon von KIKokon mit den Vorlagen

Alle Befehle laufen auf dem Worker im Wurzelverzeichnis des Klons. Die Anbieterdatei liegt eine Ebene höher, außerhalb des Klons.

## 1. Image bauen

Baue das Image aus dem Quellcode, auf dem Rechner mit Docker und für dessen Prozessor (x86-64 oder ARM64):

```bash
docker build -t kikokon-worker worker
```

Für Prüfläufe mit `pip` oder `npm` gibt es ein [größeres Image](../../worker/README.md#images).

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

In der Datei steht nur der Name der Variable. Modellschlüssel und die Anmeldung für Claude Code trägst du ausschließlich
auf dem Worker in die Prozessumgebung ein. Sie gehören in keine Datei, auch in keine Env-Datei.

## 3. Zugangsdaten in der Worker-Shell setzen

```bash
export KIKOKON_WORKER_TOKEN="$(openssl rand -hex 32)"
printf 'Git-Konto: '; read -r KIKOKON_WORKER_GIT_USER
printf 'Git-Token (unsichtbar): '; read -rs KIKOKON_WORKER_GIT_TOKEN; echo
printf 'Modellschlüssel (unsichtbar): '; read -rs MODELL_SCHLUESSEL; echo
export KIKOKON_WORKER_GIT_USER KIKOKON_WORKER_GIT_TOKEN MODELL_SCHLUESSEL
```

Bewahre das Worker-Token für die Anmeldung in KIKokon auf. Setze `KIKOKON_WORKER_GIT_HOSTS` auf die Adresse deines
Git-Servers. Die Beispieldatei `deploy/worker/compose.env.example` enthält dafür einen neutralen Beispielwert.

## 4. Worker starten

### Mit Docker Compose

Die Vorlage `deploy/worker/docker-compose.example.yml` startet ein eigenes Compose-Projekt mit eigenem Datenvolume.
Mit den Beispielwerten ist der Worker nur auf dem Worker-Rechner über Port 8100 erreichbar. Ist der Port schon belegt, ändere
`WORKER_PUBLISH_PORT`. Für Zugriff von einem anderen Rechner oder aus einem anderen Containernetz setze `WORKER_PUBLISH_IP`
gezielt auf eine erreichbare Schnittstelle. Der Worker spricht HTTP. Außerhalb des eigenen Netzes gehört ein TLS-Proxy davor.

`WORKER_LISTEN_IP` und `WORKER_LISTEN_PORT` gelten im Container. `KIKOKON_WORKER_REPO_ROOTS` enthält die erlaubten
Klonverzeichnisse unter `/work`, zum Beispiel `/work/repos:/work/projekte`. Die Shell-Variablen haben Vorrang vor den
Beispielwerten. Prüfe die Konfiguration in derselben Shell und starte den Worker bei Erfolg.

```bash
docker compose --env-file deploy/worker/compose.env.example -f deploy/worker/docker-compose.example.yml config --quiet
docker compose --env-file deploy/worker/compose.env.example -f deploy/worker/docker-compose.example.yml up -d
```

### Einzelner Worker im Netz von KIKokon

Für den Schnellstart im gemeinsamen Docker-Netz `docker_default` gilt der interne Port 8099. Setze dazu
`KIKOKON_WORKER_GIT_HOSTS` in der Shell.

```bash
docker run -d --name kikokon-worker --restart unless-stopped --stop-timeout 45 --network docker_default \
  -e KIKOKON_WORKER_TOKEN -e KIKOKON_WORKER_GIT_HOSTS -e KIKOKON_WORKER_GIT_USER -e KIKOKON_WORKER_GIT_TOKEN \
  -e MODELL_SCHLUESSEL -e KIKOKON_WORKER_PROVIDERS_FILE=/etc/kikokon/providers.json \
  --read-only --tmpfs /tmp:size=1g --cap-drop ALL --security-opt no-new-privileges \
  -v kikokon_worker:/work -v "$PWD/../providers.json:/etc/kikokon/providers.json:ro" kikokon-worker
```

### Beenden und aktualisieren

Beim Stoppen dürfen laufende Jobs noch 20 Sekunden fertig werden, danach enden sie als unterbrochen. Für längere Läufe erhöhe
`KIKOKON_WORKER_SHUTDOWN_GRACE_SEC` und dazu `stop_grace_period` in der Compose-Datei, bei `docker run` den Wert von
`--stop-timeout`, in Kubernetes und OpenShift `terminationGracePeriodSeconds`. Die Umgebung muss immer länger warten als der
Worker. Wie viel länger, steht unter [Beenden](../../worker/README.md#beenden).

## 5. KIKokon den Worker nennen

**Für Compose** gib die vollständige, vom Backend erreichbare URL einschließlich des veröffentlichten Ports über
`WORKER_ALLOWED_URLS` frei, in deiner Datei mit den Umgebungswerten oder in Portainer. Mehrere trennst du durch Kommas:

```dotenv
WORKER_ALLOWED_URLS=http://worker-1.example.org:8100,http://worker-2.example.org:8100
```

Ist die Variable leer, gilt die Liste aus der YAML-Datei (`KIKOKON_CONFIG_FILE`). Ein gesetzter Wert ersetzt sie. Der Worker
aus `WORKER_HOST` ist immer freigegeben, an andere Adressen sendet KIKokon nichts. Danach den Stack neu starten.

Unter *Einstellungen → Worker und Vorschauen → Worker hinzufügen*
trägst du diese URL, das Worker-Token und eine der erlaubten Repo-Wurzeln ein. Weise dem Worker die gewünschten Projekte zu.

**Für den Einzelbetrieb** ergänze in deiner Datei mit den Umgebungswerten (`../kikokon.env` im Schnellstart). Als Token gilt der Wert von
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

Oben in KIKokon steht jetzt „Worker: Wach“ mit der Version von OpenCode. Damit der Worker auch Repositories klont, trage ihn
zusätzlich unter *Worker hinzufügen* ein: Adresse `http://kikokon-worker:8099`, dasselbe Token, Repo-Wurzel `/work/repos` und
*Fehlende Repos automatisch anlegen* eingeschaltet.

Den Repo-Pfad im Projekt kannst du leer lassen. KIKokon trägt ihn dann unter der Repo-Wurzel ein, zum Beispiel `/work/repos/beispiel`.
Ein eigener Pfad muss absolut sein und unter der Repo-Wurzel liegen, sonst zeigt KIKokon beim Speichern eine Meldung am Feld. Hat ein
älteres Projekt noch einen Pfad, der nicht zum Worker passt, leere das Feld und speichere.

## 6. Profil anlegen

1. *Einstellungen → Worker und Vorschauen → CLI-Profil hinzufügen*
2. Adapter *OpenCode CLI*, Modell aus der Liste wählen, zum Beispiel `gateway/modell-klein`
3. Bei den übrigen Profilen *Aktiv* ausschalten: Diese Agenten hat der Container nicht
4. Unter den Profilen je Einsatzzweck das neue Profil wählen
5. *Änderungen speichern*, danach *Profil testen*. Der Lauf erscheint im *KI-Studio* und antwortet mit „ok“

## Token wechseln

Wo das Token liegt, entscheidet, wo du es wechselst:

- **In der Datenbank:** Hat der Worker in der Worker-Verwaltung (*Einstellungen → Worker und Vorschauen*) ein eigenes
  Token, wirkt ein neues `WORKER_TOKEN` im Stack nicht mehr. Trage das neue Token im Container als `KIKOKON_WORKER_TOKEN`
  ein und starte ihn neu. Öffne danach den Worker in der Worker-Verwaltung, ersetze das Token und speichere.
- **Im Stack:** `WORKER_TOKEN` gilt nur für den zuerst angelegten Worker, solange er in der Worker-Verwaltung kein eigenes
  Token hat und seine Adresse mit dem `WORKER_HOST` des Stacks übereinstimmt. Ändere es im Stack und im Container auf
  denselben Wert und starte beide neu.

Jeder weitere Worker braucht ein eigenes Token in der Worker-Verwaltung. Ohne eigenes Token lehnt er mit HTTP 401 ab.

Warte vorher, bis kein Lauf mehr auf dem Worker arbeitet. Bis beide Seiten dasselbe Token haben, lehnt er alle Aufträge ab.

KIKokon verschlüsselt gespeicherte Tokens mit `KIKOKON_SECRETS_KEY` oder der Datei aus `KIKOKON_SECRETS_KEY_FILE`. Ändert sich
dieser Schlüssel oder fehlt er, sind sie nicht mehr lesbar. Trage dann den bisherigen Schlüssel wieder ein. Ist er verloren,
hinterlege einen neuen und ersetze danach das Token jedes Workers in der Worker-Verwaltung. Andere Worker arbeiten so lange weiter.

## Wenn etwas nicht geht

| Anzeige | Ursache und Abhilfe |
| :--- | :--- |
| Worker nicht erreichbar | Bei Compose URL, Port, Freigabe und Bindung prüfen. Im gemeinsamen Docker-Netz `WORKER_HOST` prüfen |
| Worker lehnt ab (401) | `WORKER_TOKEN` und `KIKOKON_WORKER_TOKEN` sind verschieden. Hat der Worker ein eigenes Token in der Worker-Verwaltung, gilt dieses. Weitere Worker brauchen immer ein eigenes ([Token wechseln](#token-wechseln)) |
| „Das Token des Workers … ist nicht lesbar“ | `KIKOKON_SECRETS_KEY` wurde geändert oder fehlt ([Token wechseln](#token-wechseln)) |
| „Die Worker-Adresse ist nicht freigegeben“ | Die Adresse in `WORKER_ALLOWED_URLS` eintragen und KIKokon neu starten |
| „Dieser Worker führt diesen Agenten nicht aus“ | Ein aktives Profil nutzt einen Agenten, den der Container nicht hat (Schritt 6.3) |
| Der Lauf hängt oder endet mit einem Anbieterfehler | Das Containerprotokoll nennt den Anbieter und den Fehler |
| Der Container endet mit „ist nicht beschreibbar“ | Der Datenträger unter `/work` gehört einem anderen Benutzer. Die Meldung nennt Ordner, Benutzer-ID und Gruppe ([Benutzer und Datenträger](../../worker/README.md#benutzer-und-datenträger)) |
| Klonen scheitert | Der Git-Server fehlt in `KIKOKON_WORKER_GIT_HOSTS`, oder das Token darf nicht auf das Repository |

## Sicherheit

Jobs laufen im Container ohne Root und ohne Docker. An die Schlüssel kommen sie nicht heran, wohl aber an die Klone anderer
Jobs im selben Worker. Repositories, die einander nicht vertrauen, brauchen getrennte Worker. Schütze den Hauptzweig
zusätzlich auf dem Git-Server.

Läufe, die nur lesen (Prüfaufgaben, Analysen), haben kein Web, keine Unteragenten und keine MCP-Server. Ein Versuch erscheint
als Zwischenfall im Lauf. Die Sperre gilt für die Werkzeuge der KI-Programme, nicht für den Container: Der Dienst des Modells
bleibt erreichbar. Schreibende Läufe sind nicht eingeschränkt.

Prüfaufgaben lesen den neuesten Stand des Zielbranches in einem eigenen Ordner; der geprüfte Commit steht im Lauf. Befehle
führt der Container-Worker dabei nicht aus, auch nicht die freigegebenen Prüfbefehle aus den Einstellungen.

Alle Schutzmaßnahmen und Grenzen stehen im [Aufbau des Workers](../../worker/README.md#schutz).
