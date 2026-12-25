# Benachrichtigungen: Kanal MQTT (TW-413)

Der Kanaltyp `MQTT` meldet Halts, Rückfragen und Abschlüsse von Automatik- und KI-Läufen an einen
MQTT-Broker (z. B. Mosquitto, Home Assistant, Node-RED). Grundlage ist das Benachrichtigungs-Grundgerüst
aus TW-412 (`apps.notifications`): Versand nur im Hintergrund, Wiederholung nach 1/5/15/15 min,
höchstens 5 Versuche, ein Versandfehler stört nie einen Lauf.

Bibliothek: `paho-mqtt` 2.x (reines Python, läuft auf ARM64 ohne C-Extensions).

## Einstellungen des Kanals

Gespeichert in `NotificationChannel.einstellungen` (ohne Geheimnisse); das Passwort liegt nur
verschlüsselt in `NotificationChannel.geheimnis` (`set_geheimnis`, Schlüssel `KIKOKON_SECRETS_KEY`).

| Schlüssel        | Standard                         | Bedeutung |
|------------------|----------------------------------|-----------|
| `host`           | – (Pflicht)                      | Name oder IP-Adresse des Brokers, ohne Schema |
| `port`           | `1883`, mit TLS `8883`           | TCP-Port |
| `tls`            | aus                              | TLS-Verbindung |
| `tls_ca_pruefen` | an                               | Zertifikat und Hostnamen prüfen |
| `ca_zertifikat`  | leer (System-CAs)                | eigenes CA-Zertifikat als PEM-Text |
| `benutzer`       | leer (ohne Login)                | Benutzername; Passwort = Geheimnis des Kanals |
| `client_id`      | `kikokon-<instanz>`              | MQTT-Client-ID |
| `topic_praefix`  | `kikokon/<instanz>`              | Präfix aller Topics (ohne `+`/`#`) |
| `qos`            | `1`                              | 0 oder 1 |

`<instanz>` ist der Instanzname aus *Einstellungen > Benachrichtigungen* in Kleinbuchstaben,
Sonderzeichen werden zu `-` (z. B. „Hof Pi“ → `hof-pi`).

## Topics

| Topic                                     | retained | Inhalt |
|-------------------------------------------|----------|--------|
| `<präfix>/ereignis/<gruppe>/<code>`       | nein     | Nutzlast jedes Ereignisses (JSON, `v: 1`) |
| `<präfix>/offen/<lauf-typ>/<lauf-id>`     | ja       | Nutzlast bei `halt`; leere Nachricht bei `halt_ende` löscht den Stand |

So zeigt ein Abonnent von `<präfix>/offen/#` jederzeit alle offenen Halts, auch nach einem Neustart.

Je Versand wird verbunden, veröffentlicht, auf PUBACK gewartet (Zeitlimit 10 s insgesamt) und getrennt;
es gibt keinen Dauerprozess. Zeitlimit, abgelehnter Login oder Netzfehler zählen als Fehlversuch mit
Wiederholung. Fehlertexte werden ohne Passwort gespeichert.

## Testnachricht

`apps.notifications.service.send_test(channel)` sendet sofort eine Nachricht mit `art=test`,
`gruppe=info`, `code=TEST` an `<präfix>/ereignis/info/TEST` und liefert `(ok, fehlertext)`.
Die Funktion wartet bis zum Zeitlimit; ein Endpunkt für den Testknopf ruft sie im Hintergrund auf.

## Beispiel Heimaufbau

Mosquitto auf dem Raspberry Pi (Port 1883) verlangt Login und läuft ohne TLS. Dafür wird beim Broker ein
eigener Benutzer (z. B. `kikokon`) angelegt; im Kanal dann `host` = Adresse des Pi, `tls` aus,
`benutzer` = dieser Benutzername und das Passwort als Geheimnis.
