# Vorlage: Jakarta EE 11 + Angular auf WildFly 42

Projektvorlage für den Jakarta-Pilot: Java 21, Gradle Wrapper, Angular, Oracle JDBC Thin
und ein WildFly-42-Image, das auf dem Worker mit Docker gebaut wird.
Den Inhalt dieses Verzeichnisses in den Stamm eines neuen Repositorys kopieren.

| Pfad | Zweck |
|---|---|
| `.kikokon/build-profile` | `jakarta-angular`: KIKokon prüft Freigaben mit `tw-verify-jakarta-angular`. Ältere Repos mit dem früheren Ordner werden weiter erkannt. |
| `.forgejo/workflows/build.yml` | Prüfen, Image bauen, starten, in die Forgejo-Registry pushen, Build-Info ablegen |
| `frontend/` | Angular-App, `npm ci` aus `package-lock.json`, `npm test` läuft einmalig ohne Watch |
| `build.gradle`, `gradlew`, `gradle/wrapper/` | Gradle 9.9.4 mit `distributionSha256Sum`, Tests, `ROOT.war` mit Angular-Build und API |
| `src/main/java/` | REST unter `/api`, `SpaFallbackFilter` für UI-Routen |
| `src/main/wildfly/` | Oracle-Modul und `configure.cli` (JNDI `java:jboss/datasources/AppDS`) |
| `Containerfile` | WildFly 42 (Distribution mit SHA-256) auf Eclipse Temurin 21 / Ubuntu 24.04, Basis per Digest |

## Lokal bauen

Der Oracle-JDBC-Treiber `ojdbc11` wird separat von Maven Central bezogen. Vor dem Download die
[Oracle Free Use Terms and Conditions](https://www.oracle.com/downloads/licenses/oracle-free-license.html)
prüfen. `./gradlew containerContext` lädt die in `build.gradle` festgelegte Version
([Maven Central](https://central.sonatype.com/artifact/com.oracle.database.jdbc/ojdbc11/23.26.4.0.0))
herunter, prüft die dort hinterlegte SHA-256-Prüfsumme und legt den Treiber im lokalen
Build-Kontext ab. Die JAR-Datei darf nicht in das Repository oder den öffentlichen
Quellcodeexport eingecheckt werden.

```bash
(cd frontend && npm ci && npm test && npm run build)
./gradlew check war             # build/libs/ROOT.war
./gradlew containerContext      # build/container/ für docker build
DOCKER_BUILDKIT=1 docker build -f Containerfile -t jakarta-pilot .
```

Im Dev-Modus leitet `npm start` `/api` an `http://localhost:8080` weiter.

## Gleiche Origin und SPA-Fallback

Die Angular-Dateien liegen im WAR-Stamm, die API unter `/api`. Das WAR läuft als Context `/`.
`SpaFallbackFilter` liefert für GET- und HEAD-Anfragen ohne Dateiendung `index.html`,
zum Beispiel für `/aufgaben/42`. Pfade unter `/api`, vorhandene Dateien und fehlende Assets
wie `/fehlt.js` laufen unverändert weiter. API-Fehler wie 404 oder 503 behalten ihren Status.

## Datenbank (Stage-Konfiguration)

Das Image enthält Treiber und Datasource, aber keine Zugangsdaten. WildFly liest beim Start:

| Variable | Beispiel |
|---|---|
| `APP_DB_URL` | `jdbc:oracle:thin:@//oracle-test:1521/FREEPDB1` |
| `APP_DB_USER` | Schema-Benutzer der Anwendung |
| `APP_DB_PASSWORD` | nur als Secret der Stage |

Ohne diese Werte startet das Image trotzdem (`min-pool-size=0`). `/api/health` meldet `UP`.
`/api/health/db` antwortet mit 503, solange die Datenbank nicht erreichbar ist.

## Forgejo Actions

Der Job läuft direkt auf dem Worker-Host. Der Benutzer `runner` braucht die passende Toolchain
und Zugriff auf Docker mit BuildKit. Bei Pull-Requests läuft nur die
Prüfung. Auf `main` baut der Job zusätzlich das Image für die native Architektur des Workers, startet
es und prüft `/api/health`, eine UI-Route, ein API-404 und ein Datenbank-503. Danach pusht er
`<registry>/<owner>/<repo>:<commit>` und zieht das Image per Digest erneut. Das Artefakt
`build-info` (`build-info.json`) enthält Commit, Plattform aus `docker image inspect`, Image und
Digest aus `docker push`. Das Image-Label `org.opencontainers.image.revision` enthält den Commit.

Die Stage startet das Image per Digest:
`docker run -d -p 8080:8080 --env-file stage.env <registry>/<owner>/<repo>@sha256:…`

Einstellungen im Ziel-Repository:

- Secrets `REGISTRY_USER` und `REGISTRY_TOKEN`. Das Token braucht Paket-Schreibrecht
  (`write:package`) und steht nirgends sonst.
- Variable `WORKER_RUNNER_LABEL` für das registrierte Host-Label. Standard ist `worker-host`
  mit dem Eintrag `worker-host:host` in der Runner-Konfiguration.
- Variable `REGISTRY_HOST`, Standard `registry.example.org`. Für eine Forgejo-Registry über HTTP
  im LAN muss der Docker-Daemon des Workers den konkreten Host samt Port unter
  `insecure-registries` führen. Die Einstellung `REGISTRY_TLS_VERIFY` entfällt.

## Versionen aktualisieren

- WildFly: Version in URL und Pfad sowie `--checksum=sha256:` im `Containerfile` gemeinsam ändern
  (`sha256sum wildfly-<version>.tar.gz`, gegen die `.sha1` des GitHub-Release abgleichen).
- Basis-Image: Tag und `@sha256`-Digest der Multi-Arch-Liste gemeinsam ändern, Digest per
  `skopeo inspect --format '{{.Digest}}' docker://docker.io/library/eclipse-temurin:21-jre-noble`.
- Keine Basis auf UBI 10 / RHEL 10 (dazu gehört `quay.io/wildfly/wildfly` ab 42.0.1): Diese Images
  setzen x86-64-v3 voraus und brechen auf Worker-Hosts mit x86-64-v2-CPU (Beispiel Heimaufbau: Core i5-750) mit
  `Fatal glibc error: CPU does not support x86-64-v3` ab. Jede Basis muss auf x86-64-v2 und arm64 laufen.
- Gradle: `./gradlew wrapper --gradle-version <v> --gradle-distribution-sha256-sum <sha>`.
- Oracle JDBC: `ojdbcVersion` und `ojdbcSha256` in `build.gradle` gemeinsam ändern.
