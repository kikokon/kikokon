# Benachrichtigungen

KIKokon meldet sich, wenn ein Lauf auf dich wartet, etwas schiefgeht oder fertig ist. Kanäle legst du unter
*Einstellungen → Benachrichtigungen und Außenauftritt → Kanal hinzufügen* an:

| Kanal | Wofür |
| :--- | :--- |
| [E-Mail](#e-mail) | Meldungen ins Postfach |
| [Web-Push](#web-push) | Meldungen aufs Handy oder in den Browser, ohne weiteren Dienst |
| [Webhook](#webhook) | ntfy, Gotify, Teams, Node-RED, Home Assistant und andere |
| [MQTT](#mqtt) | Hausautomation und eigene Auswertungen |

Passwörter und Tokens speichert KIKokon verschlüsselt. Dafür muss `KIKOKON_SECRETS_KEY` gesetzt sein.

## Für alle Kanäle

- **Gruppen:** *Entscheidung* (etwa „PR mergen“ oder eine Rückfrage), *Fehler*, *Kontingent* und *Info*. Ab Werk sind die ersten
  beiden eingeschaltet.
- **Ruhezeit:** Meldungen in dieser Zeit werden verworfen oder morgens gesammelt gesendet.
- **Fehlversuche:** Klappt der Versand nicht, versucht KIKokon es nach 1, 5, 15 und 15 Minuten noch einmal. Ein Lauf wird
  dadurch nie gestört.
- **Prüfen:** *Testnachricht senden* zeigt sofort, ob der Kanal geht. *Zustellungen* listet, was gesendet wurde.
- **Inhalt:** Anlass, mögliche Aktionen und ein Link. Quelltext, Prompts und Geheimnisse gehen nie hinaus.

## E-Mail

| Feld | Bedeutung |
| :--- | :--- |
| SMTP-Host | Name oder Adresse des Mailservers |
| Sicherheit | STARTTLS (Standard), SSL/TLS oder keine |
| Port | leer = passend zur Sicherheit (587, 465 oder 25) |
| Benutzer | leer = ohne Anmeldung |
| Absender | zum Beispiel `KIKokon <kikokon@example.org>` |
| Empfänger | bis zu 20 Adressen |
| Betreff-Präfix | leer = `[KIKokon]` |
| Auch Entwarnung senden | meldet auch, wenn ein Halt beendet ist |

## Web-Push

Web-Push braucht HTTPS. Ein Administrator richtet es einmal ein:

1. **Kontakt für Web-Push** eintragen, zum Beispiel `mailto:betrieb@example.org`. Darüber melden sich Push-Dienste bei Problemen.
2. **Erlaubte Push-Dienste** prüfen. Die Dienste von Google, Apple, Mozilla und Microsoft sind schon eingetragen.
3. **Kanal „Web-Push“** anlegen. Die nötigen Schlüssel erzeugt KIKokon selbst.

Danach meldet jede Person ihre Geräte selbst an: *Einstellungen → Meine Geräte*. Dort gibt es auch eigene Gruppen, eine eigene
Ruhezeit und eine Testnachricht.

**iPhone und iPad:** Die Seite zuerst in Safari über *Teilen → Zum Home-Bildschirm* ablegen (ab iOS 16.4) und von dort aus
öffnen und anmelden. Sonst kommen keine Meldungen.

**Hinter einem Anmelde-Proxy** wie Cloudflare Access müssen diese Pfade ohne Anmeldung erreichbar sein:
`/sw.js`, `/manifest.webmanifest`, `/brand/pwa-*.png`, `/brand/apple-touch-icon.png` und `/brand/favicon-*`. Sie enthalten keine
Daten. `/api/` bleibt geschützt.

## Webhook

KIKokon sendet jede Meldung als JSON per `POST` an die eingetragene URL.

1. Den Zielrechner unter **Erlaubte Webhook-Hosts** eintragen. Ohne Eintrag wird nichts gesendet. Ziele ohne HTTPS trägst du
   mit `http://` davor ein, zum Beispiel `http://nodered.example.org`.
2. Im Kanal die URL eintragen. Ein Token gehört in das Feld für das Geheimnis, nie in die URL.
3. **Header-Name** nur ändern, wenn das Ziel es verlangt, etwa `X-Gotify-Key`. Für ntfy leer lassen und als Token
   `Bearer tk_…` eintragen.

Antwortet das Ziel mit einem Fehler 4xx oder einer Weiterleitung, versucht KIKokon es nicht erneut (Ausnahmen: 408 und 429).

## MQTT

| Feld | Bedeutung |
| :--- | :--- |
| Broker-Host, Port | leer = 1883, mit TLS 8883 |
| TLS verwenden, Zertifikat prüfen | für verschlüsselte Verbindungen, auf Wunsch mit eigenem CA-Zertifikat |
| Benutzer | leer = ohne Anmeldung |
| Topic-Präfix | leer = `kikokon/<instanz>` |
| QoS | 0 oder 1 (Standard) |

`<instanz>` ist der Name der Installation in Kleinbuchstaben, Sonderzeichen werden zu `-`.

| Topic | Inhalt |
| :--- | :--- |
| `<präfix>/ereignis/<gruppe>/<code>` | jede Meldung als JSON |
| `<präfix>/offen/<lauf-typ>/<lauf-id>` | alles, was gerade wartet. Der Broker merkt sich den Stand, bis der Halt endet |

Wer `<präfix>/offen/#` abonniert, sieht also jederzeit alle offenen Halts.
