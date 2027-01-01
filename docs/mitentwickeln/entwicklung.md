# Entwicklung und Pflege

KIKokon ohne Docker starten beschreibt die [Installation, Abschnitt 2](../installation.md#2-profil-entwicklung-eigener-pc).
Hier steht, was beim Ändern von Abhängigkeiten und Images zu tun ist. Ablauf und Stil für Beiträge stehen in
[CONTRIBUTING.md](../../CONTRIBUTING.md).

## Prüfen

```bash
(cd backend && python manage.py check && python manage.py test)
(cd frontend && npm run verify)
```

## Anmeldung mit Keycloak prüfen

```bash
python3 tests/login/pruefen.py
```

Der Befehl baut Frontend und Backend aus dem aktuellen Stand, startet sie mit echtem Keycloak und `oauth2-proxy`, prüft und räumt danach nur
sein eigenes Compose-Projekt weg, auch nach einem Fehler oder Strg+C. Er braucht Linux mit Docker, Compose ab 2.24 und Buildx. Zugangsdaten entstehen
bei jedem Start neu und werden nicht ausgegeben. Ports nach außen gibt es keine. Einstellungen und Version von `oauth2-proxy` kommen aus den Vorlagen
unter `docker/`.

| Option | Zweck |
| --- | --- |
| `--backend-image`, `--frontend-image` | Fertige Images statt eines eigenen Baus |
| `--gegenprobe` | Entfernt nacheinander je einen Schutz. Der passende Prüffall muss dann scheitern. Nach Änderungen am Schutz oder an den Prüffällen ausführen |
| `--echte-zeiten` | Misst nur den Entzug einer Gruppe, mit den 5 Minuten der Vorlage statt 5 Sekunden |
| `--aufraeumen --projekt <name>` | Entfernt die Reste eines Laufs, der mit SIGKILL endete: Dann räumt er selbst nichts weg. Den Namen zeigt `docker compose ls -a` |

**Bedarf:** gemessen am 31.12.2026 rund 1,6 GB Arbeitsspeicher und gut eine Minute mit fertigen Images, mit `--gegenprobe` drei
bis vier Minuten. Dazu kommt beim ersten Mal der Download von Keycloak (rund 750 MB) und jeweils der Bau der beiden Images.

**Entzogene Gruppe:** Mit den 5 Minuten der Vorlage wirkte sie nach 303 Sekunden, mit den 5 Sekunden des Testaufbaus nach rund 6 Sekunden.
Bei der langen Messung läuft auch das `id_token` nach 5 Minuten ab. Sie zeigt die Dauer, aber nicht, was von beidem das Erneuern ausgelöst hat.

Ein Teil der Prüffälle läuft unter einem [Unterpfad](../installation/organisation.md#11-unter-einem-unterpfad): zwei Installationen hinter einem nachgestellten Portal
mit eigener Adresse und Filter, danach `oauth2-proxy` mit gesetztem `KIKOKON_BASE_PATH`.

Der Aufbau ist keine Vorlage für eine Installation: Keycloak läuft im Testmodus und ohne HTTPS. Läuft auf dem Rechner schon eine KIKokon-Installation
oder hat Docker weniger als 8 GB, startet er nicht.

In der CI läuft derselbe Befehl als eigener Job, aber nur, wenn sich Anmeldung, nginx, Compose-Vorlagen oder `openshift/` ändern. Der Job verlangt einen
Runner mit dem Label `login-test`. Dieses Label nur einem Runner mit Docker geben, auf dessen Rechner kein KIKokon läuft. Fehlt er, wartet der Job. Scheitert er, meldet er
das an KIKokon, wenn im Repository die Variable `KIKOKON_API_URL` gesetzt ist, z. B. `https://kikokon.example.org/api/v1`. Eine neue Version
von Keycloak steht samt Digest in `tests/login/compose.yml`.

## Im Browser unter einem Unterpfad prüfen

```bash
KIKOKON_BROWSER=/pfad/zu/chromium node tests/login/browser.mjs https://portal.example.org/org.example.kikokon-t/ https://portal.example.org/org.example.kikokon-p/
```

Das Skript braucht nur Node ab 22.2 und einen Browser auf Basis von Chromium, z. B. Chromium oder Edge. Es öffnet alle Seiten und lädt sie neu, prüft Kurzlinks, Upload,
Download, Bilder in Texten, Whiteboard und Abmelden und wertet jede Anfrage aus: Keine darf den Unterpfad verlassen, die Konsole muss leer bleiben. Eine gesperrte
Anfrage stellt es selbst nach. Die zweite Adresse ist freiwillig, damit prüft es, ob Speicher und Cookies getrennt sind. Der Lauf dauert gut eine Minute.

- **Nur gegen eine Testinstallation:** Es legt Projekt, Task und Whiteboard an und löscht sie danach. Dafür brauchst du die Rolle ADMIN.
- **Anmelden:** Mit `KIKOKON_BROWSER_SICHTBAR=1` öffnet sich ein Fenster, das bis zu 5 Minuten auf deine Anmeldung wartet. Das Skript fragt nie nach einem Passwort.
- **Weitere Schalter für den Browser:** `KIKOKON_BROWSER_OPTIONEN`, getrennt durch Semikolon.

Der Browser bekommt ein eigenes Profil, das danach gelöscht wird. In der CI läuft der Test nicht, starte ihn nach Änderungen am Unterpfad selbst.

## Dateinamen in der Doku

Markdown-Dateien im ganzen Repository und Ordner unter `docs/` heißen klein, Wörter mit Bindestrich, ohne Unterstriche und mit
umschriebenen Umlauten, die Sprache steht vor der Endung: `docs/betrieb/log-weiterleitung.md`, `docs/installation.en.md`. Groß bleiben übliche Namen wie
`README.md` oder `CHANGELOG.md`. Ein Test (`backend/config/tests_public_docs.py`) prüft das und nennt den richtigen Namen.

## Python-Abhängigkeiten ändern

Direkte Abhängigkeiten stehen in `backend/requirements.txt`. Nach einer Änderung beide Lockfiles mit uv unter Python 3.12
erneuern und gemeinsam einchecken:

```bash
cd backend
uv pip compile --python-version 3.12 --universal --generate-hashes --only-binary=:all: requirements.txt -o requirements.lock
uv pip compile --python-version 3.12 --universal --generate-hashes --only-binary=:all: --constraint requirements.lock requirements-organisation.in -o requirements-organisation.lock
```

Beide Lockfiles sind inhaltsgleich. Das zweite bleibt für bestehende Build-Aufrufe.

## Bilder und Content-Security-Policy

Die Regel `img-src 'self' data:` in [frontend/index.html](../../frontend/index.html) erlaubt nur Bilder der eigenen Adresse und
eingebettete Bilder. Fremde Bilder in Markdown erscheinen als Link „externes Bild laden“ und werden erst nach einem Klick in
einem neuen Tab geöffnet.

## Adressen und Browser-Speicher im Frontend

KIKokon kann unter einem Unterpfad laufen ([Beschreibung](../installation/organisation.md#11-unter-einem-unterpfad)). Der Pfad steht erst beim
Start fest. Im Frontend deshalb nie `fetch`, `window.open`, `localStorage` oder einen festen Pfad wie `/api/…` direkt verwenden, sondern:

- `withBase`, `appFetch` und `openAppWindow` aus `utils/basePath.ts`
- `appLocalStorage`, `appSessionStorage` und `openAppChannel` aus `utils/appStorage.ts`

`<Link>` und `navigate()` bekommen den Pfad vom Router. Gespeicherte Adressen, z. B. von Bildern in Texten, bleiben ohne Pfad. Der Test
`basePathUsage.test.ts` findet Stellen, die das umgehen. In `index.html` gehören Adressen in doppelte Anführungszeichen und beginnen mit `/`.

## Build-Pins aktualisieren

Pin-Updates erfolgen gemeinsam in einem Pull-Request. Die CI prüft die Referenzen
mit `python3 scripts/ci_build_pins.py` auch vor dem Image-Build.

1. Für ein neues Basis- oder CI-Image den gewünschten Tag mit `docker buildx imagetools inspect <image:tag>` auflösen. Den Digest des **Manifest-Index** mit `linux/amd64` und `linux/arm64` als `image:tag@sha256:…` in den Dockerfiles, Forgejo-Workflows bzw. beiden Compose-Dateien übernehmen. Das gilt auch für Watchtower, QEMU/binfmt und BuildKit. Die Anwendungstags für Stage und Prod werden weiterhin über die Release-Freigabe gesteuert.
2. Beim Backend-Image den Debian-Snapshot und die expliziten Paketversionen in `docker/backend.Dockerfile` gemeinsam aktualisieren. Die Paketversionen für beide Architekturen gegen den datierten Debian- und Security-Snapshot prüfen (`apt-cache policy`). Die APT-Signaturprüfung bleibt aktiv.
3. Actions auf den vollständigen Commit-SHA des gewählten Releases setzen (`git ls-remote <Action-Repository> 'refs/tags/<Version>*'`, bei annotierten Tags den dereferenzierten Commit verwenden). Alle Workflows und CI-Vorlagen aktualisieren. Für Python in der CI, Docker CLI, Buildx und gitleaks stehen Release-Version und architekturspezifische SHA256-Prüfsummen in `scripts/install-worker-python.sh`, `scripts/ci_docker_tools.sh` und `scripts/ci_secret_scan.sh`. Beide Linux-Archive anhand der jeweiligen offiziellen Release-Quellen prüfen und die Pins gemeinsam ändern.
4. Die Python-Audit-Werkzeuge über `.forgejo/requirements-audit.in` pflegen und das Lockfile mit `uv pip compile --python-version 3.12 --universal --generate-hashes --only-binary=:all: .forgejo/requirements-audit.in -o .forgejo/requirements-audit.lock` neu erzeugen. Das npm-SBOM-Werkzeug in `.forgejo/audit-npm/package.json` exakt versionieren und mit `npm install --prefix .forgejo/audit-npm --package-lock-only --ignore-scripts` das Lockfile aktualisieren. Bei Frontend-Abhängigkeitsänderungen das Lockfile mit `npm install --package-lock-only --legacy-peer-deps` im Frontend-Ordner aktualisieren. CI und Docker verwenden `npm ci`; die Peer-Option berücksichtigt die bestehenden React/Excalidraw-Peer-Konflikte.
5. Pins, Backend- und Frontend-Prüfungen ausführen und die beiden Images für beide Architekturen bauen, bevor der PR freigegeben wird:

   ```bash
   python3 scripts/ci_build_pins.py
   (cd backend && python manage.py check && python manage.py test)
   (cd frontend && npm run verify)
   docker buildx build --platform linux/amd64,linux/arm64 --build-context doctor=tools/kikokon-doctor -f docker/backend.Dockerfile backend
   docker buildx build --platform linux/amd64,linux/arm64 -f docker/frontend.Dockerfile .
   ```

## Drittanbieter-Lizenzen

[THIRD_PARTY_LICENSES.md](../../THIRD_PARTY_LICENSES.md) enthält das Lizenzverzeichnis der gesperrten Backend- und Frontend-Abhängigkeiten, die Lizenzentscheidungen und die Schriftlizenzen. Aktualisieren und prüfen mit Python 3 und npm 10 (ohne Netzwerk):

```bash
python3 scripts/generate_third_party_licenses.py
python3 scripts/generate_third_party_licenses.py --check
```

Die Frontend-SBOM wird aus `package-lock.json` erzeugt. Die Backend-SBOM `scripts/third-party-backend.cdx.json` enthält die geprüften Lizenzmetadaten beider Python-Lockfiles (einschließlich der optionalen Organisationsabhängigkeiten). Bei Backend-Updates die SBOM mit `cyclonedx-py requirements backend/requirements-organisation.lock --of JSON -o /tmp/sbom-backend.cdx.json` aktualisieren und die Lizenzfelder anhand der jeweiligen Wheel-`METADATA` und Lizenzdateien ergänzen. Unbekannte Lizenzen und Abweichungen zwischen SBOM und Lockfiles führen zum Abbruch. Alternativ können beide CycloneDX-Dateien mit `--sbom-backend` und `--sbom-frontend` übergeben werden. Änderungen an Lizenzentscheidungen und Schriften in `scripts/third-party-license-decisions.md` und `frontend/public/third-party-font-licenses.md` pflegen.

`scripts/export-public.sh` erzeugt das Verzeichnis erneut aus dem exportierten Commit. Der Export enthält außerdem die Schriftlizenzdatei, die Vite bei jedem Frontend-Build als statische Datei ausliefert.
