# Benachrichtigungen: Kanal Webhook (TW-415)

Der Kanaltyp `WEBHOOK` sendet die Nutzlast jedes Ereignisses (JSON, `v: 1`, gleich wie bei MQTT/E-Mail)
per `POST` an eine URL – z. B. ntfy, Gotify, Teams-Workflows, Node-RED oder Home Assistant. Grundlage ist
das Benachrichtigungs-Grundgerüst aus TW-412 (`apps.notifications`): Versand nur im Hintergrund, ein
Versandfehler stört nie einen Lauf. Bibliothek: `requests` (reines Python, ARM64 ohne C-Extensions).

## Einstellungen des Kanals

Gespeichert in `NotificationChannel.einstellungen` (ohne Geheimnisse); das Token liegt nur verschlüsselt
in `NotificationChannel.geheimnis` (`set_geheimnis`, Schlüssel `KIKOKON_SECRETS_KEY`).

| Schlüssel     | Standard          | Bedeutung |
|---------------|-------------------|-----------|
| `url`         | – (Pflicht)       | Ziel-URL, `https://…` (ohne Zugangsdaten in der URL) |
| `header_name` | `Authorization`   | Header, in dem das Token gesendet wird (z. B. `X-Gotify-Key`) |

Ohne Token wird kein Header gesendet. Für ntfy mit Zugangstoken: Header leer lassen, Token
`Bearer tk_…`. Token gehören nicht in die URL (Query), sondern in den Header.

## SSRF-Schutz (Einstellungen > Benachrichtigungen)

- **Erlaubte Webhook-Hosts** (`SystemSettings.notify_webhook_allowed_hosts`, einer je Zeile, `#` = Kommentar):
  Der Ziel-Host muss exakt dort stehen. Leer (Standard) = kein Webhook-Kanal ist nutzbar; die Zustellung
  wird mit einer klaren Meldung `FAILED`.
- Nur `https`. `http` ist nur erlaubt, wenn der Host mit `http://` davor eingetragen ist
  (z. B. `http://nodered.example.org` für Node-RED im LAN).
- Weiterleitungen werden nicht gefolgt, Proxys aus der Umgebung und `~/.netrc` werden nicht genutzt,
  Zeitlimit 10 s, ausgewertet wird nur der Statuscode (der Antwortinhalt wird nicht gelesen).

## Statuscodes

| Antwort                     | Ergebnis |
|-----------------------------|----------|
| 2xx                         | `SENT` |
| 5xx, 408, 429, Zeitlimit, Netzfehler | Wiederholung nach 1/5/15/15 min, höchstens 5 Versuche |
| 3xx (Weiterleitung), übrige 4xx, ungültige Einstellung | sofort `FAILED`, keine Wiederholung |

Fehlertexte enthalten Host und Statuscode, nie Token oder vollständige URL.

## Testnachricht

`apps.notifications.service.send_test(channel)` sendet sofort eine Nachricht mit `art=test`,
`gruppe=info`, `code=TEST` und liefert `(ok, fehlertext)`, z. B. „Webhook: Host „…“ steht nicht in
„Erlaubte Webhook-Hosts““ oder „Webhook: ntfy.example.org lehnt ab (HTTP 403).“.
