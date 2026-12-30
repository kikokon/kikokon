# Betrieb in Organisationen (Profil `organisation`)

Das Betriebsprofil `KIKOKON_PROFILE=organisation` härtet KIKokon für den produktiven
Einsatz in Behörden- und Unternehmensumgebungen (z. B. Red Hat OpenShift / Kubernetes hinter
einem OAuth-/Reverse-Proxy mit TLS-Terminierung).

Bei einer Störung hilft das [Runbook „KIKokon reagiert nicht“](../betrieb/runbook-kikokon-reagiert-nicht.md).
Die Anleitung zum Wächter beschreibt Einrichtung, Überwachung und Alarme.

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

Setze im Betriebsprofil `organisation` die `DATABASE_URL` für die PostgreSQL-Datenbank
über die Umgebung. Die vorhandenen Sicherheitsvorgaben dieses Profils gelten weiterhin.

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
| Erlaubte Hosts | `DJANGO_ALLOWED_HOSTS` | Pflicht, kein `*`, nicht ausschließlich `localhost`/`127.0.0.1` |
| Pflichtanmeldung | `STRICT_AUTH` | Muss `True` sein (kein anonymer Zugriff, kein Heimnetz-Komfortmodus) |
| Rollen aus Headern | `ALLOW_HEADER_ROLES` | Muss `False` sein (`X-KIKokon-Role` und `X-Forwarded-Role` werden nie akzeptiert) |
| Authentifizierungsquelle | `KIKOKON_TRUSTED_PROXIES` oder `KIKOKON_API_TOKEN` | Mindestens eines sicher konfiguriert (gültige IP/CIDR ohne `0.0.0.0/0` bzw. `::/0`; Token mind. 32 Zeichen, kein Platzhalter) |
| Sichere Cookies | `SESSION_COOKIE_SECURE`, `CSRF_COOKIE_SECURE` | Müssen `True` sein (`SESSION_COOKIE_HTTPONLY=True`) |
| HSTS & Proxy-TLS | `SECURE_HSTS_SECONDS`, `SECURE_HSTS_INCLUDE_SUBDOMAINS`, `SECURE_PROXY_SSL_HEADER_ENABLED` | Standard `31536000` (mindestens `3600`), Subdomains aktiv, `X-Forwarded-Proto: https` |
| CORS | `CORS_ALLOW_ALL_ORIGINS`, `CORS_ALLOWED_ORIGINS` | `CORS_ALLOW_ALL_ORIGINS=False`; eingetragene Origins ausschließlich `https://` |
| Webhooks | `WEBHOOK_SECRET`, `WEBHOOK_SECRET_OPTIONAL` | `WEBHOOK_SECRET` Pflicht (mind. 32 Zeichen, kein Platzhalter), `WEBHOOK_SECRET_OPTIONAL=False` |
| Automatischer Merge | `AUTO_MERGE_ENABLED` | Muss `False` sein (Release-Automatiklauf bietet ausschließlich `MANUAL`, Einschalten per API wird mit HTTP 403 abgelehnt) |
| CLI-Worker & WoL | `CLI_WORKER_ENABLED`, `WOL_ENABLED` | Müssen `False` sein (Worker-Endpunkte antworten mit HTTP 403, keine HTTP-/UDP-Pakete) |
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
