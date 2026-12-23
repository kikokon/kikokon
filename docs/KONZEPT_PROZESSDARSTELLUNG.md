# Konzept: Abläufe sichtbar machen (TW-100, TW-111, TW-108)

Stand 08.12.2026. Ergebnis der Prüfaufgabe, noch keine Umsetzung und noch keine Tasks.
Am Ende stehen drei Wege und eine Empfehlung; die Entscheidung liegt beim PO.

## 1. Mit welchem Werkzeug entstand der Screenshot in TW-111?

Sehr wahrscheinlich mit **draw.io (diagrams.net) im Skizzenstil**. Dafür spricht:

- handgezeichnete Umrisse und schraffierte Füllungen bei normaler, nicht handschriftlicher Schrift
- Wolken als Form für die Ticket-Verweise und Fähnchen als Symbol, beides aus der Formenbibliothek von draw.io
- das feine Raster im Hintergrund
- Verweise auf Tickets als unterstrichene Links in den Formen

Excalidraw zeichnet ähnlich, hat aber keine Wolkenform und nutzt im Standard eine Handschrift.
Sicher ist das nicht: Am Bild allein lässt sich nicht ablesen, ob es die freie Web-Fassung oder das
Plugin für Confluence oder Jira war.

Was das Bild leistet, ist die eigentliche Anforderung: ein Ablauf aus Schritten und Verzweigungen,
farblich gruppiert, und **an jedem Schritt der Verweis auf das zugehörige Ticket**.

## 2. Drei Wünsche, die man trennen sollte

| Task | Wunsch | Kern |
| --- | --- | --- |
| TW-100 | Übersicht, wie KIKokon arbeitet; am Task sehen, in welchem Schritt er steht und wer blockiert | eine feste Karte des Ablaufs mit Markierung „hier steht dieser Task“ |
| TW-111 | Anforderungen als Prozessdiagramm, dessen Schritte auf Tasks und Threads verweisen | ein Diagramm je Vorhaben, verknüpft mit dem Board |
| TW-108 | Whiteboard wie Miro für Sitzungen mit Kunden; Flipchart-Fotos übernehmen | freies Zeichnen und Sammeln, danach Übernahme in Tasks |

TW-100 und TW-111 brauchen dasselbe Bauteil (ein Diagramm, dessen Knoten etwas über Tasks wissen).
TW-108 ist etwas anderes: eine freie Fläche ohne feste Struktur.

## 3. Was heute schon da ist

- **Bildanhänge gehen an die KI.** Ein Flipchart-Foto am Task, Thread oder im Konzept-Thread kann die KI lesen und in Anforderungen übersetzen. Der Teil „Flipchart-Fotos einfließen lassen“ aus TW-108 geht damit im Kern schon.
- **Wo ein Task steht**, weiß KIKokon: Status, Schrittanzeige des Automatiklaufs, getrennte Zustände für gemergt, auf Test und auf Prod, offene Rückfragen im Posteingang, Abhängigkeiten („hängt ab von“).
- **Diagramm-Widget am Thread:** Es speichert Mermaid-Text, zeigt ihn aber nur als Text an. Gezeichnet wird nichts; eine Diagramm-Bibliothek ist nicht eingebunden.

## 4. Bausteine im Vergleich

| Baustein | Lizenz | Stärke | Schwäche für uns |
| --- | --- | --- | --- |
| **Mermaid** | MIT | Diagramm als Text: versionierbar, von der KI erzeugbar, Knoten können Links tragen und nach Status gefärbt werden | kein freies Zeichnen, Anordnung bestimmt die Bibliothek |
| **React Flow** | MIT | Knoten und Kanten als React-Komponenten, volle Kontrolle über Aussehen und Verhalten | man baut den Editor selbst; deutlich mehr Arbeit |
| **Excalidraw** | MIT | echtes Whiteboard als React-Komponente, sieht aus wie der Screenshot, Bilder auf der Fläche | gemeinsames Arbeiten in Echtzeit ist nicht eingebaut und müsste das eigene Backend leisten; großes Paket |
| **tldraw** | eigene Lizenz | sehr gutes Whiteboard | braucht in Produktion einen Lizenzschlüssel; für gewerbliche Nutzung kostenpflichtig, sonst Wasserzeichen. **Scheidet aus.** |
| **bpmn-js** | bpmn.io-Lizenz | echte BPMN-Notation mit gutem Editor | das Wasserzeichen muss sichtbar bleiben; BPMN ist für Fachanwender oft zu schwer |
| **draw.io** | Apache 2.0 | allen vertraut, so entstand der Screenshot | der Einbettungsmodus ist laut Doku nur über `embed.diagrams.net` vorgesehen, also einen fremden Server. Selbst betreiben heißt ein weiterer Container. Status und Links kämen nur über eigenen Code am XML. |
| **anatomy** (aus TW-100) | – | ein Agent-Skill, der isometrische Schaubilder technischer Systeme als SVG erzeugt | kein Baustein für Abläufe oder Verweise. Denkbar für ein einmal erzeugtes Schaubild der Systemlandschaft. |

Für alle Bibliotheken gilt: Sie vergrößern das Frontend spürbar und müssen so eingebunden werden,
dass sie erst geladen werden, wenn jemand ein Diagramm öffnet. Auf dem Pi zählt das.

## 5. Drei Wege

### Weg 1: Diagramm als Text (Mermaid)

- Ein Vorhaben (Thread oder Konzept) bekommt ein Prozessdiagramm als Text. Die KI erzeugt es aus der Beschreibung oder aus einem Flipchart-Foto; der PO ändert den Text oder lässt nachschärfen.
- Knoten tragen Task- oder Thread-Schlüssel (`TW-…`, `TH-…`). KIKokon färbt sie nach Status und öffnet beim Klick den Task.
- Für TW-100 eine feste Seite „So läuft ein Task durch KIKokon“ in der Hilfe; am Task ist der aktuelle Schritt markiert, mit dem, worauf er wartet.
- **Deckt:** TW-111 weitgehend, TW-100 ganz. **Deckt nicht:** freies Zeichnen (TW-108).
- **Aufwand:** klein bis mittel, zwei bis drei PRs. Eine neue Bibliothek, keine Stack-Änderung.
- **Risiko:** Die Anordnung ist nicht frei wählbar; große Abläufe werden unübersichtlich.

### Weg 2: Whiteboard (Excalidraw)

- Eine freie Fläche je Thread oder Sitzung: Kärtchen, Pfeile, Rahmen, Fotos. Zuerst für eine Person oder mit Speichern und Neuladen, ohne gleichzeitiges Zeichnen.
- Elemente lassen sich mit Tasks verknüpfen; aus markierten Kärtchen entstehen Tasks. Die KI bekommt das Board als Bild und schlägt Struktur vor.
- **Deckt:** TW-108, und TW-111 in der freien Form des Screenshots. **Deckt nicht:** die Live-Markierung aus TW-100.
- **Aufwand:** mittel bis groß. Status-Färbung und Verknüpfung sind eigener Code. Gleichzeitiges Arbeiten mit dem Kunden wäre ein eigenes, größeres Stück.
- **Risiko:** großes Paket im Frontend; ohne Echtzeit bleibt es hinter Miro zurück.

### Weg 3: draw.io einbetten

- Der vertraute Editor in KIKokon, Diagramme als Datei am Thread.
- **Deckt:** freies Zeichnen wie im Screenshot.
- **Aufwand und Risiko:** Entweder gehen die Diagramme über einen fremden Server, oder es kommt ein weiterer Container auf den Pi. Verweise auf Tasks und Status-Färbung müssten über das XML gebaut werden. **Nicht empfohlen.**

## 6. Empfehlung

1. **Jetzt Weg 1.** Er erfüllt TW-100 und den Kern von TW-111 (Ablauf mit Verweisen und Status) mit dem kleinsten Eingriff, und die KI kann Diagramme schreiben und lesen.
2. **TW-108 vorerst über Fotos.** Sitzungen am Flipchart fotografieren, Bild an den Konzept-Thread hängen, die KI leitet Anforderungen und das Diagramm ab. Das geht mit Weg 1 ohne Whiteboard.
3. **Weg 2 erst, wenn Sitzungen wirklich am Bildschirm stattfinden sollen.** Dann als eigenes Vorhaben, mit der Frage vorab, ob gleichzeitiges Arbeiten nötig ist.

## 7. Offene Fragen an den PO

1. Reicht für TW-111 ein automatisch angeordnetes Diagramm, oder muss die Anordnung frei sein wie im Screenshot?
2. Soll das Diagramm am Thread, am Konzept-Thread oder am Release hängen?
3. Finden Anforderungssitzungen mit Kunden am Bildschirm statt, und müssen dabei mehrere gleichzeitig zeichnen?
4. Für TW-100: Reicht die Markierung „hier steht der Task und darauf wartet er“, oder soll sichtbar sein, **welche Person** am Zug ist? Letzteres setzt Benutzer voraus (TW-14).

## 8. Entscheidungen des PO (08.12.2026)

| Frage | Antwort | Folge |
| --- | --- | --- |
| 1. Anordnung des Diagramms | a: automatisch reicht | Weg 1 (Mermaid) |
| 2. Wo hängt das Diagramm | c: am Release | Prozessdiagramm je Release, Knoten verweisen auf die Tasks des Releases |
| 3. Sitzungen mit Kunden | b: am Bildschirm, eine Person zeichnet | zusätzlich Weg 2 in der Einzelvariante: Whiteboard (Excalidraw) ohne gleichzeitiges Zeichnen |
| 4. Wer ist am Zug (TW-100) | a: „hier steht der Task und darauf wartet er“ reicht | keine Personen, TW-14 bleibt unberührt |

Umsetzung in kleinen PRs, Release DRAFT-2:

1. **TW-100:** Diagramm-Baustein (Mermaid, wird erst beim Öffnen geladen), feste Seite „So läuft ein Task durch KIKokon“ und am Task die Markierung des aktuellen Schritts mit dem, worauf er wartet.
2. **TW-111:** Prozessdiagramm am Release. Es entsteht aus den Tasks des Releases und ihren Abhängigkeiten, lässt sich als Text ergänzen (Schritte, Verzweigungen), färbt Knoten nach Status und öffnet beim Klick den Task.
3. **TW-108:** Whiteboard für Sitzungen am Bildschirm (Excalidraw, wird erst beim Öffnen geladen). Eine Person zeichnet, gespeichert wird am Release oder Thread; Elemente lassen sich mit Tasks verknüpfen. Kein gleichzeitiges Zeichnen.

Die Paketgrößen von Mermaid und Excalidraw werden beim Einbinden gemessen und im jeweiligen PR genannt.

## 9. Quellen zu Lizenzen und Einbettung (geprüft am 08.12.2026)

- tldraw: https://tldraw.dev/sdk-features/license-key und https://tldraw.dev/legal/tldraw-license
- Excalidraw: https://npmjs.com/package/@excalidraw/excalidraw
- bpmn-js: https://forum.bpmn.io/t/license-questions/85
- draw.io: https://www.drawio.com/docs/reference/embed-mode/
- anatomy: https://ossinsight.io/analyze/wheresryan22/anatomy

Mermaid und React Flow (beide MIT) habe ich nicht erneut nachgeschlagen; die Angabe stammt aus meinem Wissen und
sollte vor einer Einbindung an der jeweiligen Lizenzdatei geprüft werden.
