# Umsetzungsplan: verlässliche KI-Läufe, Modellauswahl und Automatiklauf

Stand: 7. Dezember 2026, Quellstand `main` = `d3c539e`.

## Grundlagen

Der Plan fasst drei Quellen zusammen:

- **A** – „Auffälligkeiten beim Abarbeiten von TH-29“ (Lauf mit der Google Antigravity CLI, 28 Punkte, im Plan als `A1`–`A28`).
- **C** – TH-30-Laufprotokoll und Übergabe (Codex-Lauf, unvollständig; Befunde im Plan als `C1`–`C7`, siehe Tabelle unten).
- **M** – Konzept TW-151 „Modellauswahl je Zweck für alle CLIs am Worker“.

Befunde aus dem Codex-Lauf, wie sie hier nummeriert sind:

| Nr. | Befund |
|---|---|
| C1 | `next-task` beachtet Task-Links, aber keine blockierenden Threads aus dem Konzeptplan |
| C2 | Gesamtstatus bleibt `PENDING`, obwohl der Lauf schon gestartet ist („Wartet“ und „Läuft“ sind nicht unterscheidbar) |
| C3 | Zeitlimit wird als `FAILED` gemeldet, obwohl Code und grüne Tests im Worktree liegen; ein Lauf ohne Schreibrechte und ohne Änderung wird als `SUCCESS` gemeldet |
| C4 | Merge schließt den Task sofort; Test-Bereitstellung und Prod-Promotion sind davon nicht getrennt sichtbar |
| C5 | Worker-Profil und Kontingent: Lauf soll fest an ein Profil gebunden sein, bei Kontingentpause Stand behalten |
| C6 | Rückfragen und Freigaben brauchen Aufsicht, auch mobil („Wartet auf Antwort“ im Posteingang) |
| C7 | Kommentar aus der Vorprüfung („nur lesen“) landete im Umsetzungsprompt und verhinderte die Umsetzung |

### Was schon erledigt ist (nicht mehr im Plan)

| Befund | Stand |
|---|---|
| A9 | Watchdog zählt CLI-Läufe als Aktivität (06.12.) – offen bleibt nur: Skript ins Repo (Paket 0.1) |
| A12 | SSH-Key-Rechte eingeengt (06.12.) |
| A15 | Release-Merges halten bei fehlendem CI-Status an (TW-118, `ec44ab2`) – auf dem Pi prüfen, ob dieser Stand läuft |
| A25 (Teil) | Worker macht vor `prepare` ein `git fetch` und zweigt von `origin/<base>` ab; Diff läuft gegen die Merge-Basis (#143) |
| A17 (Teil) | Kommentare des **eigenen** Tasks gehen in den Prompt (#149) |
| A1 (Teil) | Release-Gate mit Dialog „zuordnen / schnell anlegen / Planung“ (TW-116, TW-117) |

## Leitlinien

1. **Erst messen, dann automatisieren.** Solange ein Lauf fälschlich `FAILED` oder `SUCCESS` meldet, kann kein Automatiklauf darauf aufbauen. Deshalb kommen die Lauf-Ergebnisse (Phase 1) vor der Pipeline (Phase 5).
2. **Agent-Code einmal anfassen.** Modellauswahl (M), Leerlauf-Abbruch (A14, A21) und Fortschritt (A11) ändern dieselbe Stelle im Worker-Agenten. Sie werden gemeinsam umgebaut.
3. **Human-in-the-Loop bleibt.** Kein automatischer Merge und keine automatische Prod-Promotion. Ein vom PO gestarteter Automatiklauf legt bei grünem Ergebnis den PR selbst an und hält vor „PR mergen“. Außerhalb eines Automatiklaufs pusht KIKokon weiterhin nur über „Freigeben“.
4. **Projektregeln:** Migrationen nur `AddField` mit Default, neue Schwellenwerte in `SystemSettings` und auf der Einstellungsseite, KI-Läufe asynchron, keine nativen Browser-Dialoge.
5. **Nicht in den TH-30-Lauf hineinarbeiten.** `ai_assistant/router.py` und `tasks/overlap.py` sind dort die heißen Dateien. Jedes Paket hier ist ein eigener kleiner PR auf aktuellem `main`.

## Reihenfolge im Überblick

| Phase | Inhalt | Deckt ab | Umfang |
|---|---|---|---|
| 0 | Agent und Watchdog ins Repo, ehrlicher `/status` | A9, Voraussetzung für 1 und M | klein |
| 1 | Verlässliche Läufe: Agent-Jobs, Leerlauf-Abbruch, Ergebnis-Bewertung, „Läuft“ | A10, A11, A14, A21, C2, C3 | groß |
| 2 | Modellauswahl je Profil (TW-151) und fester Worker pro Lauf | M, C5 | mittel |
| 3 | Richtige Basis und richtiger Zielbranch, Merge-Prüfung, neutraler Abgleich | A22, A24, A28 | klein–mittel |
| 4 | Kontext und Konzept-Ableitung | A1, A4, A5, A6, A16, A17, A19, A27, C7 | mittel |
| 5 | Überschneidung reibungsärmer | A2, A18, A20, A23 | mittel |
| 6 | Automatiklauf (serverseitige Pipeline) mit Rückfragen | A3, A26, C1, C4, C6 | groß |
| 7 | Sicherheit und Betrieb | A7, A8, A13, A15 | mittel |

Schnelle Einzelkorrekturen, die sofort und unabhängig gehen (je ein kleiner PR): **3.2** (Merge-Prüfung wartet auf Forgejo), **3.3** (neutraler Abgleich-Prompt), **4.5** (Skill beim Start umstellen), **5.2** (Doku-Dateien), **5.3** („bewusst parallel“ in beide Richtungen).

---

## Phase 0 – Fundament

### 0.1 Agent und Watchdog versionieren
- `imac-worker-agent.py` (liegt nur unter `/usr/local/bin/` auf dem Worker-Host) und das Watchdog-Skript nach `scripts/imac-worker/` übernehmen, mit Installationsskript nach dem Muster von `install-imac-worker-preview-routes.sh`.
- `/status` meldet echte CLI-Versionen (heute fest „2.1.197“, installiert ist 2.1.332) und eine Fähigkeitsliste (`capabilities: ["jobs", "model", "idle_exit"]`). Das Backend richtet sich danach und bleibt mit einem alten Agenten lauffähig.
- **Fertig, wenn:** Agent auf dem Worker-Host aus dem Repo installiert ist, `/status` unter 0,8 s antwortet und Schlafen/Aufwecken wie in der INVENTAR-Checkliste geprüft sind.

## Phase 1 – Verlässliche Läufe

### 1.1 Agent-Jobs statt langer HTTP-Antwort
- Heute wartet das Backend bis zu 20 Minuten auf eine einzige HTTP-Antwort. Daher kommen „Read timed out“ (A14) und „Antwort nach 550 s nicht eingegangen“ (TH-30).
- Neu: `POST /execute` startet einen Job und antwortet sofort mit einer Job-ID. `GET /jobs/{id}` liefert Zustand, letzte Ausgabezeilen, geänderte Dateien und am Ende das Ergebnis. Der Job-Zustand liegt auf dem Worker-Host in einer Datei und übersteht einen Agent-Neustart.
- Das Backend fragt im Hintergrund-Worker ab. Nach einem Backend-Neustart nimmt es offene Jobs anhand der gespeicherten Job-ID wieder auf, statt sie nach der Frist als fehlgeschlagen zu werten.
- **Fertig, wenn:** ein Lauf einen Backend-Neustart übersteht und kein Lauf mehr an einem HTTP-Zeitlimit scheitert.

### 1.2 Leerlauf-Abbruch für hängende CLIs (A14, A21)
- Der Agent beobachtet Ausgabe und Dateiänderungen im Worktree. Kommt nach einer einstellbaren Ruhezeit (90 s, in `SystemSettings` einstellbar) nichts mehr und der Prozess läuft noch, beendet er ihn sauber (erst `SIGTERM`, dann `SIGKILL`) und meldet den Ausgang „CLI hing nach getaner Arbeit“.
- Gilt für alle CLIs, wirkt vor allem gegen den `qemu-x86_64`-Hänger bei `agy -p`. Spart rund 15 Minuten pro betroffenem Lauf.
- **Fertig, wenn:** ein künstlich hängender Prozess nach der Ruhezeit beendet wird und der Lauf nicht als `FAILED` endet, wenn ein Ergebnis vorliegt.

### 1.3 Ergebnis getrennt bewerten (C3)
- Am Lauf getrennt speichern (neue Felder, `AddField` mit Default): **CLI-Ausgang** (`OK`, `ZEITLIMIT`, `HING`, `KEINE_SCHREIBRECHTE`, `FEHLER`), **Änderungen im Worktree** (ja/nein, Anzahl Dateien), **Testnachweis** (falls gemeldet).
- Daraus ergibt sich der Status:
  - Zeitlimit oder Hänger **mit** Änderungen → `WARNING` „Ergebnis vorhanden, CLI nicht sauber beendet“, mit Knopf „Abschlusslauf auf demselben Stand“.
  - Umsetzungslauf mit `OK`, aber **ohne** Änderungen → `WARNING` „Keine Änderung im Worktree“ (statt `SUCCESS`).
  - Meldet die CLI fehlende Schreibrechte (read-only Sandbox) → `FAILED` mit genau diesem Grund.
- **Fertig, wenn:** die drei Fälle aus TW-133, TW-137 und dem TH-30-Lauf `cf5306a9` in Tests nachgestellt sind und richtig eingestuft werden.

### 1.4 „Wartet“ und „Läuft“ unterscheiden, Fortschritt zeigen (A10, A11, C2)
- Neues Feld `phase` am Lauf: `WARTET` (Warteschlange), `LAEUFT`, `WARTET_AUF_ANTWORT`. Der Status `PENDING` bleibt für bestehende Abfragen erhalten.
- Aus den Job-Daten entstehen Zwischenschritte („3 Dateien geändert“, „Tests laufen“), höchstens einer pro Minute.
- Schläft der Worker, während ein Lauf `LAEUFT`: Hinweis im Lauf und automatisches Aufwecken.
- **Fertig, wenn:** Board und Run-Log „wartet“, „läuft seit …“ und den letzten Zwischenstand zeigen.

## Phase 2 – Modellauswahl (TW-151) und fester Worker

### 2.1 Modell je Worker-Profil
- Wie in TW-151 beschrieben: Profilfelder `model`, `fallback_model` (Claude), `reasoning_effort` (Codex); Rangfolge Profil → Config-Datei der CLI → Standard; Argument-Tabelle je CLI im Agenten; Prüfung des Modellnamens; `GET /models`; „Profil testen“; echtes Modell am Lauf.
- Baut auf 0.1 und 1.1 auf, weil derselbe Aufruf im Agenten umgebaut wird.
- Startbelegung laut PO: Umsetzung und Review mit Opus (oder Codex); Analyse, YAML und Sonstiges mit Sonnet.

### 2.2 Worker pro Lauf festlegen (C5)
- Ein Lauf (und später ein Automatiklauf) kann „nur dieses Profil“ verlangen. Dann gilt die globale Ausweichregel bei Kontingentfehlern für diesen Lauf nicht; er meldet stattdessen „Kontingentpause“ und behält Task, Worktree und Basis.
- Die Überschneidungsanalyse beachtet dieselbe Vorgabe.
- **Fertig, wenn:** ein Kontingentfehler bei festem Profil zu einer Pause mit „Erneut versuchen“ führt und nicht zu einem Wechsel der CLI.

## Phase 3 – Basis, Zielbranch, Merge-Prüfung

### 3.1 `release.target_branch` durchreichen (A28)
- `prepare`, `status`, `sync`, `approve` und das Anlegen des PR bekommen den Zielbranch des Releases (falls gesetzt), sonst wie bisher `origin/HEAD`. Der Worker nimmt `base_branch` schon an; es fehlt die Übergabe aus dem Backend und das PR-Ziel.
- **Fertig, wenn:** ein Task in einem Release mit `target_branch = "hotfix/…"` von diesem Branch abzweigt und sein PR dorthin zeigt. Das ist auch Voraussetzung für TW-125 bis TW-127 (Hotfix-Fälle).

### 3.2 Merge-Prüfung wartet auf Forgejo (A24)
- Meldet Forgejo direkt nach einem Push `mergeable = false` oder noch nichts, fragt das Backend bis zu etwa 20 s nach, bevor es „Konflikt“ meldet. Wartezeit in `SystemSettings`.

### 3.3 Abgleich-Prompt projektneutral (A22)
- Der feste Text mit Django-Migrationen und `npm run verify` entfällt. Die Prüfbefehle kommen aus dem Projekt bzw. der Ziel-Anwendung (neues Feld „Prüfbefehle“, leer = Hinweis „keine automatischen Prüfungen hinterlegt“). KIKokon selbst bekommt seine heutigen Befehle als Wert.
- Dieselben Prüfbefehle nutzt später Paket 7.3 (Prüflauf vor dem Merge bei Repos ohne CI).

## Phase 4 – Kontext und Konzept-Ableitung

### 4.1 Ergebnisse erledigter Blocker in den Prompt (A17)
- Zu jedem erledigten Task, der den aktuellen Task blockiert hat (`BLOCKS`), gehen Kommentare von Menschen und die letzte Lauf-Zusammenfassung gekürzt mit in den Prompt. Grenzen in `SystemSettings` (Anzahl Blocker, Zeichen).

### 4.2 Kommentare nach Zweck kennzeichnen (C7)
- Kommentar bekommt eine Art: `HINWEIS` (Standard), `ANWEISUNG`, `VORPRUEFUNG`. Ergebnisse lesender KI-Prüfungen werden als `VORPRUEFUNG` gespeichert und im Umsetzungsprompt als „Ergebnis der Vorprüfung, kein Auftrag“ ausgewiesen. So kann ein „nur lesen“ aus der Vorprüfung die Umsetzung nicht mehr stoppen.

### 4.3 Ziel-Struktur am Konzept bzw. Release (A19)
- Neues Textfeld „Ziel-Struktur“ (Ordner, App-Grenzen, Wiederverwenden oder Kopieren). Die Konzept-KI füllt es beim Ableiten aus, der PO bestätigt, und es geht in jeden Task-Prompt des Konzepts.

### 4.4 Prüfaufgaben als eigene Task-Art (A4)
- `task_kind`: `UMSETZUNG` (Standard) oder `PRUEFUNG`. Prüfaufgaben laufen lesend ohne Worktree, ihr Ergebnis wird als Kommentar und Lauf gespeichert, und sie lassen sich ohne PR abschließen. Sie zählen nicht als Blocker „ohne Code“ in der Übernahme-Prüfung.

### 4.5 Ableitung härten (A1, A5, A6, A16, A27)
- Umsetzungs-Tasks bekommen beim Ableiten keinen Planungs-Skill. Zusätzlich: Beim Wechsel nach „In Bearbeitung“ stellt KIKokon einen Planungs-Skill auf den Standard-Umsetzungs-Skill um und sagt das an.
- Beim Ableiten wird ein Release-Entwurf vorgeschlagen und nach Bestätigung angelegt; alle abgeleiteten Tasks sind zugeordnet.
- Jeder Task bekommt seine Ziel-Anwendung (Repo). Genannte Dateipfade werden gegen dieses Repo geprüft; Treffer in einem anderen Repo des Projekts oder gar kein Treffer erscheinen als Warnung in der Ableitungs-Vorschau.

## Phase 5 – Überschneidung reibungsärmer

### 5.1 Analyse automatisch anstoßen (A2)
- Wechsel nach „In Bearbeitung“ ohne Analyse startet die Analyse selbst und merkt sich den gewünschten Statuswechsel. Nach einem konfliktfreien Ergebnis wird er ausgeführt, sonst erscheint die Entscheidung.

### 5.2 Doku-Dateien nur als Hinweis (A18)
- Dateimuster (Vorschlag `*.md`, einstellbar) blockieren nicht, sondern erscheinen als Hinweis. Eine Überschneidung zählt erst, wenn mindestens eine andere Datei gemeinsam ist.

### 5.3 „Bewusst parallel“ gilt in beide Richtungen (A20)
- Eine Entscheidung zwischen zwei Tasks wird für beide gespeichert.

### 5.4 Nachbesserung ohne neue Startkette (A20)
- Eine Nachbesserung auf dem bestehenden Worktree braucht keine neue Überschneidungsprüfung, solange die Berührungsfläche gleich bleibt. Vergrößert der Lauf sie, wird danach nachgeprüft.

### 5.5 Abgleich nach dem ersten Merge vorbereiten (A23)
- Wird ein „bewusst parallel“-Partner gemergt, startet für den anderen automatisch „Mit main abgleichen“ (lokal im Worktree). Gepusht wird weiterhin erst mit „Freigeben“.

## Phase 6 – Automatiklauf

### 6.1 Pipeline für einen Task (A3, A26)
- Serverseitiger Ablauf mit gespeichertem Zustand: Release prüfen → Überschneidung → „In Bearbeitung“ → Umsetzung → Ergebnis prüfen (Phase 1) → bei grünem Ergebnis Freigeben (Push und PR) → CI abwarten → **Halt: PR mergen**. Ist das Ergebnis nicht grün (Warnung, fehlender Testnachweis, Konflikt), hält der Lauf schon vor dem Freigeben. Test-Bereitstellung und Prod-Promotion löst er nie selbst aus.
- Hält nur bei Fehlern, Konflikten und Entscheidungen an. Jeder Halt nennt den Grund und die passenden Aktionen. Läuft unabhängig von einem Chat-Agenten und setzt nach einem Neustart fort.
- Neues Modell `AutomationRun` (Schritt, Task, Lauf-ID, Profil, Worktree, Basis, Halt-Grund). Pro Task und pro Konzept höchstens ein aktiver Lauf.

### 6.2 Automatiklauf für ein Konzept (C1)
- „Automatiklauf vorbereiten“ im Konzept-Thread zeigt Reihenfolge, Ziel-Release, Worker-Profil und Freigabepunkte. Die Reihenfolge entsteht aus Planschritten, Task-Links **und** blockierenden Threads; `next-task` wird entsprechend korrigiert.
- Vor jedem Task prüft das Backend Release, Status, Basis und offene Überschneidungen neu.

### 6.3 Rückfragen und Freigaben im Posteingang (C6)
- Braucht die KI eine Entscheidung, gibt sie ein strukturiertes Ergebnis ab und beendet den Aufruf. Der Lauf steht auf „Wartet auf Antwort“, der Posteingang zeigt eine Karte mit Befund und Optionen – auch am Handy.
- Die Antwort gilt für genau eine Frage; doppelte Antworten starten keinen zweiten Lauf. Danach startet ein neuer Aufruf mit demselben Worktree, der Frage und der Antwort.

### 6.4 Merge, Test-Stage und Prod getrennt zeigen (C4)
- Am Task und im Automatiklauf drei getrennte Zustände: gemergt, auf Test bestätigt, auf Prod bestätigt (aus den Deployment-Nachweisen von TW-119/TW-155). Ein geschlossener Task gilt nicht als Nachweis für Prod.
- Vorher klären: Laut TW-118 soll ein Release-Task nach dem Merge auf Review bleiben; die laufende Instanz hat TW-118 und TW-119 trotzdem geschlossen. Prüfen, ob der Pi den Stand `ec44ab2` oder neuer ausführt.

## Phase 7 – Sicherheit und Betrieb

### 7.1 Schreibende API-Aufrufe absichern (A13)
- Die Token-Prüfung gibt es schon (`KIKOKON_API_TOKEN`, `config/auth.py`); im Heimnetz-Modus ist sie nicht erzwungen. Vorschlag: Lesen bleibt im LAN offen, **schreibende** Aufrufe brauchen Token oder Sitzung. Das Frontend meldet sich dafür mit dem gewählten Benutzer an.
- Vom PO entschieden: Schreibende Aufrufe brauchen Token oder Anmeldung.

### 7.2 Lesende Diagnose auf dem Pi (A8)
- Kleiner Dienst auf dem Pi mit fester Befehlsliste (`docker ps`, Ports, Stack-Status, ausgewählte Dateien lesend), Token-geschützt, ohne freie Befehle. KIKokon bietet ihn Prüfaufgaben (4.4) als Werkzeug an. Eintrag in `INVENTAR.md`.

### 7.3 Prüflauf vor dem Merge bei Repos ohne CI (A15)
- Hat ein Repo keinen CI-Status, führt der Worker die hinterlegten Prüfbefehle (3.3) im Worktree aus und speichert das Ergebnis als Nachweis. Ohne Nachweis hält der Merge an. Zusätzlich eine Vorlage für einen Minimal-Workflow.

### 7.4 Repo-Hygiene (A7)
- Pro Repo ein Hauptbranch; Live-Stand der Portainer-Stacks zurück ins Repo. Für `temperatursteuerung` mit TW-138 begonnen; Rest ist Handarbeit je Repo, kein KIKokon-Code.

---

## Zuordnung Befund → Paket

| Befund | Paket | | Befund | Paket |
|---|---|---|---|---|
| A1 | 4.5 | | A17 | 4.1 |
| A2 | 5.1 | | A18 | 5.2 |
| A3 | 6.1 | | A19 | 4.3 |
| A4 | 4.4 | | A20 | 5.3, 5.4 |
| A5 | 4.5 | | A21 | 1.2 |
| A6 | 4.5 | | A22 | 3.3 |
| A7 | 7.4 | | A23 | 5.5 |
| A8 | 7.2 | | A24 | 3.2 |
| A9 | 0.1 | | A25 | erledigt |
| A10 | 1.4 | | A26 | 6.1 |
| A11 | 1.4 | | A27 | 4.5 |
| A12 | erledigt | | A28 | 3.1 |
| A13 | 7.1 | | C1 | 6.2 |
| A14 | 1.1–1.3 | | C2 | 1.4 |
| A15 | 7.3 | | C3 | 1.3 |
| A16 | 4.5 | | C4 | 6.4 |
| | | | C5 | 2.2 |
| | | | C6 | 6.3 |
| | | | C7 | 4.2 |

## Verhältnis zum laufenden TH-30

- TH-30 steht nach TW-119 an einer sauberen Grenze (TW-120 nicht gestartet). Offen dort: TW-120 bis TW-127, die Prod-Promotion von TW-119, außerdem TW-128 und TW-129.
- Phase 0 bis 2 ändern vor allem den Agenten, `worker_service.py` und das Lauf-Modell. Sie berühren die TH-30-Tasks kaum und machen deren weitere Läufe verlässlicher. Empfehlung: **Phase 0–2 vor TW-120**.
- Paket 3.1 (Zielbranch) sollte vor TW-125 bis TW-127 fertig sein.
- TW-128 und TW-129 (KI-Start nach Status) gehen in Paket 6.1 auf: Die Pipeline braucht dieselbe Regel im Backend.

## Entscheidungen des PO (7. Dezember 2026)

Diese Fassung im Repo ist verbindlich.

1. **Umsetzung:** Alles direkt als PRs auf Forgejo, keine Board-Tasks.
2. **Reihenfolge:** TH-30 ist ab TW-120 pausiert, bis Phase 0 bis 2 fertig sind.
3. **Automatiklauf:** Bei grünem Ergebnis legt er den PR selbst an und hält erst vor „PR mergen“. Die Prod-Freigabe bleibt immer beim PO.
4. **API-Absicherung (7.1):** Schreibende API-Aufrufe brauchen Token oder Anmeldung.
5. **Leerlauf-Abbruch (1.2):** 90 s, einstellbar.
6. **Modelle (2.1):** Umsetzung und Review mit Opus (oder Codex); Analyse, YAML und Sonstiges mit Sonnet.
7. **Start:** Phase 0 und die fünf kleinen Korrekturen (3.2, 3.3, 4.5, 5.2, 5.3).
