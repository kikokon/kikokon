# Schnittstellen-Vertrag für den Kern-Worker

- [openapi.yaml](openapi.yaml): Schnittstelle zwischen KIKokon-Backend und Worker, Version 1
  (Status, Wecken, Modelle, Jobs, Repo, Worktree). Bewusste Abweichungen vom heutigen Stand stehen dort
  unter `x-abweichung`.
- [tests/](tests/): Vertragstests, die nur über HTTP mit dem Worker sprechen. Die Sprache des Workers
  spielt keine Rolle.

## Tests ausführen

Voraussetzung: Python 3.12, PyYAML und Git. Der Worker braucht ein **Wegwerf-Repo** mit eigenem `origin`,
einer `README.md` auf `main` und eingetragenem Git-Benutzer. Die Tests legen dort Zweige an und pushen.

```bash
cd contracts/worker/tests
CONTRACT_BASE_URL=http://127.0.0.1:8099 CONTRACT_TOKEN=... CONTRACT_REPO_PATH=/pfad/zum/repo \
  python -m unittest -v test_contract
```

| Variable | Bedeutung |
|---|---|
| `CONTRACT_BASE_URL` | Adresse des Workers. Ohne sie läuft nur die Prüfung des Vertrags selbst |
| `CONTRACT_TOKEN` | Token des Test-Workers |
| `CONTRACT_REPO_PATH` | Pfad des Wegwerf-Repos auf dem Worker |
| `CONTRACT_AGENT` | Kennung eines Agenten, den der Worker anbietet (Standard `claude`) |
| `CONTRACT_ORIGIN` | Git-Adresse des zugehörigen `origin`, für Tests mit fremden Commits |
| `CONTRACT_SAME_HOST=1` | Tests und Worker teilen das Dateisystem; Testdateien entstehen direkt statt über Prüfläufe |
| `CONTRACT_IDLE_FILE` | Datei mit dem Leerlaufzähler des Workers. Ohne sie entfallen die Tests zu `/wake` |
| `CONTRACT_KNOWN_DEVIATIONS` | Kennungen aus `x-abweichung`, die dieser Worker noch hat. Besteht ein solcher Test doch, schlägt er als überholt fehl |
| `CONTRACT_SKIP` | Gruppen auslassen: `jobs`, `repo`, `worktree` |
| `CONTRACT_ALLOW_REMOTE=1` | Erlaubt andere Adressen als den eigenen Rechner |

## Nicht abgedeckt

Schutzgeländer der Agenten, Neustart und geordnetes Beenden (`shutting_down`) während eines Jobs, Klonen von einem echten
Git-Server und Secret-Funde in früheren Commits prüft jeder Worker selbst. Für den Kern-Worker stehen diese Tests in [worker/tests](../../worker/tests/). Läufe mit
einem echten Modell deckt keine der Testreihen ab.
