# KIKokon 2.0 Product Roadmap & Backlog

*Erfasst am 14.11.2026 aus der nahtlosen Brainstorming-Reihe (16 E-Mails) & geschärft nach Klärung.*

---

## 🏛️ Epics & Themenschwerpunkte

```mermaid
flowchart TD
    PRM["1. Portfolio & Vorhaben (PRM)"] --> PROJ["2. Projekt- & Thread-Steuerung"]
    PROJ --> DEV["3. AI- & Human-Entwicklung"]
    DEV --> QA["4. Testing, Doku & Compliance"]
    QA --> OPS["5. Service Desk & Live-Support (BMC)"]
```

---

### Epic 1: Portfolio- & Vorhabenmanagement (PRM-Ebene)
> *Kontext:* Abbildung des internen PRM-Tools (Portfolio Resource Management / Multi-Project-Management) und geführter Kunden-Intake.

* **F-01: Kunden-Vorhaben-Intake mit KI-Begleitung**
  * Kunden erfassen Anforderungen dialoggeführt (Ausgangssituation, Ziele, Dringlichkeit).
  * KI strukturiert den Intake vor.
  * Übergabe an den Portfoliomanager zur Umwandlung in ein verbindliches Projekt.
* **F-02: Portfolio-Dashboard & Projekt-Lebenszyklus**
  * Multi-Projekt-Matrix über alle Stadien: *Idee / Intake → Geplant → In Umsetzung → In Betrieb*.
  * Dynamische Restaufwandsschätzung (wird mit jedem Thread/Task präziser).
  * Kriterienbasierte Priorisierung, Filterung und Sortierung.
* **F-03: Ressourcen-Budgetierung & Schwellenwert-Governance**
  * Freigabe von Budgetgrenzen (Entwicklungsaufwand / Token / Kosten) bei Projektstart.
  * Bei 80 % und 100 % Budgeterreichung: automatische Berichterstellung und Genehmigungsschleife für Re-Budgets.

---

### Epic 2: Projekt- & Thread-Steuerung (Hierarchisches Backlog)
> *Kontext:* Strukturierte Planung von Anforderungen vom Projekt bis zum Thread.

* **F-04: Hierarchisches Backlog (Projekt- & Thread-Level)**
  * Backlog pro Gesamtprojekt und granular pro Feature-Thread.
  * Priorisierung von Stories/Tasks nach Business-Value und Dringlichkeit.
* **F-05: Agile Metriken & Burndown-Charts**
  * Automatische Burndown-Visualisierung pro Sprint/Thread.
  * Trend- und Velocity-Analyse basierend auf erledigten Tasks.
* **F-06: Not-Aus & Pausierungs-Schalter (Kill-Switch)**
  * Granularer Not-Aus: Sofortiger Abbruch oder Pause laufender KI-Agenten und Hintergrund-Jobs auf Thread-Ebene oder für das gesamte Projekt.

---

### Epic 3: AI- & Human-Entwicklungskollaboration
> *Kontext:* Optimale Zusammenarbeit zwischen KI und menschlichen Entwicklern.

* **F-07: "Developer Fun Factor" (Human-Challenge Flag)**
  * Markierung spannender/komplexer Teilaufgaben (`human_challenge`), die gezielt für menschliche Entwickler reserviert bleiben.
  * Entwickler sind nicht nur Reviewer, sondern können kreative Schlüsselstellen selbst coden.
* **F-08: Interaktive Kollaborations-Widgets im Thread**
  * To-Do-Checklisten, Entscheidungsbäume, Ja/Nein-Entscheidungsblöcke und interaktive Mermaid-Prozessdiagramme direkt in Threads und Kommentaren.
* **F-09: Zentraler Schnittstellen-Doku-Bereich & Gemeinsame Mockups**
  * Übergreifende Dokumentation für Schnittstellenverantwortliche.
  * Bereitstellung wiederverwendbarer Mock-APIs / Mockups für abhängige Systeme.
* **F-10: Rollenspezifische Dokumentations-Pools**
  * Dedizierte Vorgaben-Bereiche für *Solution Architect*, *Software Architect*, *Entwicklungsleiter*, *Lead PO* und *Schnittstellenverantwortliche*.
  * Vorgaben gelten projektweit oder können gezielt pro Thread injiziert werden.

---

### Epic 4: Testing, Living Docs & DSGVO-Compliance
> *Kontext:* Qualitätssicherung, Abnahme, Dokumenten-Sync nach SharePoint ("meins") und GitHub.

* **F-11: Synthetische Beispieldaten & Demo-Projekt**
  * Vorkonfiguriertes Musterprojekt mit synthetischen Daten für Feature-Demos und Onboarding.
  * Gleichzeitige Nutzung der synthetischen Daten als automatisierte Fixtures für Regressionstests.
* **F-12: End-to-End User Interface Tests als Standard**
  * Standardmäßige Generierung und Ausführung automatisierter UI-Tests (z. B. Playwright).
  * Geführte Abnahmebegleitung mit automatischem Abnahmeprotokoll (Sign-Off).
* **F-13: Automatisierter Dokumenten-Export & Migration**
  * PDF-Download und Anbindung an das interne SharePoint ("meins") für Benutzeranleitungen.
  * Git-Docs-as-Code: Fortlaufender Sync nach `docs/` in GitHub.
  * Import-Assistent für Confluence-Dokus und Jira-Historie (Zusammenfassung von Stories, Review-Kommentaren und Code-Referenzen).
* **F-14: DSGVO-Verarbeitungsverzeichnis**
  * Automatisierte Nachverfolgung aller Datenflüsse: Datenfelder, Personenbezug, Datenherkunft, Empfänger und verarbeitende Systeme.
* **F-15: Automatisches Vulnerability-Management (CVEs)**
  * Webhook-Anbindung für GitHub Dependabot / Security Alerts.
  * Automatische Erstellung von Refactoring-Tasks zur Behebung von Schwachstellen.

---

### Epic 5: Service Desk, Support & Deep-Linking (BMC Helix)
> *Kontext:* Nahtlose Brücke zwischen IT-Service-Management (Support) und Entwicklung.

* **F-16: BMC Helix Webhook & REST-Integration**
  * Generischer Webhook-Endpunkt zur automatischen Übernahme gemeldeter Störungs-Tickets.
  * Automatische Ableitung von FAQs, Bug-Tasks oder Change Requests (CRs).
* **F-17: KI-Support-Engineer (Fehler-Replikation)**
  * KI analysiert eingehende BMC-Tickets und versucht den gemeldeten Fehler auf dem Entwicklungssystem reproduzierbar nachzustellen.
* **F-18: Bidirektionales Deep-Linking mit vorbefülltem State**
  * Aus einem Ticket springt der Entwickler/Tester mit einem Klick direkt in die Zielanwendung.
  * Die genaue Maske/der Schritt wird geöffnet und die im Ticket genannten Formulardaten sind bereits vorbefüllt.
* **F-19: In-App KI-Bedienungs-Assistent**
  * Kontextbezogener Frage-Antwort-Chat für Endanwender zur direkten Bedienung von KIKokon ("Wie lege ich einen neuen Thread an?").

---

## 🎯 Nächste Schritte & Priorisierungsvorschlag

1. **Sprint 1 (Quick Wins & Steuerung):**
   - Not-Aus / Kill-Switch für Threads & Agenten (F-06).
   - "Developer Fun Factor" Flag an Tasks (`human_challenge`) (F-07).
   - Rollen-Dokumentationsbereiche & Architekturregeln im Projekt erweitern (F-10).
2. **Sprint 2 (Service Desk & Deep-Link):**
   - BMC Helix Webhook-Endpunkt für eingehende Tickets (F-16).
   - Deep-Link State-Handling für Tickets (F-18).
3. **Sprint 3 (Portfolio & Backlog):**
   - Portfolio-Übersicht (PRM-Level) & Projekt-Phasen (F-02, F-04).
   - Verarbeitungsverzeichnis (DSGVO) (F-14).
