# Architektur von KIKokon

Diese Seite zeigt, aus welchen Teilen KIKokon besteht und welche Regeln dahinter stehen.

## Bausteine

| Teil | Aufgabe | Technik |
| :--- | :--- | :--- |
| Weboberfläche (`frontend/`) | Tasks, Releases, Reviews und Einstellungen im Browser | React, TypeScript, PrimeReact |
| Backend (`backend/`) | REST-API, Rechte, Automatik und Datenhaltung | Python, Django, Django Ninja |
| Datenbank | alle Daten der Installation | SQLite, für größere Installationen PostgreSQL |
| Worker (`worker/`) | führt KI-Läufe und Prüfungen in getrennten Git-Arbeitsordnern aus | eigener Container oder Linux-Rechner |
| Wächter (`deploy/waechter/`, `tools/kikokon-doctor/`) | prüft KIKokon von außen und hilft bei Störungen | eigenständiges Programm |
| Git-Server | Quellcode, Pull-Requests und CI | Forgejo oder ein anderer angebundener Dienst |

Weboberfläche, Backend und Datenbank genügen für den Start. Worker und Wächter sind optional.

## Weg einer Änderung

1. Ein Mensch legt einen Task an und startet die Umsetzung.
2. Das Backend stellt den Lauf in die Warteschlange und übergibt ihn an einen Worker.
3. Der Worker arbeitet in einem eigenen Git-Arbeitsordner, prüft das Ergebnis und veröffentlicht einen Branch.
4. KIKokon legt den Pull-Request an, liest das CI-Ergebnis und zeigt beides am Task.
5. Nach Review und Freigabe wird gemergt.

KI-Läufe laufen immer im Hintergrund. Ein geschlossener Browser oder ein Seitenwechsel bricht sie nicht ab.

## Grundregeln

- **Rechte:** Jeder schreibende Endpunkt nennt seine erlaubten Rollen, alles andere wird abgelehnt. Siehe [Rollen](../bedienung/rollen.md).
- **Ein Worker-Typ für alle Plattformen:** Unterschiede wie Werkzeuge, Prüfbefehle und Richtlinien stehen im Plattform-Profil.
- **Offene Schnittstellen:** Der [Vertrag für Worker](../../contracts/worker/README.md) ist als OpenAPI beschrieben. Ticketsysteme
  werden über einen allgemeinen Webhook angebunden.
- **Kein eingebauter Fernzugang:** Eingriffe geschehen an der Konsole der eigenen Installation. Dafür gibt es das
  [Runbook](../betrieb/runbook-kikokon-reagiert-nicht.md) und den [Wächter](../../deploy/waechter/README.md).
- **Datenbank zuerst sichern:** Bei SQLite legt KIKokon vor jeder Migration selbst eine Sicherung an. Bei PostgreSQL sichert der
  Betreiber, siehe [Datenbank sichern](../installation.md#37-datenbank-sichern).
- **Läuft auf kleiner Hardware:** Die Images gibt es für `linux/amd64` und `linux/arm64`, zum Beispiel für einen Raspberry Pi.

## Weiterlesen

- [Installation](../installation.md)
- [KI-Worker anbinden](../installation/worker.md)
- [Betrieb in Organisationen](../installation/organisation.md)
