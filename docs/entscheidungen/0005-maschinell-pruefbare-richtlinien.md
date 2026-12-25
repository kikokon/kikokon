# ADR 0005: Maschinell prüfbare Richtlinien in offenen Formaten

- **Status:** Angenommen
- **Datum:** 2026-12-23
- **Entschieden von:** Projektleitung
- **Verweis:** Konzept-Thread „Plattform-Profile und Platform Owner“, Task TW-509

## Kontext

Richtlinien in Fließtext werden von Menschen und KI-Agenten unterschiedlich ausgelegt und lassen sich
nicht automatisch prüfen. Profile sollen außerdem außerhalb einzelner Installationen nutzbar und
gemeinsam pflegbar sein.

## Entscheidung

- Richtlinien in Profilen sind **maschinell prüfbar** und liegen in **offenen Formaten**, u. a.:
  `AGENTS.md` für Agentenanweisungen, W3C Design Tokens (Format 2025.10) für Gestaltung,
  Linter- und Semgrep-Regeln, ArchUnit für Architekturregeln, Policy as Code über CycloneDX-SBOMs
  und OpenRewrite-Rezepte für Migrationen.
- Profile stehen unter der **EUPL 1.2**.
- Das öffentliche Repository `kikokon/profiles` pflegt das KIKokon-Projekt. Beiträge Dritter kommen
  über Pull-Requests mit DCO-Sign-off, Secret-Scan und Review.

## Folgen

- Einhaltung wird in der CI und im Automatiklauf geprüft, nicht nur im Review.
- Profile sind zwischen Installationen austauschbar und versionierbar.
- Fremdbeiträge folgen denselben Regeln wie Beiträge zu KIKokon selbst (siehe `CONTRIBUTING.md`).
