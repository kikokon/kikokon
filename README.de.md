<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/brand/01-Logo/KIKokon-mit-Claim-dark.svg">
    <img src="docs/brand/01-Logo/KIKokon-mit-Claim-light.svg" alt="KIKokon – Viele Fäden. Ein Ergebnis." width="420">
  </picture>
</p>

<p align="center"><strong>Viele Fäden. Ein Ergebnis.</strong></p>

<p align="center"><a href="README.md">English</a> · <b>Deutsch</b></p>

KIKokon ist eine selbst gehostete Plattform für den gesamten Software-Lebenszyklus, von der ersten Idee bis zum Release.
KI-Agenten setzen Tasks in einer abgeschotteten Sandbox um und öffnen Pull-Requests; Menschen behalten die Hoheit
und entscheiden über Code-Review, CI und Release-Freigabe, was tatsächlich ausgeliefert wird.

> **Mit KI entwickelt:** Code und Dokumentation von KIKokon wurden vollständig mit KI-Modellen geschrieben. Jede größere
> Änderung prüfen ein anderes KI-Modell und automatische Tests. Was hineinkommt und was veröffentlicht wird, entscheidet
> ein Mensch. Eine unabhängige Prüfung des gesamten Codes durch Menschen gab es nicht. Setze KIKokon deshalb mit Bedacht
> ein und fange mit unwichtigen Daten an.

<p align="center">
  <img src="docs/screenshots/kikokon/readme-taskboard.png" alt="KIKokon-Aufgabenboard mit neutralen Beispieldaten" width="900">
</p>

## Schnellstart

Voraussetzungen: ein 64-Bit-Linux- oder macOS-Rechner (unter Windows: WSL 2) mit Docker Engine und Compose-Plugin
(`docker compose version` v2.20 oder neuer), freier Port `80` (standardmäßig nur an `127.0.0.1` gebunden; das Backend
ist nur über den Frontend-Proxy erreichbar) sowie `git` und `openssl`.
Der Stack nutzt SQLite; weitere Software ist nicht nötig.

```bash
git clone https://github.com/kikokon/kikokon.git
cd kikokon

# Geheimnisse liegen außerhalb des Klons und werden nie eingecheckt.
cat > ../kikokon.env <<EOF
WEBHOOK_SECRET=$(openssl rand -hex 32)
DJANGO_SECRET_KEY=$(openssl rand -hex 50)
KIKOKON_IMAGE_REGISTRY=local/kikokon
EOF

docker compose --env-file ../kikokon.env -f docker/docker-compose.yml up -d --build
```

Damit werden die Images aus dem Quellcode gebaut (auf einem Raspberry Pi 10–20 Minuten). `local/kikokon` ist nur ein Name
dafür. Er verhindert, dass Docker stattdessen Images aus dem Internet lädt.

Planung, Board und Releases funktionieren für sich allein. Für Pull-Requests, Merges und KI-Läufe brauchst du einen
[Forgejo](https://forgejo.org/)-Server: einen eigenen oder den mitgelieferten. Ein
[Installationsskript](docs/installation.md#installer-für-eine-neuinstallation) richtet KIKokon und auf Wunsch auch dieses Forgejo
ein. Es braucht [fertige Images](docs/installation.md#34-weg-0-fertige-images-von-ghcrio) dieser Version.
Mit GitHub kann KIKokon bisher nur Repositories verbinden sowie Issues und Meilensteine abgleichen.

Prüfen, einmaligen Einrichtungscode aus dem Backend-Log ablesen, optional das neutrale Beispielprojekt anlegen
und [http://localhost/](http://localhost/) öffnen:

```bash
curl http://localhost/api/v1/health               # {"status": "ok", ...}
docker logs kikokon-backend                       # zeigt den einmaligen Einrichtungscode
docker exec kikokon-backend python manage.py seed_demo
```

Beim ersten Aufruf führt die Weboberfläche durch die Einrichtung des Admin-Kontos (Name, Passwort und einmaliger
Einrichtungscode aus dem Backend-Log). Danach ist der Schreibschutz automatisch eingeschaltet; API-Tokens lassen
sich anonym nie anlegen.

Die [API-Dokumentation](http://localhost/api/v1/docs) öffnet sich nach der Anmeldung.
Lesezugriffe auf die API brauchen auch bei ausgeschaltetem Schreibschutz eine Sitzung oder ein Token. Öffentliche
Statusabfragen und API-Tokens beschreibt die [Installation, Abschnitt 3.11](docs/installation.md#311-skripte-und-statusabfragen).
Standardmäßig bindet das Frontend nur auf `127.0.0.1:80`. Sobald das Admin-Konto eingerichtet ist, öffnet
`KIKOKON_BIND_HOST=0.0.0.0` (oder eine konkrete LAN-Adresse) in `../kikokon.env` mit erneutem `up -d` die
Oberfläche bewusst für andere Geräte im Netz.

**Podman statt Docker:** [KIKokon mit Podman installieren](docs/installation/podman.md), ohne Root-Rechte und ohne Compose.

**Raspberry Pi mit Portainer:** [KIKokon auf dem Raspberry Pi mit Portainer installieren](docs/installation/raspberry-pi-portainer.md), ohne Registry.

**Weiter:** Was du als Nächstes tun kannst, zeigen die [ersten Schritte](docs/einstieg/erste-schritte.md). Raspberry Pi,
Portainer, PostgreSQL, Updates und Sicherung beschreibt [docs/installation.md](docs/installation.md).

## Funktionen

- **Projekte, Threads und Tasks:** Threads bündeln, was fachlich zusammengehört. Projektziele und Regeln für die
  Architektur gehen an jeden Task und jeden KI-Lauf.
- **KI-Agenten in der Sandbox:** Ein getrennter Worker setzt Tasks in einem eigenen Git-Worktree um und öffnet einen
  Pull-Request. Er arbeitet mit OpenCode und jedem Anbieter mit OpenAI-kompatibler Schnittstelle oder mit Claude Code und
  eigenem Abo. Der Worker ist neu, bei uns lief er bisher nur in Proben: [Stand und Grenzen](docs/installation/worker.md).
- **Menschen entscheiden:** Review, CI und Testergebnisse stehen am Task. Gemergtes bleibt im Review, bis der Product Owner
  ein Release für eine Stage freigibt.
- **Releases und Stages:** Releasepläne, Test- und Produktions-Stage, Rückweg auf ein früheres Release und ein lesbarer
  Änderungsbericht für Endanwender.
- **Wissen beim Task:** Code-Karte, Spezifikationen, Whiteboard und Dokumentation.
- **Qualität und Compliance:** Komponenten und Schwachstellen, Verarbeitungsverzeichnis und ein Service Desk, an den sich
  [Ticketsysteme per Webhook](docs/bedienung/ticketsysteme.md) anbinden lassen.
- **Betrieb:** `kikokon doctor` prüft die Installation von außen, sichert die Datenbank und spielt sie zurück. Als Wächter
  liefert es [Messwerte und Alarme](deploy/waechter/README.md).
- **Selbst gehostet und offen:** Django und React, SQLite oder PostgreSQL, auf einem Raspberry Pi ebenso wie auf einem
  Server, angebunden an Forgejo und Forgejo Actions.

Die Oberfläche ist derzeit deutsch.

## Dokumentation

Alles Weitere findest du auf der [Startseite der Dokumentation](docs/README.md):

| Du willst … | Hier geht es los |
| :--- | :--- |
| KIKokon kennenlernen | [Erste Schritte](docs/einstieg/erste-schritte.md), [Von der Idee zum Release](docs/einstieg/ablauf.md) |
| es einrichten | [Installation](docs/installation.md), [KI-Worker](docs/installation/worker.md), [OpenShift](openshift/README.md) |
| damit arbeiten | [Rollen und Rechte](docs/bedienung/rollen.md), [Suche](docs/bedienung/suche.md), [Benachrichtigungen](docs/bedienung/benachrichtigungen.md) |
| es betreiben | [KIKokon reagiert nicht](docs/betrieb/runbook-kikokon-reagiert-nicht.md), [Diagnose und Überwachung](deploy/waechter/README.md) |
| es weiterentwickeln | [Architektur](docs/mitentwickeln/architektur.md), [Entwicklung und Pflege](docs/mitentwickeln/entwicklung.md) |

## Mitwirken

Beiträge sind willkommen: Fehlermeldungen, Doku-Verbesserungen und Pull-Requests. Ablauf, Code-Stil, Tests und
DCO-Sign-off stehen in [CONTRIBUTING.md](CONTRIBUTING.md) (English/Deutsch), die Arbeit von Hand in der IDE in
[docs/mitentwickeln/tasks-von-hand.md](docs/mitentwickeln/tasks-von-hand.md). Vorlagen für [Issues](.github/ISSUE_TEMPLATE/) und
[Pull-Requests](.github/pull_request_template.md) sowie die Pflicht-Reviewer in [CODEOWNERS](.github/CODEOWNERS)
liegen unter `.github/`. Wie Fremd-PRs geprüft und übernommen werden, beschreibt
[docs/mitentwickeln/beitraege-uebernehmen.md](docs/mitentwickeln/beitraege-uebernehmen.md).
Für alle Beteiligten gilt der [Verhaltenskodex](CODE_OF_CONDUCT.md). Fragen und Ideen sind in den
[GitHub Discussions](https://github.com/kikokon/kikokon/discussions) willkommen; die Änderungen je Release stehen in
[CHANGELOG.md](CHANGELOG.md).

## Sicherheit

Sicherheitslücken bitte vertraulich über den in [SECURITY.md](SECURITY.md) beschriebenen Meldeweg melden, nie als
öffentliches Issue. Tokens und Secrets gehören ausschließlich in Umgebungsvariablen; die Vorlagen unter `deploy/`
enthalten nur Platzhalter.

## Lizenz

Der Quellcode steht unter der [EUPL 1.2](LICENSE). Name, Logo und Markenassets sind gemäß [NOTICE](NOTICE) und der
[Markenrichtlinie](TRADEMARKS.md) von der EUPL ausgenommen. Das freigegebene [Brandkit](docs/brand/README.md) enthält
die Markenassets und Schriftlizenz. Die Lizenzen der Drittanbieter stehen in [THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md).

## KIKokon unterstützen

KIKokon wird in der Freizeit entwickelt. Wer das Projekt finanziell unterstützen möchte, kann das
bald über GitHub Sponsors tun (der Sponsor-Link folgt, sobald das Profil freigeschaltet ist, und
erscheint dann als Schaltfläche „Sponsor“ im Repository). Das Geld fließt in

- KI-Kontingente für die Umsetzung und Prüfung von Tasks,
- Testhardware (z. B. ARM64-Einplatinenrechner),
- Entwicklungszeit für Pflege, Sicherheitsupdates und Doku.

Genauso wertvoll sind Fehlermeldungen, Verbesserungen an der Doku und Pull-Requests, siehe
[CONTRIBUTING.md](CONTRIBUTING.md).
