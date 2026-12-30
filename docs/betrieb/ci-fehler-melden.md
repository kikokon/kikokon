# Gescheiterte CI-Jobs an KIKokon melden

Forgejo gibt Job-Logs je nach Version nicht über die API heraus. Damit KIKokon trotzdem weiß, welcher Test gescheitert
ist, schickt der gescheiterte Job das Ende seines Logs selbst. Der Halt „CI abwarten“ zeigt dann die Namen der Tests und
einen kurzen Auszug, und „Erneut prüfen und nachbessern“ gibt beides an die KI weiter.

## Einrichten

Nötig sind `scripts/ci_log.sh` und `scripts/ci_report_failure.py` aus diesem Repository (bash und Python 3, sonst nichts)
sowie das Secret `WEBHOOK_SECRET` mit demselben Wert wie im Backend.

```yaml
env:
  KIKOKON_API_URL: https://kikokon.example.org/api/v1

jobs:
  tests:
    name: Tests
    # Pull-Requests aus Forks nicht ausführen, sie dürfen das Secret nicht sehen
    if: ${{ !github.event.pull_request || github.event.pull_request.head.repo.full_name == github.repository }}
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@<Commit-SHA>
      - name: Tests
        shell: bash
        run: |
          . scripts/ci_log.sh
          python manage.py test
      - name: Fehler an KIKokon melden
        if: failure()
        continue-on-error: true
        env:
          WEBHOOK_SECRET: ${{ secrets.WEBHOOK_SECRET }}
          CI_HEAD_SHA: ${{ github.event.pull_request.head.sha || github.sha }}
          CI_PR_NUMBER: ${{ github.event.pull_request.number }}
          CI_RUN_URL: ${{ github.server_url }}/${{ github.repository }}/actions/runs/${{ github.run_id }}
        run: python3 scripts/ci_report_failure.py --job "Tests"
```

`--job` muss genau dem `name` des Jobs entsprechen. Erkannt werden gescheiterte Tests von Django/unittest, Vitest, Rust und
`node --test`; sonst zeigt KIKokon die Fehlerzeilen, zum Beispiel von Compiler oder Linter.

## Was dabei gilt

- Die Meldung ändert das Ergebnis des Jobs nie, auch nicht, wenn KIKokon nicht erreichbar ist.
- KIKokon speichert nur den Auszug, nicht das Log: höchstens 30 Tests und 30 Zeilen je Job, 30 Tage lang.
- Bekannte Secrets des Jobs ersetzt schon das Skript, typische Zugangsdaten danach noch einmal KIKokon. Eigene
  Geheimnisse gehören trotzdem nie in ein Log.
- Ein Auszug gilt nur für genau den gemeldeten Commit. Nach einem neuen Push erscheint er nicht mehr.
- Die Meldung löst nichts aus: keinen Push, keinen Merge, keinen KI-Lauf. Die KI bekommt den Auszug als nicht
  vertrauenswürdige Daten gekennzeichnet, und erst, wenn ein Mensch die Nachbesserung startet.
