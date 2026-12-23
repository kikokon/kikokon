## Zweck

<!-- Was ändert dieser Pull-Request und warum? Verweis auf das Issue, z. B. „Behebt #123“. -->

## Änderungen

<!-- Stichpunkte zu den wichtigsten Änderungen. Migrationen, neue Einstellungen oder
     Änderungen an CI, Skripten oder Docker-Dateien bitte ausdrücklich nennen. -->

## Tests

<!-- Welche Prüfungen hast du ausgeführt? Ergebnis wörtlich, z. B. „Ran 120 tests … OK“. -->

- [ ] `cd backend && python manage.py check && python manage.py test`
- [ ] `cd frontend && npm run verify`

## Checkliste

- [ ] Jeder Commit hat ein `Signed-off-by:` ([DCO](https://developercertificate.org/), `git commit -s`).
- [ ] Ich stelle den Beitrag unter die EUPL 1.2 (siehe `LICENSE`).
- [ ] Keine Secrets, Zugangsdaten, IP-Adressen oder personenbezogenen Daten im Code.
- [ ] Migrationen sind abwärtskompatibel und laufen mit SQLite und PostgreSQL (falls betroffen).
- [ ] Neue Funktionen bzw. Fehlerbehebungen haben Tests.
- [ ] Doku angepasst (falls nötig).

Details zu Ablauf, Code-Stil und DCO: `CONTRIBUTING.md` im Repository.
