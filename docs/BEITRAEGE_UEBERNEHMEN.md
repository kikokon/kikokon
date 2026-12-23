# Fremd-PRs sicher prüfen und übernehmen (TW-488)

Dieses Dokument richtet sich an Maintainer. Beitragende lesen [CONTRIBUTING.md](../CONTRIBUTING.md).

## Grundsatz

- **Forgejo ist das Hauptrepository**, GitHub ist nur ein Push-Spiegel von `main`. Auf GitHub wird
  nie gemergt und nie direkt gepusht; ein Merge dort würde vom nächsten Spiegel-Push überschrieben.
- **Fremdcode läuft nie auf dem Worker-Runner.** Der Self-hosted-Runner der Forgejo-CI hat Zugänge
  ins interne Netz (Worker, Registry, KIKokon-Webhooks). Fremde Beiträge werden zuerst auf GitHub
  in einer Sandbox ohne Secrets geprüft und erst nach menschlichem Review intern gebaut.
- **Die KI-Automatik übernimmt keine Fremd-PRs.** KIKokon mergt nur Pull-Requests, die es selbst
  für einen Task angelegt hat (`ai/tw-<Nr>`, Freigabe des aktuellen Head-Commits). Webhook-Ereignisse
  von PRs aus Forks werden ignoriert (`_is_fork_pull_request` in `backend/apps/cicd/services_forgejo.py`).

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

**Forgejo (`ci-cd.yml`):** Die PR-Jobs `backend-tests`, `frontend-tests` und `security-audit`
laufen nur, wenn `github.event.pull_request.head.repo.full_name == github.repository`, also für
Branches im eigenen Repository. Weil ein Fork die Workflow-Datei selbst mitbringt, ist diese
Bedingung nur eine zweite Linie. Die erste Linie sind die Forgejo-Einstellungen:

- Keine Selbstregistrierung, keine Konten für Außenstehende. Beiträge kommen über GitHub.
- Wer Schreibrechte bekommt, ist Maintainer. Forks im Forgejo-Repository nicht zulassen bzw.
  Workflows aus Forks nur nach ausdrücklicher Freigabe starten, falls die Forgejo-Version das anbietet.
- Der Runner-Label des Worker-Runners steht nur dem eigenen Repository bzw. der eigenen Organisation
  zur Verfügung (Runner auf Repository- oder Organisationsebene registrieren, nicht instanzweit).

## Merge-Weg Schritt für Schritt

Einmalig im lokalen Klon des Hauptrepositorys den Spiegel als zweites Remote eintragen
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
   git fetch github pull/<N>/head:pr-<N>
   git log --format='%h %an %s%n%(trailers:key=Signed-off-by)' main..pr-<N>
   git diff main...pr-<N> -- .forgejo .github scripts docker deploy   # CI-relevante Änderungen
   ```
   Ändert der PR `.forgejo/workflows/`, `scripts/ci_*` oder die Installationsskripte, besonders
   gründlich prüfen: Diese Dateien laufen im nächsten Schritt auf dem Worker-Runner.
3. **Forgejo-CI laufen lassen:** `git push origin pr-<N>` und auf Forgejo einen PR
   `pr-<N>` → `main` anlegen (Titel z. B. `GitHub #<N>: <Titel>`). Im PR-Text keine
   KIKokon-Task-ID und kein `#<Nr>` auf fremde Issues übernehmen, damit der PR nicht versehentlich
   mit einem Task verknüpft wird; die GitHub-Nummer als `GitHub-PR <N>` schreiben.
4. **Mergen als Merge-Commit** (kein Squash, kein Rebase), damit die Commit-SHAs des Beitrags
   unverändert in `main` landen.
5. **Spiegel:** Forgejo pusht `main` nach GitHub. GitHub erkennt die enthaltenen Commits und
   markiert den PR als gemergt. Danach `pr-<N>` auf Forgejo und lokal löschen.

Sind Nacharbeiten nötig, bittet der Maintainer im GitHub-PR darum. Eigene Korrekturen kommen als
zusätzlicher, unterschriebener Commit auf `pr-<N>`, nie durch Umschreiben der fremden Commits.

**Hinweis zum öffentlichen Repository:** Der Weg setzt voraus, dass das GitHub-Repository ein
Spiegel mit derselben Historie ist. Wird das öffentliche Repository als Export ohne Historie
befüllt (`scripts/export-public.sh`), lassen sich die PR-Commits nicht direkt mergen. Dann den
Beitrag mit `git format-patch main..pr-<N>` / `git am` (Autor und `Signed-off-by:` bleiben erhalten)
übernehmen und den GitHub-PR mit Verweis auf den Commit schließen.

## Sign-off bei internen Commits

Die DCO-Prüfung gilt für Pull-Requests auf GitHub. Interne Commits der Maintainer und der
KI-Automatik auf Forgejo brauchen keinen Sign-off; sie liegen beim Erstellen eines GitHub-PRs
bereits in `main` und gehören damit nicht zum geprüften Bereich `base..head`.
