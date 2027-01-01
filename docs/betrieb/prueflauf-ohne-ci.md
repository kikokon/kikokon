# Prüflauf vor dem Merge bei Repos ohne CI

Meldet Forgejo für den Stand eines Pull-Requests keine CI-Prüfung, gibt es keinen Nachweis, dass der
Stand geprüft wurde. KIKokon holt den Nachweis dann selbst: Der Worker führt die Prüfbefehle des
Projekts im Worktree des Tasks aus. Ohne grünen Prüflauf hält der Merge an.

## Ablauf

1. Am Projekt unter „Prüfbefehle“ einen Befehl pro Zeile eintragen (z. B. `npm test`). Zeilen mit `#` sind Kommentare.
2. Task umsetzen und „Freigeben“ (Push und Pull-Request).
3. Im Dialog „Mit KI umsetzen“ erscheint am Pull-Request „Prüfnachweis ohne CI“ mit dem Knopf „Prüflauf starten“.
   Der Automatiklauf startet den Prüflauf selbst.
4. Der Worker führt die Befehle der Reihe nach im Worktree aus. Der erste Fehler beendet den Lauf.
5. Bei grünem Prüflauf ist „PR mergen“ frei. Das Ergebnis steht mit Ausgabe am Pull-Request und als Kommentar am Task.

## Was als Nachweis zählt

- Der Nachweis gilt für genau einen Stand des Pull-Requests. Nach einem neuen Push braucht es einen neuen Prüflauf.
- Der Worktree muss auf dem Stand des Pull-Requests stehen und darf keine offenen Änderungen haben.
  Sonst gilt der Prüflauf als fehlgeschlagen („Erst Freigeben, dann erneut prüfen“).
- Hat ein Repo eine CI, zählt nur die CI. Ein Prüflauf ersetzt keine rote oder laufende CI.

## Ausnahmen

- **Bewusst ohne Nachweis mergen:** mit Begründung (mindestens 10 Zeichen), die am Task protokolliert wird.
  Nicht bei Release-Tasks: sie brauchen immer eine grüne CI oder einen bestandenen Prüflauf.
- **Abschalten:** Einstellungen → „Repos ohne CI: Merge nur mit bestandenem Prüflauf“. Für Release-Tasks bleibt die Pflicht.
- **Zeitlimit:** Einstellungen → „Prüflauf ohne CI: Zeitlimit (Minuten)“, Standard 20.

## Grenzen

- Die Prüfbefehle laufen auf dem Worker mit den Rechten des Worker-Kontos, wie jeder KI-Lauf dort auch.
  Sie stammen aus dem Projekt in KIKokon und sind damit durch den Schreibschutz der API geschützt.
- Der Prüflauf prüft den Zweig des Tasks, nicht das Ergebnis des Merges mit dem Zielbranch.
  Hat sich der Zielbranch bewegt, vorher „Mit main abgleichen“.
- Abhängigkeiten bereitet der Worker vor, soweit er sie erkennt (`requirements.txt`, `package.json`).

## Besser: eine CI im Repo

Der Prüflauf ist die Rückfallebene. Eine CI prüft jeden Push, auch den von Hand.
Vorlage für einen Minimal-Workflow: [`docs/vorlagen/forgejo-minimal-ci.yml`](../vorlagen/forgejo-minimal-ci.yml).
Sobald das Repo einen CI-Status meldet, entfällt der Prüflauf von selbst.
