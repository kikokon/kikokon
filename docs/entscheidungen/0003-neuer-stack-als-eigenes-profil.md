# ADR 0003: Neuer abweichender Stack wird eigenes Profil

- **Status:** Angenommen
- **Datum:** 2026-12-23
- **Entschieden von:** Projektleitung
- **Verweis:** Konzept-Thread „Plattform-Profile und Platform Owner“, Task TW-509

## Kontext

Projekte wollen gelegentlich einen Technologie-Stack einsetzen, den kein bestehendes Profil abdeckt.
Ohne Regel entstünden stille Ausnahmen in einzelnen Projekten, die niemand verantwortet.

## Entscheidung

- Einen neuen, abweichenden Stack **beantragt der Product Owner**.
- Der **Architekt muss zustimmen**.
- Nach Zustimmung wird der Stack ein **eigenes Plattform-Profil** mit eigenen
  Plattformverantwortlichen (ADR 0002).

## Folgen

- Es gibt keine projektlokalen Sonderwege an den Profilen vorbei.
- Jedes Profil hat benannte Verantwortliche; die Zahl der Profile wächst kontrolliert.
- Der Antrags- und Zustimmungsweg muss in KIKokon abbildbar und nachvollziehbar sein.
