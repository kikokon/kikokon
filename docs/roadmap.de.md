# Roadmap

**Stand:** 2027-01-01

> Diese Roadmap beschreibt Absichten, keine Zusagen. Themen, Reihenfolge und Umfang können sich jederzeit ändern.

English version: [roadmap.md](roadmap.md)

Die Roadmap nennt Themen, keine einzelnen Aufgaben. Ausgelieferte Änderungen stehen im [CHANGELOG](../CHANGELOG.md).

## Jetzt

Woran gerade gearbeitet wird. Manches davon ist schon gebaut, aber noch nicht im veröffentlichten Code.

- **Pflege**: Klarer Umgang mit gestörten Workern und hängenden Prüfläufen sowie eine Wartungssperre, die neue KI-Läufe für Updates anhält.
- **GitHub als Git-Server**: Neben dem Verbinden von Repositories und dem Abgleich von Issues und Meilensteinen gehen künftig auch Pull-Requests, Merges, KI-Läufe und Webhooks mit GitHub.
- **Releasebegleiter**: Ein zweites Modell prüft jede Änderung vor dem Merge; Steuerdateien gibt immer ein Mensch frei.
- **Klarer Überblick**: Aufgeräumtere Oberfläche und eine Suche in der Kopfzeile.
- **Dokumentation je Anwendung**: Die Dokumentation einer Anwendung entsteht in KIKokon und wächst mit jeder Änderung mit.

## Als Nächstes

Themen, die danach geplant sind.

- **Assistent in der Oberfläche**: Hilft beim Einrichten, bei Einstellungen und Konzepten und beantwortet Fragen zur Bedienung.
- **Plattform-Profile**: Versionierte Regeln und Werkzeuge je Technik mit verantwortlichem Owner, dazu eine Vorschau je Pull-Request auf OpenShift.
- **Bestehende Anwendungen übernehmen**: Ein Assistent erfasst eine Anwendung, übernimmt Quellcode mit Historie und Dokumentation, bereitet Test-Stages mit erzeugten Testdaten vor und schützt personenbezogene Daten vor KI-Aufrufen.
- **Selbstständiger arbeiten**: Automatikläufe brauchen seltener einen Eingriff.
- **Rechte je Rolle**: Rechte lassen sich in den Einstellungen anpassen.
- **Teams und Boards**: Mehrere Teams planen auf einem gemeinsamen, anwendungsübergreifenden Board.
- **Migration älterer Java-Webanwendungen**: Begleiteter Umstieg von JSF-Anwendungen auf einen aktuellen Anwendungsserver.
- **Abnahme auf OpenShift**: Ein vollständiger Durchlauf auf einem echten Cluster.

## Später

Themen im Backlog, noch ohne festen Platz.

- **Mandantenfähigkeit**: Getrennte Mandanten mit eigener Konfiguration, eigenen Projektberechtigungen und eigenem Audit-Log.
- **Sicherheit im Betrieb**: Verschlüsselung gespeicherter Zugangsdaten mit einer geprüften Bibliothek und eine Warteschlange außerhalb des Webservers.
- **Wissensbereich**: Architekturnotizen, Entscheidungen und Leitplanken als strukturierte Bausteine, die Menschen und KI-Läufe direkt nutzen.
- **Kontext- und Kostenvorschau**: Vor dem Start eines KI-Laufs zeigt ein Dialog den gewählten Kontext, das erwartete Token-Budget, Kosten und Dauer.
- **Überblick über interne und externe Läufe**: Eine gemeinsame Ansicht für KI-Läufe, CI-Jobs und Übergaben an externe Werkzeuge, mit Kostenerfassung je Lauf.
- **Schnittstellen-Verzeichnis**: Zentrale Schnittstellen-Repositories, deren Spezifikationen mit Projekten verknüpft und an KI-Läufe übergeben werden.
- **Governance-Checklisten**: Checklisten für Projektstart und Freigabegremien, mit KI-Unterstützung und blockierenden Pflichtpunkten.
- **Automatischer Weg vom Fehler zur Korrektur**: Browser-Diagnose eines gemeldeten Fehlers, isolierter Korrekturzweig mit Tests, eine Review-Ansicht und Prüfung nach dem Ausrollen auf die Test-Stage.
- **GitOps auf Container-Plattformen**: Deployments über ein Konfigurations-Repository mit Rückmeldung von Pipeline und Rollout.
- **Unternehmensintegration**: Konzepte zur Anbindung von Low-Code- und ERP-Entwicklungsumgebungen sowie eine IDE-Anbindung an KIKokon.
- **Zweite Oberflächensprache**: Englisch als zusätzliche Sprache der Weboberfläche.
- **Einstellbares Task-Präfix**: Jedes Projekt kann einen eigenen Schlüssel für Task-Nummern verwenden.

## Ideen und Konzepte

Konzepte in Ausarbeitung; ob und wie sie umgesetzt werden, ist offen.

- **Community-Beiträge senden und empfangen**: Beiträge aus dem öffentlichen Repository werden kontrolliert übernommen, und eigene Änderungen lassen sich anderen Installationen anbieten.
