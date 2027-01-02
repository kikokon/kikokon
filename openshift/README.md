# KIKokon auf OpenShift

Vorlagen für den Betrieb auf Red Hat OpenShift mit dem Profil `organisation`. KI-Funktionen laufen dort über ein
LiteLLM-Gateway der Organisation. KI-Worker sind in diesem Profil aus, bis sie
[bewusst eingeschaltet](../docs/installation/organisation.md#4-worker-bewusst-einschalten) werden. Vorlagen dafür beschreibt
[Abschnitt 4](#4-worker).

## 1. Vorlagen
Die Manifeste im Verzeichnis `openshift/` sind **allgemeine Vorlagen**: Sie enthalten keine
Secrets, Hostnamen, Registry- oder Kontonamen, sondern nur Platzhalter (`<...>`, `example.org`) und
die Image-Variablen `${KIKOKON_IMAGE_REGISTRY}` und `${KIKOKON_IMAGE_TAG}`.

| Datei | Inhalt |
| :--- | :--- |
| `openshift/config-secrets.example.yaml` | Vorlage für ConfigMap `kikokon-config` und Secrets `kikokon-secrets` / `kikokon-box-key` / `kikokon-proxy-secret` |
| `openshift/backend-deployment.yaml` | PVC, Deployment und Service des Backends (Image über Variable) |
| `openshift/frontend-deployment.yaml` | Deployment, Service und Route des Frontends (Image über Variable) |
| `openshift/worker-config.example.yaml` | Vorlage je [Worker](#4-worker): NetworkPolicy, ConfigMaps und Secret |
| `openshift/worker-statefulset.yaml` | Vorlage je Worker: Service und StatefulSet mit Datenträger (Image über Parameter) |
| `openshift/scaling-secret.example.yaml` | Freiwillig: Secret und Zugang des Clusters zum [automatischen Skalieren](#worker-automatisch-skalieren) |
| `openshift/worker-scaledobject.yaml` | Freiwillig, je Worker: `ScaledObject`, das ihn ein- und ausschaltet |
| `openshift/oauth2-proxy.example.yaml` | Nur bei Anmeldung über Keycloak, Entra ID oder ein Portal mit OIDC: oauth2-proxy, Route und Netzregeln |
| `openshift/portal-bridge.example.yaml` | Nur bei Anmeldung über ein Portal im PVP-R-Profil: Brücke, Route und Netzregeln |
| `openshift/container-probe.sh` | Prüft beide Images vorab mit den Einschränkungen von OpenShift |

Das Daten-PVC heißt `kikokon-data`. Zeigt `oc get pvc` bei einer bestehenden Installation einen anderen Namen, trage ihn vor dem
Aktualisieren in `backend-deployment.yaml` an beiden Stellen ein (`metadata.name` des PVC und `claimName`). Sonst entsteht ein neues, leeres PVC.

## 2. Eigene Werte ablegen
Eigene Werte gehören **nie** in dieses Repository, sondern in ein eigenes, zugriffsgeschütztes
Betriebs-Repository bzw. den eigenen Secret-Speicher:

1. **ConfigMap & Secrets:** `openshift/config-secrets.example.yaml` in das eigene Betriebs-Repository
   kopieren (z. B. `kikokon-betrieb/openshift/config-secrets.yaml`) und dort Hostnamen
   (`kikokon.example.org`), LiteLLM-Adresse und Modellnamen eintragen. Die geheimen Werte (`DJANGO_SECRET_KEY`, `KIKOKON_API_TOKEN`, `LITELLM_API_KEY`,
   `WEBHOOK_SECRET`, `secrets.key`, `proxy-secret`) nicht im Klartext ablegen, sondern über den eigenen Vault,
   Sealed Secrets oder External Secrets erzeugen. Eine versehentlich im Repo-Ordner abgelegte Kopie
   `openshift/config-secrets.yaml` ist per `.gitignore` gesperrt.
2. **Images:** Die eigene Registry samt Namespace und das Tag werden beim Ausrollen als Variablen
   übergeben (z. B. in der eigenen CI/CD-Pipeline oder einer privaten `.env`-Datei):
   - `KIKOKON_IMAGE_REGISTRY` – z. B. `registry.example.org/example-org`
   - `KIKOKON_IMAGE_TAG` – das Tag aus [Images bauen](#images-bauen), z. B. `0.2.1`
3. **Fachliche Konfiguration** (Profil, erlaubte Hosts, Forgejo, Registry): private YAML nach Vorlage
   [`deploy/config.example.yaml`](../deploy/config.example.yaml), eingebunden über
   `KIKOKON_CONFIG_FILE` (Vorrang: Umgebung > Datei > Profil > neutraler Standard).

## 3. Ausrollen
**Git-Server:** Für Pull-Requests, Merges und KI-Läufe brauchst du eine eigene Forgejo-Instanz, die der Cluster erreicht. KIKokon bringt
noch keine mit, und GitHub lässt sich noch nicht anbinden. Anmeldung, Planung und Board kannst du auch ohne testen.

### Images bauen
Baue die Images aus dem Quellcode und lege sie in deine eigene Registry. Auf einem Linux-Rechner mit Docker und derselben
Prozessorart wie die Knoten des Clusters, im Wurzelverzeichnis des Klons:

```bash
export KIKOKON_IMAGE_REGISTRY=registry.example.org/example-org
export KIKOKON_IMAGE_TAG=0.2.1
docker login registry.example.org

docker build --build-context doctor=tools/kikokon-doctor -f docker/backend.Dockerfile \
  -t "$KIKOKON_IMAGE_REGISTRY/kikokon-backend:$KIKOKON_IMAGE_TAG" backend
docker build -f docker/frontend.Dockerfile -t "$KIKOKON_IMAGE_REGISTRY/kikokon-frontend:$KIKOKON_IMAGE_TAG" .
docker build -t "$KIKOKON_IMAGE_REGISTRY/kikokon-worker:$KIKOKON_IMAGE_TAG" worker   # nur für KI-Läufe

for name in backend frontend worker; do docker push "$KIKOKON_IMAGE_REGISTRY/kikokon-$name:$KIKOKON_IMAGE_TAG"; done
```

Ohne Worker die dritte Zeile und `worker` in der letzten weglassen. Ist die Registry nicht öffentlich, braucht der Namespace ein Pull-Secret.

### Datenbank
Zum Testen genügt SQLite mit einem Backend-Pod: `DATABASE_URL` leer lassen und `replicas: 1` nicht erhöhen.

### Pflichtwerte
Fehlt einer dieser Werte oder steht in einem Schlüssel oder Token noch ein Platzhalter, startet das Backend nicht und
nennt den Grund im Log. Adressen mit `example.org` prüft es nicht, diese selbst durch die eigenen ersetzen.

| Wert | Vorgabe |
| :--- | :--- |
| `DJANGO_ALLOWED_HOSTS` | Adresse der Route und `kikokon-backend`, kein `*` |
| `DJANGO_SECRET_KEY`, `WEBHOOK_SECRET`, `secrets.key` | je mindestens 32 zufällige Zeichen |
| `KIKOKON_API_TOKEN` oder `KIKOKON_TRUSTED_PROXIES` | Token mit mindestens 32 Zeichen oder Adressen für den [Anmelde-Proxy](#anmelde-proxy); den ungenutzten Wert leeren |
| `proxy-secret` | nur mit `KIKOKON_TRUSTED_PROXIES`: mindestens 32 zufällige Zeichen |

Außerdem `CORS_ALLOWED_ORIGINS` und `CSRF_TRUSTED_ORIGINS` auf `https://` und die Adresse im Browser setzen, sonst scheitert das
Speichern mit HTTP 403. Das ist meist die Adresse der Route, hinter einem Portal dessen Adresse. Läuft KIKokon dort unter einem Pfad, setze
zusätzlich `KIKOKON_BASE_PATH` ([Schritte](../docs/installation/organisation.md#11-unter-einem-unterpfad)).

**Zustandsprüfungen:** Sie senden `kikokon-backend` als Host (`httpHeaders` in `backend-deployment.yaml`). Dieser Name muss in
`DJANGO_ALLOWED_HOSTS` stehen. Beide Werte nur gemeinsam ändern, sonst antwortet Django mit HTTP 400 und der Pod startet immer neu.

### Reihenfolge
```bash
# 1. Namespace wählen (Name frei wählbar)
oc project <namespace>

# 2. Eigene ConfigMap & Secrets aus dem Betriebs-Repository anwenden
oc apply -f /pfad/zum/betriebs-repo/openshift/config-secrets.yaml

# 3. Backend ausrollen und warten; der erste Start legt die Datenbank an (höchstens 10 Minuten)
export KIKOKON_IMAGE_REGISTRY=registry.example.org/example-org
export KIKOKON_IMAGE_TAG=0.2.1
envsubst '${KIKOKON_IMAGE_REGISTRY} ${KIKOKON_IMAGE_TAG}' < openshift/backend-deployment.yaml | oc apply -f -
oc rollout status deployment/kikokon-backend --timeout=11m

# 4. Frontend ausrollen; nginx startet erst, wenn es den Service kikokon-backend gibt
envsubst '${KIKOKON_IMAGE_REGISTRY} ${KIKOKON_IMAGE_TAG}' < openshift/frontend-deployment.yaml | oc apply -f -
oc rollout status deployment/kikokon-frontend

# 5. Adresse der Route abfragen
oc get route kikokon -o jsonpath='{.spec.host}'
```

Weicht die Adresse der Route von den eigenen Werten ab, die ConfigMap anpassen, erneut anwenden und das Backend mit
`oc rollout restart deployment/kikokon-backend` neu starten.

`envsubst` (Paket `gettext`) ersetzt nur die beiden genannten Variablen. Fehlen sie, entsteht ein
ungültiger Image-Name: Die Pods starten dann mit `InvalidImageName` nicht, statt still ein fremdes
Image zu ziehen.

### Prüfen
```bash
oc get pods                                             # alle Pods „Running“ und bereit
oc logs deployment/kikokon-backend                      # bei Startfehlern: Liste der fehlenden Werte
curl -fsS https://<adresse-der-route>/api/v1/health     # "status": "ok"
curl -fsS https://<adresse-der-route>/api/v1/tasks -H "Authorization: Bearer <api-bearer-token>"
```

**Anmeldung im Browser:** Die Vorlagen enthalten keinen Anmelde-Proxy. Ohne ihn lädt die Oberfläche, aber niemand kann sich
anmelden; die API ist mit dem Token nutzbar.

### Anmelde-Proxy
Der Proxy steht vor dem Frontend und sendet Benutzer, Gruppen und ein gemeinsames Geheimnis. Was er können muss, steht unter
[Sicherer Weg vom Anmelde-Proxy zum Backend](../docs/installation/organisation.md#6-sicherer-weg-vom-anmelde-proxy-zum-backend).

1. In der eigenen `config-secrets.yaml` setzen und anwenden:

   | Wert | Ablage | Inhalt |
   | :--- | :--- | :--- |
   | `proxy-secret` | Secret `kikokon-proxy-secret` | Zufallswert, denselben sendet der Proxy im Header `X-KIKokon-Proxy-Secret` |
   | `KIKOKON_TRUSTED_PROXIES` | ConfigMap | Adressen der Pods des Frontends, meist das Pod-Netz |
   | `KIKOKON_LOGIN_PROXY_ENABLED` | ConfigMap | `"true"` |
   | `KIKOKON_PROXY_GROUP_ROLES` | ConfigMap | Gruppen und ihre Rollen |

   Name, E-Mail, Kennung und Abmelden sind freiwillig: [Abschnitt 7](../docs/installation/organisation.md#7-name-e-mail-kennung-und-abmelden).

2. Die Route auf den Service des Proxys zeigen lassen. Bleibt sie auf `kikokon-frontend`, umgeht der Browser den Proxy.
3. Zwei Netzregeln (NetworkPolicy) anlegen: Das Frontend nimmt Verbindungen nur vom Proxy an, das Backend nur vom Frontend und von
   eingetragenen Diensten. Das Pod-Netz enthält auch fremde Pods. Ohne die Regeln hält sie allein das Geheimnis ab.
4. Backend und Frontend mit `oc rollout restart deployment/kikokon-backend deployment/kikokon-frontend` neu starten.

Für Keycloak, Entra ID und Portale mit OIDC gibt es eine fertige [Vorlage](oauth2-proxy.example.yaml) mit Route und beiden Netzregeln,
[Schritte](../docs/installation/organisation.md#10-anmeldung-mit-oauth2-proxy). Sie braucht `KIKOKON_BASE_PATH` in `kikokon-config`, ohne
Unterpfad leer (`""`). **Beim Wechsel von einer älteren Vorlage** diesen Wert zuerst ergänzen, sonst starten die neuen Pods nicht.
`OAUTH2_PROXY_API_ROUTES` und `OAUTH2_PROXY_SKIP_AUTH_ROUTES` stehen jetzt beim Deployment. Eigene Änderungen daran in der ConfigMap
`kikokon-login-proxy` wirken nicht mehr, übertrage sie dorthin.

### Portal im PVP-R-Profil
Übernimmt ein Portal die Anmeldung und sendet `X-PVP-…`-Kopfzeilen, ist der Anmelde-Proxy die mitgelieferte Brücke:
[Vorlage](portal-bridge.example.yaml) mit Route und beiden Netzregeln,
[Schritte](../docs/installation/organisation.md#8-portal-im-pvp-r-profil).

### Vorab ohne Cluster prüfen
Unter Linux mit Docker startet dieses Skript beide Images mit fremder Benutzer-ID, Gruppe 0 und ohne Capabilities:

```bash
openshift/container-probe.sh <backend-image> <frontend-image>
```

Welche Benutzer-Header nginx mit und ohne Proxy-Betrieb weiterreicht, prüft `docker/login-proxy-probe.sh` mit denselben Angaben in
umgekehrter Reihenfolge: `docker/login-proxy-probe.sh <frontend-image> <backend-image>`.

nginx darf dort Port 80 nicht öffnen und lauscht nur auf 8080. Mit Compose und Portainer bleibt Port 80 offen.

### Nicht auf einem echten Cluster geprüft
- Vergabe von Benutzer-ID und Dateirechten durch OpenShift, auch für das Daten-PVC und `secrets.key`
- Zustandsprüfungen durch das kubelet und Dauer des ersten Starts auf dem Speicher des Clusters
- Route mit TLS und ein Anmelde-Proxy
- PostgreSQL im Cluster und mehr als ein Backend-Pod

## 4. Worker
Worker sind freiwillig und im Profil `organisation` aus. Ein Worker führt KI-Läufe und Prüfläufe in einem eigenen Pod aus. Was er kann und
wo seine Grenzen liegen, steht im [Aufbau des Workers](../worker/README.md). Im Profil `organisation` startet KIKokon KI-Läufe nur auf
Workern mit API-Schlüssel oder Gateway, nicht mit Abo-Anmeldung.

**Je Worker ein Pod.** Jeder Worker hat eine eigene Kennung und damit ein eigenes StatefulSet, einen eigenen Service, Datenträger,
ein eigenes Token und einen eigenen Eintrag in KIKokon. `replicas` ist nie größer als 1: Jobs und Worktrees liegen auf dem Datenträger
ihres Pods. Hinter einem gemeinsamen Service fragte KIKokon einen Lauf bei einem Pod ab, der ihn nicht kennt, und der Lauf ginge
verloren. Mehr Leistung bringt ein weiterer Worker.

**Zwei Dateien.** Beide sind OpenShift-Templates mit der Kennung als Parameter `WORKER`. `oc` bringt alles dafür mit, und die
Namen lassen sich nicht versehentlich doppelt vergeben.

- `worker-config.example.yaml`: Einstellungen, Zugangsdaten und Netzregeln. Je Worker eine ausgefüllte Kopie im eigenen
  Betriebs-Repository, Zugangsdaten wie in [Abschnitt 2](#2-eigene-werte-ablegen) nicht im Klartext ablegen.
- `worker-statefulset.yaml`: Service und StatefulSet, für alle Worker gleich und unverändert.

### Ersten Worker anlegen
Das Image `kikokon-worker` muss in der eigenen Registry liegen. Für Prüfläufe mit `pip` oder `npm` dort unter demselben Namen das
[größere Image](../worker/README.md#images) ablegen. Nutzen Git-Server oder Gateway eine eigene Zertifizierungsstelle, ein Image
mit deren Zertifikat ableiten.

1. `worker-config.example.yaml` als `worker-config-1.yaml` in das Betriebs-Repository kopieren und ausfüllen:

   | Angabe | Bedeutung |
   | :--- | :--- |
   | `KIKOKON_WORKER_TOKEN` | Eigener Zufallswert je Worker, zum Beispiel aus `openssl rand -hex 32` |
   | `KIKOKON_WORKER_GIT_HOSTS`, `KIKOKON_WORKER_GIT_USER`, `KIKOKON_WORKER_GIT_TOKEN` | Git-Server und ein Konto, das nur auf die nötigen Repositories schreiben darf |
   | `KIKOKON_WORKER_REPO_ROOTS` | Ordner für Klone, `/work/repos` auf dem Datenträger des Workers |
   | `providers.json`, `MODELL_SCHLUESSEL` | Adresse und Modelle des Modell-Gateways und der Schlüssel dafür |
   | `<ip-des-git-servers>`, `<ip-des-modell-gateways>` | Adressen für die NetworkPolicy, dazu die Ports |

   Für Git unterstützen die Vorlagen nur `https://` auf Port 443, denn SSH-Schlüssel und `known_hosts` sind nicht vorgesehen.
   Läuft der Git-Server oder das Gateway im selben Cluster, in der NetworkPolicy statt der Adresse die Pods über
   `namespaceSelector` und `podSelector` angeben, mit dem Port des Pods. Ein Beispiel steht in der Vorlage.

2. Einstellungen anwenden. Erst weitermachen, wenn `oc` alle vier Objekte ohne Fehler meldet, sonst liefe der Worker ohne Netzregeln:

   ```bash
   oc process --local -f /pfad/zum/betriebs-repo/openshift/worker-config-1.yaml -p WORKER=1 | oc apply -f -
   ```

3. Worker starten. Der Service heißt danach `kikokon-worker-1`:

   ```bash
   oc process --local -f openshift/worker-statefulset.yaml -p WORKER=1 \
     -p KIKOKON_IMAGE_REGISTRY="$KIKOKON_IMAGE_REGISTRY" -p KIKOKON_IMAGE_TAG="$KIKOKON_IMAGE_TAG" | oc apply -f -
   oc rollout status statefulset/kikokon-worker-1
   ```

4. Netzregeln prüfen. Der erste Befehl muss antworten, der zweite muss scheitern:

   ```bash
   oc exec deployment/kikokon-backend -- python -c "import urllib.request as r; print(r.urlopen('http://kikokon-worker-1:8099/status', timeout=5).read())"
   oc exec deployment/kikokon-frontend -- wget -q -T 5 -O - http://kikokon-worker-1:8099/status
   ```

Nach Änderungen an den Einstellungen den Worker mit `oc rollout restart statefulset/kikokon-worker-1` neu starten.

### In KIKokon eintragen
Voraussetzung ist ein eingerichteter [Anmelde-Proxy](#anmelde-proxy). Ohne ihn kann sich niemand in der Oberfläche anmelden.

1. In der eigenen `config-secrets.yaml` setzen, anwenden und das Backend neu starten:

   | Wert | Ablage | Inhalt |
   | :--- | :--- | :--- |
   | `ORGANISATION_WORKER_ENABLED` | ConfigMap | `"True"` |
   | `WORKER_ALLOWED_URLS` | ConfigMap | Adressen aller Worker, kommagetrennt: `http://kikokon-worker-1:8099`. An andere Adressen sendet KIKokon nichts |
   | `WORKER_REPOS_BASE_DIR` | ConfigMap | `/work/repos`, derselbe Ordner wie `KIKOKON_WORKER_REPO_ROOTS`. Daraus entsteht der Repo-Pfad neuer Projekte ohne zugewiesenen Worker |
   | `WORKER_TOKEN` | Secret | Eigener Zufallswert mit mindestens 32 Zeichen. Das Backend verlangt ihn beim Start, `WORKER_HOST` bleibt leer |

2. *Einstellungen → Worker und Vorschauen → Worker hinzufügen*: Adresse `http://kikokon-worker-1:8099`, das `KIKOKON_WORKER_TOKEN` dieses
   Workers und die Repo-Wurzel `/work/repos`. *Fehlende Repos automatisch anlegen* einschalten und die Projekte zuweisen.
   Auch *Läuft dauerhaft* einschalten: KIKokon fragt den Worker dann jede Minute ab, weckt ihn nie und meldet einen Ausfall nach
   5 Minuten mit dem Alarm `KIKokonDauerhafterWorkerAusgefallen`.
3. Bei Projekten, die es schon vorher gab, den Repo-Pfad prüfen. Er muss unter `/work/repos` liegen.

Alle Vorgaben des Backends stehen unter [Worker bewusst einschalten](../docs/installation/organisation.md#4-worker-bewusst-einschalten).

### Modellprofil wählen
Unter *Einstellungen → Worker und Vorschauen → CLI-Profil hinzufügen* den Adapter *OpenCode CLI* und ein Modell aus der Liste wählen, zum
Beispiel `gateway/<standard-modell>`. Die Liste kommt aus `providers.json`. Die weiteren Schritte stehen unter
[Profil anlegen](../docs/installation/worker.md#6-profil-anlegen).

### Weiteren Worker ergänzen
1. Eine weitere Kopie der Einstellungen anlegen, zum Beispiel `worker-config-2.yaml`, mit **eigenem** `KIKOKON_WORKER_TOKEN`.
2. Beide `oc process`-Befehle mit `-p WORKER=2` und der neuen Datei ausführen.
3. `http://kikokon-worker-2:8099` in `WORKER_ALLOWED_URLS` ergänzen und das Backend neu starten.
4. Den Worker in KIKokon mit seinem Token hinzufügen.

Repositories, die einander nicht vertrauen, gehören auf getrennte Worker.

### Beenden, Speicher und Rechte
- **Beenden:** Laufende Jobs dürfen noch 20 Sekunden fertig werden, danach bricht der Worker sie ab und speichert sie als unterbrochen.
  Der Cluster wartet 45 Sekunden: 20 Sekunden Frist, 5 Sekunden Schonfrist und 20 Sekunden zum Speichern. Für längere Läufe beide
  Parameter erhöhen, zum Beispiel `-p SHUTDOWN_GRACE_SEC=3600 -p TERMINATION_GRACE_SEC=3625`. Beim Leeren eines Knotens gilt
  zusätzlich dessen eigene Wartezeit.
- **Datenträger:** 20 GiB unter `/work`, beim ersten Anlegen änderbar mit `-p STORAGE_SIZE=50Gi`. Er bleibt beim Ausschalten und beim Löschen des StatefulSets erhalten.
- **Rechte:** Benutzer-ID aus dem Cluster, Gruppe 0, keine Capabilities, kein Zugang zur Cluster-API. Das Wurzelverzeichnis ist
  schreibgeschützt, beschreibbar sind nur `/work` und `/tmp`. `/tmp` liegt im Arbeitsspeicher und zählt zur Speichergrenze von 4 GiB.
- **Eigene Parameter** bei jedem Aufruf wieder angeben, sonst gilt der Standard. `--param-file=<datei>` liest sie aus einer Datei.

### Worker automatisch skalieren
Freiwillig. Ohne diesen Abschnitt laufen alle Worker dauerhaft, auch wenn das Secret `kikokon-scaling` fehlt. KIKokon berechnet, welche
Worker gebraucht werden, und meldet je Worker 0 oder 1. Der Cluster fragt das ab und startet genau diesen Worker. Ausschalten kann er
ihn auch, das ist aber erst nach einer Prüfung einzuschalten (siehe unten). KIKokon braucht dafür keine Rechte im Cluster. Ein Worker, der noch Aufträge, gebundene Tasks oder unveröffentlichte Änderungen hat, bekommt nie 0.

Voraussetzung ist der *Custom Metrics Autoscaler* von OpenShift, die Red-Hat-Ausgabe von KEDA, im Namespace `openshift-keda`.
**Red Hat nennt den benötigten Auslöser `metrics-api` nicht unter den unterstützten.** KEDA selbst enthält ihn. Vor dem produktiven Einsatz
mit dem Betreiber des Clusters klären, ob das genügt.

**Einrichten**

1. `scaling-secret.example.yaml` als `scaling-secret.yaml` in das Betriebs-Repository kopieren, das Token eintragen und anwenden:

   ```bash
   oc apply -f /pfad/zum/betriebs-repo/openshift/scaling-secret.yaml
   ```

2. In der eigenen `config-secrets.yaml` bei `DJANGO_ALLOWED_HOSTS` den Namen `kikokon-backend.<namespace>.svc` ergänzen, sonst lehnt das
   Backend die Abfrage mit HTTP 400 ab. Danach die Datei anwenden, `backend-deployment.yaml` wie in [Abschnitt 3](#3-ausrollen) erneut
   anwenden und das Backend mit `oc rollout restart deployment/kikokon-backend` neu starten.
3. In KIKokon unter *Einstellungen → Worker und Vorschauen → Automatisches Skalieren* Mindest- und Höchstzahl eintragen und einschalten.
   Nach einer Minute zeigt die Seite je Worker einen Wert, zum Beispiel `worker_3 = 1`. Die Zahl dahinter ist die `WORKER_ID`, hier 3.
4. Die Abfrage prüfen. Die Antwort enthält dieselben Werte:

   ```bash
   oc exec deployment/kikokon-backend -- python -c "import os, urllib.request as r; print(r.urlopen(r.Request('http://kikokon-backend.<namespace>.svc:8000/api/v1/worker-scaling', headers={'Authorization': 'Bearer ' + os.environ['KIKOKON_SCALING_TOKEN']}), timeout=5).read())"
   ```

5. Je Worker das Objekt anlegen. `WORKER` ist die Kennung im Cluster, `WORKER_ID` die Nummer in KIKokon. **Beide müssen denselben Worker
   meinen**, sonst beendet der Cluster einen Worker, der noch arbeitet. Welche Nummer zu welcher Kennung gehört, zeigt die Adresse des
   Workers in KIKokon: `http://kikokon-worker-1:8099` ist `WORKER=1`.

   ```bash
   oc process --local -f openshift/worker-scaledobject.yaml -p WORKER=1 -p WORKER_ID=3 -p NAMESPACE=<namespace> | oc apply -f -
   ```

6. Zuordnung innerhalb von 5 Minuten prüfen. Vorher endet kein Pod:

   ```bash
   oc get scaledobject -o custom-columns='WORKER:.spec.scaleTargetRef.name,WERT:.spec.triggers[0].metadata.valueLocation'
   ```

**Zuerst die Version prüfen:** `oc get csv -n openshift-keda` zeigt sie. Die Vorgabe `PAUSE_SCALE_IN=true` wirkt erst ab KEDA 2.18.0. Ältere
Versionen kennen die Angabe nicht und beenden einen Worker auch mit der Vorgabe, sobald KIKokon für ihn 5 Minuten lang 0 meldet.

Ab KEDA 2.18.0 **startet der Cluster Worker mit der Vorgabe nur und beendet keinen**. Der Grund ist ein Fehler in KEDA 2.20.0 bis 2.21.0, also auch in der
Version, auf der der aktuelle Custom Metrics Autoscaler 2.20.2 beruht: Ist KIKokon länger als 5 Minuten nicht erreichbar, kann KEDA eine
gescheiterte Abfrage als 0 werten und einen arbeitenden Worker beenden.

- **2.17.2:** Der Cluster beendet auch Worker, unabhängig von `PAUSE_SCALE_IN`. Der Fehler ist in dieser Version nicht enthalten.
- **2.18.0 bis 2.19.0** oder eine Version, in der der Fehler nachweislich behoben ist: beim Befehl aus Schritt 5
  `-p PAUSE_SCALE_IN=false` ergänzen. Danach beendet der Cluster auch Worker.
- **2.20.0 bis 2.21.0:** bei der Vorgabe bleiben. Einen Worker, für den die Einstellungsseite 0 zeigt, bei Bedarf von Hand mit
  `oc scale statefulset/kikokon-worker-1 --replicas=0` beenden. Wird er wieder gebraucht, startet ihn der Cluster.

**Vor Updates des Autoscalers:** Beendet der Cluster Worker, die Freigabe von Updates auf „Manual“ stellen (`installPlanApproval: Manual` in
der Subscription). Sonst kann ein automatisches Update auf 2.20.0 bis 2.21.0 den Fehler unbemerkt mitbringen. Vor einem solchen Update die
Objekte wieder mit `PAUSE_SCALE_IN=true` anwenden.

**Netzregeln:** Nur die Vorlagen für den Anmelde-Proxy und die Portal-Brücke beschränken den Zugang zum Backend. Gilt im Namespace schon eine NetworkPolicy für eingehende
Verbindungen zum Backend, zusätzlich diese anwenden. Gibt es keine, sie weglassen: Sie würde sonst alle anderen Zugriffe sperren, auch den
des Frontends.

```yaml
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: kikokon-backend-keda
spec:
  podSelector:
    matchLabels:
      app.kubernetes.io/name: kikokon
      app.kubernetes.io/component: backend
  policyTypes:
    - Ingress
  ingress:
    - from:
        - namespaceSelector:
            matchLabels:
              kubernetes.io/metadata.name: openshift-keda
      ports:
        - port: 8000
          protocol: TCP
```

**Wartezeiten**

- **Worker starten:** Der Cluster fragt alle 30 Sekunden. Dazu kommt der Start des Pods. Wartende Läufe beginnen, sobald der Worker antwortet.
- **Worker ausschalten**, nur mit `PAUSE_SCALE_IN=false`: KIKokon leert den Worker und prüft ihn frühestens nach einer Minute
  erneut. Erst dann meldet es 0. Der Cluster wartet ab der letzten 1 noch 5 Minuten. Bis zum Ende des Pods vergehen also mindestens 6 Minuten. Kommt vorher wieder eine 1, bleibt er an.
- **Beenden:** Ein geleerter Worker endet sofort. Läuft wider Erwarten noch ein Job, gilt die Frist aus
  [Beenden, Speicher und Rechte](#beenden-speicher-und-rechte) (`TERMINATION_GRACE_SEC`). Ein neuer Pod startet erst, wenn der alte weg ist.
- **Datenträger:** Er bleibt beim Ausschalten erhalten, und der Worker findet nach dem Start alles wieder vor.

**Grenzen**

- Mindest- und Höchstzahl gelten in KIKokon für alle Worker zusammen. `minReplicaCount` 0 und `maxReplicaCount` 1 im Cluster heißen nur, dass
  dieser eine Worker aus oder an sein darf. Beide Werte nicht ändern.
- Die Höchstzahl in KIKokon ist höchstens die Zahl der eingetragenen Worker. Für mehr zuerst einen
  [weiteren Worker ergänzen](#weiteren-worker-ergänzen) und auch für ihn ein Objekt anlegen.
- Ein Worker ohne Objekt läuft im Cluster dauerhaft weiter, auch wenn KIKokon für ihn 0 meldet. Er bekommt dann nur keine Arbeit.
- Die Quota des Namespace muss für alle Worker reichen, nicht nur für die Höchstzahl. Worker, die noch etwas halten, bleiben auch darüber an.
- Wird ein Worker in KIKokon gelöscht und neu eingetragen, bekommt er eine neue Nummer. Sein Objekt mit der neuen `WORKER_ID` erneut anwenden.
- `oc apply` mit `worker-statefulset.yaml` startet einen ausgeschalteten Worker. Mit `PAUSE_SCALE_IN=false` schaltet der
  Cluster ihn wieder aus, wenn er nicht gebraucht wird.

**Ist KIKokon nicht erreichbar**, ändert der Cluster nichts: Laufende Worker bleiben an, ausgeschaltete aus. Das gilt bei HTTP 401, 503, einer
Zeitüberschreitung, einem fehlenden Secret und einer unbekannten `WORKER_ID`. Dafür sorgen zwei Regeln in der Vorlage: `PAUSE_SCALE_IN`
verhindert ab KEDA 2.18.0 das Beenden ganz, und es gibt absichtlich kein `fallback`. Keines ergänzen: Mit `replicas: 0` würde KEDA
laufende Worker beenden, mit `replicas: 1` bis Version 2.16 alle ausgeschalteten starten.

**Skalieren ausschalten**

1. In KIKokon *Automatisches Skalieren* ausschalten. Die Adresse antwortet dann mit 503. Danach gleich Schritt 2 ausführen.
2. Die Objekte löschen. Die Zahl der Pods bleibt dabei, wie sie ist:

   ```bash
   oc delete scaledobject -l app.kubernetes.io/name=kikokon,app.kubernetes.io/component=worker
   ```

3. Ausgeschaltete Worker wieder starten. KEDA holt das nicht nach:

   ```bash
   oc scale statefulset -l app.kubernetes.io/name=kikokon,app.kubernetes.io/component=worker --replicas=1
   ```

**Fehlersuche**

`oc describe scaledobject kikokon-worker-1` und `oc logs -n openshift-keda deployment/keda-operator` nennen den Grund.

| Anzeige | Ursache |
| :--- | :--- |
| `api returned 400` | `kikokon-backend.<namespace>.svc` fehlt in `DJANGO_ALLOWED_HOSTS` |
| `api returned 401` | Token im Secret und im Backend verschieden. Das Backend liest das Secret nur beim Start |
| `api returned 503` | Skalieren in KIKokon aus, oder KIKokon kann den Wert nicht sicher bestimmen. Den Grund nennt die Einstellungsseite |
| `valueLocation must point to…` | In KIKokon gibt es keinen Worker mit dieser `WORKER_ID` |
| Zeitüberschreitung | NetworkPolicy, Namespace in der Adresse oder ausgelastetes Backend. KEDA wartet 3 Sekunden |
| `no matches for kind "ScaledObject"` | Der Custom Metrics Autoscaler ist nicht installiert |
| Worker bleibt an, obwohl die Einstellungsseite 0 zeigt | `PAUSE_SCALE_IN` steht noch auf `true` (Vorgabe), oder die Wartezeit läuft |
| Worker bleibt an, und die Einstellungsseite zeigt 1 | Die Worker-Verwaltung in KIKokon nennt, was ihn hält |

**Geprüfte Versionen** (Stand Dezember 2026, nur Dokumentation und Quelltext gelesen)

- Custom Metrics Autoscaler 2.20.2 für OpenShift 4.12 bis 4.22
  ([Versionshinweise](https://docs.okd.io/latest/nodes/cma/nodes-cma-rn/nodes-cma-autoscaling-custom-rn.html)). Als unterstützte Auslöser
  nennt die [Dokumentation](https://docs.okd.io/latest/nodes/cma/nodes-cma-autoscaling-custom-trigger.html) Prometheus, CPU, Arbeitsspeicher,
  Kafka und Cron. [StatefulSet, Grenzen und Wartezeit](https://docs.okd.io/latest/nodes/cma/nodes-cma-autoscaling-custom-adding.html) sind
  beschrieben, `initialCooldownPeriod` nicht.
- KEDA 2.20: [Felder des ScaledObject](https://keda.sh/docs/2.20/reference/scaledobject-spec/) und
  [Auslöser `metrics-api`](https://keda.sh/docs/2.20/scalers/metrics-api/) mit `valueLocation`, `authMode: bearer` und `activationTargetValue`.
- Das Verhalten bei Fehlern steht nicht in der Dokumentation, sondern im
  [Quelltext von KEDA 2.20.0](https://github.com/kedacore/keda/blob/v2.20.0/pkg/scaling/executor/scale_scaledobjects.go): Ohne `fallback`
  setzt es bei einem Fehler nur den Zustand `TriggerError`. In 2.14.1, 2.16.1, 2.17.2, 2.18.1 und 2.19.0 ist es ebenso.
- Der Fehler ab 2.20.0 steht in
  [`scale_handler.go`](https://github.com/kedacore/keda/blob/v2.20.2/pkg/scaling/scale_handler.go): Schließt eine zweite Abfrage den
  Zwischenspeicher (`ErrCacheClosed`), gilt der Worker als nicht gebraucht und ohne Fehler. Ist die Wartezeit seit der letzten 1 vorbei, folgt
  die 0. In 2.20.1, 2.20.2 und 2.21.0 ist es ebenso, im Entwicklungsstand von KEDA vom Dezember 2026 behoben.
  `paused-scale-in` prüft KEDA vor diesem Schritt.

**Offen für die Abnahme** auf einem echten Cluster:

- ob die Red-Hat-Ausgabe `metrics-api`, `initialCooldownPeriod` und `paused-scale-in` enthält und ob der Fehler dort behoben ist
- Ausfall von mehr als 5 Minuten mit 503, 401 und Zeitüberschreitung sowie Neustart des Backends, je mit laufendem und mit ausgeschaltetem Worker
- gemessene Zeiten bis zum Start und bis zum Ende eines Workers
- Wirkung der NetworkPolicy für `openshift-keda`

### Was die NetworkPolicy leistet
Nur Pods mit den Labels des Backends aus demselben Namespace erreichen den Worker. Er selbst erreicht nur DNS, den Git-Server und das
Modell-Gateway. Das gilt auch für alles, was ein Job startet. Ihre Grenzen:

- **Keine Hostnamen.** Sie kennt nur IP-Adressen, Ports und Labels. Ändert sich eine Adresse, scheitern Verbindungen, bis die Regel
  angepasst ist. Teilen sich mehrere Dienste eine Adresse, sind alle auf dem freigegebenen Port erreichbar.
- **Keine Verschlüsselung.** Token und Aufträge gehen zwischen Backend und Worker im Klartext durch das Netz des Clusters.
- **Kein Schutz vor Berechtigten.** Wer im Namespace Pods anlegen darf, kann ihnen die Labels des Backends geben.
- **Regeln addieren sich.** Erlaubt eine andere NetworkPolicy im Namespace mehr, gilt das auch für den Worker.
- **Paketquellen sind gesperrt.** Für `pip` oder `npm` in Prüfläufen eine Regel für den eigenen Paketspiegel ergänzen.

### Nicht auf einem echten Cluster geprüft
Die Tests lesen die Vorlagen nur als YAML und gleichen sie mit dem Quelltext des Workers ab. Offen sind:

- Annahme der Vorlagen durch `oc process` und die Cluster-API
- Zugriff auf Git-Server oder Gateway über eine Route desselben Clusters und welche Adressen die NetworkPolicy dafür braucht
- Wirkung der NetworkPolicy, auch Labels und Ports des DNS von OpenShift und die Zustandsprüfungen durch das kubelet
- Rechte auf dem neuen Datenträger mit der vergebenen Benutzer-ID und Start mit schreibgeschütztem Wurzelverzeichnis
- Verhalten beim Neustart und beim Leeren eines Knotens mit laufenden Jobs
- Bedarf an Arbeitsspeicher und Rechenzeit bei echten KI-Läufen

## 5. Absicherung und Schlüsselrotation
Alle Pflichtwerte beim Start (Pflichtanmeldung, keine Rollen aus Headern, sichere Cookies,
Auto-Merge und WoL aus, CLI-Worker nur mit eigenem Schalter) sowie die dateibasierte Schlüsselverwaltung
(`KIKOKON_SECRETS_KEY_FILE`) inkl. unterbrechungsfreier Schlüsselrotation (`rotate_secrets_key`)
sind in [Betrieb in Organisationen](../docs/installation/organisation.md) beschrieben.
