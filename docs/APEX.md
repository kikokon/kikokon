# Oracle-APEX-Anwendungen mit KIKokon (TW-177)

KIKokon bearbeitet APEX-Apps wie normale Repos: Die App liegt als **APEXlang** (`.apx`) im Git-Repo,
die KI ändert Dateien in einem Worktree, `apex validate` prüft, der Releaseplan spielt ein.

```
Repo (APEXlang)  ──PR/merge──▶  main  ──Deploy-Knopf──▶  TEST-DB (apex import)
                                              │
                    Release „Nach Prod“  ─────┴──────▶  PROD-DB (derselbe Commit + Version)
TEST-DB ──„Stand aus Test-DB holen“──▶ apex export ──▶ Branch + Pull-Request
```

## 1. Einrichtung

1. **Schlüssel für Zugangsdaten**: Im Heimserver-Profil im Portainer-Stack beim Backend
   `KIKOKON_SECRETS_KEY` (oder `KIKOKON_SECRETS_KEY_FILE`) setzen (mind. 32 zufällige Zeichen,
   z. B. `python3 -c "import secrets; print(secrets.token_urlsafe(32))"`). Im Profil `organisation` ist
   ausschließlich die Datei `KIKOKON_SECRETS_KEY_FILE` zulässig; die unterbrechungsfreie Rotation
   ist in [ORGANISATION_BETRIEB.md](ORGANISATION_BETRIEB.md) beschrieben.
   Ohne Schlüssel speichert KIKokon keine Zugangsdaten. Geht er verloren, Passwort und Wallet neu hochladen.
2. **Anwendung/Projekt** mit `git_url` (Forgejo) und `repo_path` auf dem Worker (z. B. `/home/runner/repos/<repo>`).
3. **Stages** anlegen (z. B. `apextest` Rolle TEST, `apexprod` Rolle PROD) und über das Datenbank-Symbol
   „Deploy-Art & APEX-Zugang“ öffnen:
   - Deploy-Art **Oracle APEX**, App-ID, Workspace, Parsing-Schema, DB-Benutzer, APEXlang-Ordner (Standard `apex`)
   - **Wallet-ZIP** (Oracle Cloud → Datenbank → Database connection → *Instance wallet* herunterladen), DB-Passwort.
     Der TNS-Alias wird aus dem Wallet vorgeschlagen (`<db>_low` schont die OCPU bei Always Free).
   - **Verbindung testen** (läuft im Hintergrund über den Worker, meldet DB- und APEX-Version).
   - **Schema vorbereiten** (TW-197): legt das Parsing-Schema an, falls es fehlt, setzt Quota auf DATA, vergibt
     Grundrechte und ordnet es dem APEX-Workspace zu. Ohne Zuordnung parst die App still im Workspace-Standardschema
     `WKSP_<NAME>` und findet ihre Tabellen nicht.
4. **Worker**: Java (Temurin 21) und SQLcl installiert das Self-Update selbst nach `/home/runner/opt`
   (`scripts/install-worker-sqlcl.sh`, ohne sudo). Kontrolle: `POST http://<worker-host>:8099/apex/tools`.

Zugangsdaten liegen nur verschlüsselt in der DB, die API zeigt nur „gesetzt ✓“. Der Worker bekommt sie je Auftrag,
legt das Wallet nur in einem geschützten tmp-Ordner ab und gibt das Passwort nur über stdin an SQLcl.

## 2. Arbeitsweise

| Schritt | Was passiert |
|---|---|
| KI-Task | Änderungen am APEXlang im Worktree; jeder Prüflauf ruft `tw-apex-validate <Ordner>` (Fehler gehen an die KI zurück) |
| Merge nach main | wie immer per PR auf Forgejo |
| Deploy-Knopf an der TEST-Stage | Kopf von `main` (CI nicht rot/laufend) → `apex validate` → neue DB-Skripte → `apex import` (ganze App) |
| „DB-Skripte einspielen“ (TEST-Stage) | nur die neuen `db/NN_*.sql` des grünen main-Stands, ohne App-Import |
| Release auf TEST | wie Deploy, setzt zusätzlich die App-Version = Release-Version und liest sie zurück |
| Release auf PROD („Nach Prod“) | **genau der Commit, der für dieses Release auf TEST lief**; Version setzen + zurücklesen. Passt sie, ist der Nachweis **bestätigt**, sonst ⚠ |
| Smoke-Test (TW-200/202) | nach jedem Einspielen auf TEST automatisch (Testbenutzer + Ziel-URL an der Stage): Anmeldung, alle Seiten, ORA-/PLS-Fehler, IR ohne Spalten, Reload-Schleifen; im Headless-Browser zusätzlich JS-Fehler. Release nach PROD erst nach grünem Smoke-Test |
| „Stand aus Test-DB holen“ | `apex export -exptype APEXLANG` in einen Branch `apex/export-…` + Pull-Request (z. B. nach Klicks im Builder) |
| Lebenszeichen | Always Free stoppt eine DB nach 7 Tagen Leerlauf: KIKokon testet die Verbindung, wenn es länger als *n* Tage keinen Kontakt gab (Einstellungen, Standard 6, 0 = aus) |

Alle Aufträge laufen asynchron (Status läuft/ok/fehlgeschlagen an der Stage); verwaiste Aufträge gelten nach 45 Minuten
als fehlgeschlagen. Prod bekommt einen Stand nur über den Releaseplan.

### PR-Vorschauen auf apextest (TW-312)

- Im Backend/Portainer `APEX_PREVIEW_APP_ID_BASE` auf die erste von vier freien, zusammenhängenden App-IDs
  der APEX-Instanz setzen. Die IDs für Vorschauen reservieren und den Worker per Self-Update aktualisieren.
  Die Anwendung benötigt eine aktive APEX-Stage namens `apextest` mit Rolle TEST, Workspace, Parsing-Schema,
  Zugangsdaten und für den Vorschaulink eine Ziel-URL.
- Im KI-Dialog beim offenen Pull-Request **APEX-Vorschau erstellen** wählen. Der Worker validiert und importiert
  den in Forgejo gelesenen PR-Head in eine separate App. Der PR-Status zeigt die App-ID und den Link nach dem
  Import. Nach neuen Commits übernimmt **APEX-Vorschau aktualisieren** den neuen Head in dieselbe App.
- Der Import setzt die Dummy-Build-Options anhand der Stage-Modi `off`, `all` oder `list`. Für `list` wird
  die TW-Nummer aus der Build Option gelesen (z. B. Static ID `tw_story_312` oder Name `Story TW-312`).
  Auf Prod gilt `off`. Die Vorschau verwendet das Test-Parsing-Schema und spielt keine DB-Skripte ein.
- Beim Merge oder Schließen des PRs wird die Vorschau anhand von Workspace, App-ID und Vorschau-Alias
  gelöscht. Der Platz wird nach erfolgreicher Bereinigung frei. Bei einem vorübergehenden Fehler versucht
  KIKokon die Bereinigung erneut. Für die Löschung benötigt der Stage-Zugang das Recht für
  `APEX_INSTANCE_ADMIN.REMOVE_APPLICATION`.

### Feedback auf einer APEX-Vorschau-Stage (TW-309)

- Im APEX-Export die Build Option `TW_PREVIEW` mit Standardstatus **Exclude** anlegen.
  Der Import schaltet sie auf einer Stage mit `dummy_mode=all` ein.
- Auf der globalen Seite eine Region mit der Build Option `TW_PREVIEW` versehen und dort
  `<script src="/__tw/feedback.js" data-scope="stage-<UUID ohne Bindestriche>" defer></script>`
  mit dem Scope dieser Vorschau-Stage einbinden. Story-Bereiche mit dem HTML-Attribut
  `data-tw-story="TW-123"` markieren.
- Im nginx der APEX-Vorschau die drei `location`-Blöcke aus
  `scripts/preview-feedback.nginx.template` einbinden und die Variablen wie für die
  [Web-Vorschau](worker-setup.md#freigabelinks-für-web-vorschauen-tw-308) rendern.
  APEX lädt das Skript über die Region. Deshalb entfällt die `sub_filter`-Direktive in
  diesem Server-Block.

### Kundenfeedback für APEX-PR-Vorschauen (TW-323)

- Auf der globalen Seite des APEX-Exports in der Region mit Build Option `TW_PREVIEW`
  das Widget mit dem APEX-App-Alias laden:
  `<script src="/__tw/feedback.js" data-apex-alias="&APP_ALIAS." defer></script>`.
  Verwendet dieselbe App auch Stage-Freigaben, bleibt deren `data-scope="stage-…"` zusätzlich am Script-Tag.
  Der Worker aktiviert `TW_PREVIEW` in PR-Importen auch bei `dummy_mode=off` oder `list`.
  [Oracle-Referenz zu APP_ALIAS](https://docs.oracle.com/en/database/oracle/apex/24.2/htmdb/using-available-built-in-substitution-strings.html).
- Am nginx der APEX-Testinstanz `scripts/apex-pr-feedback.nginx.template` einbinden.
  Mit `envsubst '${TW_PREVIEW_FEEDBACK_UPSTREAM}'` nur die Backend-Origin ohne Pfad oder
  abschließenden Schrägstrich einsetzen. Die aktuelle `scripts/preview-feedback.js` nach
  `/etc/nginx/tw-preview/feedback.js` mounten. Bei gemeinsamer Nutzung mit Stage-Feedback
  die exakte Location für `/__tw/feedback.js` einmal einbinden.
  Der APEX-Host muss in `DEPLOY_ALLOWED_HOSTS` stehen.
- Nach Worker-Update und Import der Vorschau kann der PO im KI-Dialog beim offenen PR über
  **Freigabelinks** einen Kundenlink erstellen. Der Scope gilt für die importierte App
  und ihren Commit. Import eines anderen Commits, Bereinigung, Ablauf und Widerruf beenden
  die Feedback-Berechtigung. Das Story-Manifest enthält höchstens die Klick-Dummy-Story des PR-Tasks.

### DB-Skripte (`db/NN_*.sql`)

- Eingespielt werden nur Dateien nach dem Muster `db/NN_name.sql` (z. B. `db/01_datenmodell.sql`), aufsteigend nach Namen.
  Andere Dateien im Ordner (z. B. `02_excel_zu_sql.py`) zählen nicht.
- Sie laufen als DB-Benutzer der Stage mit `alter session set current_schema = <Parsing-Schema>`; jedes Skript in einem
  eigenen SQLcl-Lauf mit `whenever sqlerror exit failure`.
- Eingespielte Skripte stehen mit SHA-256 (CRLF = LF) in `<Parsing-Schema>.TW_SCHEMA_SCRIPTS`. Neue Skripte laufen genau
  einmal; ein **nachträglich geändertes, schon eingespieltes Skript bricht den Auftrag ab** – Änderungen gehören in ein
  neues, höher nummeriertes Skript.
- Beim Deploy/Release laufen sie nach `apex validate` und **vor** `apex import`, auf PROD mit demselben Commit wie auf TEST.
  Schlägt ein Skript fehl, wird die App nicht eingespielt; die Ausgabe (ORA-Fehler) steht am Auftrag.
- Ein Skript, das mittendrin scheitert, ist ggf. teilweise ausgeführt (DDL committet sofort). Korrektur als neues Skript
  oder – nur auf TEST – Objekte von Hand bereinigen und das Skript korrigieren, solange es noch nicht vermerkt ist.

## 3. Vorlage `CLAUDE.md` für APEX-Repos

```markdown
# CLAUDE.md – <App-Name> (Oracle APEX)

Die App liegt als **APEXlang** (`.apx`) im Ordner `apex/`, das Datenmodell als SQL in `db/`.

## APEXlang-Regeln
- Änderungen an der App nur im APEXlang unter `apex/` – nie als SQL-Export, nie im Builder ohne anschließenden Export.
- **Static IDs nie umbenennen oder löschen** (Regionen, Items, Buttons, Seiten-Aliase). Neue Elemente bekommen
  sprechende Static IDs (klein, mit Unterstrich).
- Seiten-IDs bleiben stabil.
- Nach jeder Änderung **`apex validate -input apex`**; nur ein fehlerfreier Stand wird committet.
- Fachregeln als Seitenvalidierungen/Prozesse in der App, nicht als neue DB-Constraints, außer das Konzept sagt es.

## Datenbank
- Schema-Änderungen nur additiv in neuen, nummerierten Skripten (`db/NN_….sql`); eingespielte Skripte nicht ändern.
- Keine Zugangsdaten, Wallets (`Wallet_*.zip`, `*.sso`, `*.p12`) oder Passwörter ins Repo.
```

## 4. Grenzen

- Eingespielt wird immer die **ganze App** (`apex import`), keine einzelnen Seiten.
- Fehler beim Einspielen der DB-Skripte gehen noch nicht automatisch an eine KI zurück: Die Ausgabe steht am Auftrag
  der Stage; für eine Korrektur den ORA-Fehler in den Task übernehmen (KI ändert das Skript, solange es noch nicht vermerkt ist).
- Die App-Version setzt der Worker über `apex_application_admin.set_application_version`. Kennt die APEX-Version
  das nicht, bleibt der Nachweis ⚠ mit der Fehlermeldung am Auftrag; eingespielt ist die App trotzdem.
