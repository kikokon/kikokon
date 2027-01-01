# Öffentlicher Export

KIKokon wird in einem privaten Repository entwickelt. Das öffentliche Repository entsteht daraus mit
`scripts/export-public.sh`: ohne Historie und ohne interne Dateien. Diese Seite ist für die Maintainer gedacht. Im
öffentlichen Repository fehlen die Listen, die das Skript braucht; dort läuft es nicht.

## Wer was baut

- Im öffentlichen Repository prüft [pr-check.yml](../../.github/workflows/pr-check.yml) Pull-Requests, auch aus Forks:
  Sign-off, Backend und Frontend, ohne Zugriff auf Geheimnisse.
- `.github/workflows/release-images.yml` baut die öffentlichen Images bei jedem Versions-Tag: Backend, Frontend und das
  schlanke Worker-Image. Jedes hat einen eigenen Job, ein Fehler hält die anderen nicht auf. Ein neues Paket ist auf ghcr.io
  zuerst privat und muss dort einmal von Hand öffentlich gestellt werden. Das Worker-Image mit Claude Code wird nie veröffentlicht.
- Gemergt wird im privaten Repository. Wie fremde Pull-Requests dorthin kommen, steht unter
  [Beiträge übernehmen](beitraege-uebernehmen.md).

## Exportieren

```bash
bash scripts/export-public.sh /pfad/zum/leeren/ziel                # exportiert main, Archiv /pfad/zum/leeren/ziel.tar.gz
bash scripts/export-public.sh --ref HEAD --no-archive /tmp/export   # wie in der CI
bash scripts/export-public.sh --run-tests /pfad/zum/leeren/ziel     # zusätzlich Backend-Tests und npm run verify in einer Kopie
bash scripts/export-public.sh --roadmap-veraltet-ok /tmp/export     # veraltete docs/roadmap.md nur als Warnung melden
```

Das Skript exportiert den eingecheckten Stand ohne Git-Historie und ohne die Pfade aus `scripts/public-exclude.txt`. Danach prüft es den Baum mit `scripts/ci_public_scan.py` und bricht bei privaten Bezügen ohne Archiv ab.

Bilder, PDF, Schriften und Archive kann diese Prüfung nicht lesen. Sie gehen nur hinaus, wenn Pfad und Prüfsumme in `scripts/public-binaries.txt` stehen. Das gilt auch für Textdateien, in denen ein Bild oder ein langer Base64-Block steckt. Bei einer neuen oder geänderten Datei bricht der Export ab und nennt die fehlende Zeile. Trage sie erst ein, wenn du die Datei angesehen hast und darauf keine Namen, Konten, Adressen oder Orte zu sehen sind. Das reproduzierbare `.tar.gz` dient als Inhalt des ersten Commits im öffentlichen Repository. Das Skript pusht nichts, ändert keine Remotes und legt kein Repository an.

## Roadmap

Soll eine aus Tasks erzeugte [öffentliche Roadmap](../bedienung/roadmap.md) mit hinaus, übergib sie dem Skript:

```bash
ROADMAP_FILE=/tmp/ROADMAP.md bash scripts/export-public.sh /pfad/zum/leeren/ziel
```

Vor dem Export prüft das Skript die Themen-Roadmap: Das Stand-Datum in `docs/roadmap.md` (*Last updated*) und `docs/roadmap.de.md` (*Stand*) muss in beiden Dateien gleich sein, darf nicht vor dem letzten Release-Tag `vX.Y.Z` im exportierten Stand liegen und höchstens 60 Tage vor dem Commit-Datum des Export-Refs. Sonst bricht der Export mit Hinweis ab; `--roadmap-veraltet-ok` lässt ihn bewusst mit Warnung weiterlaufen. Das Skript erzeugt den Roadmap-Text nicht selbst, es arbeitet offline auf dem Git-Stand. Der Inhalt der Roadmap läuft wie jede andere Datei durch den Export-Scan.
