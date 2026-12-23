# Lesende Diagnose auf dem Raspberry Pi (Phase 7.2)

Ein kleiner Dienst, der KIKokon den Stand des Pi zeigt, ohne der KI einen Zugang zu geben.
Prüfaufgaben (Aufgabenart „Prüfung“) bekommen diesen Stand als Tatsachen in den Auftrag.

## Was der Dienst kann und was nicht

- Feste Befehlsliste: `containers`, `stacks`, `images`, `ports`, `disk`, `memory`, `uptime`. Die Stacks liest der Dienst aus den Labels der Container; ein Compose-Plugin auf dem Host braucht er nicht.
  Der Aufrufer wählt nur einen Namen. Es gibt keine freien Befehle und keine Parameter für Befehle.
- Dateien nur aus der Freigabeliste in der Konfiguration (Schlüssel → absoluter Pfad), höchstens 64 KB.
- Nur `GET`. Alles andere wird mit 405 abgelehnt. Kein Aufruf läuft über eine Shell.
- Jeder Aufruf braucht ein Bearer-Token (mindestens 32 Zeichen). Der Dienst lauscht nur auf `127.0.0.1`.
- Keine Abhängigkeiten außer Python 3 (läuft auf ARM64 ohne Zusatzpakete).

| Aufruf | Antwort |
| --- | --- |
| `GET /checks` | Liste der Checks und der freigegebenen Dateien |
| `GET /snapshot` | Laufzeit, Container, Stacks, Ports, Platte, Speicher in einem Zug |
| `GET /check/<name>` | ein einzelner Check |
| `GET /file/<schlüssel>` | Inhalt einer freigegebenen Datei |

## Sicherheit, ehrlich benannt

- **Gruppe `docker`:** `docker ps` braucht Zugriff auf den Docker-Socket. Wer in der Gruppe `docker`
  ist, hat auf dem Pi praktisch root-Rechte. Der Dienst selbst ruft nur die feste Liste auf; das Konto
  `tw-diagnose` ist aber so mächtig wie der Socket. Wem das zu viel ist: einen lesenden
  Socket-Proxy davorsetzen (das wäre ein weiterer Container, also eine Stack-Änderung) oder die
  Docker-Checks weglassen (`docker` in der Konfiguration auf einen nicht vorhandenen Pfad setzen;
  sie melden dann „nicht verfügbar“).
- **Freigabeliste der Dateien:** keine Dateien mit Zugangsdaten eintragen (`.env`, Token-Dateien,
  Compose-Dateien mit Passwörtern im Klartext). Der Inhalt landet im Auftrag an ein KI-Modell.
- **Ausgabe von `docker ps`:** enthält Image-Namen, Ports und Containernamen, keine Umgebungsvariablen.
- Das Token steht nur in der Token-Datei auf dem Pi und in der Umgebung des Backends, nie im Repo.

## Einrichten auf dem Pi (einmalig, von Hand)

Diese Schritte ändern den Pi und den Stack. Sie werden nicht automatisch ausgeführt.

Bestehende Installationen unter `/opt/threadweaver` und `/etc/threadweaver` laufen unverändert weiter
(TW-491). Ein Umzug auf die neuen Pfade ist optional und in `docs/TW-491_TECHNISCHE_BEZEICHNER.md`
(Schritt D) beschrieben.

```bash
sudo useradd --system --no-create-home --groups docker tw-diagnose
sudo install -d /opt/kikokon/pi-diagnose /etc/kikokon
sudo install -m 0644 pi_diagnose.py /opt/kikokon/pi-diagnose/
sudo install -m 0644 config.example.json /etc/kikokon/pi-diagnose.json   # Pfade anpassen
openssl rand -hex 32 | sudo install -m 0600 -o tw-diagnose /dev/stdin /etc/kikokon/pi-diagnose.token
sudo install -m 0644 pi-diagnose.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now pi-diagnose
```

Danach im Portainer-Stack beim Backend zwei Umgebungsvariablen ergänzen:

```
PI_DIAGNOSE_URL=http://127.0.0.1:8770
PI_DIAGNOSE_TOKEN=<Inhalt von /etc/kikokon/pi-diagnose.token>
```

Das Backend läuft mit `network_mode: host` und erreicht den Dienst deshalb über `127.0.0.1`.
Ohne diese beiden Variablen bleibt alles wie bisher: kein Aufruf, kein Zusatz im Auftrag.

## Prüfen

- In KIKokon: `GET /api/v1/ai/pi-diagnose` zeigt den Stand (`?check=containers`, `?file=<schlüssel>`).
- Umfang im Auftrag: Einstellungen → „Prüfaufgaben: Umfang der Pi-Diagnose im Auftrag“ (0 = aus).
- Tests des Dienstes: `python3 -m unittest test_pi_diagnose` in diesem Ordner.

## Eintrag für `INVENTAR.md` (hof-notfall), sobald der Dienst läuft

| Dienst | Gerät | Port | Art | Zweck |
| --- | --- | --- | --- | --- |
| `pi-diagnose` (systemd) | Raspberry Pi (Host aus `INVENTAR` bzw. eigener Konfiguration) | `127.0.0.1:8770` | lesend, Token | Stand des Pi für KIKokon-Prüfaufgaben |
