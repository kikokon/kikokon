# KIKokon Brandkit 1.1

**KIKokon – Viele Fäden. Ein Ergebnis.**

**KIKokon – Many Threads. One Solution.** (English tagline)

Das Brandkit basiert auf dem freigegebenen Markenboard für TW-490. Das Logo wurde für die praktische Verwendung als Vektor nachgezeichnet. Die Wortmarke ist exakt `KIKokon` geschrieben, das `KI` steht in Violett vor `Kokon`. Im Dark Mode ist die Wortmarke weiß.

## Einstieg

- `Brandguide.pdf` enthält den druckbaren Markenleitfaden.
- `Brandguide.html` ist die bearbeitbare, im Browser lesbare Fassung.
- `Brandguide-EN.pdf` und `Brandguide-EN.html` enthalten den englischen Markenleitfaden.
- `01-Logo/` enthält transparente SVG- und PNG-Logo-Varianten. Dateien mit `-EN-` verwenden den englischen Claim. Die SVG-Schrift besteht aus Pfaden und funktioniert unabhängig von installierten Fonts.
- `02-Icons/` enthält Favicon, App-Icons, Apple-Touch-Icon, PWA-Icons und das Manifest-Beispiel.
- `03-Typografie/` enthält die normale variable DM-Sans-Schrift inklusive OFL-Lizenz.
- `04-Design-Tokens/` enthält wiederverwendbare CSS-Variablen und JSON-Design-Tokens.
- `05-Vorlagen/` enthält die deutschen und englischen OpenGraph-Grafiken in 1200 × 630 px.
- `06-Referenz/` enthält das vom PO freigegebene Markenboard.

## Empfohlene Verwendung in der Anwendung

- Header/Sidebar: `KIKokon-horizontal-light.svg` bzw. `KIKokon-horizontal-dark.svg`.
- Login/Titelseite: `KIKokon-mit-Claim-light.svg` bzw. die Dunkelvariante.
- Kleine Navigation: `KIKokon-Symbol.svg`.
- Favicon: `favicon.svg` und als Fallback `favicon.ico`. Apple-Touch und PWA-Icons getrennt verlinken.
- Social Preview: `KIKokon-OpenGraph-1200x630.png`.

Beispiel für die Integration der Browser-Icons (Pfade an das tatsächliche öffentliche Asset-Verzeichnis anpassen):

```html
<link rel="icon" type="image/svg+xml" href="/icons/favicon.svg">
<link rel="icon" type="image/x-icon" href="/icons/favicon.ico">
<link rel="apple-touch-icon" href="/icons/apple-touch-icon.png">
<meta name="theme-color" content="#603FC2">
<meta property="og:image" content="/assets/KIKokon-OpenGraph-1200x630.png">
```

Die CSS-Datei kann in die vorhandene Theme-Struktur integriert werden. Der relative Fontpfad ist gegebenenfalls anzupassen. Statusfarben und bestehende semantische Tokens des Produkts werden weiterhin fachlich festgelegt.

## Schriftquelle

DM Sans Variable aus dem [Google Fonts Repository](https://github.com/google/fonts/tree/main/ofl/dmsans), unter der mitgelieferten SIL Open Font License. Sie darf gemäß den Lizenzbedingungen lokal gebündelt werden. Das Markenboard und die Vektorvarianten enthalten die vereinbarte KIKokon-Wortmarke.

## Marke und Lizenz

Name „KIKokon“, Logo, Bildmarke und die übrigen Dateien dieses Brandkits (deutsch und englisch) sind **nicht** Teil der Open-Source-Lizenz (EUPL 1.2) des Codes. Sie dürfen nur für unveränderte offizielle Versionen verwendet werden; Einzelheiten regelt [TRADEMARKS.md](../../TRADEMARKS.md). Ausgenommen ist die Schrift DM Sans in `03-Typografie/`, die unter der mitgelieferten SIL Open Font License steht.

Dieses Brandkit ersetzt seit 22.12.2026 das frühere Brand Kit „ThreadWeaver Studio“. Die Anwendung verwendet dieses Brandkit seit TW-490.
