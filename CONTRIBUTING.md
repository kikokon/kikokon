# Contributing to KIKokon

*Deutsche Fassung weiter unten: [Mitwirken an KIKokon](#mitwirken-an-kikokon).*

> **Note:** This documentation describes the upcoming version 0.2.1. Code and images will follow shortly. Until then, issues, questions and
> documentation fixes are welcome. The sections on code, tests and automated checks apply once the code is here.

Thank you for your interest! Bug reports, feature requests, documentation improvements and pull
requests are welcome. This page describes how a contribution gets into KIKokon safely and traceably.
Everyone taking part follows the [Code of Conduct](CODE_OF_CONDUCT.md). Questions and ideas belong in
[GitHub Discussions](https://github.com/kikokon/kikokon/discussions), bugs and concrete requests in issues.
Contributions in German are just as welcome as in English.

## License

KIKokon is licensed under the [EUPL 1.2](LICENSE). By contributing, you license your contribution
under the same terms. Name, logo and brand assets are excluded, see [NOTICE](NOTICE) and
[TRADEMARKS.md](TRADEMARKS.md).

## Workflow

1. **Open an issue first** for larger changes, using the templates under *Issues → New issue*, so we can
   agree on scope and approach before you invest time. **Never** report security vulnerabilities as
   issues; follow [SECURITY.md](SECURITY.md).
2. **Fork and branch:** fork the repository on GitHub and work on your own branch based on `main`
   (e.g. `fix/calendar-timezone`).
3. **Small, focused commits** with a sign-off (see [DCO](#dco-instead-of-a-cla)).
4. **Run the checks locally** (see [Tests](#tests)).
5. **Open a pull request** against `main` and fill in the template. The “PR-Prüfung (GitHub)”
   workflow runs after a maintainer approves it and checks sign-offs, backend and frontend.
6. **Review:** a maintainer reviews the PR (required reviewer via `CODEOWNERS`). After approval the
   change is applied to the primary repository with you as the author. It reaches GitHub with the next export, then the
   maintainer closes the PR with a reference to it
   (see [For maintainers](#for-maintainers-taking-over-a-pull-request)).

## DCO instead of a CLA

We do not require a Contributor License Agreement. Instead, every commit certifies the
[Developer Certificate of Origin 1.1](https://developercertificate.org/): that you wrote the
contribution yourself or have the right to submit it under the project license.

To do so, every commit carries a `Signed-off-by:` line with your name and the commit author's
e-mail address:

```bash
git commit -s -m "fix: correct calendar time zone"
# adds: Signed-off-by: Erika Muster <erika@example.org>
```

Forgot it? Sign off all commits of your branch and force-push:

```bash
git rebase --signoff main
git push --force-with-lease
```

The “DCO-Sign-off” check reports every commit without a matching sign-off. Merge commits are exempt.

## Code style

- **Backend:** Python 3.12, Django 5.2, Django Ninja (`/api/v1/...`). Migrations must work on SQLite
  and PostgreSQL and stay backwards compatible (never drop or rename columns without a default).
  Parse YAML only with `yaml.safe_load()`. No C extensions or x86-only binaries (ARM64 is a supported target).
- **Frontend:** React, TypeScript, PrimeReact, Vite; no `oxlint` or `tsc --noEmit` errors. Messages via
  `useNotify()` or `<Message>` instead of native `alert`/`confirm`, input fields with icons via
  `IconField`/`InputIcon`, example texts only as `placeholder`.
- **Configuration over constants:** new thresholds, URLs or intervals belong in the system settings or
  environment variables. No IP addresses, accounts or host names in code; use neutral placeholders
  such as `example.org`.
- **AI calls** always run asynchronously in a background worker, never inside the HTTP request.
- **No secrets** in the repository (tokens, passwords, private keys).
- **Tests:** new features and bug fixes come with a test.

## Tests

```bash
# Backend
cd backend
python manage.py check
python manage.py test

# Frontend (lint, type check, Vitest, build)
cd frontend
npm ci --legacy-peer-deps
npm run verify
```

Setting up a development environment is described in [docs/INSTALLATION.md](docs/INSTALLATION.md).

## Architecture decisions

[docs/mitentwickeln/architektur.md](docs/mitentwickeln/architektur.md) (German) gives an overview of the components and basic rules. If your change
affects architecture, roles and permissions, interfaces, data storage or operations for the long term, explain in the
pull request which alternatives you considered and why you chose this one.

## Commit language

Commit messages, comments and documentation are mostly written in **German** in the style
`type(scope): short description`, e.g. `fix(calendar): correct time zone`
(types: `feat`, `fix`, `docs`, `test`, `refactor`, `chore`). If the contribution belongs to a
KIKokon task, its key goes into the scope, e.g. `feat(TW-123): …`. English commit messages are
accepted; the maintainer may keep them as they are.

## Versions and changelog

The version number is defined once in `backend/VERSION`; the app and the release
images read it from there (`frontend/package.json` is kept in sync by a test). Notable changes go into
[CHANGELOG.md](CHANGELOG.md) under *Unreleased*. A release tag `vX.Y.Z` must match `backend/VERSION`,
otherwise the release image workflow stops.

Checklist for completing a release (maintainers):

1. `backend/VERSION` and the *Unreleased* section of [CHANGELOG.md](CHANGELOG.md) are updated.
2. **Review the roadmap and update its date:** check [docs/ROADMAP.md](docs/ROADMAP.md) and
   [docs/ROADMAP.de.md](docs/ROADMAP.de.md) against the open releases, the backlog and the concept threads,
   remove delivered topics and set *Last updated* / *Stand* in both files to the same date. A draft can be
   generated with `python manage.py roadmap_entwurf` (or *Settings → Public roadmap → Roadmap draft*).
   The public export stops if the roadmap is older than the latest release tag or older than 60 days.
3. Create the tag `vX.Y.Z` on the merged state.

## What automation does with your PR – and what it doesn't

- On GitHub only `.github/workflows/pr-check.yml` runs, on GitHub-hosted runners, without secrets and
  with read-only permissions. Workflows from forks only start after a maintainer approves them.
- KIKokon's internal CI and AI automation never execute or merge external PRs. Merging always
  requires a human review.

## Working manually in an IDE

If you want to implement tasks of your own KIKokon installation by hand and still use review, diff and
merge in the app, see [docs/mitentwickeln/tasks-von-hand.md](docs/mitentwickeln/tasks-von-hand.md) (German).

## For maintainers: taking over a pull request

KIKokon is developed in a private repository on Forgejo. The public repository on GitHub receives its state as an
export without the internal history. A merge directly on GitHub would be overwritten by the next export. Therefore:

1. Review the PR on GitHub (code, DCO check and PR check green).
2. Update with `git fetch github main`, fetch the branch with `git fetch github pull/<N>/head:pr-<N>` and apply its commits to a branch of the primary repository
   with `git format-patch` and `git am`. Author and sign-off are kept.
3. Open a PR for that branch on Forgejo, let the Forgejo CI run and merge it there as a merge commit (no squash).
4. The next export brings the change to GitHub. Then close the GitHub PR and name the version or the commit on GitHub that contains it.

Details and security rules: [docs/mitentwickeln/beitraege-uebernehmen.md](docs/mitentwickeln/beitraege-uebernehmen.md) (German).

---

# Mitwirken an KIKokon

> **Hinweis:** Die Dokumentation beschreibt die kommende Version 0.2.1. Code und Images folgen in Kürze. Bis dahin sind Issues, Fragen und
> Korrekturen an der Doku willkommen. Die Abschnitte zu Code, Tests und automatischen Prüfungen gelten, sobald der Code hier ist.

Danke für dein Interesse! Fehlermeldungen, Wünsche, Doku-Verbesserungen und Pull-Requests sind
willkommen. Diese Seite beschreibt, wie ein Beitrag sicher und nachvollziehbar in KIKokon gelangt.
Für alle Beteiligten gilt der [Verhaltenskodex](CODE_OF_CONDUCT.md). Fragen und Ideen gehören in die
[GitHub Discussions](https://github.com/kikokon/kikokon/discussions), Fehler und konkrete Wünsche in Issues.

## Lizenz

KIKokon steht unter der [EUPL 1.2](LICENSE). Mit einem Beitrag stellst du deinen Code unter
dieselbe Lizenz. Name, Logo und Markenassets sind ausgenommen, siehe [NOTICE](NOTICE) und
[TRADEMARKS.md](TRADEMARKS.md).

## Ablauf

1. **Issue zuerst** (bei größeren Änderungen): Beschreibe Fehler oder Wunsch über die
   Vorlagen unter *Issues → New issue* (die Vorlagen sind englisch, Meldungen auf Deutsch sind willkommen).
   So klären wir Umfang und Lösungsweg, bevor du Zeit investierst.
   Sicherheitslücken **nie** als Issue melden, sondern wie in [SECURITY.md](SECURITY.md) beschrieben.
2. **Fork & Branch:** Forke das Repository auf GitHub und arbeite in einem eigenen Branch
   (z. B. `fix/kalender-zeitzone`). Basis ist `main`.
3. **Kleine, fokussierte Commits** mit Sign-off (siehe [DCO](#dco-statt-cla)).
4. **Lokal prüfen** (siehe [Tests](#tests-1)).
5. **Pull-Request** gegen `main` öffnen und die Vorlage ausfüllen. Der Workflow „PR-Prüfung
   (GitHub)“ startet nach Freigabe durch einen Maintainer und prüft Sign-off, Backend und Frontend.
6. **Review:** Ein Maintainer prüft den PR (Pflicht-Reviewer über `CODEOWNERS`). Nach der Freigabe
   wird die Änderung mit dir als Autor in das Hauptrepository übernommen. Mit dem nächsten Export kommt sie nach GitHub,
   und der Maintainer schließt den PR mit einem Verweis darauf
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

## Architekturentscheidungen

Bausteine und Grundregeln stehen in [docs/mitentwickeln/architektur.md](docs/mitentwickeln/architektur.md). Prägt deine Änderung Architektur, Rollen
und Rechte, Schnittstellen, Datenhaltung oder Betrieb dauerhaft, dann beschreibe im Pull-Request, welche Varianten es gab
und warum du dich für diese entschieden hast.

## Versionen und Changelog

Die Versionsnummer steht nur in `backend/VERSION`; App und Release-Images lesen sie
dort (`frontend/package.json` hält ein Test synchron). Nennenswerte Änderungen kommen in
[CHANGELOG.md](CHANGELOG.md) unter *Unreleased*. Ein Release-Tag `vX.Y.Z` muss zu `backend/VERSION`
passen, sonst bricht der Workflow für die Release-Images ab.

Checkliste für den Release-Abschluss (Maintainer):

1. `backend/VERSION` und der Abschnitt *Unreleased* in [CHANGELOG.md](CHANGELOG.md) sind aktualisiert.
2. **Roadmap prüfen und Stand-Datum aktualisieren:** [docs/ROADMAP.de.md](docs/ROADMAP.de.md) und
   [docs/ROADMAP.md](docs/ROADMAP.md) mit offenen Releases, Backlog und Konzept-Threads abgleichen,
   Ausgeliefertes streichen und *Stand* / *Last updated* in beiden Dateien auf dasselbe Datum setzen. Einen
   Entwurf erzeugt `python manage.py roadmap_entwurf` (oder *Einstellungen → Benachrichtigungen und Außenauftritt →
   Roadmap-Entwurf*). Der öffentliche Export bricht ab, wenn die Roadmap älter als das letzte Release-Tag
   oder älter als 60 Tage ist.
3. Tag `vX.Y.Z` auf dem gemergten Stand setzen.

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
[docs/mitentwickeln/tasks-von-hand.md](docs/mitentwickeln/tasks-von-hand.md).

## Für Maintainer: Übernahme eines Pull-Requests

KIKokon entsteht in einem privaten Repository auf Forgejo. Das öffentliche Repository auf GitHub erhält den Stand als
Export ohne die interne Historie. Ein Merge direkt auf GitHub würde vom nächsten Export überschrieben. Darum:

1. PR auf GitHub prüfen (Code, DCO-Prüfung, PR-Prüfung grün).
2. Mit `git fetch github main` aktualisieren, den Branch mit `git fetch github pull/<N>/head:pr-<N>` holen und die Commits mit `git format-patch` und `git am` auf einen
   Branch des Hauptrepositorys übertragen. Autor und Sign-off bleiben erhalten.
3. Auf Forgejo einen PR für diesen Branch anlegen, die Forgejo-CI laufen lassen und dort als Merge-Commit mergen (kein Squash).
4. Der nächste Export bringt die Änderung nach GitHub. Danach den GitHub-PR schließen und die Version oder den Commit auf GitHub nennen, der sie enthält.

Ausführlich mit Sicherheitsregeln: [docs/mitentwickeln/beitraege-uebernehmen.md](docs/mitentwickeln/beitraege-uebernehmen.md).
