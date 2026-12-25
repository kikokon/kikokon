# SBOM & Supply-Chain Integration (Homelab vs. Firmen-Fork mit JFrog Xray)

KIKokon speichert SBOM- und Schwachstellen-Kennzahlen anbieterneutral am Projekt und zeigt sie direkt auf den Projektkarten an.

## 1. Endpunkte

- **CI-Webhook (`auth=None`, geschützt via `X-Webhook-Secret`):**
  `POST /api/v1/projects/sbom-metrics`
- **Direkter Projekt-Endpunkt:**
  `POST /api/v1/projects/{project_id}/sbom-metrics`

### Beispiel-Payload

```json
{
  "project_id": "00000000-0000-0000-0000-000000000001",
  "git_url": "https://git.example.internal/team/service.git",
  "scanner": "jfrog-xray",
  "sbom_format": "CycloneDX 1.5",
  "components_total": 184,
  "vuln_critical": 0,
  "vuln_high": 1,
  "vuln_medium": 4,
  "vuln_low": 9,
  "license_issues": 1,
  "report_url": "https://jfrog.example.internal/ui/scans/12345",
  "commit_sha": "14787f1"
}
```

> Wird weder `project_id` noch eine bekannte `git_url` übergeben, ordnet KIKokon die Metriken automatisch dem Systemprojekt (`is_self=True`) zu.

### Komponentenliste (TW-470)

Statt nur Kennzahlen kann die CI die Komponenten selbst melden. KIKokon speichert je Projekt bzw. je
Anwendung den letzten Stand mit Commit und **berechnet daraus** Komponentenzahl und CVE-Zahlen
(getrennt gemeldete Zahlen werden dann überschrieben). Auf Projekt- und Anwendungsseite öffnet ein Klick
auf „n Komponenten“ die Liste mit Suche, Lizenz-/Schweregrad-Filter und Download der SBOM-Datei.

- **Liste im Kennzahlen-Aufruf:** Feld `components` in `POST /api/v1/projects/sbom-metrics`:

  ```json
  {
    "application_id": "…optional, sonst project_id/git_url…",
    "scanner": "cyclonedx+audit",
    "commit_sha": "14787f1",
    "components": [
      {"name": "lodash", "version": "4.17.20", "type": "library", "license": "MIT",
       "purl": "pkg:npm/lodash@4.17.20", "license_issue": false,
       "vulnerabilities": [{"id": "CVE-2026-1234", "severity": "HIGH"}]}
    ]
  }
  ```

  `license_issue` ist die Bewertung gegen die Lizenz-Positivliste der CI; fehlt sie bei allen Komponenten,
  gilt der gemeldete `license_issues`-Wert. Werden neue Zahlen **ohne** Liste gemeldet, verwirft KIKokon die alte Liste.
- **SBOM-Datei hochladen:** `POST /api/v1/projects/sbom-upload?project_id=…|application_id=…|git_url=…&commit_sha=…&scanner=…`
  mit dem CycloneDX-JSON als Rohdaten (`curl --data-binary @bom.json -H 'Content-Type: application/json'`)
  oder als multipart-Feld `file`. Komponenten, Lizenzen und `vulnerabilities[].affects` werden ausgewertet,
  die Originaldatei bleibt für den Download erhalten.
- **Schutz:** Beide Aufrufe verlangen `X-Webhook-Secret` (wie alle Webhooks) und sind in der Größe begrenzt
  (Einstellungen → `sbom_max_upload_kb`, Standard 10 MB; Antwort `413`). Der Kennzahlen-Aufruf ist zusätzlich
  durch das Django-Anfragelimit (2,5 MB) begrenzt, große SBOMs daher als Datei hochladen.
- **Lesen:** `GET /api/v1/projects/{id}/sbom/components` und `…/sbom/download`, für Anwendungen
  `GET /api/v1/projects/applications/{id}/sbom/components` bzw. `…/sbom/download`.

---

## 2. Homelab-Standard (im Hauptprojekt aktiv)

In `.forgejo/workflows/ci-cd.yml` (Job `security-audit`) werden automatisch:
1. CycloneDX-SBOMs für Frontend (`@cyclonedx/cyclonedx-npm`) und Backend (`cyclonedx-py`) erzeugt,
2. Schwachstellen über `npm audit` und `pip-audit` ausgewertet,
3. `HIGH`/`CRITICAL`-Funde als Security-Alerts an `/api/v1/compliance/security-alerts` gemeldet und
4. die aggregierten SBOM-Kennzahlen an `/api/v1/projects/sbom-metrics` übertragen.

Optional kann auf dem Runner auch **Trivy** genutzt werden:
```bash
trivy fs --format cyclonedx --output sbom.cdx.json .
trivy sbom --format json --output trivy-report.json sbom.cdx.json
```

---

## 3. Adapter-Vorlage für den Firmen-Fork (JFrog CLI / Xray)

Im Firmen-Fork bleibt das KIKokon-Datenmodell unverändert. Es wird lediglich im CI-Job die JFrog CLI (`jf audit` bzw. `jf docker scan`) aufgerufen und das JSON-Ergebnis an `/api/v1/projects/sbom-metrics` gesendet (Zugangsdaten ausschließlich über CI-Secrets konfigurieren):

```yaml
      - name: Run JFrog Xray Audit & Report SBOM Metrics to KIKokon
        env:
          JF_URL: ${{ secrets.JFROG_URL }}
          JF_ACCESS_TOKEN: ${{ secrets.JFROG_ACCESS_TOKEN }}
          KIKOKON_URL: ${{ secrets.KIKOKON_URL }}
          WEBHOOK_SECRET: ${{ secrets.WEBHOOK_SECRET }}
        run: |
          jf c add corp --url="$JF_URL" --access-token="$JF_ACCESS_TOKEN" --interactive=false
          jf audit --format=simple-json > /tmp/jf-audit.json || true

          python3 - <<'PY'
          import json, os, urllib.request

          data = json.load(open("/tmp/jf-audit.json"))
          vulns = data.get("vulnerabilities") or data.get("security_violations") or []
          lics = data.get("licenses") or []
          lic_violations = data.get("license_violations") or []

          sev_counts = {"CRITICAL": 0, "HIGH": 0, "MEDIUM": 0, "LOW": 0}
          pkgs = set()
          for v in vulns:
              sev = str(v.get("severity", "")).upper()
              if sev in sev_counts:
                  sev_counts[sev] += 1
              for comp in (v.get("components") or {}).keys():
                  pkgs.add(comp)
          for lic in lics:
              for comp in (lic.get("components") or {}).keys():
                  pkgs.add(comp)

          payload = {
              "git_url": os.environ.get("GITHUB_SERVER_URL", "") + "/" + os.environ.get("GITHUB_REPOSITORY", ""),
              "scanner": "jfrog-xray",
              "sbom_format": "CycloneDX / Xray",
              "components_total": len(pkgs),
              "vuln_critical": sev_counts["CRITICAL"],
              "vuln_high": sev_counts["HIGH"],
              "vuln_medium": sev_counts["MEDIUM"],
              "vuln_low": sev_counts["LOW"],
              "license_issues": len(lic_violations),
              "commit_sha": os.environ.get("GITHUB_SHA", ""),
          }
          req = urllib.request.Request(
              os.environ["KIKOKON_URL"].rstrip("/") + "/api/v1/projects/sbom-metrics",
              data=json.dumps(payload).encode("utf-8"),
              headers={
                  "Content-Type": "application/json",
                  "X-Webhook-Secret": os.environ.get("WEBHOOK_SECRET", ""),
              },
              method="POST",
          )
          urllib.request.urlopen(req, timeout=10)
          PY
```
