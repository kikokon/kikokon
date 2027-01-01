# Messwerte des Wächters

`kikokon waechter` liefert unter `/metrics` das Prometheus-Textformat. Bei jedem Abruf wird frisch gemessen. Labels enthalten
nur Quellen- und Containernamen, keine Personendaten und keine Adressen.

| Name | Typ | Labels | Bedeutung |
|---|---|---|---|
| `kikokon_source_configured` | gauge | `source` | 1, wenn die Quelle eingerichtet ist |
| `kikokon_source_available` | gauge | `source` | 1, wenn die Quelle Werte liefert |
| `kikokon_health_up` | gauge | | 1, wenn das Backend mit `"status": "ok"` antwortet |
| `kikokon_health_response_seconds` | gauge | | Dauer dieser Abfrage |
| `kikokon_database_up` | gauge | | 1 bei erreichbarer Datenbank, 0 bei Ausfall laut Readiness |
| `kikokon_ui_up` | gauge | | 1, wenn die Oberfläche antwortet |
| `kikokon_ui_response_seconds` | gauge | | Dauer dieser Abfrage |
| `kikokon_container_running` | gauge | `container`, `expected` | 1, wenn der Container läuft; `expected="true"` für die Dienste aus `KIKOKON_CONTAINERS` |
| `kikokon_container_healthy` | gauge | `container` | Ergebnis der eigenen Prüfung des Containers, falls es eine gibt |
| `kikokon_container_restarts_total` | counter | `container` | Neustarts seit dem Anlegen; nur wenn `inspect` freigegeben ist |
| `kikokon_log_volume_size_bytes` | gauge | | Größe des Dateisystems mit dem Protokoll, ohne den für root reservierten Teil (wie `df`) |
| `kikokon_log_volume_free_bytes` | gauge | | davon frei |
| `kikokon_worker_online` | gauge | | 1 bei erreichbarem Worker, 0 bei unerreichbarem Worker |
| `kikokon_worker_disabled` | gauge | | 1 bei deaktiviertem Worker, 0 bei aktiviertem Worker |
| `kikokon_workers_configured` | gauge | | Zahl der eingerichteten Worker |
| `kikokon_workers_reachable` | gauge | | davon erreichbar |
| `kikokon_workers_sleeping` | gauge | | davon ohne Arbeit schlafend oder absichtlich ausgeschaltet |
| `kikokon_oldest_run_age_seconds` | gauge | | Alter des ältesten laufenden KI-Laufs in Sekunden |
| `kikokon_api_error_rate` | gauge | | Anteil der API-Antworten mit HTTP 5xx in den letzten fünf Minuten (0 bis 1, ohne Health-Abfragen) |

`source` ist `health`, `ui`, `docker` oder `volume`. Fehlt eine Quelle, fehlen ihre Werte, und `kikokon_source_available` ist 0.
Backend und Oberfläche gelten als verfügbar, sobald ihre Adresse eingerichtet ist: Antworten sie nicht, ist das der Messwert
(`…_up 0`) und keine fehlende Quelle.

Der Wächter fragt parallel zum Health-Check die Betriebswerte und die Bereitschaft ab. Dazu hängt er
`/operations` und `/ready` an den Pfad von `KIKOKON_HEALTH_URL` an. Die Quelle `health` richtet sich
nach dem Health-Check. Für `kikokon_database_up` zählt HTTP 200 mit `{"database":"ok"}` oder HTTP 503
mit `{"database":"down"}`. Bei anderen Antworten, Zeitüberschreitung und älteren Backends entfällt der Messwert.

Fehlt ein Feld oder ist es `null` („unbekannt“, z. B. bei gestörter Datenbank oder Zeitüberschreitung), entfällt der
zugehörige Messwert. Bei einem Ausfall der Betriebsabfrage entfallen alle diese Werte. Echte Nullwerte erscheinen als 0.
Für `worker_online` gilt folgende Zuordnung.

| Antwort | `kikokon_worker_online` | `kikokon_worker_disabled` |
|---|---|---|
| Wert `true` | 1 | 0 |
| Wert `false` | 0 | 0 |
| Wert `"disabled"` | entfällt | 1 |
| fehlt oder `null` (unbekannt) | entfällt | entfällt |

Der Wert `"disabled"` steht für abgeschaltete CLI-Worker und für einen absichtlich ausgeschalteten ersten Worker.

### Zahl der Worker

`worker_online` beschreibt weiterhin nur den ersten Worker. Für alle zusammen nennt `/operations` vier Zahlen, ohne Namen,
Adressen oder Fehlertexte.

- `workers_configured`: alle Einträge der Worker-Verwaltung
- `workers_reachable`: Worker, die zuletzt geantwortet haben
- `workers_sleeping`: Worker, deren Ausbleiben keine Störung ist
- `workers_token_rejected`: Worker, die antworten, das Token von KIKokon aber ablehnen. Sie zählen auch als fehlend.

Der Wächter gibt die ersten drei mit dem Präfix `kikokon_` weiter. Die vierte nutzt nur `kikokon doctor check`.

Als schlafend zählt ein Worker, der absichtlich ausgeschaltet ist, von Hand oder durch das automatische Skalieren. Ebenso ein
Worker, der nicht antwortet oder noch nie geprüft wurde, solange keine Arbeit auf ihn wartet und er nicht dauerhaft läuft.
Ein dauerhaft laufender Worker zählt nur bis zu seiner ersten Prüfung als schlafend.

Was übrig bleibt, fehlt: `workers_configured - workers_reachable - workers_sleeping`. Das sind

- dauerhaft laufende Worker, die nicht antworten, auch während sie geleert werden,
- Worker, die antworten, das Token von KIKokon aber ablehnen, auch ohne Arbeit,
- Worker, die KIKokon nicht ansprechen kann, weil ihre Adresse nicht freigegeben oder ihr gespeichertes Token nicht lesbar ist,
- Worker ohne Antwort, denen Arbeit zugeteilt oder fest zugeordnet ist, und
- alle passenden Worker ohne Antwort, wenn ein Lauf ohne Zuordnung wartet und kein passender Worker erreichbar ist. Ob ein
  Worker passt, entscheiden wie bei der Zuteilung Projektzuordnung, Fähigkeiten und Betriebszustand.

Wartet ein Lauf mit Absicht, zählt er nicht: bei gesperrten Worker-Starts, während sein Worktree aufgeräumt wird, hinter einem
laufenden Vorgänger desselben Tasks und wenn alle passenden Worker geleert werden oder aus sind. Hat kein Worker die nötige
Fähigkeit, fehlt auch keiner; das zeigen nur die Warteschlangenalarme. Ein Worker, der für neue Arbeit gerade startet oder
aufwacht, kann kurz als fehlend zählen.

Der erste Worker zählt mit der frischen Antwort. Antwortet er nicht innerhalb von 0,25 Sekunden, gilt er wie bei
`worker_online` als nicht erreichbar, auch wenn er nur stark belastet ist. Für alle anderen gilt der zuletzt gespeicherte Stand, damit die Dauer der
Antwort nicht von der Zahl der Worker abhängt. Dauerhaft laufende Worker prüft KIKokon jede Minute. Bei den übrigen kann der
Stand älter sein: Ein inzwischen schlafender Worker zählt dann noch als erreichbar.

Alle vier Zahlen sind `null`, wenn der Stand unbekannt ist, z. B. bei gestörter Datenbank. Bei abgeschalteten CLI-Workern sind
sie 0. Ein Worker, der nur über `WORKER_HOST` und nicht in der Worker-Verwaltung eingetragen ist, zählt nicht mit. Ältere
Backends liefern die Felder nicht. Fehlt eine der ersten drei oder passen sie nicht zusammen, entfallen alle drei Messwerte.

## Weitere Quellen der gemeinsamen Alarmregeln

Die folgenden Werte stammen aus dem Backend unter `/api/v1/metrics` oder aus der Prometheus-Konfiguration.
Der Wächter liefert ausschließlich die Werte der ersten Tabelle.

- `kikokon_worker_up` trägt den Namen im Label `worker`. Bei unbekannter Erreichbarkeit
  und bei absichtlich ausgeschalteten Workern fehlt der Wert.
- `kikokon_worker_always_on` ist 1, wenn der Worker in der Worker-Verwaltung als dauerhaft laufend eingetragen ist,
  sonst 0. Bei abgeschalteten CLI-Workern und bei absichtlich ausgeschalteten Workern ist der Wert 0. Er trägt nur das Label `worker`.
- `kikokon_worker_queue_length` zählt zugeteilte wartende Jobs und `kikokon_worker_jobs_running` offene Jobs je Worker.
- `kikokon_queue_length` und `kikokon_queue_oldest_age_seconds` erfassen die gesamte Warteschlange inklusive unzugeteilter Jobs.
- `kikokon_maintenance_active` ist 1, solange die Wartung an ist. Dann wartet alles mit Absicht: Die vier Messwerte zur
  Länge und zum Alter der Warteschlange stehen auf 0 und lösen keinen Alarm aus.
- `kikokon_queue_length_limit` und `kikokon_queue_oldest_age_limit_seconds` sind die Grenzwerte aus
  `worker.rules.yml.example`. Die [Betriebsanleitung](../../deploy/waechter/README.md#worker-und-warteschlange-überwachen)
  beschreibt die Einrichtung.
