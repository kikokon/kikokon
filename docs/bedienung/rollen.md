# Rollen und Rechte

Jeder schreibende Aufruf der API (`POST`, `PUT`, `PATCH`, `DELETE`) ist verboten, solange er seine erlaubten Rollen nicht nennt:

- Jeder schreibende Endpunkt nennt seine erlaubten Rollen ausdrücklich über `@allow_roles(...)` (`backend/config/auth.py`).
- Ein schreibender Endpunkt ohne Rollenangabe wird zentral von `RoleEnforcingNinjaAPI` (`backend/config/api.py`) mit **HTTP 403** abgelehnt – selbst für `ADMIN`.
- Ausnahmen ohne Rollenbindung sind ausschließlich mit `@role_exempt("<Begründung>")` und einem zugehörigen Eintrag in der geprüften Ausnahmeliste (`backend/apps/system_settings/tests_write_roles.py`) zulässig (Anmeldung, Abmeldung, Ersteinrichtung, signierte Webhooks, externe Vorschau-Freigabe mit eigenem Token, Client-Fehlerprotokoll).
- Ein automatischer Routen-Test (`tests_write_roles.py`) prüft alle registrierten Endpunkte dynamisch und schlägt sofort fehl, sobald ein neuer schreibender Endpunkt keine Rollen oder keine dokumentierte Ausnahme trägt.
- Die Weboberfläche (`frontend/src/utils/permissions.ts`) blendet Aktionen aus, für die die aktuelle Rolle nicht berechtigt ist.

---

## Lesezugriffe

GET und HEAD erfordern eine bestätigte Identität über Sitzung, API-Token oder vertrauten Proxy.
Ohne Identität liefert die API HTTP 401. Die Rollenprüfung über `@allow_roles` liefert bei fehlender
Berechtigung HTTP 403. Öffentlich sind nur die Statusabfragen; sie und den Zugriff mit API-Token beschreibt die
[Installation, Abschnitt 3.11](../installation.md#311-skripte-und-statusabfragen).

| Rolle | Geschützte Lesezugriffe unter `/api/v1` |
| --- | --- |
| `ADMIN` | `/auth/accounts`, `/auth/tokens`, `/settings/`, `/settings/logs`, `/settings/worker-command-audit`, Benachrichtigungskanäle mit Teststatus und Zustellprotokoll |
| `ADMIN` | `/ai/prompts` mit Suche und Einzelansicht, `/compliance/security-alerts`, `/servicedesk/tickets`, Ticketanhänge und Ticketeinträge im Posteingang |
| `ADMIN`, `PRODUCT_OWNER` | Roadmap, Vorschau-Freigaben und Feedback-Screenshots |

## Wer im Verlauf steht

Verlauf und Protokoll nennen immer die Person, die KIKokon bei der Anmeldung festgestellt hat:

| Zugriff | Name im Verlauf |
| --- | --- |
| Anmeldung mit Passwort oder über den vertrauten Proxy | Benutzername, zum Beispiel `anna`. Bei einem [verknüpften Konto](../installation/organisation.md#7-name-e-mail-kennung-und-abmelden) bleibt er auch nach einer Namensänderung gleich |
| API-Token aus den Einstellungen | Ersteller und Name des Tokens: `anna (API-Token „CI“)` |
| Fester `KIKOKON_API_TOKEN` | `KIKOKON_API_TOKEN_USER` mit Zusatz: `api-token (API-Token)` |
| Offener Betrieb ohne Anmeldung | Header `X-KIKokon-User`, sonst der Standardname `architekt` |

Mit Anmeldung oder Token hat der Header `X-KIKokon-User` keine Wirkung. Für jedes KI-Werkzeug und jedes Skript deshalb einen
eigenen, sprechend benannten Token anlegen. Der Wert des Tokens steht nie im Verlauf.

Rechte und Zuordnung richten sich nach dem reinen Benutzernamen. Beim Vier-Augen-Prinzip zählen eine Person und ihre Tokens
als dieselbe Person. Mit Anmeldung ist auch der Parameter `username` der Code-Freigabe wirkungslos.

Architektur und Code eines Threads geben deshalb zwei verschiedene Personen frei. Ohne zweite Person bleibt der Thread in der
Phase „Peer-Review“ und wird nicht abgeschlossen. Tasks, Releases und Automatikläufe hängen davon nicht ab.

**Einzelbetrieb:** Wer allein arbeitet, kann als `ADMIN` unter **Einstellungen → Allgemein** den „Einzelbetrieb“ einschalten (Standard: aus). Dann
darf dieselbe Person auch die Peer-Review freigeben, und kein zweiter Mensch prüft den Thread. Rollen, Not-Aus und alle Sperren für
Merge, Prüfung und Release bleiben. Jede solche Freigabe steht mit Name und Zeit im Verlauf des Threads (Thread bearbeiten), und das
Abnahmeprotokoll nennt sie als Freigabe ohne Vier-Augen-Prinzip. Umschalten geht nur angemeldet oder mit einem Token der Rolle `ADMIN`.
Jede Änderung steht mit Name unter `GET /settings/worker-command-audit`. Ausschalten lässt frühere Freigaben bestehen.

Im Code liefern `actor_name` (Verlauf) und `actor_identity` (Rechte, Zuordnung) aus `backend/config/actor.py` den Handelnden.
`backend/config/tests_actor.py` schlägt fehl, wenn ein Endpunkt den Header selbst liest.

## Ebenen der Einstellungen

Die Einstellungen sind in die Ebenen *Meine Einstellungen*, *Rollen* und *Anwendung* gegliedert. Gibt es einen Wert
künftig auf mehreren Ebenen, gilt **Benutzer vor Rolle vor Anwendung**. Sicherheitsvorgaben, Rechte und durch das
Betriebsprofil gesperrte Werte sind davon ausgenommen und auf keiner Ebene überschreibbar. Ebenen und Bereiche stehen in
`frontend/src/components/settings/settingsAreas.ts`.

## Rollen im Überblick

| Rolle | Bedeutung |
| --- | --- |
| `ADMIN` | Systemadministrator – Vollzugriff auf Einstellungen, Benutzerkonten, API-Tokens, Schreibschutz, Zugangsdaten/Secrets und alle Fachaktionen |
| `PRODUCT_OWNER` | Fachliche und Release-Hoheit – Projekte/Threads/Stages/Releases löschen, Release-Merge, PR-Freigabe/-Merge, Test-Deploy, Prod-Promote, Rollback, Vorschau-Freigaben, Öffentliche Roadmap |
| `ARCHITECT` | Technische und Architektur-Steuerung – Architektur-Freigabe, Code-Review, Konzepte, Planung, Design-Guides, Umsetzungsvorlagen, KI-Skills, CI-Neustart |
| `OPERATOR` | Infrastruktur und Betrieb – Verbindungsprüfungen, Smoke-Tests, Worker-Steuerung, Security-Ingest, operative Zusammenarbeit |
| `SECURITY` | Sicherheit und Compliance – DSGVO-Verzeichnis, Prüfkataloge, Security-Alerts, Abnahmeprotokolle, operative Zusammenarbeit |
| `DEVELOPER` | Operative Entwicklung – Tasks, Snippets, Anhänge, Kommentare, Whiteboards, Mockups, Brainstorming, KI-Studio, Worktree-Preview/Verify/PR-Anlage (kein Merge, kein Deploy/Promote, kein Löschen von Projekten/Threads) |

---

## Berechtigungstabelle für schreibende Endpunkte

| Bereich / Aktion | Beispiel-Endpunkte | `ADMIN` | `PRODUCT_OWNER` | `ARCHITECT` | `OPERATOR` | `SECURITY` | `DEVELOPER` |
| --- | --- | :---: | :---: | :---: | :---: | :---: | :---: |
| **Systemeinstellungen, Worker-Prüfbefehle & Rollenprofile** | `PUT /settings/`, `POST /settings/reset`, `DELETE /settings/logs`, `GET /settings/worker-command-audit`, `PUT /settings/role-profiles/{key}` sowie Befehlsfelder (`verify_commands`, `eap_build`, `dummy_profile`, `simulator_ha_url`, `deploy_kind=apex`/`apex_source_dir`) | Ja | – | – | – | – | – |
| **Benachrichtigungskanäle & -konfiguration** | `POST/PUT/DELETE /settings/notifications/*`, `PUT /settings/notifications/config` | Ja | – | – | – | – | – |
| **Benutzerkonten, API-Tokens & Schreibschutz** | `GET/POST/PATCH /auth/accounts*`, `POST/DELETE /auth/tokens*`, `POST /auth/protection` | Ja | – | – | – | – | – |
| **Zugangsdaten & Secrets (APEX & Container)** | `POST/DELETE /apex/stages/{id}/credentials`, `PUT /container/stages/{id}`, `POST/DELETE /container/stages/{id}/secrets` | Ja | – | – | – | – | – |
| **Warteschlangen- & KI-Systemwartung** | `POST /automation/overview/queue/{id}/cancel`, `POST /automation/overview/{kind}/{id}/action`, `POST /ai/prompts/cleanup`, `POST /ai/worker/profiles/{id}/test`, `PUT /workers/{id}/state` | Ja | – | – | – | – | – |
| **Löschen von Projekt, Thread, Stage, Release, Konzept** | `DELETE /projects/{id}`, `DELETE /projects/{id}/threads/{id}`, `DELETE /projects/{id}/stages/{id}`, `DELETE /projects/{id}/releases/{id}`, `DELETE /projects/applications/{id}/releases/{id}`, `DELETE /concepts/{id}` | Ja | Ja | – | – | – | – |
| **Deploy, Promote & Rollback** | `POST /projects/{id}/releases/{id}/deploy`, `POST /projects/{id}/stages/{id}/deploy`, `POST /projects/applications/{id}/releases/{id}/deploy`, `POST /projects/applications/{id}/stages/{id}/deploy`, `POST /cicd/deploy`, `POST /projects/{id}/releases/{id}/rollback`, `POST /container/stages/{id}/rollback` | Ja | Ja | – | – | – | – |
| **Wartung für ganz KIKokon** | `POST /maintenance`, `POST /maintenance/end` | Ja | Ja | – | – | – | – |
| **Release-Merge, PR-Freigabe & PR-Merge** | `POST /projects/{id}/releases/{id}/merge`, `POST /projects/applications/{id}/releases/{id}/merge`, `POST /ai/worker/worktree/{id}/pr/merge`, `POST /tasks/{id}/pr/approve`, `POST /projects/{id}/releases/{id}/backmerge` | Ja | Ja | – | – | – | – |
| **APEX-DB-Eingriffe & Export** | `POST /apex/stages/{id}/dbscripts`, `POST /apex/stages/{id}/prepare-schema`, `POST /apex/stages/{id}/export` | Ja | Ja | – | – | – | – |
| **Release-Automatiklauf, Hotfix/Urgent, Budget, Pause, Lauf-Abbruch** | `POST /automation/releases/{id}/start`, `POST /automation/release-runs/{id}/*`, `POST /ai/runs/{id}/cancel`, `POST /ai/runs/{id}/resolve`, `POST /projects/{id}/hotfix-release`, `POST /projects/{id}/releases/{id}/urgent`, `POST /projects/{id}/reapprove-budget`, `POST /projects/{id}/toggle-pause`, `POST /projects/{id}/threads/{id}/toggle-pause` | Ja | Ja | – | – | – | – |
| **Dummy-Phasen, Vorschau-Freigaben & Öffentliche Roadmap** | `POST/DELETE /tasks/{id}/dummy/*`, `GET/POST /preview-shares/*`, `PUT/POST/DELETE /roadmap/*` | Ja | Ja | – | – | – | – |
| **Architektur-Freigabe (Stufe 3)** | `POST /projects/{id}/threads/{id}/approve-architecture` | Ja | – | Ja | – | – | – |
| **Code-Review-Freigabe (Stufe 4)** | `POST /projects/{id}/threads/{id}/approve-code` | Ja | – | Ja | – | – | Ja |
| **Projekt-, Thread-, Release-, Stage-, Katalog-, Konzept-, Planungs-, Skill- & Grooming-Pflege** | `POST/PUT /projects/*`, `POST/PUT /projects/applications/*`, `POST/PUT/DELETE /projects/design-guides/*`, `POST/PUT/DELETE /projects/implementation-templates/*`, `POST/PUT /concepts/*`, `POST/PUT /projects/{id}/planning-sessions/*`, `POST/PUT/DELETE /skills/*`, `POST /grooming/sessions/*`, `POST /cicd/main-build/restart`, `POST /collaboration/role-docs`, `POST /tasks/{id}/toggle-pause`, `POST /tasks/{id}/overlap/decision`, `POST /ai/incidents/*` | Ja | Ja | Ja | – | – | – |
| **Compliance, DSGVO, Prüfkataloge & Security-Alerts** | `POST /compliance/gdpr-records`, `PUT /compliance/security-alerts/{id}`, `POST /compliance/threads/{id}/acceptance-protocol`, `POST/DELETE /compliance/check-catalogs/*` | Ja | Ja | Ja | – | Ja | – |
| **Security-Alert-Ingest & SBOM-Direktaktualisierung** | `POST /compliance/security-alerts`, `POST /projects/{id}/sbom-metrics` | Ja | Ja | Ja | Ja | Ja | – |
| **Betriebs- & Verbindungsprüfungen** | `POST /container/stages/{id}/check`, `POST /apex/stages/{id}/ping`, `POST /apex/stages/{id}/validate`, `POST /apex/stages/{id}/smoke`, `POST /ai/worker/sleep` | Ja | Ja | Ja | Ja | – | – |
| **Operative Entwicklung & Zusammenarbeit** | `POST/PUT/DELETE /tasks/*` (einzelne Tasks, Snippets, Links, Anhänge), `POST /ai/worker/worktree/{id}/approve\|discard\|preview\|sync\|verify`, `POST /automation/tasks/{id}/start`, `POST /ai/execute\|help-chat\|claude-audit\|worker/execute\|worker/wake`, `POST/PUT/DELETE /brainstorm/*`, `POST/PUT/PATCH/DELETE /design-mockups/*`, `POST/PATCH/PUT /collaboration/comments\|widgets\|mockups\|notifications/*`, `POST/PATCH/DELETE /whiteboards/*`, `POST /pulse`, `POST /servicedesk/tickets/*`, `POST/PUT/DELETE /settings/notifications/webpush/devices/*` | Ja | Ja | Ja | Ja | Ja | Ja |

> Hinweis zu `POST /projects/{id}/stages/` und `PUT /projects/{id}/stages/{id}` (sowie den Pendants unter `/projects/applications/{id}/stages`): Das Anlegen/Bearbeiten normaler Stages ist für `ADMIN`, `ARCHITECT` und `PRODUCT_OWNER` erlaubt; das Konfigurieren von `deploy_kind=container` sowie der APEX-Prüfkonfiguration (`deploy_kind=apex`, `apex_source_dir`) bleibt zusätzlich auf `ADMIN` beschränkt (inkl. Audit-Log).
>
> Hinweis zu `POST/PUT /projects/*` und `POST/PUT /projects/applications/*`: Normale Projekt- und Anwendungsmetadaten dürfen `ADMIN`, `ARCHITECT` und `PRODUCT_OWNER` bearbeiten; das Festlegen oder Ändern von Worker-Prüfbefehlen (`verify_commands`) sowie Build-/Prüfprofilen (`eap_build`, `dummy_profile`, `simulator_ha_url`) verlangt eine angemeldete `ADMIN`-Sitzung bzw. einen `ADMIN`-Token (anonym -> HTTP 401, alle anderen Rollen -> HTTP 403) und wird im Audit-Log protokolliert.
>
> Hinweis zu `POST /collaboration/inbox/transition` und `POST /concepts/{id}/actions`: Beide Endpunkte führen zusätzlich eine feingranulare fachliche Rollenprüfung pro Aktion bzw. konfigurierter Lagebild-Rollenliste (`SystemSettings.situation_action_roles`) durch.

---

## Dokumentierte Ausnahmen ohne Rollenprüfung (`@role_exempt`)

Diese schreibenden Endpunkte nutzen einen eigenen, geprüften Sicherheitsmechanismus statt der Benutzerrollen-Prüfung:

| Methode & Pfad | Sicherheitsmechanismus / Begründung |
| --- | --- |
| `POST /api/v1/auth/setup` | Einmalige Ersteinrichtung des Admin-Kontos: nur von `127.0.0.1`/`::1` oder mit einmaligem Einrichtungscode aus dem Container-Log; nach Abschluss HTTP 409 |
| `POST /api/v1/auth/login` | Anmeldung mit eigenem Benutzerkonto und gehashtem Passwort; muss ohne bestehende Sitzung erreichbar sein |
| `POST /api/v1/auth/logout` | Beendet die eigene Browser-Sitzung |
| `POST /api/v1/cicd/forgejo-webhook` | Eingehender Forgejo-Webhook, geschützt durch `verify_webhook_secret` (`X-Webhook-Secret`) |
| `POST /api/v1/cicd/webhook` | Eingehender CI/CD-Build-Webhook, geschützt durch `verify_webhook_secret` |
| `POST /api/v1/cicd/job-failure` | Meldung eines gescheiterten CI-Jobs (nur Anzeige), geschützt durch `verify_webhook_secret` |
| `POST /api/v1/projects/test-metrics` | Eingehender CI-Testmetrik-Webhook, geschützt durch `verify_webhook_secret` |
| `POST /api/v1/projects/sbom-metrics` | Eingehender CI-SBOM-Metrik-Webhook, geschützt durch `verify_webhook_secret` |
| `POST /api/v1/projects/sbom-upload` | Eingehender CycloneDX-SBOM-Upload, geschützt durch `verify_webhook_secret` |
| `POST /api/v1/compliance/security-alerts/ci-audit` | Eingehende CVE-Funde aus dem CI-Audit, geschützt durch `verify_webhook_secret` |
| `POST /api/v1/compliance/security-alerts/resolve-missing` | Eingehender CI-Audit-Webhook, geschützt durch `verify_webhook_secret` |
| `POST /api/v1/servicedesk/webhook/{adapter_id}` | Eingehender Ticketsystem-Webhook, geschützt durch `verify_webhook_secret` |
| `POST /api/v1/preview-shares/feedback` | Externes Kunden-Feedback aus Vorschau-Freigaben, geschützt durch eigenen Bearer-Freigabetoken (`_authorized_share`) |
| `POST /api/v1/settings/logs/client` | Client-Fehlerprotokollierung (`EXEMPT_SUFFIXES`), ändert keine Fachdaten und muss auch beim Anmeldevorgang erreichbar bleiben |

---

## Nachweise & Tests

- **Backend-Routen-Audit & Default-Deny-Tests:** `backend/apps/system_settings/tests_write_roles.py`
- **Backend-Schutz & Audit-Log für Worker-Prüfbefehle:** `backend/apps/system_settings/tests_worker_command_protection.py`
- **Backend-Rechte-Matrix (Auth & Schreibschutz):** `backend/apps/system_settings/tests_permissions_matrix.py`
- **Frontend-Aktions-Sichtbarkeit:** `frontend/src/components/RoleVisibility.test.tsx`, `frontend/src/utils/permissions.ts`
