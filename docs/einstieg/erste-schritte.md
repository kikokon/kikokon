# Erste Schritte

Diese Seite setzt eine laufende Installation voraus, etwa aus dem [Schnellstart](../../README.de.md#schnellstart).
Ein KI-Worker ist dafür nicht nötig: Planen, verwalten und freigeben geht auch ohne.

## 1. Anmelden

Öffne <http://localhost/>. Beim ersten Mal legst du das Admin-Konto an. Der Einrichtungscode steht im Log:

```bash
docker logs kikokon-backend
```

## 2. Beispielprojekt laden

```bash
docker exec kikokon-backend python manage.py seed_demo
```

Danach gibt es das Projekt „Beispielprojekt: Serviceportal“ mit zwei Threads, drei Tasks und zwei Stages. Der Befehl darf
mehrmals laufen, er legt nichts doppelt an.

## 3. Umsehen

| Menüpunkt | Was du dort siehst |
| :--- | :--- |
| *Übersicht* | Was gerade läuft, was wartet und welche Releases als Nächstes kommen |
| *Aufgabenboard* | Alle Tasks nach Status. Ein Klick öffnet den Task |
| *Projekte* | Ziele, Threads, Stages und der *Releaseplan* je Projekt |
| *KI-Studio* | KI-Läufe, ihre Eingaben und Ergebnisse |
| *Einstellungen* | Verbindungen, Worker, Benachrichtigungen und Konten |

So sieht das mit dem Beispielprojekt aus:

![Übersicht mit laufender Arbeit, wartenden Punkten und den nächsten Releases des Beispielprojekts](../screenshots/kikokon/demo-uebersicht.png)

![Aufgabenboard mit den Tasks des Beispielprojekts, nach Status in Spalten sortiert](../screenshots/kikokon/demo-aufgabenboard.png)

![Geöffneter Task mit Beschreibung, Status und Zuordnung zum Projekt](../screenshots/kikokon/demo-task.png)

![Projektseite des Beispielprojekts Serviceportal mit Ziel, Threads und Stages](../screenshots/kikokon/demo-projekt.png)

## 4. Eigenes Projekt anlegen

1. *Projekte → Neues Projekt*: Name und, falls vorhanden, die Adresse des Git-Repositorys eintragen.
2. Beschreibe das Ziel und die Regeln für die Architektur. KIKokon gibt beides an jeden Task und jeden KI-Lauf weiter.
3. *Neuer Thread*: Ein Thread bündelt, was fachlich zusammengehört.
4. *Neuer Task*: Beschreibe das gewünschte Ergebnis und woran man erkennt, dass es fertig ist.

## 5. Wie es weitergeht

- Den ganzen Weg bis zur Freigabe zeigt [Von der Idee zum Release](ablauf.md).
- Damit KI-Agenten Tasks umsetzen, brauchst du einen [KI-Worker](../installation/worker.md).
- Wer was darf, steht unter [Rollen und Rechte](../bedienung/rollen.md).
- Meldungen aufs Handy oder per E-Mail richtest du unter [Benachrichtigungen](../bedienung/benachrichtigungen.md) ein.
