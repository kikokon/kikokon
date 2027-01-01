# Vertrag: kikokon doctor und Wächter

| Datei | Inhalt |
|---|---|
| `check-output.example.json` | Ausgabe von `kikokon doctor check --json` |
| `protokoll.example.jsonl` | Zeilen der Protokolldatei |
| `metrics.md` | Messwerte des Wächters |
| `git-server.json` | feste Texte des Punkts `git_server`, gemeinsam für Backend und doctor |

Die Tests in `tools/kikokon-doctor/` lesen diese Dateien. Unbekannte Felder werden beim Lesen ignoriert, damit die Formate
wachsen können.

## Stufen und Exit-Codes

| Code | Bedeutung |
|---|---|
| 0 | `ok`: alles in Ordnung bzw. Befehl ausgeführt |
| 1 | `warnung`: mindestens eine Warnung, kein Fehler |
| 2 | `fehler`: mindestens ein Fehler bzw. Befehl gescheitert oder abgelehnt |
| 3 | `nicht_pruefbar`: nichts auffällig, aber mindestens ein Punkt ließ sich nicht prüfen |
| 4 | Rückfrage nicht bestätigt, nichts geändert |
| 64 | falscher Aufruf oder falsche Konfiguration |

Es zählt immer die schwerste Stufe: `fehler` vor `warnung` vor `nicht_pruefbar`. Warnung und nicht prüfbar zusammen ergeben 1.

## Prüfpunkte

Der Anker führt in `docs/betrieb/runbook-kikokon-reagiert-nicht.md`.

| ID | Prüft | Anker |
|---|---|---|
| `docker` | Docker-Schnittstelle erreichbar | `docker` |
| `container.<name>` | Zustand, Neustartschleife, eigene Prüfung | `container` |
| `backend` | Health-Adresse antwortet mit `ok` | `backend` |
| `oberflaeche` | Adresse der Oberfläche antwortet | `oberflaeche` |
| `datenbank` | Django erreicht die Datenbank | `datenbank`, `python-startet-nicht` |
| `db_integritaet` | SQLite-Integrität oder Lesbarkeit der PostgreSQL-Anwendungstabellen | `db-integritaet` |
| `migrationen` | keine offenen Migrationen | `migrationen`, `datenbank`, `python-startet-nicht` |
| `secrets_key` | Schlüssel für verschlüsselte Einstellungen vorhanden | `konfiguration` |
| `worker` | Worker-Agent erreichbar, ab zwei Workern die Zahl der fehlenden | `worker-warteschlange`, `backend`, `konfiguration`, `datenbank` |
| `laeufe` | keine hängenden Läufe | `backend`, `datenbank` |
| `sperren` | keine verwaisten Migrationssperren | `migrationen`, `datenbank` |
| `git_server` | Einstellung `GIT_SERVER` ist gültig und vollständig | `konfiguration` |
| `speicherplatz.docker` | Platte mit den Docker-Daten | `speicherplatz` |
| `speicherplatz.protokoll` | Platte mit dem Protokoll | `speicherplatz` |
| `protokoll` | Größe der Protokolldatei | `protokoll-archivieren` |

Fehlt eine Einstellung, ist der Anker `konfiguration`.

`check` fragt die Bereitschaft unter `KIKOKON_HEALTH_URL` mit angehängtem `/ready` ab. So kann auch der
Wächter den Punkt `datenbank` prüfen. Ein bestätigter Ausfall ergibt `fehler`. Eine erfolgreiche Antwort
ergänzt einen fehlenden Befund. Ein älteres Backend ohne diesen Pfad liefert nur die bisherigen Prüfpunkte.

Ab zwei eingerichteten Workern bildet `check` den Punkt `worker` aus den Zahlen unter `/operations`
([Zählweise](metrics.md#zahl-der-worker)), auch im Wächter. Fehlt mindestens einer, ist das eine `warnung`. Ohne
`KIKOKON_HEALTH_URL`, bei einem älteren Backend, ohne Worker und mit genau einem gilt der Befund von `doctor_check_db`, der
nur den ersten Worker prüft.

Lehnt ein Worker das Token von KIKokon ab, steht im JSON von `doctor_check_db` zusätzlich `"worker_token_rejected": true`. Der
Punkt `worker` behält dort einen schon bekannten Text, weil ältere Fassungen des Doctors bei einem unbekannten den ganzen Bericht
verwerfen.

Auf dem Docker-Rechner liefert `python manage.py doctor_check_db --json` die sechs Punkte von `datenbank` bis
`sperren`. Die Exit-Codes 0 bis 3 beschreiben den Befund. Kennt ein älteres Backend den Befehl noch nicht,
prüft `check` wie bisher Datenbank und Migrationen. Im Wächter ist die Ausführung im Backend gesperrt.

Der Punkt `git_server` steht in der Antwort des Backends getrennt im Feld `zusatz` und zählt dort nicht für `stufe` und
`exit_code`, weil ältere doctor-Versionen genau sechs Punkte erwarten. `check` übernimmt ihn als normalen Prüfpunkt.
Ohne `GIT_SERVER` gilt `forgejo` und der Punkt ist `ok`. Werte von Tokens stehen nie in der Ausgabe.

`kikokon doctor db check [--json]` liefert den einzelnen Punkt `db_integritaet` im selben Format.
Der feste Aufruf `python manage.py doctor_db check --json` ist auch im lesenden Modus erlaubt.
Django liefert nur `version` (1), `stufe` und `exit_code`. Die Paare sind `ok` (0), `fehler` (2) bei
erkannter Beschädigung und `nicht_pruefbar` (3) bei fehlender Datenbank, fehlendem Werkzeug,
gesperrtem Zugriff oder abgebrochener Prüfung. Das CLI prüft den Prozess-Exit-Code und erzeugt
die Meldungen aus festen Texten.

## Hinweis zum Programm

`check --json` liefert zusätzlich `programm`, die übrigen Felder bleiben unverändert. Es ist kein Prüfpunkt und ändert weder
`stufe` noch `exit_code`.

| Feld | Inhalt |
|---|---|
| `stand` | `aktuell`, `abweichend` oder `nicht_vergleichbar`, verglichen mit dem Programm im Wächter-Container |
| `meldung` | Text mit beiden Ständen (Commit und Baudatum) oder dem Grund |
| `naechster_schritt`, `runbook` | nur bei `abweichend`, Anker `programm-aktualisieren` |

Commit und Baudatum hängen als letzte Zeile an der Programmdatei: `KIKOKON-STAND commit=<SHA> datum=<JJJJ-MM-TT>`. Der Vergleich
lässt diese Zeile weg. Ein neuer Bau desselben Quelltexts gilt deshalb nicht als Abweichung.

`doctor update` endet mit 0 (ersetzt, schon aktuell oder `--dry-run`), 2 (abgelehnt oder gescheitert, das alte Programm bleibt)
oder 4 (nicht bestätigt).

## Rollback

`kikokon doctor rollback [--tag TAG]` liest `python manage.py doctor_rollback --json` im Backend. Django
liefert `result`, `reason`, `configured_tag`, `running_commit`, `current` und `previous`. Die beiden Stände sind jeweils
`null` oder enthalten `status`, `commit`, `tag` und `images`. Beim Digest-Weg enthält `images` die
vollständigen Referenzen für `backend` und `frontend`. Der Befund bezieht sich auf die bestätigte Historie.
Beim Watchtower-Weg enthält `level` die Migrationsstufe der Vorprüfung und `migrations` die Pfade mit
ihren Stufen. Die CLI nutzt die Exit-Codes 0 bis 3 und zeigt den Abschnitt [Zurückrollen](../../docs/betrieb/runbook-kikokon-reagiert-nicht.md#zurueckrollen).
Ein übergebener Tag ist nur ein unbelegter Kandidat. Im Wächter und ohne Protokolldatei geht die
Protokollzeile an die Fehlerausgabe.

## Protokolldatei

JSON Lines, eine Zeile je Aufruf (`doctor backup` mit mitgeliefertem Forgejo: zusätzlich eine Zeile `doctor backup forgejo`), höchstens 4096 Byte, geschrieben im Anhängemodus mit einem Schreibaufruf. `ts` ist UTC,
`source` ist `rust` oder `python`, `result` ist `ok`, `fehler` oder `abgebrochen`. `result` beschreibt den Aufruf: Eine Prüfung
mit Befund ist `ok`, der Befund steht in `exit_code`. `doctor bericht` endet immer mit 0, sein Format ist frei und kein Vertrag. Ausgaben aus Containern werden nie protokolliert, sie könnten
Zugangsdaten enthalten. Im Wächter wird nichts geschrieben.
