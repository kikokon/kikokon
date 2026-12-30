# Beispiel-Prüfkatalog für sichere und barrierefreie Anwendungsentwicklung

**Quelle:** Beispiel-Richtlinie für interne Webanwendungen, Version 1.0 (Neutrales Muster)
**Zweck dieser Datei:** Neutrales Beispiel für den Prüfkatalog-Import in KIKokon (`python manage.py import_check_catalog docs/governance/pruefkatalog.example.md` oder über `/api/v1/compliance/check-catalogs/import-file`).

---

## 1. Prüfpunkte

Antworttypen: `JA/NEIN` (mit Freitext), `AUSWAHL` (Auswahl mit Freitext), `TEXT`.

### 1.1 Authentifizierung und Berechtigungen (`AUTH`)
- **AUTH-01** Verwendet die Anwendung ein zentrales Anmeldeverfahren (z. B. OIDC / SSO)? `JA/NEIN`
  - → bei NEIN **AUTH-01a** Welche alternative Authentifizierung wird eingesetzt und wie wird sie abgesichert? `TEXT`
- **AUTH-02** Sind alle Benutzerrollen und Berechtigungen dokumentiert und nach dem Prinzip der geringsten Rechte vergeben? `JA/NEIN`
- **AUTH-03** Ist Mehrfaktorauthentifizierung (MFA) für privilegierte Rollen aktiviert? `JA/NEIN`

### 1.2 Datenschutz und Protokollierung (`DATEN`)
- **DATEN-01** Werden personenbezogene Daten verarbeitet? `JA/NEIN`
  - → bei JA **DATEN-01a** Ist die Verarbeitung im Verarbeitungsverzeichnis (Art. 30 DSGVO) erfasst? `JA/NEIN`
- **DATEN-02** Sind Aufbewahrungs- und Löschfristen technisch oder organisatorisch umgesetzt? `JA/NEIN`
- **DATEN-03** Werden sicherheitsrelevante Ereignisse ohne Zugangsdaten oder sensible Nutzdaten protokolliert? `JA/NEIN`

### 1.3 Betrieb, Schnittstellen und Qualität (`BETRIEB`)
- **BETRIEB-01** Sind alle externen Schnittstellen dokumentiert und versioniert? `JA/NEIN`
- **BETRIEB-02** Welche Betriebs- und Verfügbarkeitsklasse gilt für die Anwendung? `AUSWAHL: Normal | Hoch | Kritisch`
- **BETRIEB-03** Besteht ein dokumentiertes Sicherungs- und Wiederherstellungskonzept? `JA/NEIN`

---

## 2. Zusammenfassung der MUSS-Regeln für Code und Architektur

| ID | Regel |
|---|---|
| M-01 | Alle Netzwerkverbindungen zu externen und internen Diensten sind transportverschlüsselt (TLS). |
| M-02 | Keine Zugangsdaten, Schlüssel oder API-Tokens im Quellcode, in Prompts oder in Logdateien. |
| M-03 | Änderungen an produktiven Daten und Freigaben erfordern eine nachvollziehbare Prüfung. |
| M-04 | Eingaben an Schnittstellen werden serverseitig validiert; ausgehende Abrufe sind gegen SSRF abgesichert. |
