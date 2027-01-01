# Fremd-PRs sicher prüfen und übernehmen

Dieses Dokument richtet sich an Maintainer. Beitragende lesen [CONTRIBUTING.md](../../CONTRIBUTING.md).

## Grundsatz

- **Forgejo ist das Hauptrepository**, das öffentliche GitHub-Repository erhält den Stand als
  [Export ohne Historie](oeffentlicher-export.md). Auf GitHub wird nie gemergt; ein Merge dort würde vom nächsten Export überschrieben.
- **Fremdcode läuft nie auf dem Worker-Runner.** Ein Self-hosted-Runner kann Zugang zu internen
  Diensten haben. Fremde Beiträge werden zuerst auf GitHub
  in einer Sandbox ohne Secrets geprüft und erst nach menschlichem Review intern gebaut.
- **Die KI-Automatik übernimmt keine Fremd-PRs.** KIKokon mergt nur Pull-Requests, die es selbst
  für einen Task angelegt hat (`ai/tw-<Nr>`, Freigabe des aktuellen Head-Commits). Webhook-Ereignisse
  von PRs aus Forks werden ignoriert (`_is_fork_pull_request` in `backend/apps/git_server/forgejo/webhooks.py`).

## Absicherung der CI

| Ort | Workflow | Läuft für Fremd-PRs | Runner | Secrets |
| --- | --- | --- | --- | --- |
| GitHub | `.github/workflows/pr-check.yml` | ja, nach Freigabe | von GitHub gehostet (`ubuntu-latest`) | keine, `contents: read` |
| Forgejo | `.forgejo/workflows/ci-cd.yml` | nein | Worker-Runner | ja |

**GitHub (`pr-check.yml`):** Trigger `pull_request` (nie `pull_request_target`), nur
`ubuntu-latest`, `permissions: contents: read`, keine `secrets.*`, `persist-credentials: false`.
Actions nur aus `actions/*` und per voller Commit-SHA gepinnt (`scripts/ci_build_pins.py` prüft das).
Der Job „DCO-Sign-off“ (`scripts/ci_dco_check.py`) meldet fehlende `Signed-off-by:` als
Fehler-Annotation und in der Job-Zusammenfassung.

Organisationseinstellungen auf GitHub, auf die sich der Workflow verlässt:

- Actions nur aus der eigenen Organisation und von GitHub erstellte Actions, Pinning per voller SHA.
- *Fork pull request workflows*: Freigabe für **alle** externen Beitragenden erforderlich.
- *Workflow permissions*: Standard „Read repository contents“, kein Anlegen/Freigeben von PRs durch Actions.
- Auf GitHub keine Self-hosted-Runner registrieren und keine Repository- oder Organisations-Secrets
  anlegen, die PR-Workflows erreichen könnten.

**Forgejo (`ci-cd.yml`, `public-export.yml`):** Die PR-Jobs `backend-tests`, `frontend-tests`,
`security-audit` und `public-export` laufen nur, wenn `github.event.pull_request.head.repo.full_name == github.repository`, also für
Branches im eigenen Repository. Weil ein Fork die Workflow-Datei selbst mitbringt, ist diese
Bedingung nur eine zweite Linie. Die erste Linie sind die Forgejo-Einstellungen:

- Keine Selbstregistrierung, keine Konten für Außenstehende. Beiträge kommen über GitHub.
- Wer Schreibrechte bekommt, ist Maintainer. Forks im Forgejo-Repository nicht zulassen bzw.
  Workflows aus Forks nur nach ausdrücklicher Freigabe starten, falls die Forgejo-Version das anbietet.
- Der Runner-Label des Worker-Runners steht nur dem eigenen Repository bzw. der eigenen Organisation
  zur Verfügung (Runner auf Repository- oder Organisationsebene registrieren, nicht instanzweit).

## Merge-Weg Schritt für Schritt

Einmalig im lokalen Klon des Hauptrepositorys das öffentliche Repository als zweites Remote eintragen
(nur zum Lesen, nie dorthin pushen):

```bash
git remote add github https://github.com/<organisation>/<repository>.git
git remote set-url --push github no-push   # verhindert versehentliche Pushes
```

Pro Pull-Request `<N>`:

1. **Auf GitHub prüfen:** Beschreibung und Diff lesen, besonders Änderungen an
   `.github/`, `.forgejo/`, `scripts/`, `docker/`, `deploy/`, Lockfiles und Migrationen.
   „DCO-Sign-off“ und „PR-Prüfung (GitHub)“ müssen grün sein. Den Fork-Workflow erst freigeben,
   wenn der Diff keine offensichtlichen Missbrauchsversuche enthält.
2. **Branch holen:**
   ```bash
   git fetch github main pull/<N>/head:pr-<N>
   git log --format='%h %an %s%n%(trailers:key=Signed-off-by)' github/main..pr-<N>
   git diff github/main...pr-<N> -- .forgejo .github scripts docker deploy   # CI-relevante Änderungen
   ```
   Ändert der PR `.forgejo/workflows/`, `scripts/ci_*` oder die Installationsskripte, besonders
   gründlich prüfen: Diese Dateien laufen im vierten Schritt auf dem Worker-Runner.
3. **Commits übertragen:** Beide Repositorys haben keine gemeinsame Historie, deshalb die Änderungen als Patches übernehmen.
   Autor und `Signed-off-by:` bleiben erhalten.
   ```bash
   git switch -c github-pr-<N> origin/main
   git format-patch --stdout github/main..pr-<N> | git am --3way
   ```
4. **Forgejo-CI laufen lassen:** `git push origin github-pr-<N>` und auf Forgejo einen PR
   `github-pr-<N>` → `main` anlegen (Titel z. B. `GitHub #<N>: <Titel>`). Im PR-Text keine
   KIKokon-Task-ID und kein `#<Nr>` auf fremde Issues übernehmen, damit der PR nicht versehentlich
   mit einem Task verknüpft wird; die GitHub-Nummer als `GitHub-PR <N>` schreiben.
5. **Mergen als Merge-Commit** (kein Squash), damit der Commit mit seinem Autor in `main` landet.
6. **Veröffentlichen:** Der nächste Export bringt die Änderung nach GitHub. Danach den GitHub-PR schließen, dabei die
   Version oder den Commit auf GitHub nennen, der sie enthält, und die Branches `pr-<N>` und `github-pr-<N>` löschen.

Sind Nacharbeiten nötig, bittet der Maintainer im GitHub-PR darum. Eigene Korrekturen kommen als
zusätzlicher, unterschriebener Commit dazu, nie durch Umschreiben der fremden Commits.

## Sign-off bei internen Commits

Die DCO-Prüfung gilt für Pull-Requests auf GitHub. Interne Commits der Maintainer und der
KI-Automatik auf Forgejo brauchen keinen Sign-off; sie liegen beim Erstellen eines GitHub-PRs
bereits in `main` und gehören damit nicht zum geprüften Bereich `base..head`.
