# ADR 0001: Plattform-Profile statt eigener Worker pro Plattform

- **Status:** Angenommen
- **Datum:** 2026-12-23
- **Entschieden von:** Projektleitung
- **Verweis:** Konzept-Thread „Plattform-Profile und Platform Owner“, Task TW-509

## Kontext

KIKokon setzt Tasks für Anwendungen auf unterschiedlichen Plattformen um (z. B. Python/React,
Oracle APEX, Jakarta EE mit Angular). Jede Plattform braucht eigene Werkzeuge, Prüfbefehle und
Richtlinien. Zur Wahl stand, je Plattform einen eigenen Worker-Typ zu betreiben oder einen einzigen
Worker-Typ mit austauschbaren Plattform-Profilen zu verwenden.

## Entscheidung

Es gibt **einen** Worker-Typ. Was plattformspezifisch ist (Werkzeuge, Prüfbefehle, Richtlinien,
Vorlagen), beschreibt ein **Plattform-Profil**. Worker melden ihre Fähigkeiten; Aufträge werden
nach den Fähigkeiten verteilt, die das Profil des Tasks verlangt.

## Folgen

- Neue Plattformen kommen als Profil hinzu, nicht als neuer Worker-Code oder neue Infrastruktur.
- Worker bleiben austauschbar; die Verteilung braucht eine gepflegte Fähigkeitsliste je Worker.
- Profile werden zum zentralen Ort für plattformspezifische Regeln (siehe ADR 0002 bis 0005).
