# ADR 0008: Community-Beiträge: Sender- und Empfängerseite gemeinsam

- **Status:** Angenommen
- **Datum:** 2026-12-23
- **Entschieden von:** Projektleitung
- **Verweis:** Task TW-489, Task TW-509

## Kontext

Installationen von KIKokon sollen Verbesserungen an das Upstream-Projekt zurückgeben können. Das
betrifft zwei Seiten: die Installation, die einen Beitrag abgibt, und das Upstream-Projekt, das ihn
übernimmt. Werden beide getrennt gebaut, passen Format und Prüfungen nicht zusammen.

## Entscheidung

- **Senderseite** (Markierung eines Tasks als Beitrag, automatischer PR mit Export-Prüfung) und
  **Empfängerseite** (Prüfung und Übernahme beim Upstream) werden **gemeinsam** geplant und umgesetzt.
- Beim Upstream wird **nie automatisch gemergt**; jede Übernahme braucht ein menschliches Review.

## Folgen

- Beiträge durchlaufen vor dem Absenden dieselbe Export-Prüfung wie der öffentliche Export, damit
  keine privaten Bezüge abfließen.
- Die Übernahme beim Upstream folgt `docs/BEITRAEGE_UEBERNEHMEN.md`.
- Die KI-Automatik des Upstreams führt Fremd-PRs nicht aus und mergt sie nicht.
