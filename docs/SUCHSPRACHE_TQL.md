# Suchsprache im Board (TQL)

Das Suchfeld im Board versteht neben freiem Text eine kleine Abfragesprache, angelehnt an Jira (JQL).
Sie wertet die geladenen Tasks im Browser aus. Beispiele und Felder zeigt auch die Hilfe am Suchfeld.

## Aufbau

- Vergleich: `feld operator wert`, zum Beispiel `status = REVIEW` oder `priority >= HIGH`
- Operatoren: `=`, `!=`, `~` (enthält), `!~`, `>`, `>=`, `<`, `<=`, `IN (...)`, `NOT IN (...)`, `IS EMPTY`, `IS NOT EMPTY`
- Verknüpfen: `AND`, `OR`, `NOT`, Klammern
- Schalter: `is:...` und `has:...`
- Text mit Leerzeichen in Anführungszeichen: `title ~ "neuer Filter"`

## Felder

| Feld | Bedeutung |
| --- | --- |
| `key`, `tw` | Task-Nummer, z. B. `key = TW-101` |
| `title`, `desc`, `text` | Titel, Beschreibung, alles zusammen |
| `status`, `priority` / `prio`, `category` / `cat`, `type` | Status, Priorität, Kategorie, Art (BUG, BRAINSTORM, STORY) |
| `project`, `thread`, `thread_status`, `release`, `stage` | Zuordnung |
| `tag` / `tags`, `link` / `links` | Tags, Verknüpfungen (Art wie `BLOCKS` oder Nummer des anderen Tasks wie `TW-139`) |
| `device`, `skill`, `points` / `sp` | Zielsystem, Skill, Story Points |
| `created` (auch `angelegt`) | Anlagedatum |
| `updated` (auch `geaendert`) | letzte Änderung |
| `completed` (auch `resolved`, `erledigt`) | Abschlussdatum, leer bei offenen Tasks |

## Datum

- Fester Tag: `2026-12-01` oder `01.12.2026`. Ein Tag steht für den ganzen Tag.
- Relativ zu heute: `-7d` (Tage), `-2w` (Wochen), `-3m` (Monate), `-1y` (Jahre)
- Zeiträume: `heute`, `gestern`, `woche`, `monat`, `jahr` (englisch `today`, `yesterday`, `week`, `month`, `year`)

Beispiele:

- `created >= -7d`: in den letzten sieben Tagen angelegt
- `is:open AND updated < -30d`: offen und seit 30 Tagen nicht angefasst
- `completed = woche`: diese Woche abgeschlossen
- `created >= 2026-12-01 AND created < 2026-12-08`: in einem festen Zeitraum angelegt
- `completed IS EMPTY`: noch nicht abgeschlossen

`>` bei einem Tag heißt „nach diesem Tag“, also ab dem Folgetag. `>=` schließt den Tag ein.

## Schalter

| Schalter | Bedeutung |
| --- | --- |
| `is:open`, `is:done` | offen, erledigt |
| `is:blocked`, `is:paused`, `is:held` | blockiert, pausiert, gehalten |
| `is:bug`, `is:story`, `is:brainstorm`, `is:developer` | Art |
| `is:ki` (auch `is:ai`) | KI-Umsetzung läuft gerade |
| `is:ki_fertig` (auch `is:ai_done`) | KI-Umsetzung fertig, der Task wartet in „In Arbeit“ auf die Freigabe |
| `has:ki` (auch `has:ai`) | es gibt ein Ergebnis einer KI-Umsetzung |
| `has:thread`, `has:links`, `has:tags`, `has:snippets`, `has:pr`, `has:issue` | vorhanden |

## Abgleich mit Jira (JQL)

| Jira | KIKokon | Stand |
| --- | --- | --- |
| `created`, `updated`, `resolved` | `created`, `updated`, `completed` / `resolved` | vorhanden |
| relative Daten `-7d`, `-2w` | gleich | vorhanden |
| `startOfDay()`, `startOfWeek()`, `startOfMonth()`, `startOfYear()` | `heute`, `woche`, `monat`, `jahr` | vorhanden, als Wörter statt Funktionen |
| `status`, `priority`, `labels`, `text ~`, `IN`, `IS EMPTY` | gleich bzw. `tag` | vorhanden |
| `fixVersion`, `sprint`, `epic` | `release`, `thread` | vorhanden |
| `issueLinkType`, `linkedIssues()` | `link = BLOCKS`, `link = TW-139`, `has:links` | vorhanden |
| `assignee`, `reporter`, `creator`, `currentUser()` | – | fehlt: KIKokon speichert nicht, wer einen Task anlegt oder ändert |
| `updatedBy`, `status CHANGED BY`, `WAS`, `CHANGED DURING` | – | fehlt: es gibt keine Änderungshistorie je Feld |
| `due`, `duedate` | – | fehlt: Tasks haben kein Fälligkeitsdatum (Termine stehen am Release) |
| `ORDER BY` | – | fehlt: Sortieren geht über die Spalten der Tabelle |
| `watcher`, `comment ~`, `attachments IS EMPTY` | – | fehlt: Kommentare und Anhänge liegen nicht in der Task-Liste |

Die Suche nach „von wem“ und nach Änderungen einzelner Felder setzt Benutzer und eine Änderungshistorie voraus.
Beides gehört zur Benutzerverwaltung (Epic Mandantenfähigkeit, TW-14).
