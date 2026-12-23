# TW-490 – KIKokon Produktbranding

Stand 22.12.2026, Ausgangspunkt `024fdf6` (Worktree und lokales `origin/main` identisch). Das freigegebene Brandkit aus Commit `7129719` liegt bereits im Ausgangsstand. Der Forgejo-Server konnte aus der Offline-Sandbox nicht erreicht werden. Der Stand offener PRs und der laufenden Teststage ist daher vor der Übernahme in DRAFT-31 im regulären Forgejo-Workflow zu prüfen.

## Umstellung

- Frontend: Sidebar, kompakte mobile Navigation, Kopfzeile, Schreib-Login, Versionsdialog, Hilfe, Meldungen, Exportbezeichnung, Browser-Titel und Metadaten.
- Statische Dateien: `frontend/public/brand/` enthält die unveränderten SVGs, kleinen Favicon-PNGs, ICO, Apple-Touch- und PWA-Icons, OpenGraph und die lokale DM-Sans-Schrift mit OFL. Die Kompatibilitätspfade unter `frontend/public/` liefern ebenfalls die neue Grafik.
- Primärfarbe, Akzentviolett, Gold und Anthrazit entsprechen dem Brandkit. Statusfarben bleiben fachliche UI-Farben. Das Manifest enthält reguläre und maskierbare Icons.
- Backend: API-Titel und Health-Service, eingebaute Skills und KI-Prompts, neue Systemkommentare, Forgejo-PR-/Issue-/Wiki-Texte, Seed- und handbuchgenerierende Skripte.
- Bestand: `system_settings/0047_kikokon_branding.py` aktualisiert alte Standardwerte einschließlich bekannter Namensvarianten. Eigene Farbwerte und hochgeladene Bilder bleiben erhalten. `projects/0061_kikokon_display_names.py` aktualisiert den Anzeigenamen des Selbstprojekts (Schutzflag oder feste Seed-ID) und der primären Anwendung sowie Katalogeinträge mit übereinstimmender nichtleerer Repo-URL oder Repo-Pfad. Bei Namenskollisionen im eindeutigen Anwendungskatalog wird ein nummerierter Zusatz vergeben. Die exakte ursprüngliche Seed-Beschreibung und die unveränderten Seed-Architekturregeln erhalten ebenfalls den neuen Namen. IDs, Verknüpfungen, Repo-Pfade, Zeitstempel, individuell bearbeitete Texte und historische Inhalte bleiben erhalten. Die Datenmigrationen sind wiederholbar; der Rückweg spielt alte Anzeigenamen nicht pauschal zurück.
- Markenregel in [TRADEMARKS.md](../TRADEMARKS.md), Schriftlizenz in `frontend/public/brand/OFL.txt` und Drittanbieter-Verzeichnis. Die zentrale LICENSE-Datei ist Gegenstand von TW-437.

## Kompatibilität und Abnahme

Der Digest-Adapter akzeptiert bei identischen übrigen Health-Kriterien sowohl den neuen als auch den bisherigen Health-Servicewert. Falls der optionale Prod-Adapter bereits separat installiert ist, muss der kompatible Adapter vor dem ersten KIKokon-Backend auf Prod bereitstehen. Auch ein Rollback auf eine ältere Backend-Version wird so weiterhin erkannt. Alte Systemkommentare des Guards bleiben von der KI-Anweisungsbehandlung ausgeschlossen.

Die Produktbezeichnungen in historischen Kommentaren, Tasks, Migrationen, Testdaten, abgeschlossenen Planungsdokumenten und Audit-Daten werden nicht nachträglich überschrieben. Das bisherige PDF-Handbuch und seine Screenshots unter `docs/screenshots/` sind Referenzstände aus November 2026. Aktuell sind die überarbeitete Markdown-Anleitung und der KIKokon-PDF-Generator. Neue PDF-Ausgaben verwenden ausschließlich den neuen Screenshot-Ordner `docs/screenshots/kikokon/`, solange keine abweichende Quelle explizit konfiguriert wird.

Der Browser-Smoke-Test (Login, Navigation, Favicon, Export und Darstellung in Hell/Dunkel auf Desktop und Mobil) bleibt auf der Teststage erforderlich. Playwright ist in der Worker-Prüfumgebung vorhanden, das Chromium-Executable fehlt. Daher konnten keine echten Browser-Screenshots angefertigt oder neue PDF-Screenshots erzeugt werden. Der Offline-Test prüft die Login-Maske, das Umschalten des Themes, die Icon-Dateien und Manifest-Verweise sowie die Backend-/Worker-Schnittstellen über die vorhandenen Testfälle. Kein produktiver Rollout erfolgt durch TW-490.

## Automatisierte Suche und Übergabe an TW-491

Für die Suche im Quelltext und in textuellen Assets, einschließlich sämtlicher Schreibweisen mit beliebigen Leerzeichen, Unterstrichen oder Bindestrichen, wurden im Worktree diese Befehle benutzt:

```bash
git grep -IinE 'thread[[:space:]_-]*weaver|ai[[:space:]_-]*task[[:space:]_-]*manager' HEAD --
git grep -IinE 'thread[[:space:]_-]*weaver|ai[[:space:]_-]*task[[:space:]_-]*manager' --
git ls-files | rg -i 'thread[ _-]*weaver|ai[ _-]*task[ _-]*manager'
```

Die Treffer im aktiven Produkt wurden geprüft und sichtbare Texte umbenannt. Technische Treffer sind insbesondere:

| Bereich | Kennungen und Stellen für TW-491 |
| --- | --- |
| Repo, Spiegel, Arbeitsverzeichnisse | `ai-taskmanager` (Forgejo, lokale Klone, Worker-Pfade, GitHub-Spiegel); `.threadweaver-worktrees`, `.threadweaver/`, CI-Artefakte, Public-Export-Filter, OpenShift-Fork. Das öffentliche Repository ist `kikokon/kikokon` gemäß TW-439. |
| Images, Registry, Container, Volumes | `ai-taskmanager-backend`, `ai-taskmanager-frontend`, `threadweaver-*`, Compose-/Stack-Namen, Compose-Labels, Volumes und OpenShift-Labels/Secrets/Mounts. |
| Konfiguration und Authentifizierung | `THREADWEAVER_*`, `X-ThreadWeaver-*`, `ThreadWeaverAuth`, Log-Kategorien und `threadweaver.log`, Postgres-Name und -Benutzer, Pfade der Schlüsseldateien. |
| Worker und Deployment | Agent-Protokollheader, Dienstnamen, systemd/sudoers, `/usr/local/lib/threadweaver`, Cache-, Preview- und Worktree-Pfade, Service- und Smoke-User-Agent, Git-Identität, Image-Promotionskennungen. |
| Frontend | Paketname `threadweaver-frontend`, Local-/Session-Storage, BroadcastChannel, Ereignisnamen, Vite-Plugin, Hilfe-Skill-ID `threadweaver-help`, Exportformat `threadweaver-concept-plan`, interne Komponenten- und Diagrammkennungen. |
| Backend | Skill-IDs, technische Metadatenquellen und Nutzerkennungen für KI, Seed-Befehl `seed_threadweaver_self`, interne Python- und Log-Kennungen. |
| Dokumentation | Dateinamen und Verweise, Beispielbefehle sowie technische Repo-, Image-, Stack-, Env- und Service-Namen in Betriebsanleitungen und Vorlagen. |
| Versionskompatibilität | Alte Health-Kennung, alter Guard-Autor, Seed-Task-Titel und bisherige Suchbegriffe für Repo-Kontext bleiben als Kompatibilitätswerte erhalten. |

### Technische Fundstellen nach Datei

Die folgende Liste enthält die übrig gebliebenen Treffer im versionierten, aktiven Textbestand. Tests, historische Migrationen, frühere Konzepte und historische Markenreferenzen sind separat durch den Suchbefehl auffindbar. Die Anzahl ist die Anzahl betroffener Zeilen, keine Anzahl individueller Schnittstellen.

Ausgangssuche: 1614 Trefferzeilen. Nach der Umstellung (versionierte Dateien vor Commit): 1274 Trefferzeilen, davon 550 in den unten aufgeführten 117 aktiven Dateien. Die beiden neuen Migrationen enthalten zusätzlich die alten Werte für die Bestandsumstellung.

- `.agents/rules/workflow.md` (4)
- `.forgejo/audit-npm/package-lock.json` (2)
- `.forgejo/audit-npm/package.json` (1)
- `.forgejo/workflows/ci-cd.yml` (19)
- `CLAUDE.md` (6)
- `README.md` (9)
- `backend/apps/ai_assistant/automation_router.py` (1)
- `backend/apps/ai_assistant/brainstorm_router.py` (1)
- `backend/apps/ai_assistant/concept_service.py` (2)
- `backend/apps/ai_assistant/dummy_context.py` (1)
- `backend/apps/ai_assistant/imac_worker_service.py` (1)
- `backend/apps/ai_assistant/litellm_service.py` (3)
- `backend/apps/ai_assistant/mockup_router.py` (1)
- `backend/apps/ai_assistant/preview_share_router.py` (2)
- `backend/apps/ai_assistant/repo_context.py` (1)
- `backend/apps/ai_assistant/router.py` (8)
- `backend/apps/ai_assistant/sandbox_service.py` (2)
- `backend/apps/ai_assistant/situation_service.py` (1)
- `backend/apps/ai_assistant/skills_registry.py` (6)
- `backend/apps/ai_assistant/skills_router.py` (1)
- `backend/apps/ai_assistant/task_comments.py` (1)
- `backend/apps/cicd/services.py` (1)
- `backend/apps/collaboration/inbox_service.py` (2)
- `backend/apps/collaboration/whiteboard_router.py` (1)
- `backend/apps/projects/apex_router.py` (1)
- `backend/apps/projects/applications_router.py` (2)
- `backend/apps/projects/concept_router.py` (3)
- `backend/apps/projects/container_router.py` (1)
- `backend/apps/projects/container_runtime.py` (2)
- `backend/apps/projects/dummy_stage.py` (1)
- `backend/apps/projects/management/commands/rotate_secrets_key.py` (1)
- `backend/apps/projects/management/commands/seed_threadweaver_self.py` (11)
- `backend/apps/projects/planning_router.py` (1)
- `backend/apps/projects/router.py` (5)
- `backend/apps/projects/secret_box.py` (8)
- `backend/apps/projects/services_container.py` (2)
- `backend/apps/projects/services_rollback.py` (1)
- `backend/apps/servicedesk/router.py` (1)
- `backend/apps/system_settings/auth_router.py` (11)
- `backend/apps/system_settings/router.py` (5)
- `backend/apps/tasks/grooming_router.py` (1)
- `backend/apps/tasks/router.py` (4)
- `backend/capture_screenshots.py` (1)
- `backend/config/api.py` (2)
- `backend/config/auth.py` (24)
- `backend/config/middleware.py` (1)
- `backend/config/profiles.py` (52)
- `backend/config/settings.py` (17)
- `backend/config/write_protection.py` (2)
- `backend/generate_pdf_guide.py` (2)
- `deploy/compose.env.example` (7)
- `deploy/config.example.yaml` (9)
- `deploy/digest-service/README.md` (4)
- `deploy/digest-service/digest_service.py` (3)
- `deploy/digest-service/portainer_prod.py` (1)
- `deploy/digest-service/prod_runtime.py` (2)
- `deploy/pi-diagnose/README.md` (6)
- `deploy/pi-diagnose/pi-diagnose.service` (1)
- `deploy/pi-diagnose/pi_diagnose.py` (1)
- `docker-compose.portainer.yml` (13)
- `docker/docker-compose.yml` (4)
- `docs/ABLAUF_KIKOKON.md` (1)
- `docs/APEX.md` (2)
- `docs/HANDOFF_TESTSTAGE_PREVIEW_PROD.md` (3)
- `docs/KI_FORGEJO_ZUGANG.md` (7)
- `docs/ORGANISATION_BETRIEB.md` (14)
- `docs/SBOM_JFROG_ADAPTER.md` (2)
- `docs/UMSETZUNGSPLAN_AUTOMATIKLAUF.md` (1)
- `docs/worker-setup.md` (30)
- `docs/vorlagen/jakarta-angular/.forgejo/workflows/build.yml` (1)
- `docs/vorlagen/jakarta-angular/README.md` (1)
- `docs/vorlagen/oci-teststage/cloud-init.yaml` (2)
- `frontend/package-lock.json` (2)
- `frontend/package.json` (1)
- `frontend/src/api/client.ts` (19)
- `frontend/src/components/AiAssistantModal.tsx` (1)
- `frontend/src/components/AppShell.tsx` (2)
- `frontend/src/components/ContainerStagePanel.tsx` (1)
- `frontend/src/components/StageDeployKindDialog.tsx` (1)
- `frontend/src/components/KIKokonOverview.tsx` (5)
- `frontend/src/components/WriteProtectionSettings.tsx` (1)
- `frontend/src/context/UserContext.tsx` (2)
- `frontend/src/pages/AiStudioPage.tsx` (2)
- `frontend/src/pages/ApplicationsPage.tsx` (1)
- `frontend/src/pages/DocsTrainingPage.tsx` (2)
- `frontend/src/pages/SettingsPage.tsx` (2)
- `frontend/src/utils/conceptPlan.ts` (1)
- `frontend/src/utils/roleProfile.ts` (1)
- `frontend/src/utils/kikokonFlow.ts` (3)
- `frontend/vite.config.ts` (1)
- `openshift/README.md` (12)
- `openshift/backend-deployment.yaml` (15)
- `openshift/config-secrets.example.yaml` (15)
- `openshift/frontend-deployment.yaml` (12)
- `scripts/ci_security_audit.py` (3)
- `scripts/imac-preview-stage.sh` (6)
- `scripts/imac-worker-self-update.sh` (3)
- `scripts/imac-worker/auto-suspend-watchdog.sh` (1)
- `scripts/imac-worker/cleanup-cli-sessions.py` (1)
- `scripts/imac-worker/imac-worker-agent.py` (12)
- `scripts/imac-worker/imac-worker-agent.service` (1)
- `scripts/imac-worker/install-worker-files.py` (4)
- `scripts/imac-worker/setup-worker-firewall.sh` (7)
- `scripts/imac-worker/threadweaver-worker-install.sudoers` (1)
- `scripts/imac_worker_apex_routes.py` (2)
- `scripts/imac_worker_apex_smoke.py` (1)
- `scripts/imac_worker_preview_routes.py` (16)
- `scripts/imac_worker_preview_slots.py` (9)
- `scripts/install-imac-worker-agent.sh` (5)
- `scripts/install-imac-worker-preview-routes.sh` (5)
- `scripts/public-exclude.txt` (4)
- `scripts/public-private-patterns.txt` (1)
- `scripts/third-party-backend.cdx.json` (1)
- `scripts/tw-apexlang-meta` (2)
- `scripts/tw-dummy-check` (5)
- `scripts/tw-verify-jakarta-angular` (1)
- `scripts/tw_device_simulator.py` (3)


## Lokaler Prüfnachweis

- Django System Check: `System check identified no issues (0 silenced).`
- Migrationen: `No changes detected` bei `manage.py makemigrations --check --dry-run`.
- Vollständige Backend-Suite: `Ran 2041 tests in 306.079s`, `OK (skipped=10)`.
- Ergänzender Lauf für die abschließende Migrations-/Health-Prüfung: `Ran 10 tests in 0.215s`, `OK`.
- Seed- und Altbestands-Kompatibilität: `Ran 8 tests in 0.184s`, `OK`.
- Digest-Adapter einschließlich alter Health-Kennung: `Ran 88 tests in 0.955s`, `OK`.
- Frontend: `Found 0 warnings and 0 errors.` und TypeScript-Prüfung bestanden. `Test Files  104 passed (104)`, `Tests  580 passed (580)`, Vite `✓ built in 1m 12s`. Vite meldet große JavaScript-Chunks (> 500 kB), der Build war erfolgreich. Alle 29 Marken-Dateien und Manifest-Icons sind im Build vorhanden und byte-identisch mit den öffentlichen Assets.
- Lizenzverzeichnis: `python3 scripts/generate_third_party_licenses.py --check` erfolgreich.
- Kontrast rechnerisch: Weiß auf Primärviolett 7,03:1, Anthrazit auf Gold 6,69:1, Anthrazit auf Weiß 14,90:1 und Weiß auf dunkler Kartenfläche 13,00:1. Die 16-/32-Pixel-Icons wurden direkt anhand der freigegebenen PNGs angesehen und deren Abmessungen sowie Manifest-Verweise automatisiert geprüft.
