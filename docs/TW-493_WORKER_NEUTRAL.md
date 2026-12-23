# TW-493: Worker neutral benennen (statt „iMac“)

Der KI-Worker kann jeder Linux-Host sein (VM, Bare Metal, Container-Host, EU-VPS). Die frühere
Hardware-Bezeichnung „iMac“ aus dem Heimaufbau ist aus Oberfläche, Prompts, aktiver Doku und
Schnittstellen entfernt. Neuer Begriff: **Worker** / **KI-Worker**, Host: **Worker-Host**.

**Übergangsfrist:** Alle alten Namen werden bis **2027-06-30** weiter akzeptiert
(`WORKER_LEGACY_REMOVAL_DATE` in `backend/config/legacy_names.py`). Danach entfernt ein eigener
Task die Aliase.

## 1. Was sich ändert

| Bereich | Alt | Neu | Übergang |
|---|---|---|---|
| Umgebung (Backend, Agent, Installer) | `IMAC_WORKER_HOST`, `_PORT`, `_MAC`, `_BROADCAST`, `_TOKEN`, `_TOKEN_FILE`, `_BIND`, `_ALLOWED_URLS`, `_URL` | `WORKER_*` | alter Name wird gelesen, wenn der neue fehlt; einmalige Warnung im Log mit Entfernungsdatum |
| Standard-Profil-IDs | `imac-claude`, `imac-agy`, `imac-gemini`, `imac-codex` | `worker-claude`, `worker-agy`, `worker-gemini`, `worker-codex` | Datenmigration `system_settings/0049` (mit Rückweg); `canonical_profile_id()` akzeptiert alte IDs aus Läufen, Fragen, Routen, YAML und API |
| Konzept-Anbieter (`ProjectThread.ai_provider`) | `imac-*` | `worker-*` | Datenmigration `projects/0063` (mit Rückweg); API nimmt alte IDs an |
| Einstellungsfelder | `imac_worker_host`, `imac_idle_threshold_minutes` | `worker_host`, `worker_idle_threshold_minutes` | Spalten behalten den Namen (`db_column`), API nimmt alte Feldnamen an |
| Startdaten-Stages | `imac-sandbox-worker`, `imac-teststage` | `worker-sandbox`, `worker-teststage` | bestehende Stages bleiben unter altem Namen (keine Dubletten, Historie bleibt) |
| Backend-Modul | `imac_worker_service.py` / `ImacWorkerService` | `worker_service.py` / `WorkerService` | – |
| Installer im Repo | `scripts/install-imac-*.sh` | `scripts/install-worker-*.sh` | `install-imac-worker-agent.sh` und `install-imac-worker-preview-routes.sh` bleiben als Weiterleitung |
| Doku | `docs/imac-sandbox-worker-setup.md` | `docs/worker-setup.md` | iMac-Teile als Beispiel „Worker auf eigener Hardware mit Energiesparen“ |

## 2. Was (noch) bleibt: Namen auf dem Worker-Host

Diese Namen liegen unter festen Pfaden auf dem laufenden Worker-Host und im root-Installer
(`sudoers`). Sie bleiben in diesem Schritt unverändert, damit der Worker nicht ausfällt, und
werden erst nach der Host-Umstellung (Abschnitt 4) in einem Folgeschritt umbenannt:

- systemd-Units `imac-worker-agent.service`, `imac-autosuspend.service`, `imac-autosuspend.timer`
- `/usr/local/bin/imac-worker-agent.py`, `imac-preview-stage.sh`, `imac-trigger-suspend.sh`
- Repo-Pfade `scripts/imac-worker/`, `scripts/imac_worker_*.py`, `scripts/imac-preview-stage.sh`,
  `scripts/imac-worker-self-update.sh`, Zustandsdatei `/run/imac_idle_minutes`
- Forgejo-Runner-Label `imac-host` (Vorlage `docs/vorlagen/jakarta-angular`)
- Datenbankspalten `imac_worker_host`, `imac_idle_threshold_minutes` (Rückweg ohne Schemaänderung)

## 3. Upgrade des Backends (Pi / Portainer)

1. Image wie gewohnt ausrollen. `entrypoint.sh` sichert die Datenbank vor `migrate`.
2. Die Migrationen stellen Profil-IDs, Routen und Konzept-Anbieter um. Eigene Profile mit
   anderen IDs bleiben unverändert; existiert `worker-*` bereits, bleibt das alte Profil stehen.
3. Prüfen: `GET /api/v1/health` → 200, Einstellungen → KI-Worker zeigt „Claude Code (Worker)“ usw.,
   ein bestehender Task mit `imac-claude` startet einen Lauf ohne Fehler.
4. Stack-Variablen (optional sofort, spätestens bis 2027-06-30): in Portainer `IMAC_WORKER_TOKEN`
   → `WORKER_TOKEN` und `IMAC_WORKER_HOST` → `WORKER_HOST` umbenennen (gleicher Wert). Solange
   nur der alte Name gesetzt ist, steht beim Start eine Warnung im Log.

**Rückweg:** älteres Image ausrollen und vorher im laufenden Container
`python manage.py migrate system_settings 0048 && python manage.py migrate projects 0062`
ausführen (stellt `imac-*` wieder her). Alternativ das Pre-Migration-Backup zurückspielen.

## 4. Worker-Host (der Betreiber führt die Umstellung selbst durch)

Der Worker-Agent liest ab diesem Stand `WORKER_*` und fällt auf `IMAC_WORKER_*` zurück. Am Host
muss für das Upgrade **nichts** geändert werden; das Self-Update installiert den neuen Agenten
unter den bisherigen Pfaden.

Optionale Umstellung der Variablen (Reihenfolge):

1. Vorher prüfen: `systemctl status imac-worker-agent` → *active*,
   `GET /api/v1/ai/worker/status` → online.
2. `sudo systemctl edit imac-worker-agent.service` und im Drop-in `IMAC_WORKER_*` in `WORKER_*`
   umbenennen (Werte unverändert).
3. `sudo systemctl restart imac-worker-agent.service`; im Journal darf keine Veraltet-Warnung
   mehr stehen (`journalctl -u imac-worker-agent -n 50`).
4. Prüfen: Status online, Aufwecken (`POST /api/v1/ai/worker/wake`) nach Suspend, ein Lauf Ende
   zu Ende, Teststage `:3088` erreichbar.

**Rückweg:** im Drop-in die alten Namen wiederherstellen und den Dienst neu starten.

## 5. Dokumentierte Suche

```bash
git grep -il imac -- . ':!*.ttf'
```

Erwartete Treffer: Übergangsaliase mit Kennzeichnung „TW-493-Übergang“ und Entfernungsdatum,
Host-Namen aus Abschnitt 2, Tests der Aliase, ältere Migrationen (unveränderlich), als Beispiel
gekennzeichnete Heimaufbau-Abschnitte in `docs/worker-setup.md` und abgeschlossene Plan-/
Handoff-Dokumente (`docs/TW-49x_*`, `docs/superpowers/`, `docs/UMSETZUNGSPLAN_AUTOMATIKLAUF.md`).
Die Erkennung von Hardware-Namen in `projects/inventory_import.py` ist ein Gerätefilter, kein
Produktname. Die Schrift-Dateien (`*.ttf`) enthalten zufällig die Bytefolge.
