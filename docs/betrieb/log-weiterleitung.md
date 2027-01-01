# Backend-Logs an Graylog oder Syslog senden

Das Backend schreibt weiterhin in die Container-Ausgabe und die rotierende Datei
`logs/kikokon.log` im Datenverzeichnis. Die zentrale Weiterleitung ist standardmäßig aus.
Django richtet das Logging vor dem ersten Datenbankzugriff ein. Deshalb liest das Backend
die Einstellungen beim Start aus seiner Umgebung. Änderungen erfordern einen Neustart
mit der neuen Umgebung.

**UDP und TCP ohne TLS sind unverschlüsselt.** Logs können personenbezogene Daten
enthalten, etwa in Meldungen, URLs und Stacktraces. Bei gescheiterten KI-Läufen
können die Logs Teile der KI-Ausgabe enthalten. Der Backend-Handler schwärzt
erkannte Zugangsdaten vor dem Versand. Beschränke den Zugriff auf die Logs und
lege eine Aufbewahrungsfrist fest. Für die Übertragung empfiehlt sich TLS.

## Backend konfigurieren

| Variable | Werte | Vorgabe |
|---|---|---|
| `KIKOKON_LOG_ENABLED` | `true` oder `false` | `false` |
| `KIKOKON_LOG_FORMAT` | `syslog` oder `gelf` | `syslog` |
| `KIKOKON_LOG_HOST` | DNS-Name oder IP-Adresse ohne Schema und Port | Pflicht bei aktiviertem Versand |
| `KIKOKON_LOG_PORT` | 1 bis 65535 | Pflicht bei aktiviertem Versand |
| `KIKOKON_LOG_TRANSPORT` | `udp`, `tcp` oder `tls` für TCP mit TLS | `udp` |
| `KIKOKON_LOG_LEVEL` | `DEBUG`, `INFO`, `WARNING`, `ERROR`, `CRITICAL` | `INFO` |

Beide Compose-Vorlagen reichen die sechs Variablen an das Backend weiter.
Leere Werte gelten als ungesetzt. Die Vorlage `deploy/compose.env.example`
enthält die Vorgaben.

Der Mindest-Schweregrad filtert die Meldungen, die der jeweilige Logger bereits
ausgibt. Beispielsweise beginnt `django.request` bei `WARNING`. Bei ungültigen
Einstellungen startet das Backend mit einer lokalen Warnung und deaktivierter
Weiterleitung. Nach der Schwärzung begrenzt der Handler Meldungen auf 8.000
und Stacktraces auf 32.000 Zeichen. Gekürzte Texte enden mit `… [gekürzt]`.

Jeder Backend-Prozess hat eine Warteschlange für 256 Meldungen. Ein Hintergrundthread
übernimmt die Namensauflösung, die Verbindung und den Versand. Bei voller Warteschlange
verwirft der Handler die neu ankommende Meldung. Der Zähler `dropped` des Handlers
erfasst diese Verluste und Versandfehler pro Prozess bis zum Neustart. Bei einem
Prozessende können noch ausstehende Meldungen verloren gehen. Nach einem
Verbindungsabbruch bei TCP oder TLS können einzelne Meldungen verloren gehen,
ohne dass `dropped` steigt. Der Sender kann die Daten bereits an das Betriebssystem
übergeben haben, bevor der Abbruch sichtbar wird. Die lokalen Logs
bleiben für die Fehlersuche verfügbar.

## Graylog mit GELF über TLS

1. Öffne in Graylog **System → Inputs**, wähle **GELF TCP** und lege einen Input an.
   Wähle die zuständigen Knoten, eine für das Backend erreichbare Bind-Adresse und
   beispielsweise Port 12201.
2. Aktiviere **Null frame delimiter**. Das Backend sendet unkomprimiertes GELF 1.1
   in UTF-8 mit einem Nullbyte nach jeder Nachricht. Für UDP wähle stattdessen
   **GELF UDP** und setze den Transport auf `udp`.
3. Aktiviere für TCP mit TLS **Enable TLS** und hinterlege auf dem Graylog-Server
   Zertifikatskette und privaten Schlüssel. Das Backend prüft die Vertrauenskette
   und den Namen aus `KIKOKON_LOG_HOST`. Bei einer internen CA muss deren Zertifikat
   im Vertrauensspeicher des Backends liegen. Der Input muss Verbindungen ohne
   Clientzertifikat akzeptieren.
4. Starte den Input und setze im Backend die folgenden Umgebungsvariablen.

```dotenv
KIKOKON_LOG_ENABLED=true
KIKOKON_LOG_FORMAT=gelf
KIKOKON_LOG_HOST=example.org
KIKOKON_LOG_PORT=12201
KIKOKON_LOG_TRANSPORT=tls
KIKOKON_LOG_LEVEL=INFO
```

Prüfe nach dem Neustart in Graylog eine Meldung aus dem Backend. `host` und
`_stage` enthalten die Stufe aus `KIKOKON_STAGE`. `_module` enthält den Loggernamen.
GELF überträgt den Zeitpunkt als Unix-Zeit in Sekunden in `timestamp`, den
Schweregrad in `level`, die Meldung in `short_message` und bei einer Ausnahme
den Stacktrace in `full_message`. Graylog führt die Zusatzfelder als `stage`
und `module`. [Graylog GELF Inputs](https://go2docs.graylog.org/current/getting_in_log_data/gelf.html)

## Syslog nach RFC 5424

Richte einen Syslog-Empfänger für RFC 5424 mit TLS und längenbasiertem Framing
ein. Beispiel für das Backend

```dotenv
KIKOKON_LOG_ENABLED=true
KIKOKON_LOG_FORMAT=syslog
KIKOKON_LOG_HOST=example.org
KIKOKON_LOG_PORT=6514
KIKOKON_LOG_TRANSPORT=tls
KIKOKON_LOG_LEVEL=WARNING
```

Der Header enthält die Facility `user`, den Schweregrad, den UTC-Zeitpunkt,
die Stufe als Hostname und `kikokon` als Anwendungsnamen. Der Nachrichtenteil
ist UTF-8 mit BOM und einem JSON-Objekt mit `module`, `stage`, `message` und
`error`. Bei TCP und TLS steht vor jeder Nachricht ihre Bytezahl und ein Leerzeichen.
Bei UDP entspricht ein Datagramm einer Nachricht. Lange Stacktraces können bei
UDP die zulässige Paketgröße überschreiten.

## Weiterleitung durch die Plattform

Lass `KIKOKON_LOG_ENABLED` ausgeschaltet, wenn die Plattform die Container-Ausgabe
weiterleitet. Die Plattform erhält die lokalen Textmeldungen. Die Schwärzung
und die Feldaufteilung des Backend-Handlers greifen auf diesem Weg nicht.

**Docker Compose** unterstützt einen Syslog-Treiber direkt am Backend-Dienst.
Der Docker-Daemon muss den Empfänger erreichen und dessen Zertifikat prüfen können.
Erstelle den Container nach der Änderung neu.

```yaml
logging:
  driver: syslog
  options:
    syslog-address: "tcp+tls://example.org:6514"
    syslog-format: "rfc5424micro"
    tag: "kikokon"
```

[Docker Syslog-Treiber](https://docs.docker.com/engine/logging/drivers/syslog/)

**OpenShift Logging 6** verwendet einen `ClusterLogForwarder` mit einem
berechtigten ServiceAccount. Wähle die Anwendungslogs des Backend-Namespace
und die Labels des Backend-Pods als Eingang. Lege einen Ausgang vom Typ
`syslog` mit `syslog.rfc: RFC5424` und `syslog.url: tls://example.org:6514`
an. Hinterlege die CA bei Bedarf unter `tls.ca`. Verbinde den Eingang und den
Ausgang über eine Pipeline mit `inputRefs` und `outputRefs`.
[OpenShift Log-Weiterleitung](https://docs.redhat.com/en/documentation/red_hat_openshift_logging/6.3/html/configuring_logging/configuring-log-forwarding)

## Doctor-Protokoll mit Filebeat sammeln

`kikokon doctor` schreibt je Aufruf eine JSON-Zeile in die Datei aus
`KIKOKON_DOCTOR_LOG`. Richte auf dem Rechner mit dieser Datei einen
Filebeat-Eingang ein. Ersetze den Platzhalter durch den vollständigen
Dateinamen und gib dem Sammler Leserechte.

```yaml
filebeat.inputs:
  - type: filestream
    id: kikokon-doctor
    paths:
      - "<KIKOKON_DOCTOR_LOG>"
    parsers:
      - ndjson:
          target: doctor
          add_error_key: true
```

Konfiguriere den Ausgang des Sammlers für das zentrale Log-System. Prüfe nach
einem Aufruf die Felder `doctor.ts`, `doctor.command`, `doctor.result` und
`doctor.message`. Das [Protokollformat](../../contracts/doctor/README.md)
beschreibt die weiteren Felder. [Filebeat filestream](https://www.elastic.co/docs/reference/beats/filebeat/filebeat-input-filestream)
