# Digest-Deploy-Dienste für TEST und PROD

Der Dienst ist für eine einzelne isolierte Stage mit der Rolle `TEST` und genau einen Controller mit eindeutigem ID-Raum vorgesehen. Die lokale Konfiguration legt Stage-UUID, Docker-Namensraum, Plattform, Komponenten, Registry-Repositories und Prüfkommandos fest. Verwende einen isolierten Test-Daemon mit lokalem Unix-Socket, eigene Test-Repositories und Test-Zugangsdaten. Die Stage bleibt von Produktionsnetzen, Produktionsdiensten und Produktionsdaten getrennt.

> TW-491: Labels `io.threadweaver.digest-*` und der Stack-Name `threadweaver-pi` bleiben dauerhaft
> (bestehende Container und Stack), siehe `docs/TW-491_TECHNISCHE_BEZEICHNER.md`, Abschnitt 3.

## TEST einrichten

1. Kopiere [config.example.json](config.example.json) in eine lokale Konfigurationsdatei und setze Stage-UUID, Registry-Repositories, Docker-Pfade und Prüfkommandos für die isolierte Umgebung. Der Dienst vergibt Containernamen als `<namespace>-<komponente>`. Das Beispiel veröffentlicht keine Containerports. Bei Bedarf ordnet etwa `"ports": {"8080": 31081}` in einer Komponente den TCP-Port 8080 dem Host-Port 31081 mit Bindung an `127.0.0.1` zu.
2. Lege auf demselben Test-Daemon ein internes Bridge-Netz mit dem Namen `<namespace>-net` und dem festen Label `io.threadweaver.digest-stage=<stage_id>` an. Der folgende Befehl verwendet die Beispielwerte.

   ```sh
   docker --host unix:///var/run/docker.sock network create --driver bridge --internal \
     --label io.threadweaver.digest-stage=aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa tw155-test-net
   ```

3. Lege eine private, dem Dienstkonto gehörende Token-Datei (Modus `0600`) mit einem zufälligen Bearer-Token von mindestens 32 Zeichen an. Starte den Dienst mit Python 3.10 oder neuer. Das Zustandsverzeichnis gehört demselben Konto und hat Modus `0700`. Verwende pro Namensraum ein gemeinsames Zustandsverzeichnis für Sperre und Wiederholungen.

   ```sh
   python3 digest_service.py --config config.json --state-dir ./state \
     --token-file ./token --port 8765
   ```

## Registry und Aufruf

Verwende standardmäßig TLS für die Test-Registry. Für eine private HTTP-Test-Registry kann die lokale Konfiguration den optionalen Schlüssel `"insecure_registry": "registry.example.test:5000"` enthalten. Host und gegebenenfalls Port müssen exakt mit der Registry eines konfigurierten Repositories übereinstimmen. Der Dienst ergänzt `--insecure` ausschließlich für dieses Ziel. Docker kann damit auf HTTP zurückfallen und bei HTTPS die Zertifikatsprüfung überspringen. Der Test-Daemon hat eine eigene Registry-Konfiguration für den nachfolgenden Pull. Halte auch dort die Ausnahme auf das exakte Testziel beschränkt. Verwende für TLS-Ziele einen Registry-Host außerhalb von Dockers eingebauter Loopback-Ausnahme. [Docker-Manifest-Dokumentation](https://docs.docker.com/reference/cli/docker/manifest/) · [Docker-26-Registry-Konfiguration](https://github.com/moby/moby/blob/v26.1.4/registry/config.go)

Sende `POST /deploy` an `http://127.0.0.1:8765` mit `Authorization: Bearer <Token>` und `Content-Type: application/json`. Der Request enthält genau `deployment_id`, `release_id`, `stage_id`, `role` mit dem Wert `TEST` sowie `images` mit einer `repository@sha256:<digest>`-Referenz pro konfigurierter Komponente. `release_id` und `stage_id` sind kanonische UUIDs. `deployment_id` ist ein JSON-String mit einer kanonischen UUID oder einer positiven dezimalen Django-`BigAutoField`-ID von `"1"` bis `"9223372036854775807"` ohne Vorzeichen oder führende Nullen. Bei Multi-Plattform-Images gib für jede Komponente den Digest des einzelnen Manifests der Zielplattform an.

Vor dem ersten Pull liest `docker manifest inspect` alle angeforderten Digest-Referenzen. Der Dienst akzeptiert OCI-Image-Manifeste und Docker-v2-Image-Manifeste und weist OCI-Indizes sowie Docker-Manifestlisten ab. Nach dem Pull müssen Repository-Digest, Plattform und lokale Image-ID stimmen. Für die lokale Image-ID ist `config.digest` aus dem Registry-Manifest maßgeblich. Der Dienst prüft anschließend die tatsächlich laufenden Container und führt ihre Prüfkommandos aus.

Setze beim Aufrufer ein Timeout von **45 Sekunden**. Nach einem Timeout kann der Dienst den angenommenen Lauf weiterverarbeiten. Frage den Nachweis mit `GET /deploy/<deployment_id>` und demselben Bearer-Token ab. Halte das Zustandsverzeichnis über Dienstneustarts hinweg persistent.

- `200 PENDING` liefert die gespeicherte Zuordnung und `images`, sobald die ID gespeichert ist und die vollständige Prüfung noch aussteht.
- `200 SUCCEEDED` liefert die gespeicherte Zuordnung und `deployed_images`. Dafür müssen die erfolgreiche Prüfung und der dabei beobachtete Laufzeitstand gemeinsam gespeichert sein. Der Abruf gleicht lokale Images, Netzwerk, laufende Container und Startzeiten per Docker-Inspektion ab.
- `404` bedeutet, dass die ID unbekannt ist. `409` meldet einen aktiven Rollout, eine durch einen neueren Versuch überholte ID oder einen nicht mehr verifizierbaren Stand. Das gilt auch für alte erfolgreiche Datensätze ohne gespeicherten Laufzeitnachweis.

Der Abruf verwendet SQLite im Lesemodus und führt ausschließlich Docker-Leseoperationen aus. Ein Timeout oder ein aktiver Rollout kann durch erneuten GET abgeglichen werden.

## Aufräumen

Beende den Testdienst und warte auf laufende Requests. Wähle ausschließlich Container mit den erwarteten Namen und den Labels `io.threadweaver.digest-stage=<stage_id>` sowie `io.threadweaver.digest-component=<komponente>` aus. Entferne diese über ihre geprüften Container-IDs. Entferne dann das interne `<namespace>-net` nach Prüfung des Stage-Labels. Für den endgültigen Abbau lösche das private Zustandsverzeichnis und die zugehörigen lokalen Test-Zugangsdaten.

## TW-119 PROD-Profil für den lokalen Pi

`prod_service.py` ist der separate Einstiegspunkt für genau eine ARM64-Produktivstage. Er verwendet denselben HTTP-Vertrag wie TEST und bindet ausschließlich an `127.0.0.1`. Der Aufruf erwartet `--config`, `--state-dir`, `--token-file`, `--api-key-file`, `--ca-file` und einen expliziten `--port`. Verwende eigene lokale Dateien und einen eigenen Port für PROD. JSON-Profil, Bearer-Token und Portainer-API-Key sind private reguläre Dateien des Dienstkontos, etwa mit Modus `0600`. Das dedizierte lokale Zustandsverzeichnis gehört demselben Konto und hat Modus `0700`. Der Portainer-API-Key und der Bearer-Token müssen verschieden sein.

| Feld | Inhalt |
|---|---|
| `role`, `platform`, `hostname` | `PROD`, `linux/arm64` und der exakte lokale Pi-Hostname |
| `portainer` | `stage_id`, `stack_id`, `endpoint_id`, `entry_point`, `origin`, `repositories` in der Reihenfolge Backend, Frontend, das geprüfte Compose-`template` mit beiden Image-Platzhaltern und die vollständige `environment` als Liste aus Name-Wert-Paaren |
| `bootstrap_images` | Das separat geprüfte ursprüngliche Paar unveränderlicher Plattform-Refs, je ein Wert für `backend` und `frontend` |
| `authorizations` | Liste lokaler Freigaben mit genau `release_id`, `stage_id`, `role` (`PROD`) und `images` (beide unveränderlichen Plattform-Refs). Das Profil wird beim Start geladen. |
| `manifests` | Map von vollständigen Image-Refs auf je `manifest` und `config`. Beide Werte enthalten die unveränderten UTF-8-Antworttexte des konkreten Plattformmanifests und seines Config-Blobs. |
| `write_enabled` | Optionale lokale Schreibfreigabe. Der Default ist `false`. |

Der Dienst prüft den SHA-256 des Manifesttexts gegen den freigegebenen Plattform-Pin und den SHA-256 des Config-Texts gegen dessen `config.digest`. Die Config muss Linux/ARM64 angeben. Bewahre dabei die Originalbytes inklusive Leerzeichen und Zeilenenden. Der Aufrufer kann weder diese Nachweise noch Docker-Kommandos per HTTP übergeben. Django erzeugt die `deployment_id` für einen neuen Versuch und sendet sie im authentifizierten POST. Der Dienst bindet die ID bei der Annahme dauerhaft an den vollständigen Request.

Das lokale Profil in `portainer_prod.py` bindet die Vorprüfung an einen vorbereiteten ARM64-Stack. Stack-ID, Environment-ID und weitere Metadaten müssen zum Profil passen. Die vollständige Env muss dieselben eindeutigen Namen und Werte wie der lokale Vertrag enthalten. Die Compose-Datei muss außerhalb der beiden Image-Platzhalter exakt dem lokal geprüften Template entsprechen. Für Backend und Frontend prüft die Vorprüfung je das festgelegte Forgejo-Repository und das Format `@sha256:<64 kleingeschriebene Hex-Zeichen>`.

Serverseitiger Aufruf der Vorprüfung mit `PortainerAdapter.from_https(profile, ca_file=ca_file, api_key=api_key).preflight(images)`. Setze `profile.origin` lokal auf den bereits als CE bestätigten HTTPS-Origin. Stelle den Pfad zur PEM-CA und den API-Key aus lokaler Konfiguration bereit. Der Transport prüft die Zertifikatskette gegen diese CA und den konfigurierten DNS-Namen oder die IP-Adresse gegen das Zertifikat. Er verwendet ein Socket-Timeout von drei Sekunden und folgt keinen Weiterleitungen.

Vor dem ersten authentifizierten GET jedes Preflights prüft `GET /api/system/status` ohne API-Key das Feld `Version`. Zulässig sind `2.45.4` und höhere stabile Patchversionen innerhalb `2.45`. Der lesende Adapter sendet den API-Key nur bei `GET /api/stacks/{stack_id}` und `GET /api/stacks/{stack_id}/file`. Die Verifikation der CE-Edition gehört zur Provisionierung des konfigurierten Origins. Der Statusendpunkt liefert dem Adapter die Versionsnummer.

### Schreibfreigabe und Wiederaufnahme

Der PROD-Dienst prüft Schreibfreigabe und Zuordnung vor dem ersten Zugriff. Für den ersten Versuch verifiziert er den lokal hinterlegten Bootstrap mit dem Runtime-Prüfer. Danach verwendet er die Pins des letzten per GET bestätigten Versuchs. Für beide Fälle prüft der Schreibadapter bei der Vorbereitung, dass der aktive Portainer-Stack exakt diesem erwarteten Paar entspricht. Die Prüfung gilt auch, wenn der Stack bereits das beantragte Zielpaar meldet. Der POST liefert nach API-Annahme oder bei bereits nachgewiesenen Stack-Pins `200 PENDING` mit der gespeicherten Zuordnung und `images`.

Der Schreibadapter prüft Stack, Compose-Datei und komplette Env für jeden neuen Versuch frisch. Liegt das Sollpaar bereits an, erfasst er `NO_CHANGE` ohne PUT. Andernfalls müssen beide aktuellen Pins mit `expected_current` übereinstimmen. Direkt vor dem Versand prüft er die Version erneut und speichert `PENDING` unter der Deployment-ID. Der einzige Schreibaufruf ist `PUT /api/stacks/{id}?endpointId=N` mit `StackFileContent`, der vollständigen unveränderten `Env` und `Prune: false`. Force-Repull ist für diesen Digest-Wechsel nicht konfiguriert. Portainer CE 2.45.4 startet die Compose-Bereitstellung asynchron. [Portainer-Handler in 2.45.4](https://github.com/portainer/portainer/blob/2.45.4/api/http/handler/stacks/stack_update.go)

Das dauerhafte lokale Verzeichnis enthält die beiden Journale `release-prod.sqlite3` und `portainer-prod.sqlite3` samt Sperrdateien. Der Dienst speichert die exakte Release-Zuordnung, erwartete Ausgangspins, Config-Digests und den späteren Runtime-Nachweis. Der Adapter erfasst die PUT-Absicht vor dem Versand. Bewahre beide Journale gemeinsam über Neustarts hinweg auf. Ein identischer, weiterhin lokal freigegebener POST für die zuletzt gespeicherte ID liefert `PENDING` ohne weiteren PUT. Mit `GET /deploy/<deployment_id>` kann Django auch nach einem Neustart und bei deaktiviertem Schreibschalter abgleichen. Der GET liest Portainer und Docker und schreibt die Bestätigung ausschließlich in das lokale Journal.

- Bei internem `ACCEPTED`, `NO_CHANGE` oder `RECONCILED` bestätigt der GET erst dann mit `200 SUCCEEDED` und `deployed_images`, wenn der unabhängige ARM64-Runtime-Nachweis beide Dienste bestätigt und Portainer vor und nach dieser Prüfung die Ziel-Pins im aktiven Stack meldet. Meldet der GET wieder `200 PENDING`, verwirft der Dienst die aktuelle Runtime-Bestätigung im Release-Journal. Eine neue ID benötigt dann erneut die erfolgreiche Bestätigung des laufenden Versuchs. Ein erneuter Klick für denselben ausstehenden Auftrag fragt die gespeicherte ID per GET ab. Solange der aktuelle PROD-Versuch auf der Stage aussteht, lehnt Django einen abweichenden Auftrag ab.
- Bei unklarem Ausgang, etwa nach PUT-Timeout, Verbindungsabbruch oder einem Neustart zwischen den beiden Journaleinträgen, bleibt GET ohne erfolgreiche lokale Klärung `PENDING`. Auch bei sichtbaren Ziel-Pins bleiben neue Schreibversuche gesperrt. Bewahre in diesem Fall beide Journale auf.
- Unbekannte IDs liefern `404`. Ältere, durch einen neuen Versuch überholte IDs und widersprüchliche Journale liefern `409`.

### Lokale Klärung nach verlorener PUT-Antwort

Führe den Aufruf ausschließlich auf dem Pi unter dem bestehenden PROD-Dienstkonto aus. Verwende dieselben privaten Dateien, dieselbe CA und dasselbe persistente Zustandsverzeichnis wie der Dienst. Setze `DEPLOYMENT_ID` auf die konkrete ausstehende ID aus dem Release-Versuch. Der Anlass `lost-put-response` ist fest vorgegeben. Der Schreibschalter kann deaktiviert bleiben.

```sh
python3 prod_service.py --config "$PROD_CONFIG" --state-dir "$PROD_STATE" \
  --token-file "$PROD_TOKEN_FILE" --api-key-file "$PROD_API_KEY_FILE" --ca-file "$PROD_CA" \
  --reconcile "$DEPLOYMENT_ID" --confirm-deployment-id "$DEPLOYMENT_ID" --reason lost-put-response
```

Der Aufruf vergleicht den jeweils jüngsten Eintrag beider Journale mit dem lokalen Zielprofil. ID, Release, Stage, Ausgangs- und Zielpins sowie die erwarteten Config-Digests müssen übereinstimmen. Fehlt der gebundene PUT-Intent, sind die Journale widersprüchlich oder stammt der offene Writer-Eintrag aus der Zeit vor der Release-Bindung, bleibt die Sperre bestehen. Das gilt auch bei abweichenden Pins, inaktivem Stack oder fehlendem Runtime- und Health-Nachweis. Der Aufruf verwendet lesende Portainer-, Docker- und Health-Prüfungen. Er startet weder einen HTTP-Listener noch einen PUT oder Rückweg.

Der Writer speichert `RECONCILED` und den Audit-Nachweis in derselben SQLite-Transaktion unter der Deployment-ID. Der Nachweis enthält Anlass, Dienstkonto-UID, UTC-Zeitpunkt, Zielprofil-Fingerabdruck, Release-Zuordnung, Pins und Container-Nachweise. Zugangsdaten, Stack-Env und rohe Antworten werden ausgelassen. Ein explizit wiederholter Aufruf für dieselbe weiterhin jüngste ID meldet den gespeicherten Nachweisstand. Anschließend kann Django dieselbe ID über den bestehenden GET-Abgleich übernehmen. Der GET prüft den aktuellen Zustand erneut und übernimmt die Runtime-Bestätigung ins Release-Journal. Ein Neustart zwischen lokaler Klärung und GET erfordert keine erneute Operatorentscheidung.

### Lokaler Runtime-Nachweis

`ProdRuntimeVerifier(profile, hostname=pi_hostname).verify(images, config_digests)` ist ein lokaler Python-Aufruf. Der Server konfiguriert das vorhandene Prod-Profil und den Pi-Hostnamen. Der Aufrufer übergibt die bereits bestimmten ARM64-Plattform-Pins und die zugehörigen Manifest-Config-Digests für Backend und Frontend. Bei einem Docker-Image-Store mit Manifest-Deskriptor prüft der Adapter zusätzlich dessen Typ und Digest.

Der Adapter verlangt Linux auf ARM64 und liest über den lokalen Docker-Socket. Er prüft die Compose-Labels des Stacks `threadweaver-pi`, die festen Dienstnamen, das Host-Netz für das Backend, das Compose-Netz `threadweaver-pi_default` für das Frontend und das explizite Watchtower-Label `false`. Er fragt `http://127.0.0.1:8008/api/v1/health` und `http://127.0.0.1:3080/` direkt ohne Weiterleitungen ab. Erst wenn beide Dienste antworten und der zweite Inspect-Durchlauf dieselben laufenden Instanzen einschließlich ihrer Startzeit bestätigt, liefert der Aufruf je Komponente `image_id`, `container_id` und `started_at`.

### Wechsel und Rückweg

Für den bewussten Rückweg dient das vorherige Digestpaar als Ziel und das Paar des Vorwärtswechsels als `expected_current`. Der Rückweg benötigt eine lokale Freigabe für diese Ziel-Refs und einen neuen Django-Versuch. Er durchläuft dieselben Prüfungen. Ein Timeout löst keinen Rückweg aus.

Ein bestätigter amd64-Test genügt bei Multi-Arch-Images pro Komponente, wenn Test und Prod denselben unveränderlichen Index-Digest nachweisen. Bei Single-Arch-Images gilt Identität des einzelnen Digests. Der PROD-Dienst prüft die daraus für den konkreten Versuch freigegebenen ARM64-Plattform-Pins.

Vor der Produktivübernahme müssen auf einer isolierten ARM64-Umgebung mit echtem Portainer CE der authentifizierte HTTPS-Preflight mit CA- und Hostnamenprüfung, der Pull der freigegebenen Forgejo-Plattformpins und Wechsel und Rückweg mit echten Container- und Health-Nachweisen erprobt werden. Prüfe dabei den Erhalt der Backend-SQLite-Daten, des Host-Netzes und der Frontend-Erreichbarkeit sowie die Wiederaufnahme nach einem Dienstneustart mit persistenten Journalen einschließlich der lokalen Klärung. Der Dienst muss weiter erreichbar sein, wenn der Backend-Rollout die Verbindung unterbricht. Der lokale Lock koordiniert Adapterinstanzen mit gemeinsamem Journal. Zwischen Preflight und PUT gibt es keine atomare Portainer-Bedingung für die erwarteten Pins. Für den Wechsel müssen daher konkurrierende Stack-Änderungen über UI, Deploy-Automation und den bisherigen Promote-/Watchtower-Pfad betrieblich ausgeschlossen werden.

Für die Übergangsphase behält das automatische CI-Worker-Update `POST /registry/promote` und dessen Builder-Vorbereitung für das bisherige Live-Backend bei. TW-119 verwendet für Prod ausschließlich den releasegebundenen Digest-Pfad. Nach der geprüften Übernahme durch den Digest-Prod-Ausführer folgt die Entfernung der Worker-Route in einem separaten Schritt.

## Lokale Tests

Führe vom Repository-Wurzelverzeichnis aus die Tests mit simulierten Docker-, Portainer- und Prod-Health-Aufrufen aus.

```sh
python3 -B -m unittest discover -s deploy/digest-service -v
```

Die isolierte [PROD-Integrationsprobe](test_prod_integration.py) verwendet den echten HTTP-Handler mit Bearer-Prüfung, `ProdService`, `PortainerHTTPSTransport` und `PortainerProdWriter`. Neustarts bauen Handler, Dienst und Writer im selben Testprozess neu auf und öffnen dieselben temporären SQLite-Journale. Die Sandbox blockiert Loopback-Sockets. Der Handler verarbeitet deshalb HTTP-Bytes im Speicher, und der zustandsbehaftete Fake-Portainer hängt am `HTTPSConnection`-Testdouble. TLS-Handshakes, CA-Dateiladen sowie Registry-, Docker- und Health-Aufrufe werden in dieser Probe simuliert oder durch Testdaten ersetzt.

```sh
python3 -B -m unittest discover -s deploy/digest-service -p 'test_prod_integration.py' -v
```

- Bootstrap A → B und separat freigegebener Rückweg B → A erzeugen je einen PUT. Bei beiden PUTs prüft die Probe den vorherigen Commit beider Journale, die vollständige Env, die exakte Compose-Datei mit den jeweils ersetzten Pins und `Prune: false`. Nachgebauter Container- und Health-Nachweis sowie der GET derselben ID nach Neustart bestätigen den jeweiligen Wechsel.
- Bei verlorener PUT-Antwort übernimmt der Fake die neuen Pins. Die eine ID bleibt trotz sichtbarer Ziel-Pins und gesundem Runtime-Testdouble auch nach Neustart `PENDING`. Wiederholter POST sowie der separat freigegebene Rückweg erzeugen zusammen null weitere PUTs.
- Die lokale Klärung bestätigt die gebundene ID erst nach zwei passenden Stack-Beobachtungen und gültigem Runtime-Nachweis. Der Audit-Eintrag übersteht einen Neustart vor dem HTTP-Abgleich. Falsche IDs, fehlende oder abweichende Journaldaten, alte Pins, falsche Container-Nachweise und fehlerhafte Audit-Schreibvorgänge bleiben gesperrt. Der Operator-Aufruf erzeugt keinen weiteren PUT.
- Fällt der Runtime-Nachweis nach einer Bestätigung weg, liefert der GET wieder `PENDING`. Der persistierte Nachweis wird verworfen. Der freigegebene Rückweg bleibt auch nach Neustart gesperrt. Dieser getrennte Regressionstest zählt einen PUT für den ursprünglichen Wechsel.
