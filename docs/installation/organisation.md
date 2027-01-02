# Betrieb in Organisationen (Profil `organisation`)

Das Betriebsprofil `KIKOKON_PROFILE=organisation` härtet KIKokon für den produktiven
Einsatz in Behörden- und Unternehmensumgebungen (z. B. Red Hat OpenShift / Kubernetes hinter
einem OAuth-/Reverse-Proxy mit TLS-Terminierung).

Bei einer Störung hilft das [Runbook „KIKokon reagiert nicht“](../betrieb/runbook-kikokon-reagiert-nicht.md).
Die [Anleitung zum Wächter](../../deploy/waechter/README.md) beschreibt Einrichtung, Überwachung und Alarme.

Für den Link unter **Einstellungen** die vollständige HTTP- oder HTTPS-Adresse des veröffentlichten
Runbooks als `KIKOKON_RUNBOOK_URL` in der Backend-Umgebung oder der YAML-Konfiguration setzen.
Nach dem Backend-Neustart zeigt die Seite den Link an. Bei leerer oder ungültiger Adresse erscheint ein Hinweis.

## PostgreSQL-Abhängigkeiten und Probelauf

Das normale Lockfile `backend/requirements.lock` enthält den Treiber
`psycopg[binary]` inklusive des passenden Binärpakets; jedes Backend-Image kann damit SQLite und
PostgreSQL. `backend/requirements-organisation.lock` ist inhaltsgleich und bleibt nur erhalten, damit
bestehende Aufrufe mit `--build-arg BACKEND_REQUIREMENTS=requirements-organisation.lock` weiter funktionieren.

```bash
cd backend
python -m pip install --only-binary=:all: --require-hashes -r requirements.lock
```

Für OpenShift genügt das normale Backend-Image:

```bash
docker build --build-context doctor=tools/kikokon-doctor -f docker/backend.Dockerfile -t kikokon-backend:organisation backend
```

Sicherung und Umzug von SQLite nach PostgreSQL: [Installation, Abschnitte 3.7 und 3.8](../installation.md#37-datenbank-sichern).

Für den Betrieb die `DATABASE_URL` der PostgreSQL-Datenbank über die Umgebung setzen. Zum Testen reicht SQLite: `DATABASE_URL`
leer lassen und genau einen Backend-Pod betreiben. Die Sicherheitsvorgaben dieses Profils gelten in beiden Fällen.

Reihenfolge, Pflichtwerte und Prüfschritte für OpenShift stehen in der [OpenShift-Anleitung](../../openshift/README.md#3-ausrollen),
ebenso, was noch nicht auf einem echten Cluster geprüft ist.

Der CI-Probelauf verwendet eine eigene PostgreSQL-Datenbank im Service-Container.
Für die lokale Wiederholung eine leere, ausschließlich für diesen Test bestimmte
Datenbank bereitstellen und deren URL per Umgebung übergeben:

```bash
cd backend
export TW_POSTGRES_TEST_DATABASE_URL='postgresql://kikokon@localhost:5432/kikokon_test'
python manage.py test config.tests_organisation_profile.OrganisationPostgreSQLTests
```

Der Test führt Migrationen aus, lädt die WSGI-Anwendung im Profil `organisation`,
liest die Benutzertabelle über PostgreSQL und prüft den Health-Endpunkt auf HTTP 200.
Ohne bereitgestellte Datenbank wird dieser Test übersprungen.

## 1. Verbindliche Sicherheitsvorgaben im Profil `organisation`

Beim Start prüft `config.profiles.validate_startup_config` alle Pflichtwerte und Sicherheitsregeln.
Fehlt ein Pflichtwert oder ist ein Wert unsicher konfiguriert, bricht der Prozess sofort mit
`ImproperlyConfigured` und einer konkreten Fehlerliste ab:

| Bereich | Einstellung | Vorgabe im Profil `organisation` |
| --- | --- | --- |
| Debug | `DJANGO_DEBUG` | Muss `False` sein |
| Signatur-Schlüssel | `DJANGO_SECRET_KEY` | Pflicht, mindestens 32 zufällige Zeichen, kein Platzhalter |
| Erlaubte Hosts | `DJANGO_ALLOWED_HOSTS` | Pflicht, kein `*`, nicht ausschließlich `localhost`/`127.0.0.1`. Auf OpenShift zusätzlich der Host, den die Zustandsprüfungen senden (`kikokon-backend`) |
| Pflichtanmeldung | `STRICT_AUTH` | Muss `True` sein (kein anonymer Zugriff, kein Heimnetz-Komfortmodus) |
| Rollen aus Headern | `ALLOW_HEADER_ROLES` | Muss `False` sein (`X-KIKokon-Role` und `X-Forwarded-Role` werden nie akzeptiert) |
| Authentifizierungsquelle | `KIKOKON_TRUSTED_PROXIES` oder `KIKOKON_API_TOKEN` | Mindestens eines sicher konfiguriert (gültige IP/CIDR ohne `0.0.0.0/0` bzw. `::/0`; Token mind. 32 Zeichen, kein Platzhalter) |
| Geheimnis des Anmelde-Proxys | `KIKOKON_PROXY_SECRET_FILE` | Pflicht, sobald `KIKOKON_TRUSTED_PROXIES` gesetzt ist: Datei mit einer Zeile, mind. 32 zufällige Zeichen, kein Platzhalter ([Abschnitt 6](#6-sicherer-weg-vom-anmelde-proxy-zum-backend)) |
| Rolle bei Proxy-Anmeldung | `KIKOKON_PROXY_ROLE_SOURCE` | Standard `group`, umstellbar auf `profile` ([Abschnitt 5](#5-zugang-und-rolle-bei-der-anmeldung-über-den-proxy)) |
| Sichere Cookies | `SESSION_COOKIE_SECURE`, `CSRF_COOKIE_SECURE` | Müssen `True` sein (`SESSION_COOKIE_HTTPONLY=True`) |
| Proxy-TLS | `SECURE_PROXY_SSL_HEADER_ENABLED` | Standard `True`: `X-Forwarded-Proto: https` zählt als HTTPS |
| HSTS | `SECURE_HSTS_SECONDS`, `SECURE_HSTS_INCLUDE_SUBDOMAINS` | Standard aus, nur bei eigener Adresse bewusst einschalten ([HTTPS](#https-und-lange-rollenlisten)) |
| CORS | `CORS_ALLOW_ALL_ORIGINS`, `CORS_ALLOWED_ORIGINS` | `CORS_ALLOW_ALL_ORIGINS=False`; eingetragene Origins ausschließlich `https://`. Dasselbe gilt für `CSRF_TRUSTED_ORIGINS`: hier die Adresse im Browser eintragen, wenn ein Proxy TLS beendet |
| Webhooks | `WEBHOOK_SECRET`, `WEBHOOK_SECRET_OPTIONAL` | `WEBHOOK_SECRET` Pflicht (mind. 32 Zeichen, kein Platzhalter), `WEBHOOK_SECRET_OPTIONAL=False` |
| Automatischer Merge | `AUTO_MERGE_ENABLED` | Muss `False` sein (Release-Automatiklauf bietet ausschließlich `MANUAL`, Einschalten per API wird mit HTTP 403 abgelehnt) |
| CLI-Worker | `CLI_WORKER_ENABLED` | Standard `False` (Worker-Endpunkte antworten mit HTTP 403). Nur mit `ORGANISATION_WORKER_ENABLED=True` erlaubt, siehe [Abschnitt 4](#4-worker-bewusst-einschalten) |
| Wake-on-LAN | `WOL_ENABLED` | Muss `False` sein, auch mit eingeschalteten Workern (keine Weckpakete) |
| Zugangsdatenschlüssel | `SECRETS_KEY_FILE_ONLY`, `KIKOKON_SECRETS_KEY_FILE` | Ausschließlich aus Datei; Umgebungsvariable `KIKOKON_SECRETS_KEY` wird beim Start **und** zur Laufzeit abgelehnt |

## 2. Schlüssel für gespeicherte Zugangsdaten (nur aus Datei)

Gespeicherte Stage-Zugangsdaten (Oracle-APEX-Passwörter/Wallets und Container-Stage-Secrets in
`apps.projects.secret_box`) werden mit einem Hauptschlüssel von mindestens 32 Zeichen verschlüsselt.

- **Verboten im Profil `organisation`:** Übergabe über die Umgebungsvariable
  `KIKOKON_SECRETS_KEY` oder über die YAML-Konfigurationsdatei.
- **Pflicht im Profil `organisation`:** Einbinden als geschützte Datei (z. B. OpenShift-/Kubernetes-Secret-Volume
  unter `/var/run/secrets/kikokon/secrets.key` mit Dateirechten `0400` oder über einen
  HashiCorp-Vault-Agent) und Verweis über `KIKOKON_SECRETS_KEY_FILE`.

Beispiel (OpenShift / Kubernetes):

```yaml
env:
  - name: KIKOKON_PROFILE
    value: "organisation"
  - name: KIKOKON_SECRETS_KEY_FILE
    value: "/var/run/secrets/kikokon/secrets.key"
volumeMounts:
  - name: secrets-box-key
    mountPath: /var/run/secrets/kikokon
    readOnly: true
volumes:
  - name: secrets-box-key
    secret:
      secretName: kikokon-box-key
      defaultMode: 0400
```

**Compose:** Die Ergänzung `docker/docker-compose.organisation.yml` setzt das Profil und bindet die Datei ein. Pfad als
`KIKOKON_SECRETS_KEY_SOURCE` in die `.env` eintragen, `KIKOKON_SECRETS_KEY` wirkt damit nicht mehr:

```bash
(umask 077; openssl rand -hex 32 > /pfad/zur/datei/secrets-key)
```

Sind schon Zugangsdaten gespeichert, gehört stattdessen der bisherige Wert von `KIKOKON_SECRETS_KEY` in die Datei. Sonst sind sie nicht mehr lesbar.
Die vollständigen Aufrufe stehen in den Abschnitten [6](#6-sicherer-weg-vom-anmelde-proxy-zum-backend), [8](#8-portal-im-pvp-r-profil) und
[10](#10-anmeldung-mit-oauth2-proxy).

## 3. Rotation des Schlüssels (unterbrechungsfrei)

Die Schlüsseldatei unterstützt eine **mehrzeilige** Darstellung (eine Zeile je Schlüssel, leere
Zeilen werden ignoriert):

- **Zeile 1** ist der aktive **Primärschlüssel** (wird für alle neuen Verschlüsselungen genutzt
  und beim Entschlüsseln zuerst geprüft).
- **Zeilen 2..N** sind optionale **Altschlüssel** (dienen während einer Rotation ausschließlich
  zum Entschlüsseln noch nicht umgeschlüsselter Datenbankeinträge).

### Geplante Rotation ohne Ausfallzeit

1. **Neuen Schlüssel erzeugen** (mindestens 32 zufällige Zeichen, z. B. 48 Bytes Base64url):
   ```bash
   python3 -c "import secrets; print(secrets.token_urlsafe(48))"
   ```
2. **Schlüsseldatei zweizeilig aktualisieren** (neuer Schlüssel in Zeile 1, bisheriger Schlüssel
   in Zeile 2) – im OpenShift-Secret oder im Vault-Agent-Template:
   ```text
   <NEUER_SCHLUESSEL_ZEILE_1>
   <ALTER_SCHLUESSEL_ZEILE_2>
   ```
   Warten, bis der Secret-Mount bzw. Vault-Agent die aktualisierte Datei im Pod sichtbar macht.
   Ab diesem Zeitpunkt werden neue Zugangsdaten mit dem neuen Schlüssel gespeichert, während
   bestehende Einträge nahtlos lesbar bleiben.
3. **Trockenlauf prüfen** (verändert keine Daten, prüft die Entschlüsselbarkeit aller Felder):
   ```bash
   python manage.py rotate_secrets_key --dry-run
   ```
4. **Atomare Umverschlüsselung ausführen** (alle verschlüsselten Felder in `ProjectStage` und
   `ContainerStageConfig` werden in einer Datenbanktransaktion mit Zeile 1 neu verschlüsselt):
   ```bash
   python manage.py rotate_secrets_key
   ```
5. **Verifizieren, dass alle Felder den neuen Primärschlüssel nutzen**:
   ```bash
   python manage.py rotate_secrets_key --verify
   ```
6. **Altschlüssel aus der Schlüsseldatei entfernen**, sodass nur noch Zeile 1 (neuer Schlüssel)
   enthalten ist, und abschließend erneut prüfen:
   ```bash
   python manage.py rotate_secrets_key --verify
   ```

### Notfall-Rotation (Verdacht auf Schlüsselkompromittierung)

1. Alle externen Zugangsdaten (DB-Passwörter, Wallets, SSH-Schlüssel, Registry-Tokens) direkt
   an den Zielsystemen widerrufen und neu erzeugen.
2. Schlüsseldatei sofort durch **ausschließlich** einen neuen Zufallsschlüssel (einzeilig) ersetzen.
3. Die neuen Zielsystem-Zugangsdaten an den betroffenen Stages in KIKokon neu hinterlegen.
4. Optional mit `python manage.py rotate_secrets_key --verify` prüfen, dass keine unlesbaren
   Alteinträge verblieben sind.

## 4. Worker bewusst einschalten

Ohne weitere Angaben sind Worker in diesem Profil aus. Für KI-Läufe über Worker diese Werte setzen und das Backend neu starten:

| Variable | Ablage | Vorgabe |
| --- | --- | --- |
| `ORGANISATION_WORKER_ENABLED` | ConfigMap oder YAML-Konfiguration | `True` schaltet Worker ein, `CLI_WORKER_ENABLED` ist dann nicht nötig |
| `WORKER_ALLOWED_URLS` | ConfigMap oder YAML-Konfiguration | Vollständige Adressen aller Worker, kommagetrennt, ohne Zugangsdaten |
| `WORKER_TOKEN` | nur Secret | Mindestens 32 zufällige Zeichen, kein Platzhalter. Wirkt nur zusammen mit `WORKER_HOST` |
| `WORKER_HOST`, `WORKER_PORT` | ConfigMap oder YAML-Konfiguration | Optional: Name ohne `http://` und Port des Workers, der `WORKER_TOKEN` bekommt |
| `WORKER_REPOS_BASE_DIR` | nur ConfigMap | Ordner für Klone auf dem Worker, beim Container-Worker `/work/repos`. Daraus entsteht der Repo-Pfad neuer Projekte, solange ihnen kein Worker zugewiesen ist. Ist einer zugewiesen, gilt dessen Repo-Wurzel. Ohne diese Variable zählt die Repo-Wurzel des ersten Workers |

Beispiel für einen Worker ohne Eintrag in den Einstellungen, dazu `WORKER_TOKEN` im Secret mit demselben Wert wie
`KIKOKON_WORKER_TOKEN` im Worker:

```yaml
ORGANISATION_WORKER_ENABLED: "True"
WORKER_HOST: "worker.example.org"
WORKER_PORT: "8099"
WORKER_ALLOWED_URLS: "http://worker.example.org:8099"
```

Fehlt das Token oder eine gültige Adresse, startet das Backend nicht. Die Meldung nennt die Variable, nie ihren Wert.

**Eingetragene Worker:** Jeder Worker unter *Einstellungen → Worker und Vorschauen* braucht sein eigenes Token. Seine Adresse muss in
`WORKER_ALLOWED_URLS` stehen. KIKokon speichert die Tokens verschlüsselt mit dem Schlüssel aus `KIKOKON_SECRETS_KEY_FILE`. Bei
mehreren Workern alle dort eintragen.

**`WORKER_TOKEN`:** KIKokon sendet es nur an `http://WORKER_HOST:WORKER_PORT`. Sind Worker eingetragen, bekommt es nur der zuerst
angelegte, und nur mit genau dieser Adresse und ohne eigenes Token. Ohne `WORKER_HOST` wird es nie gesendet, bleibt aber für den Start
Pflicht. `http://WORKER_HOST:WORKER_PORT` gilt zusätzlich als freigegeben, auch wenn es nicht in `WORKER_ALLOWED_URLS` steht.

**Nur API-Schlüssel oder Gateway:** Auf einem Worker mit Abo- oder Kontoanmeldung, oder wenn sich die Zugangsart aus seinem Status
nicht ablesen lässt, startet kein KI-Lauf. Die Worker-Verwaltung nennt den Grund.

**Nach der Umstellung:** Den Worker bearbeiten und **Worker speichern**, auch ohne Änderung. Ein wacher Worker wird bei
wartenden Läufen von selbst neu geprüft, ein schlafender oder vom Skalieren ausgeschalteter erst nach dem Speichern.
Gebundene Läufe lassen sich in der Automatik-Übersicht auf einem anderen Worker neu beginnen.

**Verschlüsselung:** Der Worker selbst spricht nur HTTP. Für eine `https://`-Adresse muss ein TLS-Proxy davor stehen; ein solcher Worker
gehört mit eigenem Token in die Einstellungen. Über `http://` gehen Token und Aufträge im Klartext, daher nur in einem
abgeschotteten Netz verwenden, in dem allein das Backend den Worker erreicht. Auf OpenShift grenzt eine NetworkPolicy den Zugriff ein.
Sie liegt den Vorlagen bei, verschlüsselt aber nichts und ist noch nicht auf einem echten Cluster geprüft.

**OpenShift:** Die [Vorlagen je Worker](../../openshift/README.md#4-worker) enthalten auch die Schritte vom ersten Worker bis zum Modellprofil.

Der Schalter ändert nur diesen einen Punkt:

- Wake-on-LAN und automatischer Merge bleiben aus und lassen sich auch in den Einstellungen nicht einschalten. Ein Worker muss
  daher dauerhaft laufen.
- Pflichtanmeldung und alle übrigen Vorgaben aus Abschnitt 1 gelten weiter.

Meldet KIKokon im Betrieb, dass eine Worker-Adresse nicht freigegeben oder ein Token nicht lesbar ist, die genannte Variable
prüfen. `/api/v1/health` antwortet dabei weiter mit HTTP 200.

Zum Abschalten `ORGANISATION_WORKER_ENABLED` auf `False` setzen und das Backend neu starten. Eingetragene Worker bleiben gespeichert.

## 5. Zugang und Rolle bei der Anmeldung über den Proxy

Der Proxy meldet den Benutzer in `X-Forwarded-User` und seine Gruppen, durch Komma getrennt, in `X-Forwarded-Groups`.
KIKokon wertet beide Header nur von Adressen aus `KIKOKON_TRUSTED_PROXIES` und mit dem [Geheimnis des Proxys](#6-sicherer-weg-vom-anmelde-proxy-zum-backend) aus. Den
Zugang prüft es bei jeder Anfrage neu.

| Einstellung | Bedeutung |
| --- | --- |
| `KIKOKON_PROXY_GROUP_ROLES` | Ordnet Gruppen den Rollen zu, z. B. `tw-admins=ADMIN,tw-dev=DEVELOPER` oder als JSON. Bei mehreren passenden Gruppen gilt die Rolle mit den meisten Rechten. |
| `KIKOKON_PROXY_ROLE_SOURCE` | `group`: Die Gruppe hat Vorrang. `profile`: Die Rolle aus dem KIKokon-Konto hat Vorrang. Standard ist `group` im Profil `organisation`, sonst `profile`. |

| Situation | `group` | `profile` |
| --- | --- | --- |
| Gruppe und Konto vorhanden | Rolle der Gruppe | Rolle des Kontos |
| Nur Gruppe | Rolle der Gruppe | Rolle der Gruppe |
| Nur Konto, Gruppen sind zugeordnet | kein Zugang | Rolle des Kontos |
| Nur Konto, `KIKOKON_PROXY_GROUP_ROLES` ist leer | Rolle des Kontos | Rolle des Kontos |
| Weder Gruppe noch Konto mit Rolle | kein Zugang | kein Zugang |
| Konto in KIKokon gesperrt | kein Zugang | kein Zugang |
| Konto nicht prüfbar (Datenbankfehler) | kein Zugang | kein Zugang |

„Kein Zugang“ gilt auch für das Lesen. KIKokon antwortet mit HTTP 403, bei einem Datenbankfehler mit 503, und die Oberfläche
nennt den Grund. Eine Passwort-Sitzung oder ein API-Token in derselben Anfrage ändert daran nichts. Mit `group` wirkt eine
entzogene Gruppe, sobald der Proxy sie nicht mehr mitschickt. Bei einem Datenbankfehler bleibt eine schon geöffnete Seite
stehen, damit Eingaben nicht verloren gehen; Daten liefert KIKokon in dieser Zeit nicht.

Ohne Kennung (siehe [Abschnitt 7](#7-name-e-mail-kennung-und-abmelden)) gehört ein Konto zum gemeldeten Benutzer, wenn der Name bis auf Groß- und Kleinschreibung gleich ist, auch bei Umlauten.
Eine Sperre greift weiter: Ist `weiss` gesperrt, kommt auch `weiß` nicht hinein. Namen mit Komma, Steuerzeichen, unsichtbaren
Zeichen, besonderem Leerraum oder Sonderformen von Buchstaben (z. B. Ligaturen) sowie mit mehr als 150 Zeichen werden abgewiesen. Ist noch kein Admin-Konto eingerichtet, die Ersteinrichtung ohne
den Proxy aufrufen oder vorher eine Gruppe der Rolle `ADMIN` zuordnen. Ebenso abgewiesen werden Namen, die wie die Kennzeichnung eines
API-Tokens aussehen, z. B. `anna (API-Token)`.

**Nur eindeutige Gruppen zuordnen.** Wer eine Gruppe anlegen oder umbenennen darf, könnte ihr sonst den Namen der Admin-Gruppe geben.
In `KIKOKON_PROXY_GROUP_ROLES` deshalb nur Gruppennamen eintragen, die im Anmeldedienst eindeutig und nicht frei wählbar sind, oder die
Kennungen der Gruppen, wenn der Proxy sie sendet. Trennzeichen ist nur das Komma. Gruppen mit einem Komma im Namen lassen sich nicht zuordnen: Aus `lesen,tw-admins` läse KIKokon zwei
Gruppen. Darf jemand Gruppen mit Komma im Namen anlegen, deshalb immer die Kennungen der Gruppen senden. Groß- und Kleinschreibung zählt nicht.

**Bürgerinnen und Bürger** kommen nie hinein. Meldet ein Portal den Benutzer `[citizen]`, antwortet KIKokon mit HTTP 403, auch wenn Kennung und
Rolle stimmen. Es entsteht kein Konto.

### Rollen mit Zusatz in Klammern

Manche Portale liefern Rollen mit einem Zusatz, der sagt, für welche Organisation sie gelten, z. B. `APP_LESEN(OKZ=TEST-01)`.
Damit KIKokon den Zusatz auswertet, beides setzen:

| Einstellung | Bedeutung |
| --- | --- |
| `KIKOKON_PROXY_GROUP_FORMAT` | `plain` (Standard): Der ganze Text ist der Gruppenname. `parameters`: Rolle und Zusatz werden getrennt gelesen. |
| `KIKOKON_PROXY_ORGANISATIONS` | Für welche Organisationen diese Installation da ist, z. B. `OKZ=TEST-01` oder `OKZ=TEST-01,OKZ=TEST-02`. Alle Abteilungen einer Organisation: [`OKZ=TEST-*`](#rollen-je-abteilung). Pflicht mit `parameters`. |

Es zählt nur, **wofür** eine Person berechtigt ist, nicht, aus welcher Organisation sie kommt. Beispiel mit
`KIKOKON_PROXY_ORGANISATIONS=OKZ=TEST-01` und `KIKOKON_PROXY_GROUP_ROLES=APP_ADMIN=ADMIN,APP_LESEN=DEVELOPER`:

| Das Portal meldet | Rolle in KIKokon |
| --- | --- |
| `APP_LESEN(OKZ=TEST-01)` | `DEVELOPER` |
| `APP_LESEN(OKZ=TEST-01,OKZ=TEST-02)` | `DEVELOPER` |
| `APP_ADMIN(OKZ=TEST-02);APP_LESEN(OKZ=TEST-01)` | `DEVELOPER` |
| `APP_ADMIN(OKZ=TEST-02)` | kein Zugang |
| `APP_ADMIN` oder `APP_ADMIN()` | kein Zugang |

- **Rolle ohne Zusatz zulassen:** in der Zuordnung leere Klammern schreiben, z. B. `APP_ADMIN()=ADMIN`. Der Eintrag gilt nur für die Rolle ohne Zusatz.
- **Nur für bestimmte Werte:** `APP_ADMIN(OKZ=TEST-01)=ADMIN`. Das grenzt weiter ein, erweitert `KIKOKON_PROXY_ORGANISATIONS` aber nie.
- **Weitere Schlüssel:** `APP_LESEN(OKZ=TEST-01,BEREICH=7)` gibt keine Rolle, solange `BEREICH` nicht eingetragen ist. Soll er nicht
  zählen, `BEREICH=*` ergänzen. Mit `BEREICH=7` ist er Pflicht: Verschiedene Schlüssel müssen alle passen, beim gleichen Schlüssel genügt
  einer der Werte. `OKZ=*` lässt jede Organisation zu, auch neben festen Werten.
- **Trennzeichen:** Zwischen Rollen gelten Komma und Semikolon, in der Klammer trennt nur das Komma. Vor `,`, `)` und `\` in einem Wert
  steht ein umgekehrter Schrägstrich. Eine öffnende Klammer in einem Wert schreibt man als `&#40;`, sonst gilt der Text als unlesbar. Groß- und Kleinschreibung zählt bei Werten, bei Rollen und Schlüsseln nicht.
- **Unlesbarer Text**, z. B. eine offene Klammer, gibt keine Rolle, auch nicht aus dem lesbaren Teil. Im Log steht der Grund ohne die Rollen.
  Das gilt auch für fremde Gruppen im selben Header, z. B. `Gruppe (Wien` oder `BEREICH\Gruppe`. Der Proxy soll deshalb nur die Rollen für KIKokon senden.
- **Keine frei wählbaren Gruppennamen:** Eine Gruppe namens `x;APP_ADMIN(OKZ=TEST-01)` ergäbe die Admin-Rolle. `parameters` nur nutzen, wenn allein
  die Verwaltung des Portals die gesendeten Rollen vergibt.

`parameters` braucht `KIKOKON_PROXY_ROLE_SOURCE=group` und mindestens eine zugeordnete Rolle. Sonst startet das Backend nicht und nennt die Variable.

#### Rollen je Abteilung

Vergibt das Portal Rollen je Abteilung, z. B. `APP_LESEN(OKZ=TEST-ABT01)`, musst du nicht jede Abteilung eintragen. Ein Stern am Ende gilt für alle
Abteilungen einer Organisation. Beispiel mit `KIKOKON_PROXY_ORGANISATIONS=OKZ=TEST-*` und der Zuordnung von oben:

| Das Portal meldet | Rolle in KIKokon |
| --- | --- |
| `APP_LESEN(OKZ=TEST-ABT01)` | `DEVELOPER` |
| `APP_LESEN(OKZ=TEST-ABT01);APP_ADMIN(OKZ=TEST-ABT02)` | `ADMIN`, die höchste Rolle zählt in der ganzen Installation |
| `APP_LESEN(OKZ=TEST)` | kein Zugang. Soll auch `TEST` selbst gelten: `OKZ=TEST,OKZ=TEST-*` |
| `APP_LESEN(OKZ=TESTX)` oder `APP_LESEN(OKZ=TESTX-ABT01)` | kein Zugang |

- **Wo der Stern stehen darf:** nur am Ende und nur nach `-`, `.` oder `/`. Diese Zeichen trennen üblicherweise Organisation und Abteilung. Davor muss ein
  Buchstabe oder eine Ziffer stehen. `_` zählt nicht, weil es oft zum Namen selbst gehört. Hinter dem Trennzeichen muss die Rolle mit einem
  Buchstaben oder einer Ziffer weitergehen: `TEST-` allein gibt keinen Zugang.
- **Unklare Muster** wie `TEST*`, `*-ABT01` oder `TE*ST` brechen den Start ab. Die Meldung nennt `KIKOKON_PROXY_ORGANISATIONS`. Das gilt auch für
  einen Stern in anderer Schreibweise, z. B. `&#42;` oder `\*`. Ein Stern als normales Zeichen in einem Wert lässt sich nicht eintragen.
- **Vorher prüfen:** Das Muster gilt für alles, was so beginnt. Heißt eine andere Organisation `TEST-NORD`, gehört auch sie zu `TEST-*`.
  Dann ein längeres Muster nehmen, z. B. `OKZ=TEST-MITTE-*`, oder die Abteilungen einzeln eintragen.
- **Stern in der Rolle einer Person:** Er ist dort nur ein Zeichen. `APP_LESEN(OKZ=TEST-*)` gibt mit `OKZ=TEST-*` keinen Zugang.
- **Nicht in der Zuordnung:** In `KIKOKON_PROXY_GROUP_ROLES` gibt es keine Muster. `APP_ADMIN(OKZ=TEST-*)=ADMIN` gilt für keine Abteilung.

**Zugang entziehen:** In diesen Fällen genügt es nicht, die Gruppe zu entziehen oder das Konto zu löschen:

- **API-Tokens:** Außerhalb des Profils `organisation` gelten sie weiter, auch wenn die Person keine passende Gruppe mehr hat. Deshalb das Konto in
  KIKokon sperren **und** ihre Tokens unter **Einstellungen → Sicherheit und Konten** widerrufen: Die Sperre allein beendet nur die Anmeldung, nicht die Tokens.
  Im Profil `organisation` haben Tokens aus den Einstellungen keine Wirkung.
- **Gelöschte Konten:** Mit `KIKOKON_PROXY_CREATE_ACCOUNTS=true` entsteht ein gelöschtes Konto beim nächsten Besuch neu, solange die Person eine
  passende Gruppe hat. Konten deshalb sperren, nicht löschen.
- **Ohne eigenes Konto** folgt der Name dem Anmeldedienst. Wer dort umbenannt wird, gilt in KIKokon als andere Person, auch beim
  Vier-Augen-Prinzip. Wo das zählt, Konten anlegen und mit einer Kennung verknüpfen ([Abschnitt 7](#7-name-e-mail-kennung-und-abmelden)).

**Abgewiesene Anmeldungen** stehen als Warnung im Log des Backends, mit Name und Grund und je Fall höchstens einmal je Minute. Gruppen, Geheimnis
und Token stehen dort nie.

Beide Werte stehen in der Umgebung oder in der Konfigurationsdatei, nicht in den Einstellungen der Oberfläche: Sie entscheiden,
wer überhaupt hineinkommt. In der Oberfläche könnte ein Admin-Konto die Vorgabe des Betreibers aufheben oder alle aussperren.
Ein unbekannter Wert bricht den Start mit einer Meldung ab, ebenso mit `group` eine Gruppenzuordnung ohne eine einzige
gültige Rolle. Beides gilt nur, wenn `KIKOKON_TRUSTED_PROXIES` gesetzt ist. Einzelne unbrauchbare Einträge und mit `group` eine leere Zuordnung meldet KIKokon beim Start als Warnung im Log.

### Portal ausgefallen, wie komme ich hinein?

**Mit der Oberfläche gar nicht, bis Portal oder Anmeldedienst wieder laufen.** Das ist Absicht: Jeder zweite Weg wäre auch ein Weg am
Anmeldedienst vorbei. Ein neues Passwort hilft nicht, denn Passwörter und Djangos `/admin` zählen im Profil `organisation` nicht. KIKokon
läuft inzwischen weiter.

Wer Zugriff auf den Server hat, erreicht die API mit dem festen API-Token. Er muss **vorher** eingerichtet sein:

- `KIKOKON_API_TOKEN` mit mindestens 32 zufälligen Zeichen.
- `KIKOKON_API_TOKEN_ROLE`: ohne Angabe `DEVELOPER`, mit einer unbekannten Rolle startet das Backend nicht. Für Konten und Einstellungen braucht es `ADMIN`. Dann ist der Token so
  wertvoll wie ein Admin-Konto. Wer ihn sonst nicht braucht, setzt die Rolle erst im Notfall um und startet das Backend neu.

Mit Compose stehen beide Werte in der `.env`. Weitergereicht werden sie von `docker/docker-compose.organisation.yml`.

Im Container des Backends (Docker: `docker exec -it kikokon-backend bash`, OpenShift: `oc rsh deployment/kikokon-backend`). Den Host aus
`DJANGO_ALLOWED_HOSTS` einsetzen:

```bash
curl -sS -H "Host: kikokon.example.org" -H "Authorization: Bearer $KIKOKON_API_TOKEN" http://localhost:8000/api/v1/auth/status
```

`"via": "token"` heißt, der Token gilt. Ebenso gehen alle anderen Aufrufe der API. Diese Befehle brauchen keinen Token:

| Befehl | Wirkung |
| --- | --- |
| `python manage.py proxy_accounts` | zeigt Konten und ihre Kennung, mit `--link` und `--unlink` lassen sie sich ändern |
| `python manage.py write_protection --unlock <name>` | entsperrt ein Konto |

Danach die Rolle des Tokens zurückstellen und das Backend neu starten. Änderungen über die API stehen unter dem Namen des Tokens in Verlauf
oder Log. Die beiden Befehle protokollieren nichts, also selbst notieren, was geändert wurde.

## 6. Sicherer Weg vom Anmelde-Proxy zum Backend

Der Weg ist: Browser → Anmelde-Proxy → nginx im Frontend → Backend. Der Proxy weist sich dabei mit einem gemeinsamen Geheimnis aus, das
er bei jeder Anfrage im Header `X-KIKokon-Proxy-Secret` mitschickt. nginx reicht es nur durch und kennt es nicht. Das Backend nimmt
den Benutzer nur an, wenn die Absenderadresse eingetragen ist **und** das Geheimnis stimmt.

| Angriff | Was schützt |
| --- | --- |
| Browser schickt gefälschte Header, kein Proxy-Betrieb | nginx leert sie |
| Browser oder Pod umgeht den Proxy und schickt nginx direkt einen Benutzer-Header | Das Geheimnis fehlt, HTTP 403 |
| Pod aus einem eingetragenen Netz schickt dem Backend direkt einen Benutzer-Header | Das Geheimnis fehlt, HTTP 403 |
| Geheimnis ist bekannt, die Adresse aber fremd | Die Adresse fehlt in `KIKOKON_TRUSTED_PROXIES`, HTTP 403 |
| Browser schickt gefälschte Header durch den Proxy | **Nur der Proxy selbst**, siehe unten |

**Ohne Benutzer-Header greift dieser Schutz nicht.** Wer den Proxy umgeht und keinen `X-Forwarded-User` schickt, wird behandelt, als gäbe
es keinen Proxy. Im Profil `organisation` hilft ihm dann nur der feste API-Token. Eine Sitzung zählt dort nie, `/admin` und die
Anmeldung mit Passwort sind gesperrt. In den anderen Profilen gelten die
Regeln des Heimbetriebs: Sitzung und Token. Schreiben ohne Anmeldung geht über nginx mit `KIKOKON_LOGIN_PROXY_ENABLED=true` nie. Leitet der
Proxy `/api/` direkt an das Backend, geht es, solange der Schreibschutz aus ist. Dort den Schreibschutz einschalten und das Backend nur
für den Proxy erreichbar machen.

nginx prüft den Proxy absichtlich nicht selbst. Es sähe nur dessen Adresse, und die wechselt im Cluster. Trüge nginx das Geheimnis
selbst ein, könnte sich jeder als beliebiger Benutzer ausgeben, der nginx erreicht.

### Einrichten

1. **Geheimnis erzeugen:** eine Zeile mit mindestens 32 Zeichen, ohne Leerzeichen und Komma. Für nichts anderes verwenden:
   ```bash
   (umask 077; openssl rand -hex 32 | tr -d '\n' > proxy-secret)
   ```
2. **Anmelde-Proxy:** Er muss bei jeder Anfrage diese Header selbst setzen (für Name, E-Mail und Kennung zusätzlich die aus Abschnitt 7) und gleichnamige aus dem Browser verwerfen:
   `X-Forwarded-User`, `X-Forwarded-Groups` und `X-KIKokon-Proxy-Secret` mit dem Inhalt der Datei. Gleichnamige
   Header aus dem Browser muss er auch dann verwerfen, wenn er selbst keinen Wert dafür hat, zum Beispiel bei einem Benutzer ohne
   Gruppen. Sonst bestimmt der Browser die Gruppen und damit die Rolle. Kann ein Proxy keinen festen
   Header aus einer Datei oder einem Secret setzen, eignet er sich nicht. Das Geheimnis darf nicht in seinem Log stehen.
3. **Backend:** `KIKOKON_PROXY_SECRET_FILE` auf die eingebundene Datei setzen und in `KIKOKON_TRUSTED_PROXIES` die Adresse eintragen,
   von der das Backend die Anfrage bekommt. Das ist die von nginx, nicht die des Anmelde-Proxys.
4. **Frontend:** `KIKOKON_LOGIN_PROXY_ENABLED=true` setzen. Ohne den Schalter leert nginx alle Benutzer-Header.
5. Backend und Frontend neu starten.

**OpenShift:** Alle Werte stehen in der [Vorlage](../../openshift/config-secrets.example.yaml), das Geheimnis im Secret
`kikokon-proxy-secret`.

**Compose:** Die Werte in der `.env` setzen und die Ergänzung mit angeben. Den Netzbereich zeigt `docker network inspect`:

```bash
# .env: KIKOKON_TRUSTED_PROXIES=<netz-des-frontends>  KIKOKON_PROXY_SECRET_SOURCE=/pfad/zur/datei/proxy-secret
docker compose --env-file .env -f docker/docker-compose.yml -f docker/docker-compose.organisation.yml \
  -f docker/docker-compose.login-proxy.yml up -d
```

In einem anderen Betriebsprofil `-f docker/docker-compose.organisation.yml` weglassen, auch bei den Aufrufen in den Abschnitten 8 und 10.

### Zusätzlich absichern

- **Nur der Proxy erreicht nginx.** Die Route oder der veröffentlichte Port zeigt auf den Anmelde-Proxy, nicht auf das Frontend.
  Sonst umgeht ein Browser die Anmeldung am Proxy. Einen fremden Benutzer kann er nicht vortäuschen. Er sieht aber die Oberfläche
  und kann es mit einem API-Token versuchen. Lesen und Schreiben ohne Anmeldung weist KIKokon mit HTTP 401 ab.
- **Nur das Frontend erreicht das Backend.** Im Cluster eine NetworkPolicy anlegen, die am Backend nur die Pods des Frontends und
  eingetragene Dienste zulässt. Das ist besonders wichtig, wenn in `KIKOKON_TRUSTED_PROXIES` das ganze Pod-Netz steht.
- **Verschlüsselung:** Hinter dem Proxy geht das Geheimnis im Klartext durch das Netz. Wer dort mitliest, kann sich als Proxy ausgeben.

### HTTPS und lange Rollenlisten

**HTTPS:** nginx sieht selbst nur `http`, weil die Verschlüsselung davor endet. Mit `KIKOKON_LOGIN_PROXY_ENABLED=true` übernimmt es deshalb
`X-Forwarded-Proto`, aber nur mit dem Wert `http` oder `https`. Die Brücke aus
[Abschnitt 8](#8-portal-im-pvp-r-profil) setzt den Wert selbst. Sonst muss ihn der Webserver setzen, der HTTPS beendet, und einen Wert aus
dem Browser ersetzen. Bei nginx: `proxy_set_header X-Forwarded-Proto $scheme;`. Ohne den Schalter bleibt der Header ohne Wirkung.
Hängen zwei Stationen ihren Wert an (`https, https`), zählt das als `http`. Die letzte Station soll den Wert ersetzen.

**HSTS** (`Strict-Transport-Security`) sagt dem Browser, dass er eine Adresse nur noch über HTTPS aufrufen darf. Das gilt für den **ganzen Host**,
auch für andere Anwendungen darauf, und lässt sich vor Ablauf kaum zurücknehmen. KIKokon sendet es deshalb von sich aus nicht.

- **Hinter einem Portal:** aus lassen. Der Host gehört dem Portal, also setzt das Portal HSTS.
- **Eigene Adresse nur für KIKokon:** am besten setzt es der Webserver davor, dann gilt es auch für die Seiten der Oberfläche. Sonst `SECURE_HSTS_SECONDS`
  zuerst auf `300` setzen, alles prüfen und dann erhöhen, z. B. auf `31536000` (ein Jahr). KIKokon sendet es nur mit den Antworten des
  Backends (`/api/`, `/media/`).
- **Unteradressen:** `SECURE_HSTS_INCLUDE_SUBDOMAINS=true` nur setzen, wenn jede davon HTTPS hat.
- **Zurücknehmen:** Mit `0` sendet KIKokon nichts mehr. Browser, die den Wert schon kennen, halten sich bis zum Ablauf daran, außer der
  Webserver davor sendet eine Zeit lang `max-age=0`. Bis zu diesem Stand kam der Wert (ein Jahr, mit Unteradressen) über das mitgelieferte nginx nur mit Dateien
  unter `/media/` an, und nur, wenn der Server davor `X-Forwarded-Proto: https` sendet.

**Lange Rollenlisten:** KIKokon liest bis zu 32767 Zeichen Rollen je Person. So viel nimmt jede Station je Kopfzeile an:

| Station | Grenze je Kopfzeile |
| --- | --- |
| Brücke zum Portal | 64 KiB |
| nginx im Frontend, mit `KIKOKON_LOGIN_PROXY_ENABLED=true` | 128 KiB, weil das Cookie von `oauth2-proxy` das ganze Token enthält |
| Backend, mit `KIKOKON_TRUSTED_PROXIES` | 128 KiB |
| nginx und Backend ohne Anmelde-Proxy | 8 KiB, wie bisher |

Den Speicher belegt nur eine Anfrage, die ihn braucht: höchstens zwei solche Puffer in Brücke und nginx. Ist eine Kopfzeile größer, antworten sie mit
HTTP 431 und „Die Angaben … sind zu groß“. Mit `KIKOKON_PROXY_GROUP_FORMAT=parameters`
liest KIKokon höchstens 32767 Zeichen. Sind es mehr, meldet es HTTP 403 „kein Zugang“, im Log des Backends steht „zu lang“. Der Inhalt steht nie im Log.

**Grenzen davor** kann KIKokon nicht ändern. Mit deren Verwaltung klären:

| Station | Was sie begrenzen kann |
| --- | --- |
| Portal oder eigener Webserver | Länge einer Kopfzeile. Apache und nginx nehmen ohne eigene Einstellung nur rund 8 KB an (`LimitRequestFieldSize`, `large_client_header_buffers`). Mit `oauth2-proxy` muss auch die Antwort mit den Cookies hineinpassen, bei nginx `proxy_buffer_size` und `proxy_buffers` |
| Filter (WAF) | Länge einer Kopfzeile, aller Kopfzeilen und der Cookies, dazu ihre Anzahl. Manche Regeln sperren auch Klammern und Semikolon, wie sie in Rollen stehen |
| OpenShift-Router | Alle Kopfzeilen zusammen, üblich sind rund 24 KB (`headerBufferBytes` weniger `headerBufferMaxRewriteBytes` am IngressController). Das gilt für `edge` und `reencrypt`. Bei `passthrough`, wie in der Vorlage der Brücke, liest der Router die Kopfzeilen nicht |

Eine Absage von dort sieht anders aus als die von KIKokon und fehlt im Log von KIKokon. Am besten nur die Rollen für KIKokon
senden lassen.

### Wechsel und Fehlersuche

Zum Wechseln die Datei am Proxy und am Backend ersetzen und beide neu starten. Bis beide den neuen Wert haben, weist KIKokon die
Anmeldung über den Proxy ab. Anmeldung mit API-Token, Worker und Webhooks ohne Benutzer-Header laufen weiter.

| Meldung | Ursache |
| --- | --- |
| Start bricht ab und nennt `KIKOKON_PROXY_SECRET_FILE` | Datei fehlt, ist nicht lesbar, zu kurz oder ein Platzhalter. Ohne Anmelde-Proxy `KIKOKON_TRUSTED_PROXIES` leeren |
| „Die Anmeldung über den Proxy ist nicht vollständig eingerichtet“ (HTTP 403) | Geheimnis oder Adresse passt nicht. Welches davon, steht im Log des Backends, höchstens einmal je Minute |
| Niemand ist angemeldet, keine Meldung | Der Schalter am Frontend fehlt, oder Adresse und Geheimnis passen beide nicht |
| „Die Angaben … sind zu groß“ (HTTP 431) | Sehr viele Rollen oder Gruppen, siehe [oben](#https-und-lange-rollenlisten) |
| Frontend startet nicht und nennt `KIKOKON_LOGIN_PROXY_ENABLED` | Unbekannter Wert, oder `/etc/nginx/conf.d` ist nicht beschreibbar |

Mit schreibgeschütztem Wurzelverzeichnis braucht das Frontend beschreibbare Ordner unter `/etc/nginx/conf.d`, `/var/cache/nginx` und
`/tmp`. Welche Header nginx weiterreicht, prüft unter Linux mit Docker
`docker/login-proxy-probe.sh <frontend-image> <backend-image>`.

### Umstellen von einer älteren Version

- **Kein `KIKOKON_TRUSTED_PROXIES`:** nichts zu tun.
- **Profil `organisation` mit `KIKOKON_TRUSTED_PROXIES`:** Vor dem Update das Geheimnis einrichten, sonst startet das Backend nicht. Steht
  der Wert nur aus der alten OpenShift-Vorlage da und wird nur `KIKOKON_API_TOKEN` genutzt, `KIKOKON_TRUSTED_PROXIES` leeren.
- **Bestehende OpenShift-Aufbauten mit Anmelde-Proxy:** Zuerst das Secret `kikokon-proxy-secret` anlegen und in der eigenen ConfigMap die
  Zeile `KIKOKON_PROXY_SECRET_FILE` aus der Vorlage ergänzen. Dann auch das neue `backend-deployment.yaml` anwenden, denn erst
  dieses bindet das Secret ein. Ein neues Image allein genügt nicht. Für den Schalter ebenso `frontend-deployment.yaml` anwenden.
- **Andere Profile mit `KIKOKON_TRUSTED_PROXIES`:** Die Adresse allein genügt vorerst weiter, wenn der Proxy das Backend direkt aufruft.
  KIKokon meldet das bei jedem Start als Warnung. Sobald `KIKOKON_PROXY_SECRET_FILE` gesetzt ist, sind Adresse und Geheimnis nötig. Deshalb
  zuerst den Proxy das Geheimnis senden lassen, dann das Backend umstellen. Über nginx gilt die Adresse allein nie.
- **Der Proxy leitet `/api/` selbst an das Backend:** Das geht weiter, er muss dann ebenfalls das Geheimnis senden. In
  `KIKOKON_TRUSTED_PROXIES` steht in diesem Fall seine Adresse, der Schalter am Frontend bleibt aus.

**Zurück auf eine ältere Version:** Vor dem Rücksprung des Backends zuerst `KIKOKON_LOGIN_PROXY_ENABLED` am Frontend ausschalten und das
Frontend neu starten. Das ältere Backend prüft nur die Adresse. Bei eingeschaltetem Schalter könnte sich sonst jeder, der nginx
erreicht, als beliebiger Benutzer ausgeben.

## 7. Name, E-Mail, Kennung und Abmelden

Freiwillig und im Standard aus. Damit zeigt KIKokon den lesbaren Namen und die E-Mail, ordnet Konten über eine gleichbleibende
Kennung zu und meldet auch am Proxy ab. Den sicheren Weg aus [Abschnitt 6](#6-sicherer-weg-vom-anmelde-proxy-zum-backend) mit
Geheimnis setzt das voraus.

| Einstellung | Bedeutung |
| --- | --- |
| `KIKOKON_PROXY_IDENTITY_HEADERS` | `true`: Kennung, Name und E-Mail aus den Headern unten auswerten. Ohne Geheimnis bricht der Start ab. |
| `KIKOKON_PROXY_CREATE_ACCOUNTS` | `true`: Beim ersten Besuch mit Kennung ein Konto anlegen. Standard ist `false`: Die Person arbeitet mit der Rolle ihrer Gruppe ohne Konto. |
| `KIKOKON_PROXY_LOGOUT_URL` | Abmeldeadresse des Proxys, z. B. `/oauth2/sign_out` oder `https://anmeldung.example.org/logout`. Leer: kein Eintrag „Abmelden“. |

| Header vom Proxy | Inhalt |
| --- | --- |
| `X-Forwarded-Subject` | Kennung, die sich nie ändert und nie neu vergeben wird. Höchstens 255 sichtbare ASCII-Zeichen ohne Leerzeichen und Komma, Groß- und Kleinschreibung zählt |
| `X-Forwarded-Name` | Lesbarer Name in UTF-8, höchstens 150 Zeichen. Ein Komma ohne Leerzeichen danach trennt Vor- und Nachname |
| `X-Forwarded-Email` | E-Mail, nur zur Anzeige. KIKokon ordnet damit nie ein Konto zu |
| `X-Forwarded-Participant` | Herkunft der Person, freiwillig und nur im Log. Sie gibt und verhindert keinen Zugang |

**Vor dem Einschalten:** Der Proxy muss diese drei Header selbst setzen und gleichnamige aus dem Browser verwerfen, auch wenn er keinen
Wert hat. Sonst gibt sich eine angemeldete Person mit einer fremden Kennung als jemand anderes aus. Deshalb gibt es den eigenen Schalter: Nach einem
Update bleiben die Header ohne Wirkung. Einen unbrauchbaren Namen oder eine unbrauchbare E-Mail lässt KIKokon weg, eine unbrauchbare
Kennung führt zu HTTP 403.

### Welches Konto gehört zu wem?

| Situation | Ergebnis |
| --- | --- |
| Kennung ist mit einem Konto verknüpft | Dieses Konto, auch unter neuem Namen. Der Benutzername in KIKokon bleibt gleich, angezeigter Name und E-Mail folgen dem Proxy |
| Gleicher Name, Konto hat eine andere Kennung | Kein Zugang |
| Gleicher Name, Konto hat noch keine Kennung | Kein Zugang, bis ein ADMIN es verknüpft. Ausnahme siehe unten |
| Kein Konto mit diesem Namen | Neues Konto oder Zugang ohne Konto, je nach `KIKOKON_PROXY_CREATE_ACCOUNTS` |
| Proxy sendet keine Kennung | Kein Zugang, auch nicht über den Namen |

Zugang braucht in jedem Fall eine Rolle nach Abschnitt 5. Neu angelegte Konten haben kein Passwort und keine eigene Rolle: Entzieht der
Anmeldedienst die Gruppe, ist der Zugang weg. In der Kontenverwaltung steht bei ihnen „DEVELOPER“, bis ein ADMIN eine Rolle wählt.

**Ausnahme für Administratoren:** Damit die Umstellung niemanden aussperrt, verknüpft KIKokon ein gleichnamiges Konto beim ersten Besuch selbst,
wenn der Proxy die Rolle `ADMIN` über eine Gruppe belegt und sie für dieses Konto auch gilt. Jede solche Verknüpfung steht als Warnung im
Log. Kommt die Rolle `ADMIN` nur aus dem Konto, verknüpft KIKokon nie selbst: Sonst übernähme das Konto, wer seinen Namen im Anmeldedienst
ändert. Vergibt keine Gruppe die Rolle `ADMIN` und ist kein aktives Admin-Konto verknüpft, steht beim Start eine Warnung mit dem nötigen
Befehl im Log.

**Alle Administratoren vor dem Einschalten verknüpfen.** Sonst könnte jemand aus der Admin-Gruppe unter dem Namen eines anderen, noch
nicht verknüpften Kontos handeln.

**Ersteinrichtung:** Übernimmt sie ein vorhandenes Konto als Admin-Konto, löst sie dessen Verknüpfung. Danach neu verknüpfen.

**Gesperrte Konten:** Ein gesperrtes Konto ohne Kennung sperrt weiter jeden ähnlichen Namen. Trifft das eine andere Person, dem gesperrten Konto die
Kennung der früheren Person geben, ersatzweise einen eindeutigen Platzhalter wie `frueher-1`.

### Umstellen

1. Den Proxy die drei Header setzen lassen.
2. Solange der Schalter aus ist, die vorhandenen Konten verknüpfen, zuerst alle Administratoren: unter **Einstellungen → Benutzerkonten → Kennung** oder im Container.
   Das hat noch keine Wirkung:
   ```bash
   python manage.py proxy_accounts                          # Konten und ihre Kennungen
   python manage.py proxy_accounts --link anna 3f1c-beispiel
   python manage.py proxy_accounts --unlink anna
   ```
   Die Kennung steht im Anmeldedienst. Eine wählen, die dort sichtbar ist, z. B. bei Keycloak die Benutzer-ID (`sub`), bei Entra ID die
   Objekt-ID (`oid`).
3. `KIKOKON_PROXY_IDENTITY_HEADERS=true` und die Abmeldeadresse setzen, das Backend neu starten.

Zurück geht es mit `false`: Dann zählt wieder nur der Name, Verknüpfungen bleiben gespeichert. Ebenso verhält sich eine ältere Version.
Wer inzwischen anders heißt, hat dann unter dem neuen Namen kein Konto. Mit dem Befehl kommt auch hinein, wer sich ausgesperrt hat.

### Abmelden und abgelaufene Anmeldung

„Abmelden“ beendet zuerst die Sitzung in KIKokon und öffnet dann `KIKOKON_PROXY_LOGOUT_URL`. Erlaubt sind `https://`, ein Pfad auf derselben
Adresse und für Tests `http://localhost`. Die Adresse steht nur in der Konfiguration, kein Aufruf kann sie ändern. Eine unzulässige
Adresse bricht den Start ab. Ob dabei auch die Sitzung im Anmeldedienst endet, entscheidet die Abmeldeadresse. Bleibt sie dort bestehen, meldet der Proxy
beim nächsten Aufruf womöglich ohne Passwort wieder an.

Läuft die Anmeldung ab, zeigt die Oberfläche oben einen Hinweis und behält alle Eingaben. „In neuem Tab anmelden“ führt über den Proxy zur
Anmeldung. Danach in den alten Tab zurückkehren und speichern. Ist jetzt eine andere Person oder Rolle angemeldet, fragt KIKokon nach, bevor
es Eingaben verwirft. Bis dahin bleibt der Inhalt der Seite sichtbar, auch wenn die Abmeldung in einem anderen Tab geschah: An gemeinsam genutzten
Geräten den Browser schließen. Benutzerwechsel und Passwort-Anmeldung gibt es bei Anmeldung über den Proxy nicht.

| Meldung | Ursache |
| --- | --- |
| „… nicht mit deiner Anmeldung verknüpft“ (HTTP 403) | Konto verknüpfen (Schritt 2) |
| „… nicht vollständig eingerichtet“, im Log steht `X-Forwarded-Subject` | Der Proxy sendet keine oder eine unbrauchbare Kennung |

## 8. Portal im PVP-R-Profil

Manche Organisationen nutzen ein gemeinsames Portal, das Personen anmeldet und jede Anfrage mit `X-PVP-…`-Kopfzeilen an die Anwendung
weitergibt. KIKokon liest diese Kopfzeilen, wenn `KIKOKON_PROXY_INPUT=pvp` gesetzt ist. Davor gehört eine **Brücke**: ein eigener Container aus
dem Image des Frontends.

Der Weg ist: Browser → Portal → Brücke → nginx im Frontend → Backend. Die Brücke

- lässt nur das Portal durch, erkennbar an seinem **Client-Zertifikat**, an **festen Adressen** oder an beidem. Ohne eine Prüfung startet sie nicht;
- verwirft Benutzer, Gruppen, Geheimnis und API-Tokens, die jemand anderes mitschickt, und setzt das Geheimnis selbst;
- weist Anfragen ohne Benutzer des Portals ab.

| Kopfzeile des Portals | Verwendung in KIKokon |
| --- | --- |
| `X-PVP-USERID` | Benutzername |
| `X-PVP-GID` | Gleichbleibende Kennung der Person, siehe [Abschnitt 7](#7-name-e-mail-kennung-und-abmelden) |
| `X-PVP-ROLES` | Rollen mit Organisation, siehe [Rollen mit Zusatz in Klammern](#rollen-mit-zusatz-in-klammern) |
| `X-PVP-GIVEN-NAME`, `X-PVP-PRINCIPAL-NAME`, `X-PVP-MAIL` | Name und E-Mail, nur zur Anzeige |
| `X-PVP-PARTICIPANT-ID` | Herkunft der Person, nur im Log. Sie gibt und verhindert keinen Zugang |

Es zählt, **für welche** Organisation eine Person berechtigt ist, nicht, aus welcher sie kommt.

Grundlage ist das **R-Profil 2.1** (Fassung 2.1.3). KIKokon wertet `X-PVP-VERSION` nicht aus, entscheidend sind die Kopfzeilen in der Tabelle.
Portale mit PVP 1.x nutzen andere Namen und werden abgewiesen.

### Mit dem Portal klären

1. Womit weist sich das Portal aus: Client-Zertifikat (empfohlen) oder feste Absenderadressen?
2. Entfernt das Portal gleichnamige `X-PVP-…`-Kopfzeilen aus dem Browser? **Das ist Voraussetzung**, die Brücke kann sie nicht unterscheiden.
3. Welche Rollen und welcher Schlüssel für die Organisation kommen an, z. B. `APP_LESEN(OKZ=TEST-01)`? Nach einem Komma darf kein Leerzeichen stehen.
4. Leitet das Portal nur Anfragen mit der nötigen Sicherheitsstufe weiter? KIKokon prüft die Stufe (`X-PVP-SECCLASS`) nicht.
5. Unter welcher Adresse öffnen Personen KIKokon im Browser (**Portaladresse**), und unter welcher ruft das Portal die Brücke auf (**Zieladresse**)?
   Hat die Portaladresse einen Pfad, z. B. `https://portal.example.org/org.example.kikokon-t/`, gilt zusätzlich [Abschnitt 11](#11-unter-einem-unterpfad).
6. Sendet das Portal selbst HSTS? KIKokon tut es hinter einem Portal nicht, siehe [HTTPS](#https-und-lange-rollenlisten).

### Backend einstellen

Zuerst den Weg aus [Abschnitt 6](#6-sicherer-weg-vom-anmelde-proxy-zum-backend) einrichten. Dann zusätzlich setzen:

| Einstellung | Wert |
| --- | --- |
| `KIKOKON_PROXY_INPUT` | `pvp`. Standard ist `forwarded`, dann bleiben `X-PVP-…`-Kopfzeilen ohne Wirkung. |
| `KIKOKON_PROXY_GROUP_FORMAT` | `parameters` |
| `KIKOKON_PROXY_ORGANISATIONS` | Organisationen dieser Installation, z. B. `OKZ=TEST-01` |
| `KIKOKON_PROXY_ROLE_SOURCE` | `group` |
| `KIKOKON_PROXY_GROUP_ROLES` | z. B. `APP_ADMIN=ADMIN,APP_LESEN=DEVELOPER` |
| `KIKOKON_PROXY_LOGOUT_URL` | `/portal-abmelden`. Die Brücke sendet von dort die Abmeldung an das Portal. |
| `DJANGO_ALLOWED_HOSTS` | Zieladresse aus Punkt 5, z. B. `kikokon.example.org`, auf OpenShift zusätzlich `kikokon-backend` für die Zustandsprüfung |
| `CSRF_TRUSTED_ORIGINS` | Portaladresse aus Punkt 5 mit `https://` und ohne Pfad, z. B. `https://portal.example.org` |

Kennung, Name und E-Mail sind mit `pvp` immer eingeschaltet, eine Person ohne `X-PVP-GID` kommt nicht hinein. Vorhandene Konten vorher
[verknüpfen](#umstellen), zuerst alle Administratoren.

### Brücke einstellen

| Einstellung | Bedeutung |
| --- | --- |
| `KIKOKON_PORTAL_CLIENT_CA_FILE` | CA, die das Client-Zertifikat des Portals ausgestellt hat. Zwischenzertifikate gehören in dieselbe Datei. |
| `KIKOKON_PORTAL_CLIENT_NAMES` | Vollständige Namen der erlaubten Zertifikate, mehrere durch Semikolon getrennt. Pflicht mit der CA, denn sie stellt auch andere Zertifikate aus. |
| `KIKOKON_PORTAL_TLS_CERT_FILE`, `KIKOKON_PORTAL_TLS_KEY_FILE` | Eigenes Zertifikat der Brücke. Pflicht mit Client-Zertifikat, mit festen Adressen freiwillig. |
| `KIKOKON_PORTAL_ADDRESSES` | Feste Adressen oder Netze des Portals, durch Komma getrennt. Zusammen mit dem Zertifikat muss beides stimmen. |
| `KIKOKON_PORTAL_ROUTER_ADDRESSES` | Nur wenn ein eigener Router davor die Verschlüsselung beendet und `X-Forwarded-For` selbst setzt: seine Adressen. Nur von dort zählt diese Kopfzeile. |
| `KIKOKON_PORTAL_LOGOUT_PATH` | Abmeldeadresse am Portal. Leer: `/pvp/LOGOUT` |
| `KIKOKON_PORTAL_UPSTREAM`, `KIKOKON_PORTAL_SECRET_FILE` | Frontend und Geheimnis aus Abschnitt 6. In den Vorlagen schon gesetzt. |

Den Namen im Zertifikat zeigt `openssl x509 -in portal.crt -noout -subject -nameopt RFC2253`, ohne das vorangestellte `subject=` übernehmen. Umlaute und
Kommas erscheinen dort als `\C3\96` und `\,`, genau so eintragen.

Die Brücke fragt keine Sperrlisten ab. Ein gesperrtes Zertifikat gilt bis zum Ablauf, wenn sein Name eingetragen bleibt.

**Compose:** Zertifikate in einen Ordner außerhalb des Repositories legen, die Werte aus der [Vorlage](../../deploy/compose.env.example) in die
`.env` eintragen und alle Ergänzungen angeben:

```bash
docker compose --env-file .env -f docker/docker-compose.yml -f docker/docker-compose.organisation.yml \
  -f docker/docker-compose.login-proxy.yml -f docker/docker-compose.portal-bridge.yml up -d
```

Die Brücke lauscht auf Port 8443 und zuerst nur auf dem eigenen Rechner. Mit `KIKOKON_PORTAL_BIND_HOST` die Schnittstelle öffnen, über die das Portal kommt. Den
Port des Frontends nicht nach außen öffnen. Feste Adressen eignen sich nur, wenn Docker die echte Absenderadresse weitergibt. Sonst steht im
Log der Brücke immer dieselbe interne Adresse. Diese nicht eintragen, auch nicht als Router, denn sie stünde für alle Absender.

**OpenShift:** Die [Vorlage](../../openshift/portal-bridge.example.yaml) enthält Brücke, Route und Netzregeln für die Prüfung mit Client-Zertifikat.
Danach die bisherige Route `kikokon` löschen, sonst umgeht der Browser das Portal. Das Backend erreichen dann nur noch Frontend und Wächter. Andere
Dienste, z. B. KEDA, Prometheus oder eine CI, vorher in der Netzregel des Backends eintragen.

#### Feste Adressen auf OpenShift

Der Router beendet dann die Verschlüsselung, und die Brücke sieht nur seine Adresse. In der Vorlage ändern:

1. Die drei Werte zu Zertifikat und CA, die Namen und die Volumes `portal-tls` und `portal-ca` entfernen.
2. Die Route auf `termination: edge` stellen, **nie** `passthrough`. Sonst bestimmt der Absender `X-Forwarded-For` selbst.
3. `KIKOKON_PORTAL_ADDRESSES` mit den Adressen des Portals und `KIKOKON_PORTAL_ROUTER_ADDRESSES` mit den Adressen der Router eintragen, möglichst
   eng. Beide nennt die Verwaltung des Clusters.
4. Jeder Pod mit einer Router-Adresse kann sich als Portal ausgeben. Deshalb nur die Router zur Brücke lassen:
   ```yaml
   apiVersion: networking.k8s.io/v1
   kind: NetworkPolicy
   metadata:
     name: kikokon-portal-bridge-only-router
   spec:
     podSelector:
       matchLabels:
         app.kubernetes.io/name: kikokon
         app.kubernetes.io/component: portal-bridge
     policyTypes: [Ingress]
     ingress:
       - from:
           - namespaceSelector:
               matchLabels:
                 policy-group.network.openshift.io/ingress: ""
   ```
5. Von einer fremden Adresse aufrufen: Die Brücke muss mit „unbekannte Absenderadresse“ antworten, und im Log muss diese fremde Adresse stehen.
   Steht dort die eines Lastverteilers, eignen sich feste Adressen hier nicht.

Zwischen Router und Brücke gehen die Daten dann unverschlüsselt durch das Netz des Clusters.

### Prüfen und Fehler finden

`docker/portal-bridge-probe.sh <frontend-image> <backend-image>` prüft die Brücke unter Linux mit Docker, mit eigenen Wegwerf-Zertifikaten und einem nachgestellten Portal.

**Beim ersten Test mit dem echten Portal:** Prüfe im Browser (Entwicklerwerkzeuge, Netzwerk), dass die Antwort der Portal-Adresse
`Strict-Transport-Security` enthält. Fehlt die Kopfzeile, muss sie das Portal ergänzen, nicht KIKokon.

| Meldung | Ursache |
| --- | --- |
| Brücke startet nicht und nennt `KIKOKON_PORTAL_…` | Der genannte Wert fehlt oder ist ungültig |
| „No required SSL certificate was sent“ (HTTP 400) | Das Portal sendet kein Client-Zertifikat, oder ein Router dazwischen beendet die Verschlüsselung |
| „The SSL certificate error“ (HTTP 400) | Das Zertifikat stammt nicht aus der eingetragenen CA oder ist abgelaufen |
| „unbekanntes Portal-Zertifikat“ (HTTP 403) | Der Name fehlt in `KIKOKON_PORTAL_CLIENT_NAMES` |
| „unbekannte Absenderadresse“ (HTTP 403) | Die Adresse steht im Log der Brücke. Nur eintragen, wenn sie dem Portal gehört |
| „Rollen … nicht eindeutig“ (HTTP 403) | Die Kopfzeile mit den Rollen kam doppelt, oder nach einem Komma steht ein Leerzeichen, z. B. `ROLLE(OKZ=TEST-01, GKZ=1)`. Beides sieht für die Brücke gleich aus. Das Portal soll nur Rollen für KIKokon senden |
| „Die Angaben des Portals sind zu groß“ (HTTP 431) | Eine Kopfzeile hat mehr als 64 KiB, siehe [Lange Rollenlisten](#https-und-lange-rollenlisten) |
| „keinen Benutzer gemeldet“ (HTTP 403) | Der Aufruf kam ohne Anmeldung am Portal |
| Anmeldung unvollständig (HTTP 403 von KIKokon) | `X-PVP-GID` fehlt, eine Kopfzeile kam doppelt oder das Geheimnis passt nicht. Der Grund steht im Log des Backends |

Neue Zertifikate liest die Brücke beim Neustart.

**Worker und Webhooks** erreichen KIKokon nicht über das Portal. Sie brauchen einen eigenen Weg zum Backend, im Cluster dessen Service.

## 9. Organisation anzeigen und wechseln

Jede Organisation hat ihre eigene Installation mit eigener Datenbank. Bist du für mehrere berechtigt, zeigt dir KIKokon in der Kopfzeile, wo du
gerade arbeitest, und du kannst wechseln.

Das setzt die Anmeldung über einen Proxy und [Rollen mit Zusatz](#rollen-mit-zusatz-in-klammern) voraus. Ohne Proxy ändert sich nichts.

### Einrichten

Öffne als ADMIN **Einstellungen → Verbindungen → Organisationen**, in jeder Installation einmal. Die Karte siehst du, wenn du über den Proxy
angemeldet bist oder dort schon etwas eingetragen ist:

| Feld | Inhalt |
| --- | --- |
| Name der Organisation dieser Installation | Steht in der Kopfzeile. Leer: der Wert aus `KIKOKON_PROXY_ORGANISATIONS`, z. B. `TEST-01`, bei `OKZ=TEST-*` also `TEST` |
| Anzeigename | Name der anderen Organisation in der Auswahl |
| Zusatz an der Rolle | Derselbe Wert wie `KIKOKON_PROXY_ORGANISATIONS` in der anderen Installation, z. B. `OKZ=TEST-02` oder [`OKZ=NORD-*`](#rollen-je-abteilung) |
| Adresse | Adresse der anderen Installation, z. B. `https://nord.example.org`. Erlaubt ist nur `https://`, für Tests auch `http://localhost`, ohne `?` und `#`. Im Rechnernamen gehen nur Buchstaben ohne Umlaute, Ziffern, Bindestrich und Punkt |

Ist eine Installation für mehrere Organisationen da, trage sie in **einem** Eintrag ein, z. B. `OKZ=TEST-02,OKZ=TEST-03`. Sie teilen sich die Daten,
deshalb gibt es zwischen ihnen keine Auswahl. Einträge für die eigene Organisation zeigt KIKokon nicht an. Du kannst also überall dieselbe Liste verwenden.
Das gilt auch, wenn sich ein Eintrag nur zum Teil mit der eigenen Organisation deckt, z. B. `OKZ=TEST-ABT01` bei `OKZ=TEST-*`: Zwischen Abteilungen gibt es keine Auswahl.
Verglichen wird nur bei denselben Schlüsseln. Steht ein weiterer dabei, z. B. `OKZ=TEST-ABT01,BEREICH=1` bei `OKZ=TEST-*`, bietet KIKokon den Eintrag an.
`TEST` selbst gehört nicht zu `TEST-*`. Trage deshalb immer beide ein, wenn beide gemeint sind.

Der Proxy muss jeder Installation alle Rollen der Person senden, auch die für andere Organisationen. Es zählen nur Rollen, deren Name in
`KIKOKON_PROXY_GROUP_ROLES` steht. Rollen ohne Zusatz und `ROLLE()` öffnen keine andere Organisation.
Verlangt eine Regel weitere Angaben, z. B. `APP_ADMIN(BEREICH=7)`, muss auch die Rolle für die andere Organisation sie haben.

### Was du beim Öffnen siehst

| Deine Berechtigung | Ergebnis |
| --- | --- |
| Hier | Du arbeitest ohne Umweg. Mit weiteren Berechtigungen erscheint die Auswahl |
| Nur in einer anderen Organisation | Du wirst dorthin weitergeleitet |
| In mehreren anderen Organisationen | Du wählst, wohin du willst |
| Nirgends | „Kein Zugang“, ohne Namen anderer Organisationen |

- **Rollen:** Hier gelten immer nur die Rollen für die Organisation dieser Installation. Die andere Installation prüft Anmeldung und Berechtigung selbst.
- **Ziel:** KIKokon leitet nur an Adressen aus den Einstellungen weiter. An die Adresse hängt es `weitergeleitet=1` an, sonst nichts über dich.
- **Keine Schleife:** KIKokon leitet höchstens einmal weiter. Hast du auch dort keinen Zugang, steht das in einer Meldung. Kommst du
  binnen 2 Minuten im selben Tab zurück, wechselst du mit der Schaltfläche.
- **Ungespeicherte Eingaben:** Hast du Text, Zahlen oder ein Datum geändert, fragt KIKokon vor dem Wechsel nach. Geänderte Auswahllisten und
  Kontrollkästchen erkennt es nur in den Einstellungen. Speichere sie vorher.
- **Entzogene Rolle:** Der Eintrag verschwindet, wenn du die Seite neu lädst.
- **Gesperrtes Konto:** Dann siehst du die Meldung dazu und wirst nicht weitergeleitet.

### Über das Portal

Lege im Portal für jede Installation einen eigenen Eintrag mit eigener Adresse an, z. B. `https://mitte.example.org` und `https://nord.example.org`, oder
mit eigenem [Unterpfad](#11-unter-einem-unterpfad), z. B. `https://portal.example.org/org.example.kikokon-t/`. Vor
jeder Installation steht eine eigene [Brücke](#8-portal-im-pvp-r-profil) mit eigenem Geheimnis. Als Adresse in den Einstellungen gilt die, unter der
Personen die andere Installation über das Portal aufrufen.

| Problem | Ursache |
| --- | --- |
| Die Auswahl fehlt | Der Proxy sendet die Rolle für die andere Organisation nicht, der Zusatz stimmt nicht genau überein, oder `KIKOKON_PROXY_GROUP_FORMAT` steht auf `plain` |
| „Du wurdest schon einmal weitergeleitet …“ | Keine der beiden Installationen gibt dir Zugang. Prüfe Rollen und `KIKOKON_PROXY_ORGANISATIONS` in beiden |

## 10. Anmeldung mit oauth2-proxy

Für Keycloak, Entra ID und andere Anmeldedienste mit OIDC liefert KIKokon fertige Vorlagen für `oauth2-proxy`. Code ändern ist nicht nötig.
Der Weg ist: Browser → eigener Webserver mit HTTPS → `oauth2-proxy` → nginx im Frontend → Backend. Vorgesehen ist das
Betriebsprofil `organisation`.

Die Vorlage legt eine geprüfte Version fest. Version und `docker/oauth2-proxy.yaml` nur gemeinsam wechseln und danach
`docker/oauth2-proxy-probe.sh <backend-image>` unter Linux mit Docker ausführen.

### Einrichten

1. **Backend vorbereiten** nach [Abschnitt 6](#6-sicherer-weg-vom-anmelde-proxy-zum-backend) und [Abschnitt 7](#7-name-e-mail-kennung-und-abmelden):
   `KIKOKON_PROXY_IDENTITY_HEADERS=true` und `KIKOKON_PROXY_GROUP_ROLES` mit den Gruppen und Rollen. Vorhandene Konten vorher verknüpfen.
   Die Adresse im Browser gehört mit `https://` in `CSRF_TRUSTED_ORIGINS`. In `DJANGO_ALLOWED_HOSTS` gehört der Rechnername, den dein Webserver
   weitergibt, meist derselbe, auf OpenShift zusätzlich `kikokon-backend` für die Zustandsprüfung. Compose erlaubt dafür `localhost` von selbst.
   Hinter einem Portal sind es [zwei verschiedene](#11-unter-einem-unterpfad).
2. **Anmeldedienst einrichten**, siehe [Keycloak](#keycloak) oder [Entra ID](#entra-id). Rücksprungadresse ist überall
   `https://kikokon.example.org/oauth2/callback`.
3. **Zwei Geheimnisdateien** anlegen, ohne Zeilenumbruch am Ende: das Client-Geheimnis des Anmeldedienstes und einen Zufallswert für das Cookie
   (`openssl rand -hex 16 | tr -d '\n'`). `oauth2-proxy` läuft als Benutzer
   65532 und muss mit Compose diese beiden Dateien **und** `proxy-secret` aus Abschnitt 6 lesen können. Sonst startet er nicht („permission
   denied“):

   ```bash
   sudo chgrp 65532 proxy-secret client-secret cookie-secret
   sudo chmod 640 proxy-secret client-secret cookie-secret
   ```

   Das Backend liest `proxy-secret` weiter. Auf OpenShift ist das nicht nötig.
4. **Starten.** Compose, mit den Werten aus `deploy/compose.env.example`:

   ```bash
   docker compose --env-file /pfad/zu/kikokon.env -f docker/docker-compose.yml -f docker/docker-compose.organisation.yml \
     -f docker/docker-compose.login-proxy.yml -f docker/docker-compose.oauth2-proxy.yml up -d
   ```

   Der eigene Webserver mit HTTPS leitet auf Port 4180 weiter. Er setzt `X-Forwarded-Proto` ([warum](#https-und-lange-rollenlisten)) und die
   Kopfzeile `Connection` selbst, die zweite setzt nginx von sich aus. Sonst kann ein Browser damit einzelne Angaben des Proxys entfernen. KIKokon weist solche Anfragen ab. Das Frontend darf von außen nicht mehr erreichbar sein.
   OpenShift: [Vorlage](../../openshift/oauth2-proxy.example.yaml) mit Route und Netzregeln, die Schritte stehen am Anfang der Datei.
5. **Prüfen:** Ohne Anmeldung führt die Oberfläche zum Anmeldedienst, und `/api/v1/tasks` antwortet mit 401. Nach der Anmeldung stimmen Name und Rolle.

| Einstellung | Bedeutung |
| --- | --- |
| `KIKOKON_LOGIN_PUBLIC_URL` | Adresse im Browser, z. B. `https://kikokon.example.org`. Auf OpenShift stattdessen `OAUTH2_PROXY_REDIRECT_URL` |
| `KIKOKON_LOGIN_ISSUER` | Adresse des Anmeldedienstes, genau wie im `iss` seiner Token |
| `KIKOKON_LOGIN_CLIENT_ID` | Name von KIKokon beim Anmeldedienst |
| `KIKOKON_LOGIN_CLIENT_SECRET_SOURCE`, `KIKOKON_LOGIN_COOKIE_SECRET_SOURCE` | Pfade der beiden Geheimnisdateien (nur Compose) |
| `KIKOKON_LOGIN_LOGOUT_DOMAIN` | Rechnername, zu dem „Abmelden“ weiterleiten darf. Auf OpenShift `OAUTH2_PROXY_WHITELIST_DOMAINS` |
| `KIKOKON_LOGIN_BIND_HOST` | Schnittstelle für Port 4180, leer: nur der eigene Rechner (nur Compose) |
| `KIKOKON_LOGIN_SCOPE` | Leer: `openid email profile` |
| `KIKOKON_LOGIN_CLAIM_USER` | Benutzername, leer: `preferred_username` |
| `KIKOKON_LOGIN_CLAIM_SUBJECT` | Gleichbleibende Kennung, leer: `sub`. Später nicht mehr ändern, sonst passen die Verknüpfungen nicht |
| `KIKOKON_LOGIN_CLAIM_GROUPS` | Gruppen oder Rollen, leer: `groups` |
| `KIKOKON_LOGIN_CLAIM_EMAIL` | E-Mail, leer: `email`. Diese Angabe ist Pflicht, siehe unten |
| `KIKOKON_LOGIN_CLAIM_NAME`, `KIKOKON_LOGIN_CLAIM_LAST_NAME` | Name, leer: `name`. Kommen Vor- und Nachname getrennt an, beide setzen |
| `KIKOKON_LOGIN_CLAIM_PARTICIPANT` | Herkunft der Person, nur für das Log |

Namen mit Doppelpunkt und Punkt, z. B. `urn:example:oidc.roles`, sind erlaubt.

### Keycloak

1. Im Realm einen Client `kikokon` anlegen: OpenID Connect, „Client authentication“ ein, nur „Standard flow“, die Rücksprungadresse aus Schritt 2.
   PKCE mit `S256` verlangen.
2. Unter „Client scopes“ beim eigenen Scope des Clients einen Mapper „Group Membership“ anlegen: Claim `groups`, „Full group path“ aus,
   „Add to ID token“ ein. Mit vollem Pfad hießen die Gruppen `/tw-dev`.
3. `KIKOKON_LOGIN_ISSUER` ist `https://login.example.org/realms/<realm>`.

Als Benutzername kommt `preferred_username` an, das ist der lesbare Anmeldename. Die Kennung `sub` ist eine UUID und bleibt gleich, auch wenn
sich Name oder E-Mail ändern.

### Entra ID

1. Eine App-Registrierung mit Plattform „Web“ und der Rücksprungadresse anlegen, dazu ein Client-Geheimnis. Das Ablaufdatum vormerken.
2. App-Rollen anlegen, z. B. `tw-dev`, und Gruppen zuweisen. Dann `KIKOKON_LOGIN_CLAIM_GROUPS=roles` setzen. Der Claim `groups` enthält dagegen
   nur Objekt-IDs und fehlt bei Personen mit sehr vielen Gruppen.
3. `KIKOKON_LOGIN_ISSUER` ist `https://login.microsoftonline.com/<mandanten-id>/v2.0`, `KIKOKON_LOGIN_SCOPE` ist
   `openid email profile offline_access`, damit sich die Anmeldung erneuern kann.
4. `KIKOKON_LOGIN_CLAIM_SUBJECT=oid` setzen, das ist die feste Kennung der Person. Haben nicht alle Konten eine E-Mail, zusätzlich
   `KIKOKON_LOGIN_CLAIM_EMAIL=preferred_username`.

### Portal mit OIDC (PVP-O-Profil)

Weicht ein Portal von den üblichen Angaben ab, reichen Einstellungen. Die Namen links sind Beispiele, die echten nennt das Portal:

| Einstellung | Beispiel |
| --- | --- |
| `KIKOKON_LOGIN_SCOPE` | `openid` |
| `KIKOKON_LOGIN_CLAIM_USER` | `urn:example:oidc.userid` |
| `KIKOKON_LOGIN_CLAIM_SUBJECT` | `urn:example:oidc.gid` |
| `KIKOKON_LOGIN_CLAIM_GROUPS` | `urn:example:oidc.roles` |
| `KIKOKON_LOGIN_CLAIM_EMAIL` | `mail`, ohne E-Mail im Token die Kennung |
| `KIKOKON_LOGIN_CLAIM_NAME`, `KIKOKON_LOGIN_CLAIM_LAST_NAME` | `given_name`, `family_name` |
| `KIKOKON_LOGIN_CLAIM_PARTICIPANT` | `participant_id` |

Alle Angaben liest `oauth2-proxy` aus dem unterschriebenen `id_token`, weitere Abfragen gibt es nicht. Rollen mit Organisation wertet KIKokon mit
`KIKOKON_PROXY_GROUP_FORMAT=parameters` aus, siehe [Rollen mit Zusatz in Klammern](#rollen-mit-zusatz-in-klammern).

Es zählt nur, **für welche** Organisation eine Person berechtigt ist. Das steht im Zusatz der Rolle, z. B. `APP_LESEN(OKZ=TEST-01)`. Die Claims
`participant_id`, `ou` und `ou_okz` sagen, woher die Person kommt. Sie dürfen nie über den Zugang entscheiden, also auch nie als
Gruppen eingetragen werden.

**Wechsel von der Brücke (R-Profil):** Die Kennung `gid` ist dieselbe wie `X-PVP-GID`, verknüpfte Konten bleiben also gültig.

1. Client-ID beim Portal eintragen lassen und `oauth2-proxy` vorbereiten, aber noch nicht erreichbar machen. Auf OpenShift die Route
   aus der Vorlage zuerst weglassen.
2. Beim Backend `KIKOKON_PROXY_INPUT` auf `forwarded` und `KIKOKON_PROXY_IDENTITY_HEADERS` auf `true` stellen, die Abmeldeadresse anpassen.
   `KIKOKON_PROXY_GROUP_FORMAT`, `KIKOKON_PROXY_ORGANISATIONS` und `KIKOKON_PROXY_GROUP_ROLES` bleiben.
3. Die Adresse auf `oauth2-proxy` umstellen und mit einem Konto je Rolle prüfen. Erst danach die Brücke entfernen, bis dahin ist der Weg zurück offen.

### Dauer der Anmeldung und Abmelden

**Abmelden macht ein kopiertes Cookie nicht ungültig.** oauth2-proxy speichert die Sitzung verschlüsselt im Cookie und führt keine Liste. „Abmelden“
löscht das Cookie nur in diesem Browser. Eine vorher angefertigte Kopie gilt weiter, bis der Anmeldedienst das Erneuern ablehnt oder das
Cookie abläuft. Ohne Refresh-Token wirkt auch eine entzogene Gruppe erst, wenn die Anmeldung abläuft. Deshalb Refresh-Token erlauben
und die Höchstdauer kurz halten. Sofort sperren: das Konto in KIKokon sperren, das wirkt bei der nächsten Anfrage. Hat die Person
noch keines, vorher ein Konto mit genau ihrem Benutzernamen anlegen. Alle Sitzungen beenden: das
Cookie-Geheimnis von oauth2-proxy austauschen und ihn neu starten.

Nach 8 Stunden ohne Aktivität ist eine neue Anmeldung nötig. Wer KIKokon laufend benutzt, bleibt angemeldet, solange der Anmeldedienst die
Sitzung erneuert. **Eine Höchstdauer daher dort einstellen**, bei Keycloak „SSO Session Max“, bei Entra ID die Anmeldehäufigkeit im bedingten
Zugriff. Alle 5 Minuten holt `oauth2-proxy` neue Angaben. Eine entzogene Gruppe wirkt also nach
spätestens 5 Minuten, ebenso eine in Keycloak beendete Sitzung. Mit `OAUTH2_PROXY_COOKIE_REFRESH` geht es schneller, dann
fragt der Proxy den Anmeldedienst öfter. Ein in KIKokon gesperrtes Konto und beim R-Profil auch eine entzogene Rolle wirken sofort.
Gibt der Anmeldedienst keine Erneuerung her, endet die Anmeldung mit dem `id_token`, und eine Änderung wirkt erst dann.

`KIKOKON_PROXY_LOGOUT_URL=/oauth2/sign_out` beendet nur die Anmeldung an KIKokon. Beim nächsten Aufruf meldet der Anmeldedienst womöglich ohne
Passwort wieder an. Damit auch seine Sitzung endet, die Abmeldeadresse des Dienstes in `rd` anhängen (umgewandelt mit `%3A%2F%2F` usw.) und seinen
Rechnernamen freigeben. Beispiel für Keycloak:

```text
KIKOKON_LOGIN_LOGOUT_DOMAIN=login.example.org
KIKOKON_PROXY_LOGOUT_URL=/oauth2/sign_out?rd=https%3A%2F%2Flogin.example.org%2Frealms%2Fbeispiel%2Fprotocol%2Fopenid-connect%2Flogout%3Fclient_id%3Dkikokon
```

Keycloak fragt dabei einmal nach, ob die Person sich wirklich abmelden will. Erst mit der Bestätigung endet seine Sitzung, die an KIKokon ist da schon beendet.

### Aufrufe ohne Browser

Diese Adressen erreichen das Backend ohne Anmeldung. Der Proxy entfernt auch dort alle mitgeschickten Angaben zu Person und Rolle.

| Adresse | Warum offen | Eigener Nachweis |
| --- | --- | --- |
| `GET /api/v1/health` | Überwachung von außen | keiner, die Antwort enthält nur Angaben zur Installation wie Profil und Zeitzone |
| `POST /api/v1/cicd/forgejo-webhook`, `/cicd/job-failure`, `/cicd/webhook` | Meldungen von Git-Server und CI | `X-Webhook-Secret` oder Signatur |
| `POST /api/v1/compliance/security-alerts/ci-audit`, `…/resolve-missing` | Prüfergebnisse der CI | `X-Webhook-Secret` |
| `POST /api/v1/projects/sbom-metrics`, `…/sbom-upload` | Stücklisten der CI | `X-Webhook-Secret` |
| `POST /api/v1/servicedesk/webhook/<name>` | Tickets aus dem Service Desk | `X-Webhook-Secret` |

Worker, API-Token, Messwerte und das Skalieren der Worker gehen **nicht** über den Proxy. Solche Dienste rufen das Backend im internen Netz auf. Auf
OpenShift dafür in der Netzregel des Backends eintragen.

### Fehlersuche

| Beobachtung | Ursache |
| --- | --- |
| Fehlerseite des Proxys direkt nach der Anmeldung, im Log `neither the id_token nor the profileURL set an email` | Das Token enthält keine E-Mail. Den Claim im Anmeldedienst ergänzen oder `KIKOKON_LOGIN_CLAIM_EMAIL` auf die Kennung setzen |
| „Kein Zugang“ trotz Anmeldung | Gruppen fehlen im `id_token` oder heißen anders. Der Grund steht im Log des Backends |
| Der Proxy startet nicht, im Log `issuer did not match` | `KIKOKON_LOGIN_ISSUER` stimmt nicht genau mit dem Anmeldedienst überein, oft fehlt ein Pfad |
| Fehlerseite 403 nach der Anmeldung oder sie beginnt immer wieder von vorn | Die Seite wird ohne HTTPS aufgerufen, das Cookie gilt nur mit HTTPS |
| HTTP 431 „Die Angaben … sind zu groß“ oder HTTP 400 „Request Header Or Cookie Too Large“ | Sehr viele Gruppen im Token. Mit 431 kommt die Absage von KIKokon, mit 400 von einem Webserver davor, siehe [Grenzen](#https-und-lange-rollenlisten). Beim Anmeldedienst nur die Gruppen für KIKokon mitgeben, und nur im `id_token`, nicht auch im Access-Token |

Das Log von `oauth2-proxy` enthält Geheimnisse und Token nicht. Läuft eine Anmeldung ab, schreibt es aber Kennung, E-Mail und Gruppen der Person.
Es sollte deshalb nur kurz aufbewahrt werden.

## 11. Unter einem Unterpfad

Viele Portale zeigen alle Anwendungen unter einer Adresse und unterscheiden sie nur am Pfad. Dann gibt es **zwei Adressen**:

| | Beispiel | Wer sie benutzt |
| --- | --- | --- |
| **Portaladresse** mit Unterpfad | `https://portal.example.org/org.example.kikokon-t/` | Personen im Browser |
| **Zieladresse** | `https://kikokon.example.org` | nur das Portal, es ruft damit deine Brücke auf |

Öffnet jemand `https://portal.example.org/org.example.kikokon-t/tasks`, ruft das Portal `https://kikokon.example.org/org.example.kikokon-t/tasks`
auf. Es ersetzt also nur den Rechnernamen. Den Pfad muss es **unverändert mitsenden**.

### Einrichten

Trage die Werte ein, für Compose in der `.env` und für OpenShift in deiner `config-secrets.yaml`:

```yaml
KIKOKON_BASE_PATH: /org.example.kikokon-t
DJANGO_ALLOWED_HOSTS: kikokon.example.org
CSRF_TRUSTED_ORIGINS: https://portal.example.org
KIKOKON_PROXY_LOGOUT_URL: /portal-abmelden
```

In der `.env` steht `=` statt `: `. Auf OpenShift braucht `DJANGO_ALLOWED_HOSTS` zusätzlich `kikokon-backend` für die Zustandsprüfung:
`kikokon.example.org,kikokon-backend`. Für `docker-compose.portainer.yml` ist der Unterpfad nicht vorgesehen.

| Einstellung | Welche Adresse |
| --- | --- |
| `KIKOKON_BASE_PATH` | Nur der Pfad, ohne Schrägstrich am Ende. Frontend, Brücke und `oauth2-proxy` lesen denselben Wert |
| `DJANGO_ALLOWED_HOSTS` | **Zieladresse**, ohne `https://` und ohne Pfad |
| `CSRF_TRUSTED_ORIGINS` | **Portaladresse**, mit `https://`, aber ohne Pfad |
| `KIKOKON_PROXY_LOGOUT_URL` | `/portal-abmelden`. Der Browser setzt den Unterpfad davor. Liegt die Abmeldeseite woanders, trage die vollständige Adresse mit `https://` ein |
| `KIKOKON_PORTAL_LOGOUT_PATH` | Leer lassen. `/pvp/LOGOUT` liegt an der Wurzel der Portaladresse, nicht unter dem Unterpfad |
| Zertifikat der Brücke und Route | **Zieladresse** |
| **Einstellungen → Benachrichtigungen → Basis-URL** | **Portaladresse** mit Pfad, sonst führen Links in E-Mails und Chats ins Leere |
| Adresse einer anderen Installation ([Abschnitt 9](#9-organisation-anzeigen-und-wechseln)) | Deren **Portaladresse** mit Pfad |

Starte danach Backend, Frontend und Brücke neu. Prüfe: anmelden, einen Task speichern, abmelden.

- **Erlaubt** sind im Pfad bis zu 100 Zeichen aus `A–Z a–z 0–9 . _ - /`. Anfänge wie `/api` und Namen von Seiten wie `/tasks` benutzt KIKokon selbst.
  Bei einem ungültigen Wert starten Frontend und Brücke nicht und nennen den Grund im Log.
- **Leer** (Standard): KIKokon läuft an der Wurzel der Adresse, wie bisher.
- **Ohne Portal:** Worker, Webhooks und Zustandsprüfungen rufen KIKokon weiter direkt und ohne Pfad auf. Dafür ist nichts zu ändern.
- **Lange Rollenlisten:** Unter dem Unterpfad gelten [dieselben Grenzen](#https-und-lange-rollenlisten).
- **Eigener Aufbau ohne die Vorlagen:** Setze `KIKOKON_BASE_PATH` beim Frontend und bei der Brücke. `/etc/nginx/conf.d` muss im Frontend beschreibbar sein.

### Mit oauth2-proxy

`oauth2-proxy` zieht mit unter den Pfad, seine Adressen und sein Cookie auch. Ändere gegenüber [Abschnitt 10](#10-anmeldung-mit-oauth2-proxy):

| Einstellung | Wert |
| --- | --- |
| Rücksprungadresse beim Anmeldedienst | `https://portal.example.org/org.example.kikokon-t/oauth2/callback` |
| `KIKOKON_LOGIN_PUBLIC_URL` (Compose) | `https://portal.example.org`, ohne Pfad |
| `OAUTH2_PROXY_REDIRECT_URL` (OpenShift) | Die Rücksprungadresse, vollständig |
| `OAUTH2_PROXY_COOKIE_NAME` (OpenShift) | `_oauth2_proxy_pfad`, Compose macht das von selbst. Mit dem Namen der Wurzel gälte hier auch die Sitzung einer Installation dort |
| `KIKOKON_PROXY_LOGOUT_URL` | `/oauth2/sign_out?rd=%2Forg.example.kikokon-t%2F`. Ohne `rd` landest du auf der Startseite des Portals |

`KIKOKON_BASE_PATH` darf hier nicht mit einem Schrägstrich enden, auch `/` allein geht nicht. Die Vorlagen setzen den Wert unverändert ein, und
aus `/x/` würde die Adresse `/x//oauth2`. An der Wurzel bleibt er leer.

**OpenShift:** `KIKOKON_BASE_PATH` muss in `kikokon-config` stehen, ohne Unterpfad leer (`""`). Fehlt der Wert, starten die Pods von `oauth2-proxy` nicht.
`OAUTH2_PROXY_API_ROUTES` und `OAUTH2_PROXY_SKIP_AUTH_ROUTES` stehen jetzt beim Deployment, weil sie den Pfad enthalten. Hast du sie in der
ConfigMap der älteren Vorlage geändert, wirkt das nicht mehr. Übertrage es dorthin.

Die [Aufrufe ohne Browser](#aufrufe-ohne-browser) über `oauth2-proxy` brauchen dann ebenfalls den Pfad, z. B. `/org.example.kikokon-t/api/v1/health`.

### Mehrere Installationen unter derselben Adresse

Cookies gelten nur für den eigenen Unterpfad. Du kannst also in jedem Profil bei mehreren Installationen gleichzeitig angemeldet sein. Rufst du KIKokon direkt
ohne Pfad auf, gelten sie wie bisher für die ganze Adresse. Auch Einstellungen im Browser, Mitteilungen und das Hilfefenster sind je Pfad getrennt. Nach dem
Wechsel auf einen Unterpfad beginnt der Browser deshalb mit den Standardwerten. Eine Ausnahme: Der letzte Entwurf im Whiteboard-Dialog „Mermaid zu
Excalidraw“ gilt für alle, ihn speichert die Zeichenbibliothek selbst.

**Lief KIKokon vorher ohne Pfad unter derselben Adresse**, melde dich dort vor der Umstellung einmal ab. Sonst bleibt im Browser ein altes
Cookie für die ganze Adresse, und nach „Abmelden“ kann die frühere Sitzung wieder gelten. KIKokon löscht es nicht selbst, denn es könnte einer
anderen Anwendung gehören. Ist die Umstellung schon geschehen, lösche die Cookies dieser Adresse im Browser. Mit Anmeldung über einen Proxy im Profil
`organisation` ist das nicht nötig.

**Mit `oauth2-proxy` an der Wurzel und unter einem Unterpfad** trennt der [Name des Cookies](#mit-oauth2-proxy) die beiden Sitzungen. Gib trotzdem jeder
Installation ein eigenes Cookie-Geheimnis. Liegt ein Unterpfad unter einem anderen, z. B. `/a` und `/a/b`, gib dem inneren mit
`OAUTH2_PROXY_COOKIE_NAME` noch einen anderen Namen, bei Compose in einer eigenen Ergänzung.

**Klick auf eine Mitteilung:** KIKokon verwendet nur ein offenes Fenster derselben Installation, nie das einer anderen Anwendung oder Installation. Im Zweifel öffnet es ein neues.

**Der Pfad ist kein Schutz.** Seiten unter derselben Adresse können einander aufrufen und den gesamten Browser-Speicher lesen. Betreibe dort nur
Anwendungen, denen du vertraust. In Profilen mit lokaler Sitzung gilt das auch für Nachbaradressen derselben Domain (z. B.
`andere.example.org`): Sie können Cookies für `portal.example.org` setzen und so eine fremde Sitzung unterschieben.

### Checkliste für den Betreiber des Portals

Kläre diese Punkte vor dem ersten Test. Ein Filter (WAF) hält Inhalte von KIKokon sonst leicht für einen Angriff.

| Punkt | Was KIKokon braucht |
| --- | --- |
| **Filter** | Texte mit SQL, HTML, Code und Befehlen müssen durchkommen, denn sie stehen in Tasks und Kommentaren. Nimm Anfragen unter `/org.example.kikokon-t/api/` nur von diesen Inhaltsregeln aus, nicht vom ganzen Filter |
| **Methoden** | `GET`, `HEAD`, `POST`, `PUT`, `PATCH` und `DELETE` |
| **Uploadgröße** | Mindestens 12 MB je Anfrage. Eine Datei darf 10 MB groß sein, dazu kommt etwas Verpackung |
| **Zeitlimit** | Mindestens 180 Sekunden je Anfrage. KIKokon bricht selbst nach 120 Sekunden ab |
| **Kopfzeilen und Cookies** | `Cookie`, `Set-Cookie`, `Origin`, `Referer` und `X-CSRFToken` unverändert weitergeben |
| **Fehlerantworten** | Antworten von KIKokon mit 4xx und 5xx nicht durch eigene Seiten ersetzen, sonst fehlt dir der Grund |
| **Dauer der Sitzung** | Ein offener Tab fragt etwa alle 10 Sekunden nach, auch im Hintergrund. Zählt das als Aktivität, endet die Sitzung nie durch Untätigkeit. Dann eine feste Höchstdauer festlegen |

So prüfst du es: Speichere einen Task mit `SELECT name FROM konten WHERE id = 1` und `<script>alert(1)</script>` in der Beschreibung, ändere und lösche ihn, und lade ein Bild
mit knapp 10 MB hoch. Den ganzen Ablauf im Browser prüft das Skript `tests/login/browser.mjs`
([Beschreibung](../mitentwickeln/entwicklung.md#im-browser-unter-einem-unterpfad-prüfen)).

**Hat etwas vor KIKokon das Speichern, Hochladen oder den ersten Aufruf blockiert,** steht das mit Uhrzeit in der Meldung, und deine Eingaben bleiben stehen.
Listen und Suchen bleiben in dem Fall oft einfach leer. Kommt die Sperrseite beim ersten Aufruf mit HTTP 200 oder 401, hält KIKokon sie für die Anmeldeseite des
Portals und bietet „Neu anmelden“ an. Mit der Uhrzeit findet der Betreiber den
Eintrag im Log des Filters. Lehnt KIKokon selbst ab, siehst du dessen Grund.

### Fehler finden

| Beobachtung | Ursache |
| --- | --- |
| „Die Anfrage wurde blockiert, bevor sie KIKokon erreicht hat“ | Ein Filter oder das Portal hat abgelehnt, siehe [Checkliste](#checkliste-für-den-betreiber-des-portals) |
| „Ein Webserver hat mit einer Fehlerseite geantwortet“ | Standardseite von nginx. Kommt sie nicht nur kurz bei einem Neustart, vergleiche die Uhrzeit mit den Logs von Frontend und Portal |
| „Statt KIKokon hat ein Server davor geantwortet“ | Zeitlimit oder Fehler am Portal, oder es erreicht KIKokon nicht. Prüfe zuerst, ob deine Änderung schon gespeichert ist |
| „Anhang zu groß für den Server“ bei weniger als 10 MB | Die Uploadgröße am Portal ist zu klein |
| HTTP 400 auf jeder Seite mit Daten | Die Zieladresse fehlt in `DJANGO_ALLOWED_HOSTS` |
| Anzeigen geht, Speichern nicht („Herkunft … nicht erlaubt“, HTTP 403) | Die Portaladresse fehlt in `CSRF_TRUSTED_ORIGINS` oder steht dort mit Pfad |
| Die Seite bleibt leer | Das Portal entfernt den Pfad, oder er stimmt nicht genau überein. Groß- und Kleinschreibung zählt |
| Abmelden zeigt eine Seite von KIKokon statt des Portals | `KIKOKON_BASE_PATH` fehlt bei der Brücke |

Unter Linux mit Docker prüfen diese Skripte den Unterpfad: `docker/base-path-probe.sh <frontend-image> <backend-image>` am nginx im Frontend,
`docker/portal-bridge-probe.sh <frontend-image> <backend-image>` an der Brücke und `docker/oauth2-proxy-probe.sh <backend-image>` an `oauth2-proxy`.
