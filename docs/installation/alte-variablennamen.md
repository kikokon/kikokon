# Alte Namen für den Worker umstellen

Die Worker-Einstellungen hießen früher `IMAC_WORKER_*`. Heute heißen sie `WORKER_*`. Die alten Namen gelten noch bis
**30.06.2027**. Neue Installationen brauchen diese Seite nicht.

## Was heißt jetzt wie?

| Bereich | Alt | Neu |
| :--- | :--- | :--- |
| Umgebungsvariablen | `IMAC_WORKER_HOST`, `IMAC_WORKER_PORT`, `IMAC_WORKER_MAC`, `IMAC_WORKER_BROADCAST`, `IMAC_WORKER_TOKEN`, `IMAC_WORKER_TOKEN_FILE`, `IMAC_WORKER_BIND`, `IMAC_WORKER_ALLOWED_URLS`, `IMAC_WORKER_URL` | gleicher Name ohne `IMAC_` |
| Profile der KI-Programme | `imac-claude`, `imac-agy`, `imac-gemini`, `imac-codex` | `worker-claude`, `worker-agy`, `worker-gemini`, `worker-codex` |
| Felder der Einstellungen in der API | `imac_worker_host`, `imac_idle_threshold_minutes` | `worker_host`, `worker_idle_threshold_minutes` |

Ist nur der alte Name einer Variable gesetzt, liest KIKokon ihn weiter und schreibt eine Warnung ins Log. Sind beide gesetzt, gilt
der neue. Profile stellt das Update selbst um.

## Backend umstellen

1. In den Umgebungsvariablen oder in der Konfigurationsdatei `IMAC_WORKER_*` in `WORKER_*` umbenennen. Die Werte bleiben gleich.
2. Das Backend neu starten.
3. Prüfen: Unter **Einstellungen** ist der Worker erreichbar und im Log steht keine Warnung zu alten Namen.

## Worker-Rechner umstellen

1. Mit `sudo systemctl edit imac-worker-agent.service` die Variablen genauso umbenennen.
2. Den Dienst mit `sudo systemctl restart imac-worker-agent.service` neu starten.
3. Prüfen: `journalctl -u imac-worker-agent -n 50` zeigt keine Warnung und der Worker ist in KIKokon erreichbar.

Dienst, Skripte und Pfade auf dem Worker-Rechner behalten ihre bisherigen Namen, zum Beispiel `imac-worker-agent.service`.

**Zurück:** die alten Variablennamen wieder eintragen und den Dienst neu starten.
