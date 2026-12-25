# ADR 0006: Betrieb und Notfall ohne eigenen Fernzugang

- **Status:** Angenommen
- **Datum:** 2026-12-23
- **Entschieden von:** Projektleitung
- **Verweis:** Konzept-Thread „KIKokon-Wächter“, Task TW-509

## Kontext

Fällt eine Installation aus oder gerät sie in einen fehlerhaften Zustand, muss jemand eingreifen
können. Ein in KIKokon eingebauter Fernzugang wäre bequem, vergrößert aber die Angriffsfläche und
widerspricht dem Betrieb in fremden, abgeschotteten Umgebungen.

## Entscheidung

- KIKokon bringt **keinen eigenen Fernzugang** mit.
- Eingriffe erfolgen über die **Konsole der jeweiligen Installation** durch deren Betreiber.
- KIKokon liefert dafür **Messwerte**, **Alarmierung** und eine **Reparatur-CLI** mit festen,
  protokollierten Befehlen (keine freien Shell-Befehle).

## Folgen

- Keine zusätzlichen offenen Ports oder Zugangsdaten für Fernwartung.
- Wiederkehrende Notfälle müssen als feste Reparaturbefehle abgebildet werden; jeder Aufruf wird
  protokolliert.
- Betreiber brauchen eine verständliche Anleitung für die Reparatur-CLI.
