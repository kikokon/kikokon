# Dokumentation

Die Seiten sind nach dem geordnet, was du gerade tun willst. Die Installation gibt es auch auf
[Englisch](installation.en.md), alle übrigen Seiten auf Deutsch.

*English readers: start with the [README](../README.md) and the [installation guide](installation.en.md). The remaining
pages are in German.*

## Einstieg

Du willst wissen, was KIKokon ist, oder hast es gerade installiert.

- [Erste Schritte](einstieg/erste-schritte.md): Beispielprojekt ansehen, eigenes Projekt und ersten Task anlegen
- [Von der Idee zum Release](einstieg/ablauf.md): wie Threads, Tasks, KI-Läufe und Freigaben zusammenhängen

## Installation

Du richtest KIKokon ein.

- [KIKokon installieren](installation.md): eigener PC, Heimserver, Portainer, SQLite oder PostgreSQL, Updates und Sicherung
- [KIKokon mit Podman installieren](installation/podman.md): ohne Docker und ohne Root-Rechte ([English](installation/podman.en.md))
- [KIKokon auf dem Raspberry Pi mit Portainer installieren](installation/raspberry-pi-portainer.md): ohne Registry, mit selbst gebauten Images ([English](installation/raspberry-pi-portainer.en.md))
- [KI-Worker anbinden](installation/worker.md): damit KI-Agenten Tasks umsetzen
- [Betrieb in Organisationen](installation/organisation.md): Pflichtanmeldung über einen Proxy, Schlüsselverwaltung
- [OpenShift](../openshift/README.md): Vorlagen für einen Cluster

## Bedienung

Du arbeitest mit KIKokon.

- [Rollen und Rechte](bedienung/rollen.md): wer was darf
- [Suche](bedienung/suche.md): Tasks mit Bedingungen finden
- [Benachrichtigungen](bedienung/benachrichtigungen.md): E-Mail, MQTT, Webhook und Web-Push
- [Ticketsysteme anbinden](bedienung/ticketsysteme.md): Tickets werden zu Tasks
- [Handbuch veröffentlichen](bedienung/handbuch-veroeffentlichen.md): Doku aus KIKokon ins Repository übernehmen
- [Öffentliche Roadmap](bedienung/roadmap.md): zeigen, woran gearbeitet wird
- [Prüfkatalog](governance/pruefkatalog.example.md): Beispiel für eigene Prüffragen
- [Vorlage Jakarta EE und Angular](vorlagen/jakarta-angular/README.md): Startpunkt für neue Anwendungen. Prüfläufe der KI dafür
  kann der Container-Worker noch nicht

## Betrieb

KIKokon läuft, und es soll so bleiben.

- [KIKokon reagiert nicht](betrieb/runbook-kikokon-reagiert-nicht.md): Hilfe bei Störungen, Schritt für Schritt
- [Diagnose und Überwachung](../deploy/waechter/README.md): `kikokon doctor`, Wächter, Messwerte und Alarme
- [Logs weiterleiten](betrieb/log-weiterleitung.md)
- [CI-Fehler melden](betrieb/ci-fehler-melden.md) und [Prüflauf ohne CI](betrieb/prueflauf-ohne-ci.md)
- [Komponenten und Schwachstellen melden](betrieb/sbom.md)
- Sonderfälle: [lesende Diagnose auf einem Raspberry Pi](../deploy/pi-diagnose/README.md),
  [feste Image-Stände statt Watchtower](../deploy/digest-service/README.md)

## Mitentwickeln

Du willst KIKokon selbst ändern.

- [Mitmachen](../CONTRIBUTING.md): Ablauf, Stil und Sign-off (Deutsch und Englisch)
- [Architektur im Überblick](mitentwickeln/architektur.md)
- [Entwicklung und Pflege](mitentwickeln/entwicklung.md): Lockfiles, Build-Pins, Lizenzen
- [Tasks von Hand umsetzen](mitentwickeln/tasks-von-hand.md): Arbeit in der IDE neben den KI-Agenten
- [Beiträge übernehmen](mitentwickeln/beitraege-uebernehmen.md): für Maintainer
- [Öffentlicher Export](mitentwickeln/oeffentlicher-export.md): wie das öffentliche Repository entsteht
- Schnittstellen: [Worker](../contracts/worker/README.md), [`kikokon doctor`](../contracts/doctor/README.md),
  [Messwerte](../contracts/doctor/metrics.md), [Aufbau des Workers](../worker/README.md)
- [Roadmap](roadmap.de.md) ([English](roadmap.md)) und [Marke](brand/README.md)
