# Handbuch veröffentlichen

Unter **Projekte** wählen ADMIN oder PRODUCT_OWNER beim Zielprojekt **Handbuch ins Repository übernehmen**.
Das Ziel ist das Repository der primären Anwendung mit Rückgriff auf die Projekteinstellungen.
Der Export umfasst alle abgeschlossenen, für das Handbuch freigegebenen Threads aus nicht archivierten Projekten.

1. Der Worker holt `origin/main` und liest die bisherige `docs/handbuch/README.md`.
2. Django führt `export_handbuch --output docs/handbuch` in einem temporären Verzeichnis aus.
   Der Index bestimmt, welche früher exportierten Seiten entfallen. Eigene Dateien bleiben erhalten.
3. Der Worker legt vom geprüften Stand einen Zweig `docs/handbuch-<datum>-<uhrzeit>-<kennung>` an.
   Bei identischem Inhalt meldet die Oberfläche, dass es keine Änderungen gibt.
4. Bei Änderungen nutzt der Worker die üblichen Prüfungen vor dem Commit und Push. Nach bestätigtem Push
   öffnet KIKokon den Pull-Request **Handbuch aktualisieren** gegen `main`. Die Oberfläche verlinkt den PR.

Ein Mensch prüft und mergt den PR. Nach dem Merge enthält der öffentliche Export `docs/handbuch/`.
Der Export-Scan prüft die Markdown-Dateien wie die übrigen Inhalte.
