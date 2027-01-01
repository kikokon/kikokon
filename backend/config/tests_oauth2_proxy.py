"""TW-795: Vorlagen für oauth2-proxy passen zusammen und zu KIKokon. Das Verhalten prüft docker/oauth2-proxy-probe.sh."""
import re
from pathlib import Path

import yaml
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase, TestCase, override_settings

REPO_ROOT = Path(__file__).resolve().parents[2]
CONFIG, COMPOSE, OPENSHIFT = "docker/oauth2-proxy.yaml", "docker/docker-compose.oauth2-proxy.yml", "openshift/oauth2-proxy.example.yaml"
BACKEND = {"app.kubernetes.io/name": "kikokon", "app.kubernetes.io/component": "backend"}
FRONTEND = {"app.kubernetes.io/name": "kikokon", "app.kubernetes.io/component": "frontend"}
# Jede Ausnahme steht hier bewusst einzeln. Webhooks verlangen im Backend X-Webhook-Secret, health enthält nur Angaben zur Installation.
OPEN = {
    ("GET", "/api/v1/health"),
    ("POST", "/api/v1/cicd/forgejo-webhook"), ("POST", "/api/v1/cicd/job-failure"), ("POST", "/api/v1/cicd/webhook"),
    ("POST", "/api/v1/compliance/security-alerts/ci-audit"), ("POST", "/api/v1/compliance/security-alerts/resolve-missing"),
    ("POST", "/api/v1/projects/sbom-metrics"), ("POST", "/api/v1/projects/sbom-upload"),
    ("POST", "/api/v1/servicedesk/webhook/{adapter_id}"),
}


def _text(name: str) -> str:
    return (REPO_ROOT / name).read_text(encoding="utf-8")


def _openshift(kind: str, name: str = "") -> dict:
    (document,) = [doc for doc in yaml.safe_load_all(_text(OPENSHIFT)) if doc and doc["kind"] == kind and name in doc["metadata"]["name"]]
    return document


def _example(schema: dict, components: dict):
    """Kleinste gültige Nutzdaten zu einem Schema, damit die Prüfung des Nachweises erreicht wird."""
    if "$ref" in schema:
        schema = components[schema["$ref"].rsplit("/", 1)[1]]
    if "enum" in schema:
        return schema["enum"][0]
    if "0-9a-fA-F]{40}" in schema.get("pattern", ""):
        return "a" * 40
    if "/" in schema.get("pattern", ""):
        return "example/repo"
    kind = schema.get("type", "object")
    if kind == "object":
        return {key: _example(schema["properties"][key], components) for key in schema.get("required", [])}
    return {"string": "x" * schema.get("minLength", 1), "integer": schema.get("minimum", 1), "number": 1, "boolean": True, "array": []}[kind]


@override_settings(WEBHOOK_SECRET="test-webhook-geheimnis-0123456789", WEBHOOK_SECRET_OPTIONAL=False)
class OpenPathProofTests(TestCase):
    def test_every_open_path_demands_its_own_proof(self):
        from config.api import api

        described = api.get_openapi_schema()
        components = described["components"]["schemas"]
        forged = {"X-Forwarded-User": "chefin", "X-Forwarded-Role": "ADMIN", "X-Forwarded-Groups": "tw-admins", "X-Webhook-Secret": "falsch"}
        for method, path in sorted(OPEN - {("GET", "/api/v1/health")}):
            body = described["paths"][path][method.lower()].get("requestBody", {}).get("content", {})
            url = re.sub(r"\{[^}]+\}", "beispiel", path)
            for headers in (forged, {key: value for key, value in forged.items() if key != "X-Webhook-Secret"}):
                with self.subTest(path=path, secret=headers.get("X-Webhook-Secret")):
                    if "multipart/form-data" in body:
                        response = self.client.post(url, {"file": SimpleUploadedFile("sbom.json", b"{}")}, headers=headers)
                    else:
                        data = _example(body["application/json"]["schema"], components) if body else {}
                        response = self.client.post(url, data, content_type="application/json", headers=headers)
                    self.assertEqual(response.status_code, 401, response.content[:200])


def _go_regex(pattern: str) -> re.Pattern:
    r"""oauth2-proxy rechnet mit den Regeln von Go. Dort gilt alles zwischen \Q und \E wörtlich, Python kennt das nicht."""
    return re.compile(re.sub(r"\\Q(.*?)\\E", lambda match: re.escape(match[1]), pattern))


class LoginProxyTemplateTests(SimpleTestCase):
    def setUp(self):
        self.config = yaml.safe_load(_text(CONFIG))
        self.compose = yaml.safe_load(_text(COMPOSE))
        self.service = self.compose["services"]["login-proxy"]
        self.data = _openshift("ConfigMap")["data"]
        self.pod = _openshift("Deployment")["spec"]["template"]
        (self.container,) = self.pod["spec"]["containers"]
        self.data |= {entry["name"]: entry["value"] for entry in self.container["env"] if "value" in entry}

    def with_path(self, base: str) -> tuple[dict, dict]:
        """Werte aus Compose und OpenShift, wie sie mit diesem KIKOKON_BASE_PATH im Container ankommen."""
        compose = {
            key: value.replace("${KIKOKON_BASE_PATH:-}", base).replace("${KIKOKON_BASE_PATH:+_pfad}", "_pfad" if base else "").replace("$$", "$")
            for key, value in self.service["environment"].items()
        }
        return compose, {key: value.replace("$(KIKOKON_BASE_PATH)", base).replace("$$", "$") for key, value in self.data.items()}

    def test_everything_of_the_proxy_moves_below_the_path(self):
        base = "/org.example.kikokon-t"
        for values, below in zip(self.with_path(""), self.with_path(base)):
            # Ohne Pfad gelten die Vorgaben von oauth2-proxy, also wie vor TW-847
            self.assertEqual((values["OAUTH2_PROXY_PROXY_PREFIX"], values["OAUTH2_PROXY_COOKIE_PATH"]), ("/oauth2", "/"))
            self.assertEqual(_go_regex(values["OAUTH2_PROXY_API_ROUTES"]).pattern, "^/api/")
            self.assertEqual((below["OAUTH2_PROXY_PROXY_PREFIX"], below["OAUTH2_PROXY_COOKIE_PATH"]), (f"{base}/oauth2", f"{base}/"))
            self.assertEqual(below["OAUTH2_PROXY_API_ROUTES"], rf"^\Q{base}\E/api/")
            self.assertEqual(
                below["OAUTH2_PROXY_SKIP_AUTH_ROUTES"], values["OAUTH2_PROXY_SKIP_AUTH_ROUTES"].replace(r"=^\Q\E/api/", rf"=^\Q{base}\E/api/"),
            )
            # Eine Cookie-Domain würde die Anmeldung an andere Rechnernamen senden
            self.assertFalse([key for key in values if "COOKIE_DOMAIN" in key])
        self.assertTrue(self.service["environment"]["OAUTH2_PROXY_REDIRECT_URL"].endswith("}${KIKOKON_BASE_PATH:-}/oauth2/callback"))

    def test_path_is_taken_literally(self):
        """TW-863: Ein Punkt im Pfad ist kein beliebiges Zeichen, sonst gälten die Ausnahmen auch für fremde Pfade."""
        base = "/org.example.kikokon-t"
        for values in self.with_path(base):
            rules = [rule.split("=", 1)[1] for rule in values["OAUTH2_PROXY_SKIP_AUTH_ROUTES"].split(",")]
            self.assertEqual(len(rules), 5)
            for pattern in (*rules, values["OAUTH2_PROXY_API_ROUTES"]):
                rule = _go_regex(pattern)
                example = "/api/v1/" + next(path for path in (
                    "health", "cicd/webhook", "compliance/security-alerts/ci-audit", "projects/sbom-upload", "servicedesk/webhook/beispiel",
                ) if rule.search(f"{base}/api/v1/{path}"))
                for other in (base.replace(".", "X"), base.replace(".", "/"), "", f"/x{base}"):
                    self.assertIsNone(rule.search(other + example), (pattern, other))

    def test_session_of_the_root_never_counts_below_the_path(self):
        """TW-863: Der Browser sendet das Cookie der Wurzel auch an den Unterpfad. Nur ein eigener Name trennt die Sitzungen sicher."""
        root, below = (compose["OAUTH2_PROXY_COOKIE_NAME"] for compose, _ in (self.with_path(""), self.with_path("/org.example.kikokon-t")))
        # Ohne Pfad der Name, den oauth2-proxy von sich aus nimmt: Niemand muss sich neu anmelden
        self.assertEqual((root, below), ("_oauth2_proxy", "_oauth2_proxy_pfad"))
        # Kubernetes kann den Namen nicht vom Pfad abhängig machen. Er steht deshalb bei den eigenen Werten.
        own = _text(OPENSHIFT).split("# Ab hier nichts ändern")[0]
        self.assertIn(f'  OAUTH2_PROXY_COOKIE_NAME: "{root}"\n', own)
        self.assertIn(f"`{below}`", own)
        self.assertIn(f"`{below}`", _text("docs/installation/organisation.md"))

    def test_openshift_reads_the_path_from_the_shared_config(self):
        first = self.container["env"][0]
        # Kubernetes setzt $(…) nur aus Werten ein, die weiter oben stehen. Fehlt der Wert, soll der Pod nicht starten.
        self.assertEqual(first, {
            "name": "KIKOKON_BASE_PATH", "valueFrom": {"configMapKeyRef": {"name": "kikokon-config", "key": "KIKOKON_BASE_PATH"}},
        })
        self.assertNotIn("$(", yaml.safe_dump(_openshift("ConfigMap")))
        # Wer die Vorlage anwendet, muss davon vorher lesen
        guide = _text("docs/installation/organisation.md")
        for text in (_text(OPENSHIFT).split("apiVersion:")[0], _text("openshift/README.md"), guide[guide.index("### Mit oauth2-proxy"):]):
            for name in ("KIKOKON_BASE_PATH", "kikokon-config", "OAUTH2_PROXY_API_ROUTES", "OAUTH2_PROXY_SKIP_AUTH_ROUTES"):
                self.assertIn(name, text)

    def test_version_is_fixed_and_the_same_everywhere(self):
        self.assertRegex(self.service["image"], r":v\d+\.\d+\.\d+@sha256:[0-9a-f]{64}$")
        self.assertEqual(self.service["image"], self.container["image"])
        self.assertIn(self.service["image"].split(":")[1].split("@")[0], _text(CONFIG))

    def test_forged_identity_is_always_dropped(self):
        headers = {entry["name"]: entry for entry in self.config["injectRequestHeaders"]}
        identity = set(re.findall(r'proxy_set_header (X-Forwarded-(?!For|Proto|Host)\S+|X-KIKokon-\S+) "";', _text("docker/nginx.conf")))
        self.assertIn("X-Forwarded-Participant", identity)
        self.assertLessEqual(identity | {"X-KIKokon-Login-Proxy"}, set(headers))
        for name, entry in headers.items():
            self.assertNotIn("preserveRequestValue", entry, name)
        portal = set(re.findall(r'"(X-PVP-[A-Z-]+)"', _text("backend/config/portal_headers.py")))
        self.assertIn("X-PVP-ROLES", portal)
        for name in {"X-Forwarded-Role", "X-KIKokon-Login-Proxy", "X-KIKokon-User", "X-KIKokon-Role"} | portal:
            self.assertEqual(headers[name]["values"], [], name)

    def test_login_is_checked_strictly(self):
        (provider,) = self.config["providers"]
        self.assertIs(provider["oidcConfig"]["insecureSkipNonce"], False)
        self.assertIs(provider["skipClaimsFromProfileURL"], True)
        self.assertEqual(provider["code_challenge_method"], "S256")
        for unsafe in ("insecureSkipIssuerVerification", "skipDiscovery", "extraAudiences"):
            self.assertNotIn(unsafe, provider["oidcConfig"])

    def test_every_injected_claim_is_read_from_the_token(self):
        (provider,) = self.config["providers"]
        builtin = {"email", "groups"}
        for entry in self.config["injectRequestHeaders"]:
            for value in entry["values"]:
                claim = value.get("claimSource", {}).get("claim")
                if claim and claim not in builtin:
                    self.assertIn(claim, provider["additionalClaims"], entry["name"])

    def test_both_templates_use_the_same_settings(self):
        for base in ("", "/org.example.kikokon-t"):
            compose, openshift = self.with_path(base)
            fixed = {
                key: value for key, value in compose.items()
                if key.startswith("OAUTH2_PROXY_") and not key.endswith(("_FILE", "_REDIRECT_URL", "_WHITELIST_DOMAINS", "_COOKIE_NAME"))
            }
            self.assertEqual({key: openshift.get(key) for key in fixed}, fixed)
        self.assertEqual(self.data["OAUTH2_PROXY_COOKIE_SECURE"], "true")
        self.assertNotEqual(self.data["OAUTH2_PROXY_COOKIE_REFRESH"], "0")

    def test_every_variable_of_the_config_can_be_set_and_is_explained(self):
        guide, example = _text("docs/installation/organisation.md"), _text("deploy/compose.env.example")
        for name in set(re.findall(r"\$\{(KIKOKON_LOGIN_[A-Z_]+)", _text(CONFIG))):
            self.assertIn(name, self.service["environment"])
        for name in set(re.findall(r"\$\{(KIKOKON_LOGIN_[A-Z_]+)", _text(COMPOSE))):
            self.assertIn(f"\n{name}=", example)
            self.assertIn(f"`{name}`", guide)

    def test_files_are_mounted_where_the_proxy_reads_them(self):
        mounts = {mount["mountPath"] for mount in self.container["volumeMounts"]}
        for name, path in self.data.items():
            if name.endswith("_FILE"):
                self.assertIn(path.rsplit("/", 1)[0], mounts, name)
        for name, path in self.service["environment"].items():
            if name.endswith("_FILE"):
                self.assertIn(path.rsplit("/", 1)[1], self.service["secrets"], name)
        self.assertTrue(self.container["securityContext"]["readOnlyRootFilesystem"])

    def test_open_paths_exist_and_are_exactly_the_agreed_ones(self):
        from config.api import api

        routes = {
            (method, f"/api/v1{prefix.rstrip('/')}/{path.lstrip('/')}".rstrip("/"))
            for prefix, router in api._routers for path, view in router.path_operations.items()
            for operation in view.operations for method in operation.methods
        }
        self.assertLessEqual(OPEN, routes)
        rules = [rule.split("=", 1) for rule in self.with_path("")[1]["OAUTH2_PROXY_SKIP_AUTH_ROUTES"].split(",")]
        for method, pattern in rules:
            self.assertTrue(_go_regex(pattern).pattern.startswith("^/api/v1/") and pattern.endswith("$"), pattern)
        opened = {
            (method, path) for method, path in routes for wanted, pattern in rules
            if wanted == method and _go_regex(pattern).search(re.sub(r"\{[^}]+\}", "beispiel", path))
        }
        self.assertEqual(opened, OPEN)

    def test_openshift_network_rules(self):
        proxy = self.pod["metadata"]["labels"]
        self.assertEqual(_openshift("Service")["spec"]["selector"], proxy)
        self.assertEqual(_openshift("Route")["spec"]["to"]["name"], _openshift("Service")["metadata"]["name"])
        watcher = {"app": "kikokon-waechter"}
        for name, target, allowed in (("frontend", FRONTEND, [proxy, watcher]), ("backend", BACKEND, [FRONTEND, watcher])):
            policy = _openshift("NetworkPolicy", f"kikokon-{name}")["spec"]
            (deployment,) = [
                doc for doc in yaml.safe_load_all(_text(f"openshift/{name}-deployment.yaml")) if doc and doc["kind"] == "Deployment"
            ]
            (container,) = deployment["spec"]["template"]["spec"]["containers"]
            self.assertEqual(deployment["spec"]["template"]["metadata"]["labels"], target)
            self.assertEqual(policy["podSelector"]["matchLabels"], target)
            self.assertEqual(policy["policyTypes"], ["Ingress"])
            (rule,) = policy["ingress"]
            self.assertEqual([peer["podSelector"]["matchLabels"] for peer in rule["from"]], allowed)
            self.assertEqual([port["port"] for port in rule["ports"]], [container["ports"][0]["containerPort"]])

    def test_nothing_changes_without_the_template(self):
        for name in ("docker/docker-compose.yml", "docker/docker-compose.login-proxy.yml", "openshift/frontend-deployment.yaml"):
            self.assertNotIn("oauth2", _text(name).lower())
