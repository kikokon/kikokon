# Roadmap

**Stand:** 2026-12-24

> Diese Roadmap beschreibt Absichten, keine Zusagen. Themen, Reihenfolge und Umfang können sich jederzeit ändern.

English version: [ROADMAP.md](ROADMAP.md)

Die Roadmap nennt Themen, keine einzelnen Aufgaben. Ausgelieferte Änderungen stehen im [CHANGELOG](../CHANGELOG.md).

## Jetzt

Releases, an denen gerade gearbeitet wird.

- **Benachrichtigungen**: Halts des Automatiklaufs, fehlgeschlagene Prüfungen und offene Freigaben erreichen das Team per E-Mail, Webhook oder Web-Push aufs Handy, mit Zustellprotokoll in den Einstellungen.
- **Schutz für KI-Läufe und Zwischenfälle**: Schutzgeländer halten KI-Läufe auf dem Worker bei ihrem eigenen Task; zusammen mit der Zwischenfall-Ansicht wird alles darüber hinaus sichtbar und lässt sich als Folgetask übernehmen.
- **Herstellerneutrale Servicedesk-Anbindung**: Jedes Ticketsystem kann Störungen über einen allgemeinen Webhook übergeben, ohne herstellerspezifischen Adapter im öffentlichen Code.
- **Übersicht und Dashboard**: Statuskarten für Automatik, KI-Läufe, Warteschlange und Releases sowie eine zentrale Liste aller Automatikläufe.
- **Veröffentlichung vorbereiten**: Community-Dateien auf Englisch, Architekturentscheidungen, diese Roadmap und ein erstes öffentliches Release.
- **Sicherheitsfunde im Blick**: Die Schwachstellen-Ansicht zeigt auch mittlere und niedrige Funde aus dem CI-Audit sowie die Komponentenliste (SBOM) je Projekt und Anwendung.
- **Bedienbarkeit auf kleinen Bildschirmen**: Eine Analyse der Darstellung in Handy-Breite und nicht funktionierender Bedienelemente als Grundlage einer gemeinsamen Überarbeitung.
- **Besserer Kontext für die KI-Umsetzung**: Ein Standard-Skill für Tasks ohne Skill, und Kommentare lassen sich optional als zusätzlicher Kontext an die KI übergeben.
- **Bestehende Anwendungen übernehmen**: Ein Assistent erfasst eine bestehende Anwendung, übernimmt den Quellcode mit Historie, legt das Repository an und bereitet Test-Stages mit erzeugten Testdaten vor.
- **Migration älterer Java-Webanwendungen**: Build-Profile für bestehende Anwendungsserver, Migrationsanalyse, automatische Umstellung der Namensräume als eigener Pull-Request und Charakterisierungstests vorher und nachher.
- **Datenbank- und Container-Stages**: Datenbankmigrationen, Vorabprüfungen und verständliche Fehlermeldungen beim Einspielen sowie sicherere Standardwerte für Container-Stages.
- **Prüfumgebung auf dem Worker**: Prüfläufe auf dem Worker nutzen die installierten Pakete und überstehen einen Neustart des Worker-Agents.

## Als Nächstes

Themen, die nach den laufenden Releases geplant sind.

- **Plattform-Profile und Platform Owner**: Versionierte Plattform-Profile mit verantwortlichem Owner, prüfbaren Regeln in offenen Formaten, einem Verfahren für Abweichungen, Werkzeug-Images je Profil und Migrationspfaden zwischen Profilversionen.
- **Monitoring und Reparatur-CLI**: Ein Wächter erkennt Ausfälle früh, und der Betrieb behebt sie mit dokumentierten, protokollierten Konsolenbefehlen, bis die Oberfläche wieder funktioniert.
- **Besprechungen und Lagebesprechungen**: Team- und Kundenbesprechungen sowie Lagebesprechungen werden eigene Thread-Arten; daraus lassen sich Tasks ableiten, und Lagebesprechungen erfassen schrittweise die betroffenen Anwendungen.
- **Teams und Boards**: Mehrere Teams mit Scrum-Takten oder Kanban-Fluss und WIP-Limits planen auf einem gemeinsamen, anwendungsübergreifenden Board.
- **Rückmeldungen aus verwalteten Anwendungen**: Ein einbettbares Widget lässt Anwender und Tester Fehler und Vorschläge direkt aus einer Anwendung melden, samt Seite, Stage und Version, zur Sichtung durch den Product Owner.
- **Freigaben im Posteingang**: Der Posteingang sammelt auch alles, was auf einen Menschen wartet: offene Reviews, Rückfragen der KI und Freigabe-Gates, mit direkter Freigabe.

## Später

Themen im Backlog, noch ohne festen Platz.

- **Mandantenfähigkeit und Berechtigungen**: Getrennte Mandanten mit eigenen Rollen, Projektberechtigungen, Konfiguration und Audit-Log sowie Anmeldung per Single Sign-on statt lokalem Benutzerwechsel.
- **Wissensbereich**: Architekturnotizen, Entscheidungen und Leitplanken als strukturierte Bausteine, die Menschen und KI-Läufe direkt nutzen.
- **Kontext- und Kostenvorschau**: Vor dem Start eines KI-Laufs zeigt ein Dialog den gewählten Kontext, das erwartete Token-Budget, Kosten und Dauer.
- **Überblick über interne und externe Läufe**: Eine gemeinsame Ansicht für KI-Läufe, CI-Jobs und Übergaben an externe Werkzeuge, mit Kostenerfassung je Lauf.
- **Schnittstellen-Verzeichnis**: Zentrale Schnittstellen-Repositories, deren Spezifikationen mit Projekten verknüpft und an KI-Läufe übergeben werden.
- **Governance-Checklisten**: Checklisten für Projektstart und Freigabegremien, mit KI-Unterstützung und blockierenden Pflichtpunkten.
- **Automatischer Weg vom Fehler zur Korrektur**: Browser-Diagnose eines gemeldeten Fehlers, isolierter Korrekturzweig mit Tests, eine Review-Ansicht und Prüfung nach dem Ausrollen auf die Test-Stage.
- **GitOps auf Container-Plattformen**: Deployments über ein Konfigurations-Repository, Rückmeldung von Pipeline- und Rollout-Status und Betrieb auf Container-Plattformen mit PostgreSQL.
- **Unternehmensintegration**: Konzepte zur Anbindung von Low-Code- und ERP-Entwicklungsumgebungen sowie eine IDE-Anbindung an KIKokon.
- **Zweite Oberflächensprache**: Englisch als zusätzliche Sprache der Weboberfläche.
- **Einstellbares Task-Präfix**: Jedes Projekt kann einen eigenen Schlüssel für Task-Nummern verwenden.

## Ideen und Konzepte

Konzepte in Ausarbeitung; ob und wie sie umgesetzt werden, ist offen.

- **Community-Beiträge senden und empfangen**: Beiträge aus dem öffentlichen Repository werden kontrolliert übernommen, und eigene Änderungen lassen sich anderen Installationen anbieten.
