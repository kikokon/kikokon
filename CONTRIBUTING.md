# Mitwirken an KIKokon

*English version below: [Contributing to KIKokon](#contributing-to-kikokon).*

Danke für dein Interesse! Fehlermeldungen, Wünsche, Doku-Verbesserungen und Pull-Requests sind
willkommen. Diese Seite beschreibt, wie ein Beitrag sicher und nachvollziehbar in KIKokon gelangt.

## Lizenz

KIKokon steht unter der [EUPL 1.2](LICENSE). Mit einem Beitrag stellst du deinen Code unter
dieselbe Lizenz. Name, Logo und Markenassets sind ausgenommen, siehe [NOTICE](NOTICE) und
[TRADEMARKS.md](TRADEMARKS.md).

## Ablauf

1. **Issue zuerst** (bei größeren Änderungen): Beschreibe Fehler oder Wunsch über die
   Vorlagen unter *Issues → New issue*. So klären wir Umfang und Lösungsweg, bevor du Zeit investierst.
   Sicherheitslücken **nie** als Issue melden, sondern wie in [SECURITY.md](SECURITY.md) beschrieben.
2. **Fork & Branch:** Forke das Repository auf GitHub und arbeite in einem eigenen Branch
   (z. B. `fix/kalender-zeitzone`). Basis ist `main`.
3. **Kleine, fokussierte Commits** mit Sign-off (siehe [DCO](#dco-statt-cla)).
4. **Lokal prüfen** (siehe [Tests](#tests)).
5. **Pull-Request** gegen `main` öffnen und die Vorlage ausfüllen. Der Workflow „PR-Prüfung
   (GitHub)“ startet nach Freigabe durch einen Maintainer und prüft Sign-off, Backend und Frontend.
6. **Review:** Ein Maintainer prüft den PR (Pflicht-Reviewer über `CODEOWNERS`). Nach der Freigabe
   wird der PR in das Hauptrepository übernommen und erscheint danach auf GitHub als gemergt
   (siehe [Für Maintainer](#für-maintainer-übernahme-eines-pull-requests)).

## DCO statt CLA

Wir verlangen keine Lizenzvereinbarung (CLA). Stattdessen bestätigst du mit jedem Commit das
[Developer Certificate of Origin 1.1](https://developercertificate.org/): dass du den Beitrag
selbst geschrieben hast oder ihn unter der Projektlizenz einreichen darfst.

Dazu trägt jeder Commit eine Zeile `Signed-off-by:` mit deinem Namen und der E-Mail-Adresse des
Commit-Autors:

```bash
git commit -s -m "fix: Zeitzone im Kalender korrigieren"
# erzeugt: Signed-off-by: Erika Muster <erika@example.org>
```

Vergessen? Alle Commits des Branches nachträglich unterschreiben:

```bash
git rebase --signoff main
git push --force-with-lease
```

Die GitHub-Prüfung „DCO-Sign-off“ meldet jeden Commit ohne passenden Sign-off im PR.
Merge-Commits sind ausgenommen.

## Code-Stil

- **Backend:** Python 3.12, Django 5.2, Django Ninja (`/api/v1/...`). Migrationen müssen mit
  SQLite und PostgreSQL funktionieren und abwärtskompatibel sein (Spalten nicht ohne Default
  löschen oder umbenennen). YAML nur mit `yaml.safe_load()` lesen. Keine C-Extensions oder
  x86-spezifischen Binaries (der Betrieb läuft auch auf ARM64).
- **Frontend:** React, TypeScript, PrimeReact, Vite. `oxlint` ohne Fehler, `tsc --noEmit` ohne Fehler.
  Hinweise über `useNotify()` oder `<Message>` statt `alert`/`confirm`, Eingabefelder mit Icon über
  `IconField`/`InputIcon`, Beispieltexte nur als `placeholder`.
- **Konfiguration statt Konstanten:** Neue Schwellenwerte, URLs oder Intervalle gehören in die
  Systemeinstellungen bzw. Umgebungsvariablen. Keine IP-Adressen, Konten oder Hostnamen im Code,
  nur neutrale Platzhalter wie `example.org`.
- **KI-Aufrufe** laufen immer asynchron im Hintergrund, nie im HTTP-Request.
- **Keine Secrets** im Repository (Tokens, Passwörter, private Schlüssel).
- **Tests:** Neue Funktionen und Fehlerbehebungen bekommen einen Test.

## Tests

```bash
# Backend
cd backend
python manage.py check
python manage.py test

# Frontend (Lint, Typprüfung, Vitest, Build)
cd frontend
npm ci --legacy-peer-deps
npm run verify
```

Die Einrichtung der Entwicklungsumgebung beschreibt [docs/INSTALLATION.md](docs/INSTALLATION.md).

## Sprache der Commits

Commit-Nachrichten, Kommentare und Doku schreiben wir auf **Deutsch** im Stil
`typ(bereich): kurze Beschreibung`, z. B. `fix(kalender): Zeitzone korrigieren`
(Typen: `feat`, `fix`, `docs`, `test`, `refactor`, `chore`). Gehört der Beitrag zu einem
KIKokon-Task, steht dessen Schlüssel im Bereich, z. B. `feat(TW-123): …`.
Englische Commits nehmen wir ebenfalls an; der Maintainer kann sie bei der Übernahme belassen.

## Was die Automatik mit deinem PR macht – und was nicht

- Auf GitHub läuft nur der Workflow `.github/workflows/pr-check.yml` auf von GitHub gehosteten
  Runnern, ohne Secrets und nur mit Leserechten. Workflows aus Forks starten erst nach Freigabe.
- Die interne CI und die KI-Automatik von KIKokon führen Fremd-PRs nicht aus und mergen sie nicht.
  Übernommen wird nur nach einem menschlichen Review.

## Von Hand in der IDE mitarbeiten

Wer Tasks einer eigenen KIKokon-Installation von Hand umsetzen und trotzdem Review, Diff und Merge
in der App nutzen möchte, findet die Anleitung in
[docs/CONTRIBUTING-manuell.md](docs/CONTRIBUTING-manuell.md).

## Für Maintainer: Übernahme eines Pull-Requests

Das Hauptrepository liegt auf Forgejo, GitHub ist ein Push-Spiegel. Ein Merge direkt auf GitHub
würde vom nächsten Spiegel-Push überschrieben. Darum:

1. PR auf GitHub prüfen (Code, DCO-Prüfung, PR-Prüfung grün).
2. Branch ins Hauptrepository holen: `git fetch github pull/<N>/head:pr-<N>` und `git push origin pr-<N>`.
3. Auf Forgejo einen PR `pr-<N>` → `main` anlegen und die Forgejo-CI laufen lassen.
4. **Als Merge-Commit** mergen (kein Squash, kein Rebase), damit die Commit-SHAs erhalten bleiben.
5. Der Spiegel pusht `main` nach GitHub, GitHub markiert den PR als gemergt.

Ausführlich mit Sicherheitsregeln: [docs/BEITRAEGE_UEBERNEHMEN.md](docs/BEITRAEGE_UEBERNEHMEN.md).

---

# Contributing to KIKokon

Thank you for your interest! Bug reports, feature requests, documentation improvements and pull
requests are welcome. The project language is German; English issues and PRs are fine.

## License

KIKokon is licensed under the [EUPL 1.2](LICENSE). By contributing, you license your contribution
under the same terms. Name, logo and brand assets are excluded, see [NOTICE](NOTICE) and
[TRADEMARKS.md](TRADEMARKS.md).

## Workflow

1. **Open an issue first** for larger changes, using the templates under *Issues → New issue*.
   **Never** report security vulnerabilities as issues; follow [SECURITY.md](SECURITY.md).
2. **Fork and branch** from `main` (e.g. `fix/calendar-timezone`).
3. **Small, focused commits** with a sign-off (see [DCO](#dco-instead-of-a-cla)).
4. **Run the checks locally** (see [Tests](#tests-1)).
5. **Open a pull request** against `main` and fill in the template. The “PR-Prüfung (GitHub)”
   workflow runs after a maintainer approves it and checks sign-offs, backend and frontend.
6. **Review:** a maintainer reviews the PR (required reviewer via `CODEOWNERS`). After approval the
   PR is merged in the primary repository and then shows up as merged on GitHub.

## DCO instead of a CLA

We do not require a Contributor License Agreement. Instead, every commit certifies the
[Developer Certificate of Origin 1.1](https://developercertificate.org/) with a
`Signed-off-by:` line carrying your name and the commit author's e-mail address:

```bash
git commit -s -m "fix: correct calendar time zone"
```

Forgot it? Sign off all commits of your branch and force-push:

```bash
git rebase --signoff main
git push --force-with-lease
```

The “DCO-Sign-off” check reports every commit without a matching sign-off. Merge commits are exempt.

## Code style

- **Backend:** Python 3.12, Django 5.2, Django Ninja. Migrations must work on SQLite and PostgreSQL
  and stay backwards compatible. Parse YAML only with `yaml.safe_load()`. No C extensions or
  x86-only binaries (ARM64 is a supported target).
- **Frontend:** React, TypeScript, PrimeReact, Vite; no `oxlint` or `tsc --noEmit` errors; no native
  `alert`/`confirm` dialogs.
- **Configuration over constants:** no IP addresses, accounts or host names in code; use neutral
  placeholders such as `example.org`.
- **AI calls** always run asynchronously in a background worker.
- **No secrets** in the repository. **Tests** for new features and bug fixes.

## Tests

```bash
cd backend && python manage.py check && python manage.py test
cd frontend && npm ci --legacy-peer-deps && npm run verify
```

## Commit language

Commit messages are written in **German** as `type(scope): short description`
(`feat`, `fix`, `docs`, `test`, `refactor`, `chore`). English commit messages are accepted.

## What automation does with your PR

Only `.github/workflows/pr-check.yml` runs on GitHub-hosted runners, without secrets and with
read-only permissions. KIKokon's internal CI and AI automation never execute or merge external PRs;
merging always requires a human review. Maintainers follow
[docs/BEITRAEGE_UEBERNEHMEN.md](docs/BEITRAEGE_UEBERNEHMEN.md).
