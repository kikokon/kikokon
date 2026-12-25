# ADR 0009: Übersicht der Automatikläufe – Sichtbarkeit und Warteschlange

- **Status:** Angenommen
- **Datum:** 2026-12-24
- **Entschieden von:** Admin (Antwort auf die KI-Rückfrage im Task)
- **Verweis:** Task TW-496 (Übersicht unter KI-Läufe → „Automatikläufe“), TW-411 (Dashboard-Karten)

## Kontext

TW-496 verlangte, dass Benutzer ohne Admin-Rolle nur die Automatikläufe ihrer Projekte sehen.
KIKokon kennt aber keine Zuordnung von Benutzern zu Projekten (kein Mitglieds- oder Besitzerfeld an
`Project`, `UserProfile` oder `Task`); alle angemeldeten Benutzer sehen alle Projekte.

Außerdem sollte ein Admin einen wartenden KI-Lauf „nach vorn ziehen“ können, falls die Warteschlange
eine Reihenfolge erlaubt.

## Entscheidung

- **Sichtbarkeit wie im übrigen System:** `GET /api/v1/automation/overview` zeigt allen angemeldeten
  Benutzern alle Task-, Konzept- und Release-Automatikläufe sowie die Warteschlange. Es gibt keine
  Einschränkung nach Projekt.
- **Steuern aus der Übersicht nur für ADMIN:** Pausieren (nur Release-Läufe), Fortsetzen, Abbrechen
  (`POST /api/v1/automation/overview/{kind}/{id}/action`) und das Herausnehmen eines wartenden KI-Laufs
  aus der Warteschlange (`POST /api/v1/automation/overview/queue/{id}/cancel`) verlangen die Rolle
  ADMIN. Die Aktionen direkt an Task, Konzept und Release behalten ihre bisherigen Rechte.
- **Kein „nach vorn ziehen“:** Die Warteschlange ist eine Datei-Sperre (`fcntl.flock` auf
  `.worker-cli-queue.lock`, siehe `cli_queue_slot()` in `ai_assistant/router.py`). Wartende Läufe sind
  blockierte Hintergrund-Threads; `flock` vergibt die Sperre ohne feste Reihenfolge. Die Übersicht zeigt
  deshalb die Ankunftsreihenfolge (`created_at`) als Position. Ein Umsortieren bräuchte eine echte
  Warteschlange mit Ticketnummern statt der Sperre und ist nicht Teil von TW-496.
- **Schwellen ohne neue Einstellung:** Als „hängt“ gilt ein aktiver Automatiklauf ohne Lebenszeichen seit
  `2 × RESUME_AFTER_SECONDS` (spätestens dann hätte die Wiederaufnahme ihn übernommen). Die Warnung zur
  Höchstwartezeit erscheint ab 80 % von `CLI_QUEUE_MAX_WAIT_MINUTES` (180 Min.). Beide Werte leiten sich
  aus den bestehenden Konstanten ab.

## Folgen

- Sobald KIKokon Projektmitgliedschaften kennt, muss die Übersicht für Nicht-Admins nach Projekt
  gefiltert werden (Stelle: `automation_overview.overview()`).
- Ein abgebrochener wartender Lauf wird `FAILED` mit `cli_outcome=ABGEBROCHEN`; der Hintergrund-Thread
  überspringt ihn, sobald er die Sperre erhält. Ein daran hängender Task-Automatiklauf hält wie bei
  einem fehlgeschlagenen KI-Lauf an.
- Release-Läufe ohne Projekt (reine Anwendungs-Releases) lassen sich nicht nach Projekt filtern; ihr Link
  führt zur Anwendungsübersicht.
