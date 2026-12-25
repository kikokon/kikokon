# Benachrichtigungen: Kanal Web-Push (TW-417)

Der Kanaltyp `WEBPUSH` schickt Meldungen bei Halts direkt aus der App aufs Handy oder in den Browser
(Web Push mit VAPID, ohne Node-RED oder andere Push-Dienste im Haus). Das funktioniert in jeder
Installation mit HTTPS gleich (Pi, OpenShift). MQTT, E-Mail und Webhook bleiben zusätzlich nutzbar.
Grundlage ist das Benachrichtigungs-Grundgerüst aus TW-412: Versand nur im Hintergrund, ein
Versandfehler stört nie einen Lauf.

## Bibliothek und ARM64

`pywebpush` (MPL-2.0) mit `py-vapid`, `http-ece` und `cryptography`. Geprüft am 23.12.2026: alle
Abhängigkeiten gibt es als fertige Wheels für `cp312`/`manylinux aarch64` (cryptography `abi3`
manylinux_2_34, cffi, aiohttp, multidict, yarl, frozenlist, propcache manylinux2014). Das Image
installiert mit `--only-binary=:all:`, es wird nichts kompiliert. `pywebpush` wird erst beim Versand
importiert; der Serverstart braucht es nicht.

## Einrichten (Administrator, Einstellungen > Benachrichtigungen)

1. **Kontakt für Web-Push** eintragen (`mailto:betrieb@example.org` oder `https://…`). Pflicht: Die
   Push-Dienste melden sich hier bei Problemen. Gespeichert in `SystemSettings.notify_webpush_contact`.
2. **Erlaubte Push-Dienste** prüfen (`SystemSettings.notify_webpush_allowed_hosts`, je Zeile ein Host,
   `*.domain` = alle Unterdomains, `#` = Kommentar). Ab Werk:
   `fcm.googleapis.com`, `web.push.apple.com`, `updates.push.services.mozilla.com`,
   `push.services.mozilla.com`, `*.notify.windows.com`.
3. **Kanal „Web-Push“ anlegen** (Kanaltyp Web-Push). Beim ersten Speichern eines aktiven Web-Push-Kanals
   erzeugt die App das VAPID-Schlüsselpaar selbst. Der private Schlüssel liegt nur verschlüsselt
   (`secret_box`, `KIKOKON_SECRETS_KEY`) in `SystemSettings.notify_webpush_vapid_private` und verlässt
   das Backend nie. Ohne Geheimnisschlüssel der Installation lehnt das Speichern mit Hinweis ab.
4. Einstellung **„Wenn ein Halt endet“** (`einstellungen.entwarnung`): `still` (Standard, die alte
   Meldung wird mit gleichem Tag still ersetzt) oder `keine` (keine Meldung).

Gruppen und Ruhezeit des Kanals gelten wie bei den anderen Kanälen (inkl. „morgens gesammelt“).

## Geräte anmelden (jeder angemeldete Benutzer)

Einstellungen > Benachrichtigungen > **Dieses Gerät**: Anmelden/Abmelden, Gerätename, Gruppen,
Ruhezeit und Testnachricht. Je Gerät gelten Gruppen und Ruhezeit zusätzlich zum Kanal; in der Ruhezeit
des Geräts wird die Meldung für dieses Gerät verworfen.

- **iPhone/iPad:** Meldungen kommen nur, wenn die App zum Home-Bildschirm hinzugefügt ist
  (Safari: Teilen > „Zum Home-Bildschirm“, ab iOS 16.4) und von dort aus geöffnet und angemeldet wird.
- Höchstens 20 Geräte je Benutzer. Gleicher Browser = gleiches Gerät (wird aktualisiert, nicht doppelt).
- Ein Browser gehört dem Benutzer, der sich darin zuletzt angemeldet hat.

API (unter `/api/v1/settings/notifications`, nur eigene Geräte): `GET webpush/config`,
`GET|POST webpush/devices`, `GET|PUT|DELETE webpush/devices/{id}`, `POST webpush/devices/{id}/test`
(Hintergrund, Ergebnis per Polling auf `GET webpush/devices/{id}`).

## Versand

- Nutzlast: das gemeinsame JSON (`v: 1`) aller Kanäle, verschlüsselt (`aes128gcm`). Keine Diffs,
  Prompts oder Geheimnisse. Der Service Worker (`/sw.js`) zeigt `titel` und `text`, ein Klick öffnet
  `link` (immer auf der eigenen Adresse), `tag` = Lauf-ID: eine neue Meldung zum Lauf ersetzt die alte.
- `TTL` 12 h; `Urgency: high` bei `entscheidung`/`fehler`, sonst `normal`.
- Nur `https`, Host aus der Erlaubt-Liste, keine Weiterleitungen, keine Umgebungs-Proxys und kein
  `~/.netrc`, Zeitlimit 10 s je Gerät.
- HTTP 404/410: Abo abgelaufen, das Gerät wird automatisch gelöscht. 408/429/5xx/Netzfehler: Fehler am
  Gerät vermerkt; erreicht kein Gerät, wiederholt das Grundgerüst die Zustellung. Mindestens ein
  erreichtes Gerät = gesendet (kein Doppelversand an die übrigen).
- Fehlertexte nennen nur Statuscode und Grund, nie Antwortinhalt, Schlüssel oder Endpoint-Pfad.

## Cloudflare Access (z. B. `app.example.org`) und andere Anmelde-Proxys

Die Push-Zustellung selbst läuft vom Push-Dienst direkt zum Gerät und berührt Cloudflare nicht. Damit
Anmeldung und Installation hinter Access funktionieren, gilt:

- `index.html` lädt das Manifest mit `crossorigin="use-credentials"`, sonst holt der Browser
  `/manifest.webmanifest` ohne Access-Cookie und bekommt die Login-Weiterleitung statt des Manifests
  (iPhone: kein Name/Icon, keine Home-Bildschirm-App).
- `/sw.js` wird beim Registrieren und bei Updates mit Cookie geladen. Ist die Access-Sitzung abgelaufen,
  antwortet Access mit einer Weiterleitung; der Browser lehnt Weiterleitungen für Service-Worker-Skripte
  ab. Der bereits installierte Service Worker läuft weiter, nur Updates warten bis zur nächsten Anmeldung.
- **Empfohlen:** in Cloudflare Zero Trust für die Anwendung eine zusätzliche Regel mit Aktion
  **Bypass** für genau diese Pfade anlegen (statische Dateien ohne Daten):
  `/sw.js`, `/manifest.webmanifest`, `/brand/pwa-*.png`, `/brand/apple-touch-icon.png`,
  `/brand/favicon-*`. Die API (`/api/…`) bleibt geschützt; die Geräte-Anmeldung läuft über die
  angemeldete Sitzung.
- Ein Klick auf eine Meldung öffnet die App; ist die Access-Sitzung abgelaufen, erscheint zuerst die
  Access-Anmeldung.

nginx liefert `/sw.js` mit `Cache-Control: no-cache` aus (`docker/nginx.conf`).
