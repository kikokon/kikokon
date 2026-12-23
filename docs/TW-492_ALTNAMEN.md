# TW-492 – Altnamen „Antigravity“ und „AI Taskmanager“

Stand 22.12.2026, Ausgangspunkt `3b9733c` (nach TW-490/PR 667 und TW-437/PR 668).

## Umstellung

- **Antigravity als eigener Produktname (Kategorie A) → KIKokon:** PC-Startskripte (`start-pc-dev.ps1`, `start-pc-dev.bat`: Banner und Fenstertitel), `README.md` (Ordnerbaum; der private lokale `file:///C:/Users/…`-Link ist jetzt der relative Link `docs/worker-setup.md`), `docs/worker-setup.md`, Kommentar in `backend/config/settings.py` und `docker-compose.portainer.yml`, help_text/verbose_name in `projects/migrations/0001_initial.py` (der Endzustand kommt ohnehin aus `0061`; kein Schemaeffekt) sowie der Testprojektname in `projects/tests.py`.
- **Google Antigravity CLI (Kategorie B):** Die Oberfläche nennt das Werkzeug einheitlich „Google Antigravity CLI“: Standard-Worker-Profil (Backend und Frontend), Auswahllisten in Einstellungen, KI-Studio und KI-Assistent, Konzept-Thread-Anbieter, Service-Desk-Standardoption, Autor der Kommentarantworten und Laufbezeichnungen. Adapter `agy`, Mention `@antigravity`, Profil-ID `imac-agy`, Googles Variablen `ANTIGRAVITY_LS_ADDRESS`/`ANTIGRAVITY_CSRF_TOKEN` und die Pfade `.gemini/antigravity-cli/` bleiben unverändert.
- **Service-Desk-Kompatibilität:** Ob eine Analyse auf Claude zurückfällt, wird über `LEGACY_ANALYSIS_MARKER` erkannt. Der Marker ist ein Teilstring des alten und des neuen Labels, damit Tickets, deren Analyse noch vor dem Update gestartet wurde, weiterhin auf Claude zurückfallen.
- **Fremdmarken:** `TRADEMARKS.md` enthält einen Abschnitt zu Fremdmarken (Claude, Codex, Antigravity, Gemini …).

## Bestandsdaten (migrationssicher)

- `projects/0062_remove_antigravity_product_name.py`: Ersetzt im Selbstprojekt (Schutzflag oder Seed-ID) und **nur in dessen Threads** feste Wendungen, die das System selbst meinen. Beispiele sind „ThreadWeaver (Antigravity Task & Code Manager)“, „# Antigravity – Knowledge-Hub“, „innerhalb von Antigravity“, „**Zielsystem:** Antigravity“, „Leitstelle von Antigravity“, `<antigravity-host>` und „Notify Antigravity“. Aufzählungen wie „Claude Code, Antigravity, Codex“ meinen die CLI und bleiben bestehen. Die Änderung läuft per `queryset.update()`: IDs, Verknüpfungen, `updated_at`, Kommentare und die Laufhistorie bleiben unverändert. Die Migration lässt sich wiederholen und hat keine Rückwärtsrichtung (noop). Die Choice-Beschriftung `ai_provider` ändert sich ohne SQL.
- `system_settings/0048_google_antigravity_cli_label.py`: Benennt nur ein agy-Profil mit dem unveränderten Standardnamen „Antigravity CLI“ um. Eigene Profilnamen (z. B. „Antigravity Claude“) bleiben erhalten.
- Lesend geprüft (Prod-API, 22.12.2026): Projektbeschreibung des Selbstprojekts und die Dokumentationen der Threads 13, 18, 19 und 20 sind Kategorie A. Thread 48 nennt nur die CLI (Kategorie B). Keine Treffer für „AI Taskmanager“ in Projekt- oder Threadtexten. Die Daten werden nicht direkt über die API geschrieben, sondern beim Deploy durch die Migration umgestellt.

## Abschluss-Suche

```bash
git grep -Iic 'antigravity' --
git grep -IinE 'ai[[:space:]_-]*task[[:space:]_-]*manager' --
```

Übrig bleiben bei „antigravity“ nur:

| Art | Stellen |
| --- | --- |
| Kategorie B (Google Antigravity CLI / IDE) | Labels „Google Antigravity CLI“, Mention `@antigravity` (`collaboration/services.py`, `CommentStream.tsx`, `skills_registry.py`, `SettingsPage.tsx`, `docs/user-guide-threadweaver.md`), Adapter-Aliase in `imac_worker_service.py`, `router.py`, `imac-worker-agent.py`, `agy-auto-archive-hook.py`, `cleanup-cli-sessions.py`, `ANTIGRAVITY_LS_ADDRESS`/`ANTIGRAVITY_CSRF_TOKEN`, `.gemini/antigravity-cli/`, `antigravity-cli-daemon.service` (`CLAUDE.md`, `.agents/rules/workflow.md`), Zusammenarbeit mit der Antigravity-IDE (`CLAUDE.md`), KI-Zugang `docs/KI_FORGEJO_ZUGANG.md`, Lauf-Referenz in `docs/UMSETZUNGSPLAN_AUTOMATIKLAUF.md`, `TRADEMARKS.md` |
| Technisch (TW-491) | Env `ANTIGRAVITY_INSTANCE_MODE` (`config/profiles.py`, Compose-Dateien), Container-/Volume-Namen `antigravity-*`/`antigravity_*` in `docker/`, alter Dev-Schlüssel `antigravity-dev-insecure-key…` (Erkennung unsicherer Schlüssel), Migrationsname `0002_seed_antigravity` und Abhängigkeiten darauf |
| Tests / Migrationen | Testdaten für Aliase, Kompatibilität und Bestandsmigrationen; Suchliste neutraler Seeds (`tests_migration_seeds.py`) |

„ai-taskmanager“ (alle Schreibweisen) kommt nur noch technisch vor: Repo-URL und -Name, Klon- und Worktree-Pfade, Image-Namen, Herkunftskommentare in Worker-Skripten und Testdaten der TW-490-Migration. Das gehört zu TW-491. Im README-Ordnerbaum steht als Wurzel der echte Repo-Ordner `ai-taskmanager/` mit dem Hinweis „KIKokon-Repository“. Sichtbare Produkttexte enthalten den Namen nicht mehr.
