# Öffentliche Roadmap

KIKokon kann aus deinen Tasks und Releases eine Datei `ROADMAP.md` erzeugen, die Außenstehenden zeigt, woran gearbeitet wird.
Hinein kommt nur, was du ausdrücklich freigibst.

## Freigeben

1. **Anwendung:** unter *Anwendungen → Bearbeiten* die Einstellung „Öffentliche Roadmap“ einschalten. Ab Werk ist sie aus.
2. **Text:** Task-Dialog und Releaseplan zeigen dann den Bereich „Öffentliche Roadmap“ mit Titel und Kurzbeschreibung
   (höchstens 600 Zeichen). „Öffentlichen Text vorschlagen“ lässt eine KI einen Entwurf schreiben.
3. **Schalter „Öffentlich“** setzen. Das dürfen nur PRODUCT_OWNER und ADMIN.

Die Datei nennt Releases in Planungsreihenfolge mit ihrem Stand und darunter die freigegebenen Tasks. Nummern, Links und
Story Points stehen nicht darin. Tasks ohne öffentliches Release stehen unter „Weitere Vorhaben“.

## Prüfen und herunterladen

*Einstellungen → Benachrichtigungen und Außenauftritt → Öffentliche Roadmap → Vorschau erzeugen* zeigt die Datei. Vorher sucht ein Filter nach privaten Adressen,
internen Rechnernamen und den Sperrwörtern, die du dort einträgst. Bei einem Treffer gibt es keinen Download, sondern
Zeile, Spalte und Grund. Auf der Kommandozeile:

```bash
python manage.py export_roadmap --output /tmp/ROADMAP.md   # endet bei Treffern mit Code 1
```

## Entwurf nach Themen

Für eine von Hand gepflegte Roadmap in den Abschnitten *Jetzt*, *Als Nächstes*, *Später* und *Ideen und Konzepte* erzeugt
KIKokon an derselben Stelle einen *Roadmap-Entwurf*. Er lässt sich als Pull-Request vorschlagen.
Zusammenfassen, übersetzen und mergen bleibt Handarbeit.

```bash
python manage.py roadmap_entwurf --project <projektname> --output-dir ..   # schreibt docs/roadmap.md und docs/roadmap.de.md
```
