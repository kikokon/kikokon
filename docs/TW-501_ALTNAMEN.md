# TW-501 – Interne Altnamen threadweaver, antigravity und imac

Stand 23.12.2026, Ausgangspunkt `e5757fe` (nach TW-498/PR 678).

## Prüfung

`backend/config/tests_legacy_names_export.py` durchsucht den öffentlichen Exportbaum (ohne die
Pfade aus `scripts/public-exclude.txt`) außerhalb von Tests und Migrationen nach `threadweaver`,
`antigravity` und `imac`, Groß-/Kleinschreibung egal, in Inhalten und Dateinamen. Der Test läuft
im privaten Repository (über `git ls-files`) und im Exportbaum (ohne Git, Dateisystem).

Erlaubt sind nur die Ausnahmen aus `GLOBAL_ALLOWED` und `FILE_ALLOWED` in diesem Test. Jede
Ausnahme nennt ihren Grund. Ein neuer Treffer schlägt fehl. Dann wird der Name ersetzt oder die
Ausnahme mit Begründung ergänzt.

## Umgestellt

- `docs/roadmap-threadweaver-2.0.md` → `docs/roadmap-kikokon-2.0.md` (nirgends verlinkt; seit TW-510 ersetzt durch `docs/ROADMAP.md` und `docs/ROADMAP.de.md`).
- Reviewte Backend-SBOM: Eigenschaft `threadweaver:source` → `kikokon:source`
  (`scripts/third-party-backend.cdx.json`; wird von keinem Werkzeug ausgewertet).
- Kommentar in `backend/config/private_markers.py`, Hardware-Beispiel in `README.md` und
  `docs/worker-setup.md` („Mac“ statt „iMac“), Planungsdokument `docs/UMSETZUNGSPLAN_AUTOMATIKLAUF.md`
  (Worker statt iMac, aktueller Modulname `worker_service.py`).
- Logtext: Veraltet-Warnungen für alte Profil-IDs `imac-*` nennen jetzt das richtige
  Übergangsende von TW-493 (2027-06-30) statt dem von TW-491.

Funktions-, Klassen- und Variablennamen im Code enthalten keinen der Altnamen mehr. Das hatten
TW-491 und TW-493 bereits erledigt (z. B. `worker_service.py`/`WorkerService`).

## Dokumentierte Ausnahmen

| Art | Beispiele | Ende |
| --- | --- | --- |
| TW-491-Rückfall | `THREADWEAVER_*`, `ANTIGRAVITY_INSTANCE_MODE`, `X-ThreadWeaver-*`, `.threadweaver/`, `.threadweaver-worktrees`, Local-Storage `threadweaver_`, `~/.cache/threadweaver` u. a. Worker-Pfade, alter Dev-Schlüssel, Skill `threadweaver-help`, Export `threadweaver-concept-plan`, `seed_threadweaver_self` | frühestens 2027-03-31 |
| TW-491 dauerhaft | Volumes `threadweaver-data`/`-docs`, PVC `threadweaver-data-pvc`, Stack `threadweaver-pi` (Netz `threadweaver-pi_default`), Labels `io.threadweaver.digest-*` | dauerhaft (keine Datenumbenennung) |
| TW-493-Rückfall | `IMAC_WORKER_*`, Profil-IDs `imac-claude`/`-agy`/`-gemini`/`-codex`, DB-Spalten/API-Feldnamen `imac_worker_host`, `imac_idle_threshold_minutes`, Skripte `scripts/imac_worker_*.py`, Units `imac-worker-agent.service`, `imac-autosuspend.*`, Runner-Label `imac-host`, Stages `imac-sandbox-worker`/`imac-teststage` | frühestens 2027-06-30 bzw. Host-Umstellung |
| Bestandsdaten | Schlüsselableitung `threadweaver/secret-box/…/v1` (`secret_box.py`, sonst wären gespeicherte Secrets nicht mehr lesbar), Autor „ThreadWeaver Guard“ alter Systemkommentare, Suchbegriff `threadweaver` für Bestandstexte (`repo_context.py`), Service-Desk-Marker laufender Analysen, alter Container- und Health-Name im Prod-Digest | solange Bestandsdaten existieren |
| Fremdmarken | „Google Antigravity CLI“, Mention `@antigravity` und Adapter-Alias `antigravity` → `agy`, `ANTIGRAVITY_LS_ADDRESS`/`ANTIGRAVITY_CSRF_TOKEN`, `.gemini/antigravity-cli/`, `TRADEMARKS.md`, Apple-Gerätename „imac“ bei der Erkennung fremder Inventarlisten (`inventory_import.py`) | – |
| Task-Protokolle | `docs/TW-490_BRANDING.md` bis `docs/TW-493_WORKER_NEUTRAL.md`, dieses Dokument, Herkunft „ThreadWeaver Studio“ im Brandkit | – |

## Bestehende Daten

Gespeicherte Worker-Profile und Routen mit alten IDs (`imac-*`) sowie Einstellungen mit alten
Feldnamen bleiben gültig: `canonical_profile_id()`/`same_profile_id()` (`config/legacy_names.py`)
und die `AliasChoices` in `system_settings/schemas.py`. Abgedeckt durch
`StoredLegacyNamesStillWorkTests` im selben Testmodul. Es gibt keine neue Migration und keine
Schemaänderung.
