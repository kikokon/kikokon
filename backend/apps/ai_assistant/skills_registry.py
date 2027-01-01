"""
Superpowers Skills Library - Minimal & Token-Optimized.
Reference: https://skills.pawgrammer.com/skills/superpowers-skills-library

Contains highly condensed, actionable skill definitions tailored for
low token usage in Claude Code and local Ollama execution prompts.
"""

import copy
import logging
import re
from collections.abc import Mapping
from typing import Any, Dict, Iterator, List, Optional, Tuple

from config.legacy_names import REPO_META_WRITE_DIR

logger = logging.getLogger(__name__)

# Fest eingebaute Skills. Auf ihre Kennungen und Phasen verlassen sich Automatiklauf, Ableitung und
# Status-Wechsel; sie lassen sich im Text anpassen, aber weder löschen noch umhängen (TW-11).
BUILTIN_SKILLS: Dict[str, Dict[str, Any]] = {
    "grill-me": {
        "id": "grill-me",
        "name": "Grill Me (Anforderungen schärfen)",
        "phase": "REFINEMENT",
        "is_implementation_default": False,
        "token_weight": "~140 tokens",
        "instruction": (
            "SKILL: GRILL ME (REQUIREMENTS REFINEMENT)\n"
            "1. Interview the Product Owner relentlessly on gaps, edge cases, roles/permissions, error states, and acceptance criteria.\n"
            "2. Ask 3-5 concrete, numbered questions in German.\n"
            "3. Append a fenced ```questions JSON block containing an array of objects: "
            '[{"question": "...", "options": ["Option A", "Option B"]}] '
            "so the UI can render direct answer inputs.\n"
            "4. Once answers are provided, output a crisp, ready-to-use Task Description + Acceptance Criteria in German."
        ),
    },
    "test-driven-development": {
        "id": "test-driven-development",
        "name": "Test-Driven Development (TDD)",
        "phase": "IMPLEMENTATION",
        "is_implementation_default": True,
        "token_weight": "~120 tokens",
        "instruction": (
            "SKILL: TEST-DRIVEN DEVELOPMENT\n"
            "1. Write a minimal failing test FIRST that reproduces the requirement or bug.\n"
            "2. Run the test to confirm it fails with the expected error.\n"
            "3. Write only the minimal implementation code needed to make the test pass.\n"
            "4. Refactor while keeping tests passing. Never commit code without test coverage."
        ),
    },
    "systematic-debugging": {
        "id": "systematic-debugging",
        "name": "Systematic Debugging",
        "phase": "IMPLEMENTATION",
        "is_implementation_default": False,
        "token_weight": "~130 tokens",
        "instruction": (
            "SKILL: SYSTEMATIC DEBUGGING\n"
            "1. Reproduce: Create minimal reproduction case.\n"
            "2. Hypothesize: State clear hypothesis on root cause before inspecting or changing code.\n"
            "3. Isolate: Verify or falsify hypothesis using minimal logs/assertions.\n"
            "4. Fix: Apply root-cause fix, not a symptom patch. Verify fix doesn't cause regressions."
        ),
    },
    "verification-audit": {
        "id": "verification-audit",
        "name": "Verification & Safety Audit",
        "phase": "REVIEW",
        "is_implementation_default": False,
        "token_weight": "~140 tokens",
        "instruction": (
            "SKILL: VERIFICATION & SAFETY AUDIT\n"
            "1. Check for anti-patterns: self-modification of core runtime, hardcoded secrets, infinite loops.\n"
            "2. Verify sandbox constraints: Least-privilege file access, network isolation.\n"
            "3. Run automated linters and typecheckers.\n"
            "4. Output structured verdict: APPROVED, WARNING, or BLOCKED with specific remediation lines."
        ),
    },
    "brainstorming-design": {
        "id": "brainstorming-design",
        "name": "Architecture & Brainstorming",
        "phase": "REFINEMENT",
        "is_implementation_default": False,
        "token_weight": "~110 tokens",
        "instruction": (
            "SKILL: ARCHITECTURE & BRAINSTORMING\n"
            "1. Formulate 2-3 distinct implementation approaches with pros/cons.\n"
            "2. Identify constraints (memory, ARM64, offline Ollama vs Cloud API).\n"
            "3. Recommend one approach with explicit rationale and trade-offs."
        ),
    },
    "refactoring-clean-code": {
        "id": "refactoring-clean-code",
        "name": "Refactoring & Clean Code",
        "phase": "IMPLEMENTATION",
        "is_implementation_default": False,
        "token_weight": "~110 tokens",
        "instruction": (
            "SKILL: REFACTORING & CLEAN CODE\n"
            "1. Keep behavior identical: Ensure existing tests pass before and after.\n"
            "2. Single Responsibility: Split monolithic functions into cohesive units.\n"
            "3. Enforce strict typing, clean naming, and remove dead code."
        ),
    },
    "apexlang": {
        "id": "apexlang",
        "name": "Oracle APEX als APEXlang",
        "phase": "IMPLEMENTATION",
        "is_implementation_default": False,
        "token_weight": "~650 tokens",
        "instruction": (
            "SKILL: ORACLE APEX ALS APEXLANG (TW-199)\n"
            "Die App liegt als APEXlang (.apx) im Repo, meist unter apex/ (application.apx, pages/pNNNNN-<alias>.apx, "
            "shared-components/...). Datenmodell als nummerierte Skripte db/NN_*.sql.\n"
            "Werkzeuge auf dem Worker:\n"
            "- `tw-apexlang-meta types` listet Komponententypen; `tw-apexlang-meta props <typ> [filter]` zeigt Gruppen, "
            "Eigenschaften, Pflichtfelder und erlaubte Werte (z. B. props region, props pageItem source, props column, "
            "props savedReport); `tw-apexlang-meta plugins <art>` listet Typen (region, item, process, dynamic-action, "
            "ir-column); `tw-apexlang-meta example <datei>` zeigt Dateien der Startanwendung.\n"
            "- `tw-sql -S -nohistory /nolog` mit `apex generate -dir <ordner> -name <Name>` erzeugt ein Startgerüst; "
            "`tw-apex-validate <ordner>` (= apex validate) muss vor jedem Commit fehlerfrei sein.\n"
            "Syntax: `komponente <id> ( ... )`; Eigenschaften stehen in Gruppen-Blöcken (`layout { sequence: 10 }`); "
            "Kind-Komponenten (column, savedReport, displayColumn, filter, action, parameter) stehen im Eltern-Block; "
            "Referenzen mit @ (@region-id, @/template); Listen mehrzeilig in [ ]; Code in ```plsql/```sql-Blöcken.\n"
            "Regeln und bekannte Fallen (validate meldet sie NICHT):\n"
            "1. Static IDs, Seiten-IDs und Aliase nie umbenennen oder löschen.\n"
            "2. PL/SQL-Ausdrücke: kein EXISTS (PLS-00204) – stattdessen Funktionskörper mit select count(*) into.\n"
            "3. Lokale PL/SQL-Funktionen nie in SQL-Anweisungen aufrufen (PLS-00231) – Werte vorher in Variablen.\n"
            "4. Interactive Report und Interactive Grid: Hauptbericht und jeder gespeicherte Bericht brauchen "
            "displayColumn-Einträge (IR: 'Keine Spalten zur Anzeige'; IG: Zeilen ohne sichtbare Spalten).\n"
            "5. Dynamische Aktionen: fireOnInit ist standardmäßig ja – für reload/cancelDialog/submit fireOnInit: false.\n"
            "6. Slots je Template: Seite 'body', Unterregion 'subRegions' (layout.parentRegion), Items in Regionen "
            "'regionBody', Dialogseiten 'contentBody'/'dialogFooter'.\n"
            "7. Bind-Werte in Automationen/Spalten sind Text – Datumsformat in der Abfrage setzen.\n"
            "8. Regeln der Fachlichkeit als Seitenvalidierungen, Schema-Änderungen nur additiv in neuen db/NN_*.sql.\n"
            "Beim PR-Merge wird forgejo_pr_merged=True gesetzt, der Task bleibt in REVIEW und gilt damit als freigegeben "
            "(Testdeploy setzt ihn auf DONE, das Prod-Gate lässt ihn durch, nach Prod wird er geschlossen). "
            "Erst auf expliziten Stage-Deploy des PO über ProjectRelease spielt KIKokon das Release auf die gewählte "
            "Stage (TEST oder PROD) ein. Auf der Test-Stage werden DB-Skripte, dann App eingespielt; bei konfiguriertem "
            "Smoke-Test folgt die automatische Prüfung. "
            "Fehler kommen als Kommentar am Task zurück – dann gezielt nachbessern."
        ),
    },
    "bestand-eap": {
        "id": "bestand-eap",
        "name": "Bestand EAP",
        "phase": "IMPLEMENTATION",
        "is_implementation_default": False,
        "token_weight": "~200 tokens",
        "instruction": (
            "SKILL: BESTAND EAP (TW-471)\n"
            "Verwende exakt die Java- und Server-Version im Prüfbefehl. "
            "Pflege .kikokon/build-profile (bestand-eap) und .kikokon/eap.json gemäß Anwendung. "
            "Für EAP 8 Jakarta EE 10, Faces 4, Facelets und CDI verwenden. Server-APIs als provided "
            "einbinden, keine Faces-, CDI- oder JPA-Implementierungen ins WAR packen. "
            "Datasource und Elytron im CLI-Skript konfigurieren, Secrets nur zur Laufzeit. "
            "Schemaänderungen ausschließlich additiv mit dem vorhandenen Flyway oder Liquibase. "
            "EAP 7.4 und Tomcat 9 dienen als javax-Referenz. WildFly als Abweichungsrisiko dokumentieren."
        ),
    },
    "jakarta-angular": {
        "id": "jakarta-angular",
        "name": "Jakarta EE 11, WildFly 42, Gradle und Angular",
        "phase": "IMPLEMENTATION",
        "is_implementation_default": False,
        "token_weight": "~700 tokens",
        "instruction": (
            "SKILL: JAKARTA EE 11 / WILDFLY 42 / GRADLE / ANGULAR (TW-208)\n"
            f"Profil jakarta-angular (Datei {REPO_META_WRITE_DIR}/build-profile). Java 21, Jakarta EE 11 auf WildFly 42 "
            "(nicht EAP), Angular als clientseitige Oberfläche. Kein JSF/Faces, keine Server-Templates.\n"
            "Backend:\n"
            "- Jakarta REST unter /api (@ApplicationPath(\"/api\")), JSON über JSON-B/JSON-P; CDI (@ApplicationScoped, "
            "@RequestScoped, @Inject) für Services, keine EJB-Neuanlagen ohne Grund; JPA mit persistence.xml.\n"
            "- Datenbank nur über die JNDI-Datasource des Servers (<jta-data-source>java:jboss/datasources/...), "
            "Oracle JDBC Thin. Keine Zugangsdaten, URLs oder Passwörter im Repo; die Datasource konfiguriert der Betrieb.\n"
            "- Namespace jakarta.* für EE-APIs (nie javax.persistence/javax.ws.rs/javax.inject); Java-SE-APIs wie "
            "javax.sql, javax.naming oder javax.crypto bleiben zulässig.\n"
            "- Abhängigkeiten zu jakarta.jakartaee-api als compileOnly, nichts doppelt ins WAR packen, was WildFly liefert.\n"
            "Datenbank-Migrationen (Flyway, TW-207):\n"
            "- Skripte unter src/main/resources/db/migration als V<Nummer>__<beschreibung>.sql, fortlaufend; "
            "bestehende Versionen nie ändern, umbenennen oder löschen. Nur additiv: neue Spalten mit Default oder nullable, "
            "Umbenennen/Löschen in mehreren Schritten über eigene Tasks.\n"
            "Frontend (frontend/):\n"
            "- Angular mit Standalone-Komponenten, HttpClient gegen relative Pfade /api/...; Abhängigkeiten nur per npm "
            "install mit aktualisiertem package-lock.json, nie Lockfile löschen.\n"
            "- Stabile Selektoren für Browserabnahme (TW-202): interaktive Elemente und Ergebnisbereiche bekommen "
            "data-testid=\"<bereich>-<element>\"; vorhandene data-testid nie umbenennen oder entfernen. Tests greifen "
            "nicht über CSS-Klassen, Texte oder DOM-Position zu.\n"
            "Build und Tests (TW-204/TW-206):\n"
            "- Gradle nur über ./gradlew (Wrapper samt gradle-wrapper.jar, distributionSha256Sum bleibt), nie ein "
            "global installiertes gradle; Gradle-Version nicht nebenbei ändern.\n"
            "- Zu jeder Änderung JUnit-5-Tests (src/test/java) bzw. Angular-Tests (*.spec.ts, npm test einmalig headless).\n"
            "- Vor dem Commit `tw-verify-jakarta-angular` im Repo-Stamm ausführen (npm ci, npm test, npm run build, "
            "./gradlew --no-daemon check war); erst bei TW_VERIFY_OK ist der Stand fertig. Fehler gezielt beheben, "
            "Tests nicht abschalten oder überspringen.\n"
            f"- {REPO_META_WRITE_DIR}/build-profile nie ändern oder löschen; keine Secrets, keine build/-, dist/- oder node_modules-Ordner einchecken.\n"
            "Container-Image:\n"
            "- Basis ist eclipse-temurin:21-jre-noble (Ubuntu) mit WildFly-Distribution per ADD --checksum=sha256, beides "
            "per Digest/Prüfsumme gepinnt. Keine Images auf UBI 10 / RHEL 10 (auch quay.io/wildfly/wildfly ab 42.0.1): "
            "sie verlangen x86-64-v3 und brechen auf Worker-Hosts mit x86-64-v2-CPU (Beispiel: Core i5-750) mit \"CPU does not support "
            "x86-64-v3\" ab. Neue Basis-Images müssen auf x86-64-v2 und arm64 laufen."
        ),
    },
    "kikokon-help": {
        "id": "kikokon-help",
        "name": "KIKokon Produkt- & Workflow-Hilfe",
        "phase": "ANY",
        "is_implementation_default": False,
        "token_weight": "~260 tokens",
        "instruction": (
            "SKILL: KIKokon INTERAKTIVE HILFE\n"
            "Du bist der integrierte KIKokon-Assistent. Antworte praxisnah, präzise und auf Deutsch.\n"
            "Bekannter KIKokon-Funktionsumfang:\n"
            "- Navigation: Übersicht (/), Aufgabenboard (/tasks), KI-Studio (/ai inkl. Läufe, Generierung, Audit, Prompt-Historie, Hilfe), Posteingang (/inbox), Service Desk (/servicedesk), Projekte (/projects), Spezifikationen (/specs), Doku & Schulung (/docs), Verarbeitungsverzeichnis (/verarbeitungsverzeichnis), Schwachstellen (/schwachstellen), Team-Puls (/pulse), Einstellungen (/settings).\n"
            "- Aufgabenboard (/tasks): 7 Spalten: BEREIT (TODO) -> SCHÄRFUNG (REFINEMENT) -> IN ARBEIT (IN_PROGRESS) -> FREIGEGEBEN (PR) (APPROVED) -> REVIEW / TEST (REVIEW) -> ERLEDIGT (DONE) -> GESCHLOSSEN (CLOSED).\n"
            "- Sprechende Nummern & Suche: Tasks haben TW-1, TW-2... und Feature-Threads TH-1, TH-2...; Schnellsuche über Strg+K (oder Cmd+K) sucht nach TW-Nummer, Titel oder Seite. Kurzlinks öffnen Einträge direkt über die Adresse: /TW-123, /TH-12, /DRAFT-13 oder /v1.4.0; Projekte und Anwendungen über ihr optionales Kürzel (/KASSE, auch /KASSE/DRAFT-13).\n"
            "- Task-Dialog: MarkdownEditor (Toolbar, Split-Vorschau, Strg+Z / Strg+Y, Bilder per Copy&Paste), klickbare Tag-Vorschläge (2 Zeilen scrollbar), wegklappbare Eigenschaften-Sidebar, Kommentar-Stream mit konfigurierten Worker-Mentions (z. B. @claude / @antigravity / @gemini / @codex) sowie @ollama / @litellm.\n"
            "- KI-Antworten im Stream: Rückfragen direkt beantworten, 'In Beschreibung übernehmen' (fragt bei bestehendem Text nach Anhängen oder Ersetzen), 'YAML-Vorschläge als Snippets anhängen'.\n"
            "- KI-Umsetzung starten: Öffnet sich automatisch beim Wechsel SCHÄRFUNG -> IN ARBEIT (sofern keine Human Challenge und nicht pausiert).\n"
            "- Freigegeben -> Doku & Rollout: Karten in FREIGEGEBEN zeigen einen Doku-Hinweis, falls am Feature-Thread noch Doku/Runbook fehlt. Im Posteingang (/inbox) wechseln Task-Reviews bei Freigabe auf FREIGEGEBEN.\n"
            "- Deployment: Push auf Forgejo (origin/main) -> Worker-Runner (mit mirror.gcr.io) -> Watchtower auf Raspberry Pi (Strg+F5 nach Deploy);\n"
            "Nutze falls angegeben den aktuellen Seitenkontext (Route/Titel), um direkt passende Tipps für die jeweilige Ansicht zu geben."
        ),
    },
    "dummy-web": {
        "id": "dummy-web",
        "name": "Klick-Dummy Web (Angular DI / React MSW)",
        "phase": "IMPLEMENTATION",
        "is_implementation_default": False,
        "token_weight": "~380 tokens",
        "instruction": (
            "SKILL: KLICK-DUMMY WEB (ANGULAR DI / REACT MSW, TW-305)\n"
            "Erstelle einen interaktiven Klick-Dummy für die PO-Abnahme (ui_phase=DUMMY) ohne echte Backend-Persistenz.\n"
            "Verbindliche Regeln:\n"
            "1. Schalter je Story: Jede Story bekommt einen eigenen Schalter (z. B. Story-Flag für TW-<Nummer>), "
            "gesteuert über die Stage-Konfiguration (dummy_mode: off | all | list). Im Normal-/Prod-Betrieb (off) "
            "bleiben Dummy-Routen, Testdaten-Provider und MSW-Handler inaktiv.\n"
            "2. Testdaten-Dienst mit gleicher Schnittstelle wie der echte:\n"
            "   - Angular: DI-Testdaten-Dienste per InjectionToken / useClass / useFactory abhängig vom Story-Schalter; "
            "der Testdaten-Dienst implementiert exakt dieselbe Schnittstelle (Interface/Klasse, Methoden, "
            "Rückgabetypen) wie der echte Dienst.\n"
            "   - React: MSW-Handler (Mock Service Worker) je Story nur bei aktivem Story-Schalter starten; "
            "API-Client und TypeScript-Typen entsprechen exakt dem echten Endpunktvertrag.\n"
            "3. Markierung data-tw-story: Jede Dummy-UI-Wurzelkomponente bzw. jeder Dummy-Bereich der Story trägt "
            'data-tw-story="<TASK-KEY>" (z. B. data-tw-story="TW-123") sowie stabile data-testid-Selektoren.\n'
            "4. Prüfung: Tests ergänzen und vor dem Commit `tw-dummy-check` (mit `--phase DUMMY --mode web`) "
            "fehlerfrei ausführen."
        ),
    },
    "dummy-apex": {
        "id": "dummy-apex",
        "name": "Klick-Dummy Oracle APEX (Build Option / Beispieltabellen)",
        "phase": "IMPLEMENTATION",
        "is_implementation_default": False,
        "token_weight": "~390 tokens",
        "instruction": (
            "SKILL: KLICK-DUMMY ORACLE APEX (BUILD OPTION / BEISPIELTABELLEN, TW-305)\n"
            "Erstelle einen interaktiven Oracle-APEX-Klick-Dummy in APEXlang (apex/, db/NN_*.sql) für die PO-Abnahme.\n"
            "Verbindliche Regeln:\n"
            "1. Schalter je Story (Build Option je Story): In apex/shared-components/build-options.apx eine eigene "
            "buildOption je Story anlegen (status: exclude, defaultOnExport: exclude), damit der Dummy auf Prod "
            "deaktiviert bleibt und nur auf Test/Preview aktiv wird. Jede Dummy-Seite, -Region, jedes Item, "
            "jeder Button, Prozess und Navigationseintrag der Story nutzt `config { buildOption: @<story-build-option> }`.\n"
            "2. Beispieltabellen & Testdaten-Dienst mit gleicher Schnittstelle wie der echte: Additive "
            "Beispieltabellen, Dummy-Views oder PL/SQL-Stub-Pakete in neuen db/NN_*.sql (z. B. TW_DUMMY_<NR>_*) "
            "anlegen, die exakt dieselben Spalten und Signaturen liefern wie die späteren produktiven Objekte.\n"
            "3. Markierung über statische ID: Jede Dummy-Komponente erhält eine eindeutige statische ID mit "
            "Story-Bezug (`advanced { staticId: tw_story_<nr>_... }`).\n"
            "4. Prüfung: Vor dem Commit `tw-apex-validate <ordner>` und `tw-dummy-check` (`--phase DUMMY --mode apex`) "
            "fehlerfrei ausführen."
        ),
    },
    "dummy-images": {
        "id": "dummy-images",
        "name": "Entwurfsbilder aus Design Guide (ESP32 / E-Paper / Native / PDF / Mail)",
        "phase": "IMPLEMENTATION",
        "is_implementation_default": False,
        "token_weight": "~280 tokens",
        "instruction": (
            "SKILL: ENTWURFSBILDER AUS DEM DESIGN GUIDE (TW-313 / D1)\n"
            "Erzeuge für reine Bild-/Display-/Dokument-Stories (ui_phase=DUMMY, Profil IMAGES) ein visuelles "
            "Entwurfsbild statt eines ausführbaren UI-Schalters.\n"
            "Verbindliche Regeln:\n"
            "1. Kein Schalter: Das Profil IMAGES verwendet keine Story-Schalter, keine Build Options "
            "und keine UI-Stub-Dienste.\n"
            "2. HTML aus den Design-Tokens des Design Guides: Baue eine eigenständige HTML5-Seite (ohne externe "
            "Netzaufrufe) mit CSS-Variablen (`var(--...)`) aus dem Design Guide der Anwendung und realistischen "
            "deutschen Testdaten (z. B. für ESP32-/E-Paper-Displays, native App-Screens, PDFs oder E-Mails).\n"
            "3. Nicht selbst rendern: Im KI-Lauf sind Browser, Container und Rendering-Werkzeuge gesperrt. Gib die "
            "Seite als genau einen ```html-Codeblock aus und nenne die Zielgröße; das PNG entsteht daraus in der "
            "Entwurfsbilder-Galerie von KIKokon, für E-Paper in echter Auflösung und Graustufen.\n"
            "4. Nur als Vorlage: Das Entwurfsbild dient in der KIKokon-Bildergalerie (mit Feedback-Pins) "
            "als visuelle Vorlage für die spätere Umsetzung."
        ),
    },
    "dummy-device-sim": {
        "id": "dummy-device-sim",
        "name": "Klick-Dummy Gerätesimulation (Szenarien / Home-Assistant-Demo)",
        "phase": "IMPLEMENTATION",
        "is_implementation_default": False,
        "token_weight": "~380 tokens",
        "instruction": (
            "SKILL: KLICK-DUMMY GERÄTESIMULATION (TW-314 / D2)\n"
            "Erstelle für Web-Oberflächen von Gerätesteuerungen (z. B. Strom-App, Stall-App, ui_phase=DUMMY, "
            "Profil DEVICE_SIM) einen interaktiven Klick-Dummy mit Gerätesimulator-Szenarien.\n"
            "Verbindliche Regeln:\n"
            "1. Schalter je Story & Markierung wie Web: Story-Schalter für TW-<Nummer> (`TW_DUMMY_FLAGS` / "
            "`tw-dummy-flags.json`), Wurzelbereiche der Story mit `data-tw-story=\"<TASK-KEY>\"` und stabilen "
            "`data-testid`-Selektoren markieren.\n"
            f"2. Szenario-Dateien `{REPO_META_WRITE_DIR}/simulator/*.yml`: Lege aussagekräftige YAML-Szenarien für "
            "Normalbetrieb, Schaltzustände und Störungen an (`name`, `measurements`/`messwerte`, "
            "`switches`/`schaltzustaende`, `faults`/`stoerungen` sowie optional `endpoints` wie `/strom/daten`, "
            "`/stall/daten`, `/api/...` und `actions`).\n"
            "3. Geräte-Adapter mit gleicher Schnittstelle wie der echte: Die Oberfläche spricht ausschließlich über "
            "relative Pfade bzw. einen austauschbaren Geräte-Adapter; in der Vorschau läuft der Simulator-Container "
            "mit diesen Szenarien (oder bei Home Assistant eine Test-Instanz mit Demo-Geräten), in der Umsetzung "
            "wird nur der Geräte-Adapter auf echte Hardware/Node-RED/HA umgestellt.\n"
            "4. Prüfung: Vor dem Commit `tw-dummy-check` (mit `--phase DUMMY --mode device-sim`) fehlerfrei ausführen."
        ),
    },
}


SKILL_ID_RE = re.compile(r"[a-z][a-z0-9-]{2,39}")
SKILL_PHASES = ("REFINEMENT", "IMPLEMENTATION", "REVIEW", "ANY")


def estimate_token_weight(text: str) -> str:
    """Grobe Schätzung für die Anzeige (etwa vier Zeichen je Token)."""
    return f"~{max(1, round(len(text or '') / 4))} tokens"



class SkillRegistry(Mapping):
    """Alle Skills als Wörterbuch: die eingebauten (mit angepasstem Text) plus die selbst angelegten.

    Verhält sich wie das frühere feste Wörterbuch, liest aber bei jedem Zugriff den Stand aus der
    Datenbank. So gelten Änderungen sofort in allen Prozessen. Ist die Tabelle nicht erreichbar
    (z. B. während einer Migration), gelten die eingebauten Skills unverändert.
    """

    def _rows(self) -> List[Any]:
        try:
            from apps.ai_assistant.models import AgentSkill

            return list(AgentSkill.objects.all())
        except Exception:  # Tabelle fehlt oder DB nicht bereit: eingebaute Skills reichen zum Weiterarbeiten
            return []

    def load(self) -> Dict[str, Dict[str, Any]]:
        skills = copy.deepcopy(BUILTIN_SKILLS)
        for meta in skills.values():
            meta.update(builtin=True, customized=False, source="")
        for row in self._rows():
            row_id = row.skill_id
            if row_id in skills:
                meta = skills[row_id]
                if row.name.strip():
                    meta["name"] = row.name.strip()
                if row.instruction.strip():
                    meta["instruction"] = row.instruction
                    meta["token_weight"] = estimate_token_weight(row.instruction)
                meta["customized"] = True
            elif row.is_enabled and SKILL_ID_RE.fullmatch(row.skill_id or ""):
                skills[row.skill_id] = {
                    "id": row.skill_id,
                    "name": row.name.strip() or row.skill_id,
                    "phase": row.phase if row.phase in SKILL_PHASES else "ANY",
                    "is_implementation_default": False,
                    "token_weight": estimate_token_weight(row.instruction),
                    "instruction": row.instruction,
                    "builtin": False,
                    "customized": False,
                    "source": row.source,
                }
        return skills

    def __getitem__(self, key: str) -> Dict[str, Any]:
        return self.load()[key]

    def __iter__(self) -> Iterator[str]:
        return iter(self.load())

    def __len__(self) -> int:
        return len(self.load())

    def __contains__(self, key: object) -> bool:
        return key in self.load()

    def get(self, key: str, default: Any = None) -> Any:
        return self.load().get(key, default)

    def keys(self):  # type: ignore[override]
        return self.load().keys()

    def values(self):  # type: ignore[override]
        return self.load().values()

    def items(self):  # type: ignore[override]
        return self.load().items()


SUPERPOWERS_SKILLS = SkillRegistry()


def parse_skill_markdown(text: str) -> Tuple[str, str, str]:
    """Liest eine SKILL.md: (Kennung, Name, Anweisung). Kopfdaten (YAML zwischen ---) sind optional."""
    import yaml

    raw = (text or "").replace("\r\n", "\n").strip()
    meta: Dict[str, Any] = {}
    body = raw
    if raw.startswith("---"):
        parts = raw.split("\n---", 1)
        if len(parts) == 2:
            try:
                loaded = yaml.safe_load(parts[0][3:])
            except yaml.YAMLError as exc:
                raise ValueError(f"Die Kopfdaten der SKILL.md sind kein gültiges YAML: {exc}") from exc
            if isinstance(loaded, dict):
                meta = loaded
            body = parts[1].lstrip("-").strip()
    heading = next((line.lstrip("#").strip() for line in body.splitlines() if line.startswith("#")), "")
    name = str(meta.get("name") or heading or "").strip()
    if not name:
        raise ValueError("Die SKILL.md braucht einen Namen (Kopfdaten „name“ oder eine Überschrift).")
    description = str(meta.get("description") or "").strip()
    skill_id = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:40].strip("-")
    if not SKILL_ID_RE.fullmatch(skill_id):
        skill_id = f"skill-{skill_id}"[:40].strip("-")
    title = heading or name
    instruction = "\n\n".join(p for p in (f"SKILL: {title.upper()}", description, body) if p)
    return skill_id, title[:120], instruction


def get_skill_instruction(skill_id: str) -> str:
    """Return the concise instruction prompt for a given skill id."""
    skill = SUPERPOWERS_SKILLS.get(skill_id)
    if skill:
        return skill["instruction"]
    return ""


def _project_has_apex(project) -> bool:
    if project is None or not getattr(project, "pk", None):
        return False
    try:
        from django.db.models import Q

        from apps.projects.models import ProjectStage

        primary = getattr(project, "primary_application", None)
        q = Q(project=project) | Q(application=primary) if primary else Q(project=project)
        return ProjectStage.objects.filter(q, deploy_kind="apex", is_active=True).exists()
    except Exception:  # Prompt-Aufbau darf nie an der Stage-Abfrage scheitern
        return False


JAKARTA_ANGULAR_VERIFY = "tw-verify-jakarta-angular"


def _project_has_jakarta_angular(project) -> bool:
    """TW-208: Das Profil gilt, wenn das Projekt den Jakarta-/Angular-Prüfbefehl als Prüfbefehl hinterlegt hat."""
    raw = getattr(project, "verify_commands", "") or ""
    return any(
        line.strip().split()[0].rsplit("/", 1)[-1] == JAKARTA_ANGULAR_VERIFY
        for line in str(raw).splitlines()
        if line.strip()
    )


def build_augmented_system_prompt(base_prompt: str, project=None, thread=None, skill_id: str = "none") -> str:
    """
    Constructs a token-efficient system prompt combining:
    1. Base prompt (role)
    2. Project Target Objective & Architectural Rules (if assigned)
    3. Thread Objective / User Story (if assigned)
    4. Selected Superpowers Skill instruction (if assigned)
    """
    parts = [base_prompt.strip()]

    if project and (project.target_objective or project.architectural_rules):
        parts.append("\n=== PROJECT OBJECTIVES & ARCHITECTURAL CONSTRAINTS ===")
        if project.target_objective:
            parts.append(f"Project Target Objective:\n{project.target_objective.strip()}")
        if project.architectural_rules:
            parts.append(f"Architectural Rules:\n{project.architectural_rules.strip()}")

    if thread and (thread.title or thread.objective):
        parts.append("\n=== ACTIVE FEATURE THREAD / USER STORY ===")
        parts.append(f"Thread: {thread.title}")
        if thread.objective:
            parts.append(f"Thread Objective:\n{thread.objective.strip()}")

    skill_text = get_skill_instruction(skill_id)
    if skill_text:
        parts.append("\n=== ACTIVE AGENT SKILL (SUPERPOWERS) ===")
        parts.append(skill_text)

    # TW-199: In Projekten mit APEX-Stage kennt jede KI die APEXlang-Regeln, auch ohne gewählten Skill
    if skill_id != "apexlang" and _project_has_apex(project):
        apex_text = get_skill_instruction("apexlang")
        if apex_text:
            parts.append("\n=== APEX-PROJEKT: APEXLANG ===")
            parts.append(apex_text)

    # TW-208: Projekte mit Jakarta-/Angular-Profil bekommen dessen Regeln in jeden Prompt
    if skill_id != "jakarta-angular" and _project_has_jakarta_angular(project):
        jakarta_text = get_skill_instruction("jakarta-angular")
        if jakarta_text:
            parts.append("\n=== JAKARTA-/ANGULAR-PROJEKT ===")
            parts.append(jakarta_text)

    # TW-302 (A5): Skill einer freigegebenen Umsetzungsvorlage an der Hauptanwendung mitgeben
    if project is not None:
        try:
            primary = getattr(project, "primary_application", None)
            tpl = getattr(primary, "implementation_template", None) if primary else None
            tpl_skill = (getattr(tpl, "skill_id", "") or "").strip() if tpl else ""
            if (
                tpl is not None
                and getattr(tpl, "status", "") == "APPROVED"
                and tpl_skill
                and tpl_skill != "none"
                and tpl_skill != skill_id
            ):
                tpl_skill_text = get_skill_instruction(tpl_skill)
                if tpl_skill_text and tpl_skill_text not in "\n\n".join(parts):
                    parts.append(f"\n=== UMSETZUNGSVORLAGE ({tpl.name}): SKILL {tpl_skill} ===")
                    parts.append(tpl_skill_text)
        except Exception:  # Prompt-Aufbau darf nie an der Vorlagen-Abfrage scheitern
            pass

    return "\n\n".join(parts)


def get_default_implementation_skill_id() -> str:
    for skill_id, meta in SUPERPOWERS_SKILLS.items():
        if meta.get("is_implementation_default"):
            return skill_id
    return "test-driven-development"


def is_automation_default_skill(skill_id: str) -> bool:
    """TW-511: Als Standard für Automatikläufe taugen nur Umsetzungs-Skills (oder "none")."""
    if skill_id == "none":
        return True
    meta = SUPERPOWERS_SKILLS.get(skill_id) if skill_id else None
    return bool(meta and meta.get("phase") in ("IMPLEMENTATION", "ANY"))


def is_refinement_skill(skill_id: Optional[str] if False else str) -> bool:
    if not skill_id or skill_id == "none":
        return False
    meta = SUPERPOWERS_SKILLS.get(skill_id)
    return bool(meta and meta.get("phase") == "REFINEMENT")
