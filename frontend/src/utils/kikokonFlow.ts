/**
 * Überblick „So arbeitet KIKokon“: vier Phasen, darunter Leitplanken und Kontext.
 * Dasselbe Diagramm steht als Text in docs/einstieg/ablauf.md (der Test apps.projects.tests_docs_sync hält beide gleich).
 *
 * Aufbau: Die vier Phasen stehen nebeneinander und sind nur von Phase zu Phase verbunden – so ordnen sich
 * die Schritte in jeder Phase von oben nach unten an, und das Bild bleibt lesbar statt endlos breit.
 */
export const KIKOKON_FLOW_CODE = `flowchart TB
  subgraph FLOW[" "]
    direction LR
    subgraph P1["1 · Idee und Anliegen"]
      direction TB
      Q1["Service-Desk-Ticket"]:::quelle
      Q2["Konzept-Thread, Brainstorming"]:::quelle
      Q3["Whiteboard-Runde"]:::quelle
      K1["KI analysiert, schlägt Tasks vor"]:::ki
      M1(["PO prüft, legt Task an"]):::mensch
      Q1 --> K1
      Q2 --> K1
      Q3 --> M1
      K1 --> M1
    end
    subgraph P2["2 · Schärfen und Planen"]
      direction TB
      K2["Backlog-Grooming: KI findet Dubletten, Abhängigkeiten"]:::ki
      M2(["PO entscheidet jeden Vorschlag"]):::mensch
      S2["Schärfung: Ziel, Kriterien, Skill"]:::schritt
      R2["Release planen, Prozessdiagramm"]:::schritt
      K2 --> M2 --> S2 --> R2
    end
    subgraph P3["3 · Umsetzen und Prüfen"]
      direction TB
      K3["Überschneidungsprüfung: berührte Dateien"]:::ki
      K4["KI setzt um: eigener Worktree, Worker"]:::ki
      F1{"Rückfrage der KI?"}:::frage
      M3(["Antwort im Posteingang"]):::mensch
      K5["Prüflauf: Tests, Build, Nachweis"]:::ki
      M4(["Review durch einen Menschen"]):::mensch
      C1["Pull-Request auf Forgejo, CI auf dem Worker"]:::schritt
      M5(["Mensch gibt frei und merged"]):::mensch
      K3 --> K4 --> F1
      F1 -- "ja" --> M3 --> K4
      F1 -- "nein" --> K5 --> M4
      M4 -- "Nachbesserung" --> K4
      M4 -- "passt" --> C1 --> M5
    end
    subgraph P4["4 · Ausliefern und Betreiben"]
      direction TB
      G1["Release-Gate: Tasks fertig, Nachweise da"]:::regel
      D1["Test-Stage"]:::schritt
      M6(["Mensch promotet nach Prod"]):::mensch
      B1["Backup vor Migration, Health-Check"]:::regel
      O1["Betrieb auf dem Raspberry Pi: Logs, Diagnose, CVE-Prüfung"]:::schritt
      R4["Störung oder Wunsch: zurück zum Service Desk. Dringend: Hotfix-Release"]:::quelle
      G1 --> D1 --> M6 --> B1 --> O1
      O1 -.-> R4
    end
    P1 ==> P2 ==> P3 ==> P4
  end

  subgraph LP["Leitplanken · gelten in jeder Phase"]
    direction LR
    L1["Human-in-the-Loop: KI schlägt vor, Mensch entscheidet"]:::regel
    L2["Not-Aus je Projekt und Schreibschutz"]:::regel
    L3["Jeder KI-Lauf ist nachlesbar: KI-Läufe, Prompt-Historie"]:::regel
    L4["Ohne Release keine Umsetzung, ohne Prüfnachweis kein Merge"]:::regel
    L1 ~~~ L2 ~~~ L3 ~~~ L4
  end

  subgraph KX["Kontext · daraus arbeitet die KI"]
    direction LR
    X1["Projektziele und Architekturregeln"]:::kontext
    X2["KI-Skills und Worker-Profile"]:::kontext
    X3["Code-Karte, Anwendungen, Abhängigkeiten"]:::kontext
    X4["Spezifikationen und Doku"]:::kontext
    X1 ~~~ X2 ~~~ X3 ~~~ X4
  end

  FLOW ~~~ LP
  LP ~~~ KX

  style FLOW fill:#FFFFFF,stroke:#FFFFFF
  classDef mensch fill:#FBEBD2,stroke:#A86E17,stroke-width:2px,color:#333333
  classDef ki fill:#E2DBF8,stroke:#6142C4,stroke-width:2px,color:#333333
  classDef schritt fill:#FFFFFF,stroke:#616161,color:#333333
  classDef quelle fill:#EAF1FC,stroke:#3D7BD9,color:#333333
  classDef frage fill:#FFFFFF,stroke:#6142C4,color:#333333
  classDef regel fill:#F5F5F5,stroke:#333333,stroke-dasharray:4 3,color:#333333
  classDef kontext fill:#E8F5F1,stroke:#1E8A6E,color:#333333`;

/** Was die Farben bedeuten */
export const KIKOKON_FLOW_LEGEND = [
  { label: 'Ein Mensch entscheidet', fill: '#FBEBD2', stroke: '#A86E17', dashed: false },
  { label: 'Die KI arbeitet', fill: '#E2DBF8', stroke: '#6142C4', dashed: false },
  { label: 'Eingang', fill: '#EAF1FC', stroke: '#3D7BD9', dashed: false },
  { label: 'Schritt im System', fill: '#FFFFFF', stroke: '#616161', dashed: false },
  { label: 'Regel', fill: '#F5F5F5', stroke: '#333333', dashed: true },
  { label: 'Kontext', fill: '#E8F5F1', stroke: '#1E8A6E', dashed: false },
] as const;
