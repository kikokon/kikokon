# ADR 0004: Erste Plattform-Profile und ihre Reihenfolge

- **Status:** Angenommen
- **Datum:** 2026-12-23
- **Entschieden von:** Projektleitung
- **Verweis:** Konzept-Thread „Plattform-Profile und Platform Owner“, Task TW-509

## Kontext

Nach ADR 0001 bis 0003 muss festgelegt werden, mit welchen Profilen begonnen wird und wer die
gemeinsamen Grundregeln pflegt.

## Entscheidung

Die ersten Profile entstehen in dieser Reihenfolge:

1. **Basisprofil** – gemeinsame Regeln für alle Profile; gepflegt von Security und Architekt.
2. **KIKokon** – Python/Django/Django Ninja und React/TypeScript/PrimeReact/Vite.
3. **Oracle APEX**.
4. **Jakarta EE + Angular**.

Jedes weitere Profil erbt vom Basisprofil.

## Folgen

- Sicherheits- und Architekturgrundsätze stehen an einer Stelle und gelten überall.
- KIKokon dient als erstes produktives Profil und Referenz für die folgenden.
- Die vorhandenen Vorlagen (z. B. `docs/vorlagen/jakarta-angular`) werden in die Profile überführt.
