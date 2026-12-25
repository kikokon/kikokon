# Benachrichtigungen: Kanal E-Mail / SMTP (TW-414)

Der Kanaltyp `EMAIL` schickt Halts, Rückfragen und Abschlüsse von Automatik- und KI-Läufen als reine
Text-E-Mail. Grundlage ist das Benachrichtigungs-Grundgerüst aus TW-412 (`apps.notifications`): Versand nur
im Hintergrund, Wiederholung nach 1/5/15/15 min, höchstens 5 Versuche, ein Versandfehler stört nie einen Lauf.

Versand über Djangos `get_connection(...)` mit den Werten des Kanals; die globalen `EMAIL_*`-Einstellungen
werden nicht genutzt (auch nicht als Rückfall für Benutzer/Passwort). Zeitlimit 20 s. Keine zusätzliche
Bibliothek (Python-Standardbibliothek `smtplib`, ARM64 ohne C-Extensions).

## Einstellungen des Kanals

Gespeichert in `NotificationChannel.einstellungen` (ohne Geheimnisse); das Passwort liegt nur
verschlüsselt in `NotificationChannel.geheimnis` (`set_geheimnis`, Schlüssel `KIKOKON_SECRETS_KEY`).

| Schlüssel           | Standard                              | Bedeutung |
|---------------------|---------------------------------------|-----------|
| `smtp_host`         | – (Pflicht)                           | Name oder IP-Adresse des SMTP-Servers, ohne Schema |
| `port`              | `25` / `587` / `465` je `sicherheit`  | TCP-Port |
| `sicherheit`        | `starttls`                            | `keine`, `starttls` oder `ssl` |
| `benutzer`          | leer (ohne Login)                     | Benutzername; Passwort = Geheimnis des Kanals |
| `absender`          | – (Pflicht)                           | z. B. `KIKokon <kikokon@example.org>` |
| `empfaenger`        | – (Pflicht, 1–20)                     | Liste oder Text mit Komma/Semikolon/Zeilenumbruch |
| `betreff_praefix`   | `[<Produktname>]`, ab Werk `[KIKokon]`| vor dem Titel; leerer Text = kein Präfix |
| `entwarnung_senden` | aus                                   | auch `halt_ende` („Halt fortgesetzt/abgebrochen“) mailen |

Ungültige Einstellungen (fehlender Host, ungültige Adressen, Zeilenumbruch im Absender) führen zu einem
Fehlversuch mit verständlichem Text in der Zustellung.

## Inhalt

- **Betreff:** `<präfix> <titel der Nutzlast>`, z. B. `[KIKokon] TW-123 wartet auf „PR mergen“`.
- **Text:** Haltegrund (max. 300 Zeichen), mögliche Aktionen mit Bezeichnung, Link, danach Projekt, Release,
  Code, Zeit und Installation. Kein HTML, keine Diffs, Prompts oder Geheimnisse.

`halt_ende` wird ohne `entwarnung_senden` nicht gemailt; die Zustellung steht dann auf `SKIPPED`
(„Entwarnung ist für diesen E-Mail-Kanal aus.“), damit das Postfach nicht doppelt voll wird.

## Testnachricht

`apps.notifications.service.send_test(channel)` sendet sofort eine Mail mit dem Betreff
`<präfix> Testnachricht` und liefert `(ok, fehlertext)`; der Fehlertext enthält kein Passwort.
