# Architekturentscheidungen (ADRs)

Dieser Ordner hält die Architekturentscheidungen von KIKokon dauerhaft im Repository fest, unabhängig
von Konzept-Threads, Tasks oder Chats, die irgendwann archiviert werden. Jede Entscheidung steht in
einer eigenen, fortlaufend nummerierten Datei (Architecture Decision Record, ADR).

## Wann ein neues ADR angelegt wird

Ein ADR ist fällig, wenn eine Entscheidung

- die Architektur, Rollen und Rechte, Schnittstellen, Datenhaltung oder den Betrieb dauerhaft prägt,
- zwischen mehreren ernsthaften Varianten gewählt hat und die Begründung später noch gebraucht wird,
- eine Leitplanke setzt, an die sich künftige Tasks, Agenten oder Beiträge halten müssen, oder
- ein bestehendes ADR ändert oder aufhebt.

Kein ADR brauchen reine Fehlerbehebungen, Umbenennungen ohne Folgen und Details, die der Code oder
die Fachdokumentation schon eindeutig beschreibt.

## Regeln

- **Dateiname:** `NNNN-kurzer-titel.md` (vierstellige Nummer, Kleinbuchstaben, Bindestriche). Nummern
  werden fortlaufend vergeben und nie wiederverwendet.
- **Unveränderlich:** Ein angenommenes ADR wird inhaltlich nicht mehr umgeschrieben. Ändert sich die
  Entscheidung, entsteht ein neues ADR; das alte erhält den Status „Abgelöst durch ADR NNNN“.
- **Status:** `Vorgeschlagen`, `Angenommen`, `Abgelöst` oder `Verworfen`.
- **Datum:** Tag der Entscheidung im Format `JJJJ-MM-TT`.
- **Öffentlich:** `docs/` geht in den öffentlichen Export. ADRs nennen keine Produkt- oder
  Herstellernamen von Fremdsystemen, wo die Entscheidung herstellerneutral ist, keine Organisationen,
  Hostnamen, IP-Adressen, lokalen Pfade, Gerätenamen und keine Personennamen (Entscheider ist die
  „Projektleitung“ bzw. die Rolle). Interne Ergänzungen gehören in eine eigene, als privat markierte
  Datei, die in `scripts/public-exclude.txt` eingetragen und durch einen Test abgesichert wird.
- **Index:** Jedes neue ADR wird unten im Index eingetragen (ein Test prüft das).

## Vorlage

```markdown
# ADR NNNN: Titel der Entscheidung

- **Status:** Vorgeschlagen
- **Datum:** JJJJ-MM-TT
- **Entschieden von:** Projektleitung
- **Verweis:** Konzept-Thread „…“ / Task TW-…

## Kontext

Welche Frage stand an, welche Kräfte und Randbedingungen wirken, welche Varianten gab es?

## Entscheidung

Was gilt ab jetzt? Kurz, eindeutig, im Präsens.

## Folgen

Was wird dadurch leichter, was schwerer, was ist als Nächstes zu tun?
```

## Index

| Nr. | Entscheidung | Status | Datum |
| :--- | :--- | :--- | :--- |
| 0001 | [Plattform-Profile statt eigener Worker pro Plattform](0001-plattform-profile-statt-worker-pro-plattform.md) | Angenommen | 2026-12-23 |
| 0002 | [Rolle Platform Owner](0002-rolle-platform-owner.md) | Angenommen | 2026-12-23 |
| 0003 | [Neuer abweichender Stack wird eigenes Profil](0003-neuer-stack-als-eigenes-profil.md) | Angenommen | 2026-12-23 |
| 0004 | [Erste Plattform-Profile und ihre Reihenfolge](0004-erste-plattform-profile.md) | Angenommen | 2026-12-23 |
| 0005 | [Maschinell prüfbare Richtlinien in offenen Formaten](0005-maschinell-pruefbare-richtlinien.md) | Angenommen | 2026-12-23 |
| 0006 | [Betrieb und Notfall ohne eigenen Fernzugang](0006-betrieb-und-notfall-ohne-fernzugang.md) | Angenommen | 2026-12-23 |
| 0007 | [Herstellerneutrale Servicedesk-Anbindung](0007-herstellerneutrale-servicedesk-anbindung.md) | Angenommen | 2026-12-23 |
| 0008 | [Community-Beiträge: Sender- und Empfängerseite gemeinsam](0008-community-beitraege-sender-und-empfaenger.md) | Angenommen | 2026-12-23 |
| 0009 | [Übersicht der Automatikläufe: Sichtbarkeit und Warteschlange](0009-automatiklauf-uebersicht-sichtbarkeit-und-warteschlange.md) | Angenommen | 2026-12-24 |
