# KIKokon reagiert nicht – was tun

Für den Betrieb. Vorwissen über KIKokon ist nicht nötig, ein Zugang zur Konsole des Docker-Rechners oder zu Portainer schon.
Einrichtung und Einstellungen: [deploy/waechter](https://github.com/kikokon/kikokon/blob/main/deploy/waechter/README.md).

## Zuerst prüfen

Auf dem Docker-Rechner:

```bash
set -a; . /etc/kikokon/doctor.env; set +a
kikokon doctor check
```

Nur Portainer verfügbar: Container `kikokon-waechter` → Konsole → `/bin/sh` → `kikokon doctor check`. Dort wird nur geprüft, neu
gestartet wird mit den Knöpfen in Portainer.

Jede Zeile nennt den Zustand und darunter den nächsten Schritt mit einem Abschnitt aus diesem Dokument. **Von oben nach unten
abarbeiten:** Läuft ein Container nicht, sind Fehler weiter unten oft nur die Folge. Danach erneut prüfen.

`NICHT PRÜFBAR` ist kein Fehler: Etwas ist nicht eingerichtet, oder ein Punkt davor muss zuerst in Ordnung sein.

| Was fällt auf | Abschnitt |
|---|---|
| Seite lädt gar nicht | [Oberfläche](#oberflaeche), [Container](#container) |
| Seite lädt, zeigt aber Fehler oder keine Daten | [Backend](#backend), [Datenbank](#datenbank) |
| Nach einem Update geht nichts mehr | [Container](#container), [Zurückrollen](#zurueckrollen) |
| Speichern schlägt fehl | [Speicherplatz](#speicherplatz) |
| Kein Admin kann sich anmelden | [Admin-Zugang](#admin-zugang) |

<a id="bericht"></a>
## Hilfe holen, auch von einer KI

```bash
kikokon doctor bericht > bericht.md
```

Die Datei enthält das Ergebnis der Prüfung, Versionen, die letzten Logzeilen der betroffenen Container, die passenden Abschnitte
aus diesem Dokument und eine fertige Frage. Sie lässt sich so an die Entwicklung oder an eine KI geben, die in der eigenen
Organisation erlaubt ist. Das Programm verschickt nichts.

Nur Portainer verfügbar: in der Konsole von `kikokon-waechter` `kikokon doctor bericht` eingeben und den Text kopieren. Logs fehlen
dort, sie stehen in Portainer beim jeweiligen Container.

1. **Vorher durchlesen.** Passwörter, Tokens und Adressen werden geschwärzt, aber nicht mit letzter Sicherheit. Namen von Personen
   und Inhalte aus KIKokon erkennt das Programm nicht.
2. Vorschläge einer KI vor dem Ausführen mit diesem Dokument vergleichen. Vor Eingriffen in die Daten [sichern](#sichern).

<a id="docker"></a>
## Docker nicht erreichbar

1. `docker ps` ausführen. „Permission denied“: Der Benutzer ist nicht in der Gruppe `docker`, den Befehl mit `sudo` wiederholen.
2. Antwortet Docker nicht: `systemctl status docker`, dann `sudo systemctl restart docker`. Das startet alle Container neu.
3. Startet Docker nicht: `journalctl -u docker -n 50`. Häufige Ursache ist eine volle Platte, siehe [Speicherplatz](#speicherplatz).

Im Wächter: Läuft der Container `kikokon-docker-proxy`, und stimmt `DOCKER_GID`?

<a id="container"></a>
## Ein Container läuft nicht

1. Ursache ansehen: `docker logs --tail 50 kikokon-backend` (Name anpassen).
2. Starten: `kikokon doctor start backend`. Läuft er, reagiert aber nicht: `kikokon doctor restart backend`.
3. **Startet immer wieder neu:** Ein weiterer Neustart hilft nicht. Die Ursache steht am Ende der Logs:
   - `Django-Migration fehlgeschlagen`: [Migrationen](#migrationen)
   - `ImproperlyConfigured`: Eine Einstellung fehlt oder ist falsch, die Meldung nennt sie.
   - `No space left on device`: [Speicherplatz](#speicherplatz)
   - trat direkt nach einem Update auf: [Zurückrollen](#zurueckrollen)
4. **Container fehlt ganz:** Stack neu ausrollen, mit `docker compose … up -d` wie bei der Installation oder in Portainer.

Ein Neustart des Backends unterbricht laufende KI-Läufe.

<a id="backend"></a>
## Backend antwortet nicht

1. Steht der Container im Zustand „läuft nicht“, zuerst [dort](#container) weitermachen.
2. Nach einem Start bis zu zwei Minuten warten, Migrationen laufen vorher.
3. „Zeitlimit erreicht“: Das Backend hängt. `kikokon doctor restart backend`.
4. „HTTP 500“ oder „meldet nicht ok“: Logs ansehen, danach [Datenbank](#datenbank).
5. „keine Verbindung“ bei laufendem Container: Stimmt der Port in `KIKOKON_HEALTH_URL`?

Bei einer Meldung zum **Worker** die Erreichbarkeit des Worker-Rechners und den Dienst des Worker-Agenten prüfen.
Sollen vorübergehend keine neuen Läufe auf dem Worker starten, siehe [Worker-Starts sperren](#worker).
Bei **hängenden Läufen** die betroffenen Aufgaben und ihre letzten Aktivitäten in KIKokon prüfen. Vor einem Eingriff
klären, ob der Worker noch arbeitet.

<a id="oberflaeche"></a>
## Oberfläche antwortet nicht

1. `kikokon doctor restart frontend`.
2. „HTTP 502“ oder „HTTP 504“: Die Oberfläche läuft, erreicht aber das Backend nicht, siehe [Backend](#backend).
3. Meldet `check` alles in Ordnung, im Browser lädt trotzdem nichts: Das Problem liegt davor, also bei Reverse-Proxy, DNS oder
   Netzwerk.

<a id="datenbank"></a>
## Datenbank antwortet nicht

1. **Mit eigener PostgreSQL:** Läuft `kikokon-postgres`? Sonst `kikokon doctor start postgres`, danach
   `kikokon doctor restart backend`. Logs: `docker logs --tail 50 kikokon-postgres`.
2. **PostgreSQL auf einem anderen Server:** Erreichbarkeit dort prüfen, `DATABASE_URL` vergleichen.
3. **SQLite:** Fast immer ist die Platte voll oder die Datei beschädigt. Zuerst [Speicherplatz](#speicherplatz), dann
   [Sicherung zurückspielen](#zurueckspielen).

<a id="db-integritaet"></a>
## Datenbankintegrität prüfen

`kikokon doctor db check` prüft SQLite mit `PRAGMA integrity_check`. Bei PostgreSQL liest Django alle
Anwendungstabellen. Die Prüfung kann bei großen Datenbanken länger dauern.

- **Fehler:** Schreibzugriffe stoppen und die letzte intakte Sicherung prüfen. Vor dem Zurückspielen den
  aktuellen Stand sichern. Siehe [Sicherung zurückspielen](#zurueckspielen).
- **Nicht prüfbar:** Datenbank, Zugriffsrechte und Python im Backend prüfen. Bei einem Zeitlimit
  `KIKOKON_PYTHON_TIMEOUT_SECONDS` erhöhen. Sperrt der Wächter-Proxy die Ausführung im Backend,
  den Befehl auf dem Docker-Rechner ausführen.

<a id="migrationen"></a>
## Migrationen offen oder fehlgeschlagen

Migrationen laufen beim Start des Backends automatisch.

1. Sichern: `kikokon doctor backup`.
2. `kikokon doctor restart backend`, danach `kikokon doctor check`.
3. Scheitert die Migration, stellt das Backend bei SQLite den Stand davor selbst wieder her; bei PostgreSQL wird sie
   zurückgerollt. Dann die vorige Version starten, siehe [Zurückrollen](#zurueckrollen), und den Fehler melden.

Bei **verwaisten Migrationssperren** zuerst den zugehörigen Auftrag und die Backend-Logs prüfen. Vor einer Freigabe
sicherstellen, dass die Migration beendet ist.

<a id="python-startet-nicht"></a>
## Python-Umgebung startet nicht

`kikokon doctor check` konnte die Datenbank nicht prüfen, weil das Backend-Programm nicht anläuft.

1. Läuft der Container nicht, zuerst [dort](#container) weitermachen.
2. `docker logs --tail 50 kikokon-backend` ansehen.
3. Auf langsamen Rechnern kann das Zeitlimit zu knapp sein: `KIKOKON_PYTHON_TIMEOUT_SECONDS` erhöhen.
4. Trat es nach einem Update auf: [Zurückrollen](#zurueckrollen).

## Läufe, Sperren und Automatik

Die folgenden drei Befehle auf dem Docker-Rechner ausführen. Sie benötigen ein laufendes Backend und
`KIKOKON_DOCTOR_LOG`. Im Wächter sind sie gesperrt. Bei Startfehlern siehe [Python-Umgebung](#python-startet-nicht).

<a id="runs"></a>
## Hängende Läufe prüfen und beenden

1. `kikokon doctor runs` listet hängende KI- und Automatikläufe mit `id`, `kind` und `status` auf.
   Vor dem Eingriff prüfen, ob der Worker noch arbeitet.
2. `ID` durch die angezeigte UUID ersetzen. Mit `kikokon doctor runs --abort ID --dry-run` den Abbruch
   auf `CANCELLED` prüfen. Für eine manuelle Prüfung stattdessen `kikokon doctor runs --reset ID --dry-run`
   verwenden. Das setzt KI-Läufe auf `WARNING` und Automatikläufe auf `HALTED`.
3. Den gewählten Befehl ohne `--dry-run` wiederholen, Lauf und Zielzustand prüfen und mit `ja` bestätigen.
   `--yes` überspringt die Rückfrage. Danach erneut `kikokon doctor runs` aufrufen.

<a id="locks"></a>
## Sperren prüfen und lösen

1. `kikokon doctor locks` zeigt Art (`kind`), ID, Alter in Sekunden und den Zustand der Sperren.
   Bei `read_only: true` zeigt `held`, ob die Betriebssystem-Sperre gehalten wird. Diese Sperren lassen
   sich hier nur ansehen.
2. Bei `orphaned: true` zuerst prüfen, ob der zugehörige Vorgang beendet ist. Für `ART:ID` die Werte
   aus `kind` und `id` einsetzen. `kikokon doctor locks --release ART:ID --dry-run` zeigt die geplante Freigabe.
3. Den Befehl ohne `--dry-run` wiederholen und mit `ja` bestätigen. Mit `kikokon doctor locks` nachprüfen.

Aktive Sperren erfordern zusätzlich `--force` und eine Bestätigung. Das kann den laufenden Vorgang abbrechen.
Beim Lösen einer Laufreservierung wird der zugehörige Lauf abgebrochen.

<a id="automation"></a>
## Neue Automatikläufe pausieren und wieder freigeben

1. `kikokon doctor automation status` zeigt die globale Startsperre an. `paused: true` bedeutet: KIKokon ist in
   Wartung. Neue Läufe, Prüfungen und Merges beginnen nicht. Aufträge warten, laufende Läufe arbeiten zu Ende.
   Es ist dieselbe Sperre wie der Schalter „Wartung“ in der Oberfläche, der auch zeigt, worauf noch gewartet wird.
   Nach einem Rückweg auf eine Version vor Einführung der Wartung hält die Sperre nur neue Automatikläufe an.
2. Mit `kikokon doctor automation pause --dry-run` den Zielzustand prüfen. `kikokon doctor automation pause`
   setzt die Sperre sofort ohne Rückfrage.
3. Nach der Störung mit `kikokon doctor automation resume --dry-run` die Freigabe prüfen und mit
   `kikokon doctor automation resume` ausführen. Projekt- und Thread-Pausen bleiben wirksam.
   Nach jeder Änderung mit `kikokon doctor automation status` nachprüfen.

<a id="worker"></a>
## Worker-Starts sperren und wieder freigeben

In der Konsole des Backend-Containers (`kikokon-backend`) ausführen, zum Beispiel über Portainer oder
`docker exec kikokon-backend …`.

1. Status prüfen: `python manage.py doctor_worker status`. Die Ausgabe nennt `configured` und `disconnected`; ist kein
   Worker eingerichtet, meldet der Befehl `configured: false` und `kein Worker konfiguriert`.
2. Mit `python manage.py doctor_worker disconnect --dry-run` den Zielzustand (`target: true`) prüfen.
   `python manage.py doctor_worker disconnect` sperrt neue Worker-Starts sofort ohne Rückfrage. Bereits laufende
   Aufträge lassen sich weiter abfragen, und eine gesetzte Automatik-Pause bleibt unverändert.
3. Nach der Störung mit `python manage.py doctor_worker reconnect --dry-run` prüfen, mit
   `python manage.py doctor_worker reconnect` wieder freigeben und mit `python manage.py doctor_worker status`
   nachprüfen.

<a id="admin-zugang"></a>
## Kein Admin kann sich anmelden

- **Wann er hilft:** Alle Admin-Konten sind gesperrt, oder das Passwort des einzigen Admins fehlt bei einem gesperrten
  Konto.
- **Wo:** In der Konsole des Backend-Containers (`kikokon-backend`), zum Beispiel über Portainer oder
  `docker exec -it kikokon-backend /bin/sh` (bzw. direkt `docker exec -it kikokon-backend python manage.py doctor_admin …`).
  Für ein neues Passwort ist ein echtes Terminal nötig; sonst bricht der Befehl mit „Keine verdeckte Eingabe möglich.“ ab.
- **Reihenfolge:**
  1. Zuerst Anzahl der gesperrten Admin-Konten anzeigen: `python manage.py doctor_admin` (Ausgabe: `{"locked_admins": N}`).
  2. Entsperrung im Trockenlauf prüfen: `python manage.py doctor_admin --unlock BENUTZERNAME --dry-run` (Ausgabe bei
     eindeutigem gesperrtem Admin-Konto: `{"dry_run": true, "message": "Entsperrung geplant"}`, sonst
     `Kein eindeutiges gesperrtes Admin-Konto gefunden.`).
  3. **Zuerst entscheiden, ob ein neues Passwort nötig ist**, denn nach dem Entsperren lässt es sich mit diesem Befehl
     nicht mehr setzen. Danach genau eine der beiden Möglichkeiten ohne `--dry-run` ausführen:
     - **Passwort bekannt:** `python manage.py doctor_admin --unlock BENUTZERNAME`
     - **Passwort fehlt:** gleich `python manage.py doctor_admin --unlock BENUTZERNAME --set-password` (neues Passwort
       niemals als Argument übergeben; unbekannte Argumente werden abgewiesen). Das Passwort wird zweimal verdeckt
       abgefragt (`Neues Passwort:` und `Passwort wiederholen:`) und braucht mindestens 8 Zeichen.

     In beiden Fällen die Rückfrage `Admin-Konto entsperren? (ja)` mit `ja` bestätigen. Jede andere Eingabe bricht mit
     Exit-Code `4` ab, ohne etwas zu ändern. Bei Erfolg erscheint `{"dry_run": false, "message": "Konto entsperrt"}`.
- **Was er nicht tut:** Keine normalen Konten entsperren, keine Konten anlegen, keine Rollen ändern und das Passwort
  eines nicht gesperrten Kontos nicht zurücksetzen. Der Schreibschutz bleibt an.
- **Danach:** Mit dem entsperrten Konto anmelden, Passwort und weitere Admin-Konten prüfen.

<a id="sichern"></a>
## Sichern

Vor jedem größeren Eingriff: `kikokon doctor backup`. Die Datei enthält alle Daten und gehört an einen geschützten Ort. Das
Programm löscht alte Sicherungen nicht.

Gehört ein mitgeliefertes Forgejo (`kikokon-forgejo`) dazu, sichert der Befehl danach auch dessen Repos und Datenbank als
`forgejo-DATUM.tar`, mit PostgreSQL zusätzlich `forgejo-DATUM.dump`. Forgejo steht dabei kurz still. Die Dateien enthalten auch
Schlüssel und Zugangsdaten von Forgejo. Scheitert nur dieser Teil, meldet der Befehl das und die Sicherung von KIKokon gilt
trotzdem. Zurückspielen: [Forgejo](#forgejo-zurueckspielen).

**Mittendrin abgebrochen** (z. B. Strg+C oder SSH-Verbindung weg): Forgejo startet von selbst wieder, die halbe Sicherung wird
gelöscht. Nur nach einem harten Abbruch (`kill -9`, Stromausfall) steht es still. Dann mit `docker start kikokon-forgejo` starten
und übrig gebliebene Dateien `forgejo-….teil` löschen. Auch sie enthalten Zugangsdaten.

**Backend läuft nicht (SQLite):** Der Befehl funktioniert dann nicht. Stattdessen den Container ganz stoppen und kopieren:

```bash
docker stop kikokon-backend
docker cp kikokon-backend:/app/data ./kikokon-data-$(date +%F)
```

**Nur Portainer verfügbar:** In der Konsole von `kikokon-backend` (SQLite) eine Kopie im Daten-Volume anlegen. Sie liegt auf
derselben Platte und ersetzt keine Sicherung an einem anderen Ort:

```bash
python -c "import sqlite3; sqlite3.connect('/app/data/db.sqlite3').backup(sqlite3.connect('/app/data/backups/manuell.sqlite3'))"
```

Bei PostgreSQL in der Konsole von `kikokon-postgres`; die Datei geht verloren, wenn der Container neu angelegt wird:

```bash
pg_dump -U kikokon -d kikokon --format=custom -f /tmp/kikokon.dump
```

<a id="zurueckspielen"></a>
## Sicherung zurückspielen

**Alles, was seit der Sicherung geändert wurde, geht verloren.**

```bash
kikokon doctor restore kikokon-DATUM.sqlite3      # PostgreSQL: kikokon-DATUM.dump
```

Der Name meint eine Datei in `KIKOKON_BACKUP_DIR`, ein Pfad geht auch. Der Befehl prüft die Datei, fragt nach, stoppt das Backend
und sichert den jetzigen Stand als `…-vor-restore…`. Danach ersetzt er die Datenbank und startet das Backend. Läuft KIKokon damit
nicht, spielt er den vorigen Stand wieder ein. Er funktioniert auch, wenn das Backend nicht startet. `config.yaml` gehört nicht zur
Sicherung und bleibt unverändert.

**Mittendrin abgebrochen** (z. B. SSH-Verbindung weg): Das Backend steht dann still. Den Befehl mit der `…-vor-restore…`-Datei
wiederholen; gibt es noch keine, reicht `kikokon doctor start backend`. Meldet er „Rückweg gescheitert“, ebenso vorgehen, sobald die
Ursache behoben ist, z. B. eine volle Platte.

**Ohne `kikokon doctor`:** Vorher den jetzigen Stand [sichern](#sichern), auch wenn er beschädigt ist.

SQLite:

```bash
docker stop kikokon-backend
docker run --rm --volumes-from kikokon-backend busybox:1.38.0-musl sh -c 'rm -f /app/data/db.sqlite3-*'
docker cp kikokon-DATUM.sqlite3 kikokon-backend:/app/data/db.sqlite3
docker start kikokon-backend
```

Der zweite Befehl entfernt Hilfsdateien eines abgebrochenen Schreibvorgangs. Blieben sie liegen, würde SQLite sie auf die
zurückgespielte Datenbank anwenden und sie beschädigen.

PostgreSQL:

```bash
docker stop kikokon-backend
docker exec kikokon-postgres psql -U kikokon -d kikokon -c "DROP SCHEMA public CASCADE" \
  -c "CREATE SCHEMA public AUTHORIZATION pg_database_owner" -c "GRANT USAGE ON SCHEMA public TO PUBLIC"
docker exec -i kikokon-postgres pg_restore -U kikokon -d kikokon --no-owner < kikokon-DATUM.dump
docker start kikokon-backend
```

Der zweite Befehl leert die Datenbank. Sonst blieben Tabellen stehen, die erst nach der Sicherung dazukamen, und die nächste
Migration würde daran scheitern.

Bei SQLite liegen zusätzlich die letzten sieben Kopien von vor jedem Start im Container unter `/app/data/backups/`.

<a id="forgejo-zurueckspielen"></a>
### Mitgeliefertes Forgejo zurückspielen

`kikokon doctor restore` spielt nur KIKokon zurück. Forgejo geht von Hand. **Repos und Datenbank immer aus derselben Sicherung
nehmen (gleiches Datum im Namen). Alles, was seitdem dazukam, geht verloren.** Vorher den jetzigen Stand mit
`kikokon doctor backup` sichern.

Zuerst in den Ordner `KIKOKON_BACKUP_DIR` wechseln und prüfen, ob die Datei lesbar ist. Meldet der Befehl einen Fehler, nicht
weitermachen. Wurde mit `sudo` gesichert, alle Schritte in einer Root-Konsole ausführen (`sudo -i`):

```bash
tar -tf forgejo-DATUM.tar > /dev/null && echo lesbar
```

Dann zurückspielen:

```bash
docker stop kikokon-forgejo
docker run --rm --volumes-from kikokon-forgejo busybox:1.38.0-musl find /var/lib/gitea -mindepth 1 -delete
docker cp - kikokon-forgejo:/var/lib < forgejo-DATUM.tar
```

Der zweite Befehl leert das Daten-Volume von Forgejo. Nur mit PostgreSQL danach auch die Datenbank ersetzen.
Heißen Datenbank oder Benutzer in der Stack-Umgebung anders (`FORGEJO_DB_NAME`, `FORGEJO_DB_USER`), `forgejo` entsprechend
ersetzen:

```bash
docker exec kikokon-postgres psql -U kikokon -d kikokon -v ON_ERROR_STOP=1 -c "DROP DATABASE IF EXISTS forgejo" \
  -c "CREATE DATABASE forgejo OWNER forgejo ENCODING 'UTF8' TEMPLATE template0" -c "REVOKE ALL ON DATABASE forgejo FROM PUBLIC"
docker exec -i kikokon-postgres pg_restore -U kikokon -d forgejo --exit-on-error < forgejo-DATUM.dump
```

Zum Schluss `docker start kikokon-forgejo`, anmelden und ein Repo öffnen.

**Datenbank von Forgejo auf einem anderen Server:** Der Befehl sichert Forgejo dann nicht. Von Hand: Forgejo stoppen, die Datenbank
dort sichern, `docker cp kikokon-forgejo:/var/lib/gitea - > forgejo-DATUM.tar`, Forgejo wieder starten.

<a id="forgejo-version"></a>
### Mitgeliefertes Forgejo auf eine neue Hauptversion bringen

KIKokon aktualisiert Forgejo nie von selbst. `FORGEJO_IMAGE_TAG` nennt die Hauptversion. Wie lange sie noch Korrekturen bekommt,
steht im [Versionsplan von Forgejo](https://forgejo.org/docs/latest/admin/release-schedule/). Spätestens zum Ende der
Unterstützung wechseln.

1. Die Hinweise zur neuen Version lesen, besonders zu Änderungen, die Handarbeit verlangen.
2. `kikokon doctor backup` ausführen und prüfen, ob `forgejo-DATUM.tar` entstanden ist, mit PostgreSQL auch `forgejo-DATUM.dump`.
   Ohne diese Dateien gibt es keinen Weg zurück. Liegt die Datenbank auf einem anderen Server, entsteht keine davon: Dann
   Datenbank und Dateien von Hand sichern, wie im Absatz direkt über diesem Abschnitt beschrieben, und beides auch so
   zurückspielen.
3. In der Stack-Umgebung `FORGEJO_IMAGE_TAG` auf die neue Hauptversion setzen.
4. Neu ausrollen, im Klon von KIKokon (`KIKOKON_COMPOSE` wie in der Installationsanleitung):

   ```bash
   $KIKOKON_COMPOSE pull forgejo
   $KIKOKON_COMPOSE up -d forgejo
   ```

5. Prüfen: `docker exec kikokon-forgejo forgejo --version` nennt die neue Version, `docker ps` zeigt nach etwa einer Minute
   `healthy`. Anmelden, ein Repo öffnen und in KIKokon einen Pull-Request ansehen.

**Zurück auf die ältere Hauptversion geht nur über die Sicherung aus Schritt 2.** Die ältere Version startet mit den schon
umgestellten Daten nicht. Alles seit der Sicherung geht verloren. Den alten Wert in `FORGEJO_IMAGE_TAG` eintragen, den
Container damit anlegen, ohne ihn zu starten, und dann [Forgejo zurückspielen](#forgejo-zurueckspielen):

```bash
$KIKOKON_COMPOSE up --no-start forgejo
```

<a id="zurueckrollen"></a>
## Zurückrollen auf die vorige Version

1. Auf dem Docker-Rechner `kikokon doctor rollback` ausführen. Die Prüfung zeigt den aktuellen und den vorigen
   abweichenden Stand der eigenen Prod-Stage. Auch ein früherer Rücksprung kann der aktuelle Stand sein.
   `UNVERIFIED` (bei Watchtower üblich) und `PENDING` sind unbestätigt. Bei einem ausstehenden Deployment
   zuerst dessen Ergebnis klären.
2. Ohne Datenbank den eingestellten `KIKOKON_IMAGE_TAG` (Standard `latest`) und den laufenden `CI_COMMIT_SHA`
   mit den Betriebsaufzeichnungen abgleichen. Der Tag steht in den Umgebungsvariablen des Stacks, die Container
   kennen ihn nicht. `kikokon doctor rollback --tag 1.2.3` zeigt den angegebenen Tag als unbelegten Kandidaten.
   Den Vorgänger für beide Images belegen. Bei unbekanntem Ziel anhalten.
3. [Sichern](#sichern). Die Verträglichkeit des alten Codes mit dem aktuellen Schema prüfen. Bei einer
   Migrationswarnung jede markierte Datei prüfen und die Warnung ausdrücklich bestätigen. Bei Zweifeln
   einen Hotfix erwägen. Eine [Wiederherstellung](#zurueckspielen) erfordert eine eigene Entscheidung.
4. Zurückrollen: über Weg A, wenn sich KIKokon noch bedienen lässt, sonst über Weg B.
5. `kikokon doctor check` ausführen und den laufenden Stand beider Dienste mit dem freigegebenen Ziel vergleichen.

**Weg A: KIKokon ist erreichbar.** Die PO-Freigabe für das Zielrelease im Releaseplan einholen. Die Ausführung
erfolgt über `ProjectRelease`.

- **Watchtower** – Die Vorprüfung prüft beide Images in der Registry und die Migrationen. Im Releaseplan
  das frühere Release wählen und den Rücksprung freigeben. Watchtower zieht die Images nach der Promotion.
- **Digest-Deployment** – Die bestätigten Pins für Backend und Frontend mit dem laufenden Stack abgleichen.
  Beide Ziel-Digests in der Registry prüfen. Das vollständige Paar über den freigegebenen Prod-Weg ausrollen.

**Weg B: KIKokon ist nicht erreichbar (Notweg).** Nur mit Freigabe der Person, die für das Release verantwortlich ist.

1. In den Umgebungsvariablen des Stacks `KIKOKON_IMAGE_TAG` auf den belegten vorigen Stand setzen: eine
   veröffentlichte Version ohne `v` (z. B. `1.2.3`), bei eigenen Builds den vollständigen Commit. Der Tag gilt
   für Backend und Frontend gemeinsam. **Ohne festen Tag holt die automatische Aktualisierung die fehlerhafte
   Version sofort wieder.**
2. Den Stack neu ausrollen, in Portainer oder mit `docker compose … up -d` wie bei der Installation.
3. Startet die vorige Version nicht, weil die Datenbank schon umgebaut ist: die Sicherung von vor dem Update
   [zurückspielen](#zurueckspielen). Alles, was danach gespeichert wurde, geht dabei verloren.
4. Den Rücksprung mit Tag, Zeitpunkt und Grund festhalten, KIKokon vermerkt ihn nicht selbst.
5. Sobald eine korrigierte Version bereitsteht, `KIKOKON_IMAGE_TAG` auf den früheren Wert (meist `latest`)
   zurückstellen und den Stack neu ausrollen. Sonst kommen spätere Updates nicht an.

Nennt der Stack statt eines Tags feste Digests, im Notweg beide Images zusammen auf das letzte bestätigte
Digest-Paar setzen.

<a id="speicherplatz"></a>
## Speicherplatz knapp

1. Belegung ansehen: `df -h` und `docker system df`.
2. [Alte Images aufräumen](#alte-images-aufraeumen).
3. Alte Dateien in `KIKOKON_BACKUP_DIR` an einen anderen Ort verschieben.
4. Danach `kikokon doctor check`; ist das Backend wegen der vollen Platte stehen geblieben, `kikokon doctor start backend`.

Bei voller Platte warnt `kikokon doctor`, dass es nicht protokollieren kann, führt Reparaturen aber trotzdem aus.

<a id="alte-images-aufraeumen"></a>
## Alte Images aufräumen

```bash
docker image prune
```

Das entfernt nur Images ohne Namen, die kein Container benutzt. **Nicht** `docker system prune --volumes` oder
`docker volume prune` verwenden: Das kann die Datenbank löschen.

Die Plattenwarnung des Wächters gilt für die Platte mit dem Protokoll. Für den ganzen Docker-Speicher gilt sie nur, wenn beides
auf derselben Platte liegt.

<a id="protokoll-archivieren"></a>
## Protokoll archivieren

Jeder Aufruf auf dem Docker-Rechner steht als eine Zeile in `KIKOKON_DOCTOR_LOG`. Lesen:

```bash
tail -n 20 /var/log/kikokon/doctor.jsonl
jq -r 'select(.result != "ok") | [.ts, .command, .message] | @tsv' /var/log/kikokon/doctor.jsonl
```

Verschieben, wenn gerade kein `kikokon doctor` läuft; der nächste Aufruf legt die Datei neu an:

```bash
mv /var/log/kikokon/doctor.jsonl /var/log/kikokon/doctor-$(date +%F).jsonl
gzip /var/log/kikokon/doctor-$(date +%F).jsonl
kikokon doctor check
```

<a id="programm-aktualisieren"></a>
## Programm kikokon ist veraltet

Der Hinweis `programm` in `kikokon doctor check` ist keine Störung. Das Programm auf dem Docker-Rechner weicht von dem im
Wächter-Container ab, der meist automatisch aktualisiert wird. Bei einer laufenden Störung zuerst diese beheben.

```bash
sudo sh -c 'set -a; . /etc/kikokon/doctor.env; kikokon doctor update --dry-run'   # nur anzeigen
sudo sh -c 'set -a; . /etc/kikokon/doctor.env; kikokon doctor update'
```

Ist das Programm im Wächter das ältere, zuerst den Wächter aktualisieren. Startet das neue Programm auf dem Rechner nicht, bleibt
das alte. Ist Docker über das Netz angebunden, lehnt `update` ab und nennt den Weg von Hand. Läuft
Docker oder Podman ohne root, `update` ohne `sudo` als dessen Benutzer aufrufen, mit dem Programm in seinem eigenen Ordner
(`~/.local/bin/kikokon`). Zurück zum bisherigen Programm:

```bash
sudo mv -f /usr/local/bin/kikokon.alt /usr/local/bin/kikokon
```

„Nicht vergleichbar“: Der Wächter-Container fehlt, steht oder heißt anders (`KIKOKON_WAECHTER_CONTAINER`), oder der Zugriff auf
Docker fehlt oder dauert zu lange (`KIKOKON_TIMEOUT_SECONDS`). Ohne Wächter kann der Hinweis stehen bleiben.

<a id="installer"></a>
## Installer hart abgebrochen

Nach Strg+C räumt `deploy/install.sh` selbst auf. Nach `kill -9` oder einem Stromausfall können Reste bleiben, und der nächste
Aufruf meldet einen anderen Aufruf oder eine bestehende Installation.

- **`kikokon.env` (neben dem Klon) ist schon da:** nichts löschen, das Skript erneut starten. Es setzt die Installation fort.
- **`kikokon.env` fehlt und KIKokon lief auf diesem Rechner noch nie:** diese Reste löschen und neu beginnen. Die Volumes nur
  löschen, wenn sie von diesem Versuch stammen, sonst sind Daten verloren.

```bash
ls -ld kikokon.env.*                 # im Ordner der Env-Datei
rmdir kikokon.env.sperre
rm kikokon.env.XXXXXX                # Name aus der Liste. Die Datei enthält Geheimnisse
docker rm -f kikokon-forgejo kikokon-postgres
docker volume rm kikokon_forgejo kikokon_pgdata
```

Bei einer vorhandenen Datenbank vor dem nächsten Versuch auch die Datenbank für Forgejo leeren.

<a id="konfiguration"></a>
## „Nicht konfiguriert“

Die genannte Variable ist nicht gesetzt. Auf dem Docker-Rechner zuerst `/etc/kikokon/doctor.env` laden (siehe oben), sonst die
[Einstellungen](https://github.com/kikokon/kikokon/blob/main/deploy/waechter/README.md#einstellungen) ergänzen.

Bei `secrets_key` den Schlüssel im Backend prüfen. Im Profil `organisation` muss die Datei aus
`KIKOKON_SECRETS_KEY_FILE` lesbar sein. Den vorhandenen Schlüssel verwenden, damit verschlüsselte Einstellungen
weiter lesbar bleiben. `check` zeigt nur an, ob ein Schlüssel vorhanden ist.

Bei `git_server` nennt die Meldung die Variable, die im Backend fehlt oder falsch ist. `GIT_SERVER` ist leer oder `forgejo`.
KIKokon läuft trotzdem weiter, nur Funktionen mit dem Git-Server sind gesperrt, zum Beispiel Freigeben, Abgleich, Merge und
das Verbinden von Repos. Nach der Korrektur das Backend neu starten.

Bei „Worker-Token passt nicht“ oder „Token passt nicht: 1“ läuft der Worker, lehnt KIKokon aber ab. In den Einstellungen unter Worker-Verwaltung das
Token eintragen, das am Worker hinterlegt ist.

<a id="alarme"></a>
## Alarme

| Alarm | Bedeutung | Abschnitt |
|---|---|---|
| `KIKokonBackendAntwortetNicht` | seit 2 Minuten keine gültige Antwort | [Backend](#backend) |
| `KIKokonDatenbankAntwortetNicht` | seit 2 Minuten meldet die Bereitschaft einen Datenbankausfall | [Datenbank](#datenbank) |
| `KIKokonOberflaecheAntwortetNicht` | seit 2 Minuten keine Antwort | [Oberfläche](#oberflaeche) |
| `KIKokonContainerLaeuftNicht` | ein erwarteter Container steht seit 2 Minuten | [Container](#container) |
| `KIKokonContainerInstabil` | mindestens 4 Wechsel in 30 Minuten | [Container](#container) |
| `KIKokonProtokollVolumeVoll` | über 85 % belegt | [Speicherplatz](#speicherplatz) |
| `KIKokonWorkerOffline` | der einzige Worker ist seit 15 Minuten offline | [Backend](#backend), [Worker-Starts sperren](#worker) |
| `KIKokonWorkerFehlen` | bei mehreren Workern fehlt seit 15 Minuten mindestens einer; schlafende und absichtlich ausgeschaltete zählen nicht | [Worker und Warteschlange](#worker-warteschlange) |
| `KIKokonKILaufZuLang` | der älteste laufende KI-Lauf dauert länger als 2 Stunden | [Hängende Läufe](#runs) |
| `KIKokonWorkerNichtErreichbar` | der genannte Worker ist seit 10 Minuten durchgehend unerreichbar und hat währenddessen wartende oder offene Jobs | [Worker und Warteschlange](#worker-warteschlange) |
| `KIKokonDauerhafterWorkerAusgefallen` | der genannte Worker läuft laut Einstellung dauerhaft und ist seit 5 Minuten durchgehend unerreichbar, auch ohne Jobs | [Worker und Warteschlange](#worker-warteschlange) |
| `KIKokonWarteschlangeZuLang` | die Zahl aller wartenden Jobs überschreitet den Grenzwert | [Worker und Warteschlange](#worker-warteschlange) |
| `KIKokonWarteschlangeZuAlt` | der älteste wartende Job überschreitet die zulässige Wartezeit | [Worker und Warteschlange](#worker-warteschlange) |
| `KIKokonQuelleFehlt` | der Wächter bekommt von einer eingerichteten Quelle keine Werte | [Alarm bleibt aus](#alarm-bleibt-aus) |
| `KIKokonWaechterFehlt` | der Wächter selbst antwortet nicht | [Alarm bleibt aus](#alarm-bleibt-aus) |

<a id="worker-warteschlange"></a>
## Worker und Warteschlange prüfen

1. In der Übersicht der Automatikläufe die wartenden Jobs und ihre Zuordnung prüfen. Die beiden
   Warteschlangenalarme zählen auch Jobs ohne Worker. Bei solchen Jobs prüfen, ob ein Worker
   für das Projekt freigegeben ist und die benötigte Fähigkeit anbietet.
2. Beim genannten Worker im Dashboard „KI-Läufe“ die offenen Jobs, freien Plätze und Weckversuche
   prüfen. Ein Worker ohne Arbeit darf schlafen. Bei offener Arbeit prüfen, ob der Rechner aufwacht
   und der Worker-Dienst erreichbar ist. Vor einem Eingriff klären, ob der Job noch läuft.
3. Bei `KIKokonDauerhafterWorkerAusgefallen` ist der Ausfall selbst der Fehler. Prüfen, ob der Worker-Dienst
   oder Pod läuft, das Backend ihn im Netz erreicht, seine Adresse freigegeben und sein Token lesbar ist.
   KIKokon weckt solche Worker nicht. Darf der Worker doch schlafen, in der Worker-Verwaltung
   **Läuft dauerhaft** ausschalten. Soll er für eine Weile weg sein, dort **Ausschalten** wählen, dann
   bleibt der Alarm aus.
4. Meldet `kikokon doctor check` „Worker erreichbar: 1 von 2, …, fehlend: 1“ oder kommt `KIKokonWorkerFehlen`, zeigt die
   Worker-Verwaltung in den Einstellungen, welcher Worker nicht antwortet. Die Meldung nennt absichtlich nur Zahlen.
   Schlafende Worker ohne Arbeit und absichtlich ausgeschaltete stehen unter „schlafend oder aus“ und sind keine Störung.
   Wartet ein Lauf und kein passender Worker antwortet, zählen alle passenden als fehlend: Es genügt, einen davon zu starten.
   Ein Worker, der gerade für neue Arbeit aufwacht, kann kurz als fehlend zählen: nach einigen Minuten erneut prüfen.
5. Fehlen die Werte, in Prometheus den Abruf von `/api/v1/metrics` im Job `kikokon-ki` prüfen.
   Für die Warteschlangenalarme zusätzlich die Grenzwerte in `worker.rules.yml` prüfen.

<a id="alarm-bleibt-aus"></a>
## Alarm bleibt aus

Fällt Prometheus oder der Alertmanager selbst aus, kommt kein Alarm. Eine eigene Überwachung dafür gibt es nicht. Kam trotz
Störung nichts an, der Reihe nach prüfen:

1. **Wächter:** Läuft `kikokon-waechter`? `docker logs kikokon-waechter`. Bei der Quelle `docker` zusätzlich `kikokon-docker-proxy`.
2. **Prometheus:** Läuft `kikokon-prometheus`? In der Oberfläche (Port 9090, nur auf dem Docker-Rechner) muss unter „Target health“
   `kikokon-waechter` auf „up“ stehen und unter „Alerts“ der Alarm auf „firing“.
3. **Alertmanager:** Läuft `kikokon-alertmanager`? Steht der Alarm in dessen Oberfläche (Port 9093), kommt aber nicht an, liegt es am
   Empfänger: `docker logs kikokon-alertmanager` nennt den Grund.
4. **Zustellung testen:**

   ```bash
   docker exec kikokon-alertmanager amtool alert add Testalarm severity=warning --alertmanager.url=http://localhost:9093
   ```

   Die Nachricht kommt nach etwa 30 Sekunden.

<a id="dashboard"></a>
## Was das Dashboard zeigt

| Kachel | Bedeutung | Nächster Schritt |
|---|---|---|
| Backend | Antwort der Health-Adresse | `kikokon doctor check`, [Backend](#backend) |
| Oberfläche | Antwort der Oberfläche | `kikokon doctor check`, [Oberfläche](#oberflaeche) |
| Quellen des Wächters | ob der Wächter alle eingerichteten Werte bekommt | [Alarm bleibt aus](#alarm-bleibt-aus) |
| Container | Verlauf je Container; häufige Wechsel sind eine Neustartschleife | `kikokon doctor start`, [Container](#container) |
| Antwortzeit | steigt sie dauerhaft, ist das Backend überlastet | `kikokon doctor restart backend`, wenn es nicht von selbst sinkt |
| Neustarts je Stunde | nur gefüllt, wenn die Abfrage freigegeben ist | [Container](#container) |
| Protokoll-Volume belegt | Platte mit dem Protokoll | [Speicherplatz](#speicherplatz) |
| Rechner: Platte belegt | nur mit node-exporter | [Speicherplatz](#speicherplatz) |
| Rechner: CPU und Speicher | nur mit node-exporter | Dauerhaft voll: andere Programme auf dem Rechner prüfen |

## Wann weitergeben

An die Entwicklung, wenn nach diesen Schritten noch ein Fehler bleibt, eine Migration scheitert oder ein Container nach dem
Zurückrollen weiter abstürzt. Dafür einen [Bericht](#bericht) mitgeben.

Bei gesperrten Konten die Administration einbeziehen. Sind alle Admin-Konten gesperrt, hilft der Notfallweg unter
[Kein Admin kann sich anmelden](#admin-zugang).
