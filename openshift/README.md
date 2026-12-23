# KIKokon Enterprise (OpenShift & LiteLLM Gateway)

Dieser Branch (`enterprise-openshift`) enthält die unternehmensweite Konfiguration für **Red Hat OpenShift (OCP)** und das zentrale **LiteLLM Gateway**.

## 1. Architektur-Prinzip: Zero Code-Drift
- Sämtliche Fachfeatures (Kanban, Lastenheft-Analyse F-20, Collaboration-Stream, Stage-Gates) sind identisch mit `main`.
- Die KI-Kommunikation wird über `AI_PROVIDER=litellm` abstrahiert.

```
+-------------------------------------------------------------------------------+
|                      KIKokon Enterprise (OpenShift)                      |
|                                                                               |
|   Frontend Pods (React / Nginx Non-Root)                                      |
|        │                                                                      |
|        ▼                                                                      |
|   Backend Pods (Django REST, Security Context non-root)                       |
|        │                                                                      |
|        ▼ (Standard OpenAI /v1/chat/completions)                               |
|   LiteLLM Enterprise Gateway (Zentral)                                        |
|   - Virtual Token Tracking pro User / Budget                                  |
|   - PII-Filterung & Compliance Guardrails                                     |
|   - Fallback & Rate Limiting                                                  |
+--------┼───────────────────────────────┼───────────────────────────────┼-------+
         │                               │                               │
         ▼                               ▼                               ▼
  Amazon Bedrock                   Azure OpenAI                    Lokale Modelle
  (Claude 3.5 Sonnet)              (GPT-4o)                        (vLLM / Ollama)
```

## 2. OpenShift Deployment
Die Manifeste im Verzeichnis `openshift/` sind **allgemeine Vorlagen** (TW-430): Sie enthalten keine
Secrets, Hostnamen, Registry- oder Kontonamen, sondern nur Platzhalter (`<...>`, `example.org`) und
die Image-Variablen `${KIKOKON_IMAGE_REGISTRY}` und `${KIKOKON_IMAGE_TAG}`.

| Datei | Inhalt |
| :--- | :--- |
| `openshift/config-secrets.example.yaml` | Vorlage für ConfigMap `kikokon-config` und Secrets `kikokon-secrets` / `kikokon-box-key` |
| `openshift/backend-deployment.yaml` | PVC, Deployment und Service des Backends (Image über Variable) |

> **TW-491 (Umbenennung):** Deployments, Services, Route, ConfigMap und Secrets heißen jetzt `kikokon-*`,
> die Images `kikokon-backend`/`kikokon-frontend`. Das Daten-PVC behält seinen Namen
> `threadweaver-data-pvc`. Bestehende Installationen legen vor dem `oc apply` ConfigMap und Secrets
> unter den neuen Namen an (gleiche Werte) und entfernen die alten Objekte erst nach erfolgreichem
> Start; Ablauf und Rückweg in `docs/TW-491_TECHNISCHE_BEZEICHNER.md`. Variablen `THREADWEAVER_*`
> werden bis zur Entfernung (frühestens 2027-03-31) als Rückfall gelesen.
| `openshift/frontend-deployment.yaml` | Deployment, Service und Route des Frontends (Image über Variable) |

### 2.1 Eigene Werte: wo das Land bzw. die Organisation sie hält
Eigene Werte gehören **nie** in dieses Repository, sondern in ein eigenes, zugriffsgeschütztes
Betriebs-Repository bzw. den eigenen Secret-Speicher:

1. **ConfigMap & Secrets:** `openshift/config-secrets.example.yaml` in das eigene Betriebs-Repository
   kopieren (z. B. `kikokon-betrieb/openshift/config-secrets.yaml`) und dort Hostnamen
   (`kikokon.example.org`), LiteLLM-Adresse, Modellnamen und Pod-Netz (`<pod-netz-cidr>`)
   eintragen. Die geheimen Werte (`DJANGO_SECRET_KEY`, `KIKOKON_API_TOKEN`, `LITELLM_API_KEY`,
   `WEBHOOK_SECRET`, `secrets.key`) nicht im Klartext ablegen, sondern über den eigenen Vault,
   Sealed Secrets oder External Secrets erzeugen. Eine versehentlich im Repo-Ordner abgelegte Kopie
   `openshift/config-secrets.yaml` ist per `.gitignore` gesperrt.
2. **Images:** Die eigene Registry samt Namespace und das Tag werden beim Ausrollen als Variablen
   übergeben (z. B. in der eigenen CI/CD-Pipeline oder einer privaten `.env`-Datei):
   - `KIKOKON_IMAGE_REGISTRY` – z. B. `registry.example.org/example-org`
   - `KIKOKON_IMAGE_TAG` – z. B. `latest` oder ein Release-Tag
3. **Fachliche Konfiguration** (Profil, erlaubte Hosts, Forgejo, Registry): private YAML nach Vorlage
   [`deploy/config.example.yaml`](../deploy/config.example.yaml), eingebunden über
   `KIKOKON_CONFIG_FILE` (Vorrang: Umgebung > Datei > Profil > neutraler Standard).

### 2.2 Ausrollen
```bash
# 1. Namespace wählen (Name frei wählbar)
oc project <namespace>

# 2. Eigene ConfigMap & Secrets aus dem Betriebs-Repository anwenden
oc apply -f /pfad/zum/betriebs-repo/openshift/config-secrets.yaml

# 3. Backend & Frontend mit eigener Registry und eigenem Tag deployen
export KIKOKON_IMAGE_REGISTRY=registry.example.org/example-org
export KIKOKON_IMAGE_TAG=latest
for f in openshift/backend-deployment.yaml openshift/frontend-deployment.yaml; do
  envsubst '${KIKOKON_IMAGE_REGISTRY} ${KIKOKON_IMAGE_TAG}' < "$f" | oc apply -f -
done

# 4. Route abfragen
oc get routes
```

`envsubst` (Paket `gettext`) ersetzt nur die beiden genannten Variablen. Fehlen sie, entsteht ein
ungültiger Image-Name: Die Pods starten dann mit `InvalidImageName` nicht, statt still ein fremdes
Image zu ziehen.

## 3. Absicherung & Schlüsselrotation (Profil `organisation`)
Alle Pflichtwerte beim Start (Pflichtanmeldung, keine Rollen aus Headern, sichere Cookies/HSTS,
deaktivierter Auto-Merge/CLI-Worker/WoL) sowie die dateibasierte Schlüsselverwaltung
(`KIKOKON_SECRETS_KEY_FILE`) inkl. unterbrechungsfreier Schlüsselrotation (`rotate_secrets_key`)
sind in [docs/ORGANISATION_BETRIEB.md](../docs/ORGANISATION_BETRIEB.md) beschrieben.

## 4. Collaboration im Stream
In Diskussionen und Task-Kommentaren können Modelle flexibel adressiert werden:
- `@bedrock`: Routet über LiteLLM an Bedrock Claude 3.5 Sonnet
- `@azure`: Routet über LiteLLM an Azure OpenAI (z. B. GPT-4o)
- `@litellm` oder `@ai`: Nutzt das konfigurierte Standard-Modell mit aktiven Firmen-Guardrails
