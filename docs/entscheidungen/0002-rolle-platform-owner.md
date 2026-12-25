# ADR 0002: Rolle Platform Owner

- **Status:** Angenommen
- **Datum:** 2026-12-23
- **Entschieden von:** Projektleitung
- **Verweis:** Konzept-Thread „Plattform-Profile und Platform Owner“, Task TW-509

## Kontext

Plattform-Profile (ADR 0001) enthalten verbindliche technische Festlegungen. Es muss klar sein, wer
sie pflegt und wie weit diese Festlegungen gegenüber fachlichen Wünschen des Product Owners reichen.

## Entscheidung

- Es gibt die Rolle **Platform Owner** (technischer Schlüssel `PLATFORM_OWNER`, deutsche Bezeichnung
  „Plattformverantwortliche(r)“).
- Ein Admin weist die Rolle **pro Plattform-Profil** zu.
- Festlegungen der Plattformverantwortlichen im Profil sind **verbindlich**; der Product Owner kann
  sie nicht übergehen.
- Eine zusätzliche Security-Zustimmung zu Profiländerungen ist nicht vorgesehen.

## Folgen

- Rechteprüfung und Oberfläche brauchen die neue Rolle und die Zuordnung Rolle ↔ Profil.
- Konflikte zwischen PO-Wunsch und Profil werden über das Profil gelöst, nicht im einzelnen Task.
- Sicherheitsvorgaben, die für alle Profile gelten, liegen im Basisprofil (ADR 0004).
