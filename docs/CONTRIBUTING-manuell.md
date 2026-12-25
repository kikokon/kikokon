# Tasks von Hand in der IDE umsetzen

Diese Anleitung beschreibt, wie du einen KIKokon-Task **von Hand in deiner IDE** (z. B. VS Code,
IntelliJ, Cursor) umsetzt und trotzdem Diff, Pull-Request, CI und Merge in KIKokon nutzt, genau
wie bei einer KI-Umsetzung. Sie gilt für Mitwirkende mit Zugang zu einer KIKokon-Installation.
Für Beiträge über GitHub siehe [CONTRIBUTING.md](../CONTRIBUTING.md).

## Prinzip: die Worktree-Konvention

KIKokon (`backend/apps/ai_assistant/sandbox_service.py`, `TaskWorktreeService`) findet die
Änderungen eines Tasks über ein festes Git-Schema:

- **Branch:** `ai/tw-<Tasknummer>`, z. B. `ai/tw-72`
- **Worktree-Ordner:** `<Elternordner des Repos>/.kikokon-worktrees/<Repo-Name>-tw-<Tasknummer>`
  - Beispiel für den Klon `~/repos/mein-service`: `~/repos/.kikokon-worktrees/mein-service-tw-72`
  - Der frühere Ordnername `.threadweaver-worktrees` wird dauerhaft weiter erkannt (TW-505: dort
    liegen bestehende Task-Worktrees, der Ordner wird nicht verschoben). Existiert ein Worktree
    unter `.kikokon-worktrees`, hat er Vorrang; sonst entstehen neue Worktrees der KI weiter im
    früheren Ordner.
- **Repository:** der Klon unter dem *Repo-Pfad* der Anwendung bzw. des Projekts in KIKokon. Freigeben und Pushen laufen über den Worker. Liegt
  er auf einem Worker-Host, muss auch der Worktree dort liegen. Arbeite dann per Remote-IDE
  (z. B. VS Code Remote-SSH) auf dem Worker. Ein Worktree nur auf deinem eigenen PC ist für
  KIKokon nicht sichtbar.

Stimmen Branch und Ordner, zeigt KIKokon den **Diff** und die **geänderten Dateien** und bietet
**Freigeben (Pull-Request)** und **PR mergen** an. Unversionierte und nicht committete Dateien
im Worktree werden ebenfalls erkannt.

## Variante A: Worktree wie die KI (voller Review- und Merge-Weg)

### 1. Task auf „In Arbeit“ setzen

Ziehe den Task auf dem Board nach **IN ARBEIT** und wähle im Dialog
**„Manuell verschieben (ohne KI)“**. Bei *Abbrechen* bleibt der Task in seiner Spalte.

### 2. Worktree anlegen

Im Repository unter dem Repo-Pfad der Anwendung:

```bash
cd ~/repos/mein-service
git fetch origin
git worktree list                       # gibt es schon einen Worktree für tw-72? Dann diesen nutzen.
git worktree add -b ai/tw-72 ../.kikokon-worktrees/mein-service-tw-72 main
```

- Existiert der Branch schon: `git worktree add ../.kikokon-worktrees/mein-service-tw-72 ai/tw-72`.
- Basis ist der Branch, auf dem der Klon steht (meist `main`). Gehört der Task zu einem Release mit
  eigenem Zielbranch (z. B. Hotfix), zweige von diesem Branch ab.

### 3. In der IDE entwickeln und committen

1. Öffne den Worktree-Ordner in der IDE.
2. Setze die Änderungen um und führe die Prüfbefehle des Projekts aus
   (bei KIKokon selbst: `python manage.py test` und `npm run verify`).
3. Committe mit dem Task-Schlüssel:
   ```bash
   git add -A
   git commit -m "feat(TW-72): Beschreibung der Umsetzung"
   ```
   Nicht committete Dateien committet KIKokon beim Freigeben mit.

### 4. Diff prüfen, freigeben und mergen

1. Öffne in KIKokon den Task-Dialog **„KI-Umsetzung starten“**, ohne einen Lauf zu starten. Der
   Abschnitt **„Geschützter Worktree (ai/tw-72 → main)“** zeigt die geänderten Dateien und den
   vollständigen Diff gegen den Basisbranch.
2. Ziehe den Task nach **FREIGEGEBEN (PR)** und bestätige **„Freigeben & PR erstellen“**
   (oder im Task-Dialog **„Freigeben (Pull-Request)“**). KIKokon pusht `ai/tw-72` nach `origin`,
   legt den Pull-Request auf Forgejo an, und die CI prüft ihn.
3. Nach Review (Vier-Augen-Prinzip) und grüner CI: **„PR mergen“**. Der Task steht danach in
   **REVIEW / TEST** und wird erst über die Release-Freigabe des PO ausgerollt.
4. Steht der Worktree danach noch, entferne ihn: `git worktree remove ../.kikokon-worktrees/mein-service-tw-72`.

Ziehst du einen Task ohne KI-Lauf direkt von IN ARBEIT nach REVIEW / TEST, fragt KIKokon nach
(„Trotzdem ins Review“). Dabei entsteht **kein** Pull-Request. Für Code-Änderungen immer den Weg
über FREIGEGEBEN (PR) nehmen.

## Variante B: eigener Branch und eigener Pull-Request (ohne Worktree)

Wenn du in deinem normalen Klon arbeitest:

1. Task mit **„Manuell verschieben (ohne KI)“** nach IN ARBEIT setzen.
2. Eigenen Branch anlegen, mit Task-Schlüssel committen und pushen:
   ```bash
   git switch -c feature/tw-72-kurzname
   git commit -m "feat(TW-72): …"
   git push -u origin feature/tw-72-kurzname
   ```
3. Auf Forgejo einen Pull-Request gegen `main` anlegen und in die Beschreibung
   `KIKokon Task-ID: <UUID des Tasks>` schreiben. Über den Forgejo-Webhook verknüpft KIKokon den
   PR mit dem Task und vermerkt den Merge. Der Diff erscheint in diesem Fall nur auf Forgejo,
   nicht im Task-Dialog.

## Probelauf

Der Test `backend/apps/ai_assistant/tests_manual_worktree.py` spielt Variante A durch: Er legt den
Worktree mit den Befehlen aus Schritt 2 an, committet eine Änderung und prüft, dass KIKokon den
Worktree, die Änderung und den Diff erkennt und weiterverwendet.
