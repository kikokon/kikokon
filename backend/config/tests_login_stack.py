"""TW-798: Der Testaufbau mit Keycloak bleibt ein Testaufbau. Das Verhalten prüft tests/login/pruefen.py mit Docker."""
import importlib.util
import json
import re
from pathlib import Path

import yaml
from django.test import SimpleTestCase

from config.private_markers import private_only

REPO_ROOT = Path(__file__).resolve().parents[2]
STACK = REPO_ROOT / "tests" / "login"
WORKFLOW = ".forgejo/workflows/login-tests.yml"


class _Loader(yaml.SafeLoader):
    """Kennt zusätzlich die Compose-Marken !reset und !override."""


def _marked(loader, _suffix, node):
    if isinstance(node, yaml.MappingNode):
        return loader.construct_mapping(node, deep=True)
    if isinstance(node, yaml.SequenceNode):
        return loader.construct_sequence(node, deep=True)
    return None


_Loader.add_multi_constructor("!", _marked)


def _compose(name: str) -> dict:
    return yaml.load((STACK / name).read_text(encoding="utf-8"), Loader=_Loader)  # noqa: S506 (von SafeLoader abgeleitet)


def _runner():
    spec = importlib.util.spec_from_file_location("login_pruefen", STACK / "pruefen.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class LoginStackTests(SimpleTestCase):
    def setUp(self):
        self.stack = _compose("compose.yml")
        # Die Backends in der Ergänzung ändern nur den Eingang, alles Übrige steht in compose.yml
        self.services = {**_compose("compose.portal.yml")["services"], **self.stack["services"]}

    def inherited(self, name: str, key: str):
        service = self.services[name]
        while key not in service and "service" in service.get("extends", {}) and "file" not in service["extends"]:
            service = self.services[service["extends"]["service"]]
        return service.get(key)

    def test_starts_only_through_the_script(self):
        self.assertRegex(self.stack["name"], r"^\$\{KIKOKON_LOGIN_TEST_PROJECT:\?")

    def test_publishes_no_port_and_limits_memory(self):
        for name in self.services:
            with self.subTest(name):
                self.assertFalse(self.inherited(name, "ports"))
                self.assertFalse(self.inherited(name, "container_name"))
                self.assertRegex(str(self.inherited(name, "mem_limit")), r"^\d+[mg]$")

    def test_touches_no_foreign_volume_and_no_file_of_the_host(self):
        for group in ("volumes", "networks"):
            self.assertEqual([value for value in self.stack[group].values() if value], [])
        for name in self.services:
            for volume in self.inherited(name, "volumes") or []:
                self.assertIn(volume.split(":")[0], self.stack["volumes"], name)

    def test_marks_are_repeated_in_every_derived_service(self):
        """Compose 2.40.3 (CI) wendet !reset und !override nur auf den Dienst an, bei dem sie stehen, nicht auf dessen Erben."""
        checked = 0
        for file in ("compose.yml", "compose.portal.yml"):
            root = yaml.compose((STACK / file).read_text(encoding="utf-8"), Loader=yaml.SafeLoader)
            nodes = next(value for key, value in root.value if key.value == "services")
            marks = {name.value: {key.value for key, value in service.value if value.tag in ("!reset", "!override")}
                     for name, service in nodes.value}
            for name, service in _compose(file)["services"].items():
                parent = service.get("extends", {})
                if "file" not in parent and parent:
                    checked += 1
                    with self.subTest(name):
                        self.assertLessEqual(marks[parent["service"]], marks[name])
        self.assertEqual(checked, 9)

    def test_foreign_images_are_pinned(self):
        for name, service in self.services.items():
            image = service.get("image", "")
            if image and not image.startswith("${KIKOKON_LOGIN_TEST_"):
                self.assertRegex(image, r":[\w.]+@sha256:[0-9a-f]{64}$", name)

    def test_proxy_comes_from_the_delivered_template(self):
        """Eine eigene Version oder eigene Einstellungen würden etwas anderes prüfen als das, was ausgeliefert wird."""
        proxy = self.services["proxy-standard"]
        self.assertNotIn("image", proxy)
        self.assertTrue(proxy["extends"]["file"].endswith("docker/docker-compose.oauth2-proxy.yml"))
        self.assertEqual(set(proxy["environment"]), {"KIKOKON_LOGIN_UPSTREAM", "OAUTH2_PROXY_COOKIE_REFRESH"})

    def test_repository_contains_no_password(self):
        realm = json.loads((STACK / "realm.json").read_text(encoding="utf-8"))
        self.assertFalse([user for user in realm["users"] if "credentials" in user])
        self.assertFalse([client for client in realm["clients"] if "secret" in client])
        for service in self.services.values():
            for key, value in (service.get("environment") or {}).items():
                if re.search(r"PASSWORD|TOKEN|_KEY$|SECRET$", key):
                    self.assertRegex(value, r"^\$\{\w+:\?\}$", key)

    def test_path_is_the_same_everywhere_and_only_set_where_it_is_tested(self):
        runner = _runner()
        paths = {name: service["environment"]["KIKOKON_BASE_PATH"] for name, service in self.services.items()
                 if "KIKOKON_BASE_PATH" in (service.get("environment") or {})}
        other = "/org.example.kikokon-p"
        self.assertEqual(paths, {"frontend-pfad-eins": runner.UNTERPFAD, "bruecke-pfad-eins": runner.UNTERPFAD,
                                 "frontend-pfad-zwei": other, "bruecke-pfad-zwei": other})
        self.assertIn(f"{runner.UNTERPFAD}/oauth2/callback", (STACK / "realm.json").read_text(encoding="utf-8"))
        self.assertIn(f'PFADE = {{"eins": "{runner.UNTERPFAD}", "zwei": "{other}"}}', (STACK / "faelle.py").read_text(encoding="utf-8"))
        # Teil 3 prüft die Vorlage: Beim Proxy selbst steht nichts, er bekommt den Pfad aus der Umgebung.
        services = _compose("compose.pfad.yml")["services"]
        self.assertEqual(set(services), {"frontend-standard", "proxy-eins"})
        # „eins“ bleibt daneben an der Wurzel (TW-863)
        self.assertEqual(services["proxy-eins"]["environment"]["OAUTH2_PROXY_COOKIE_PATH"], "/")

    def test_countercheck_changes_exist_in_the_delivered_files(self):
        """Fehlt eine Stelle, startet der Dienst nicht, und die Gegenprobe zeigt nichts."""
        files = {"/portal-bridge.sh": "portal-bridge.sh", "/docker-entrypoint.d/27-nginx-base-path.sh": "nginx-base-path.sh",
                 "/etc/nginx/templates/default.conf.template": "nginx.conf"}
        checked = 0
        for name, (_part, _case, service, change, _message) in _runner().GEGENPROBEN.items():
            script = change.get("entrypoint", ["", "", ""])[2]
            match = re.match(r"""grep -q (['"])(.+?)\1 (\S+);""", script)
            if match and service.startswith(("frontend", "bruecke")):
                checked += 1
                with self.subTest(name):
                    self.assertIn(match[2], (REPO_ROOT / "docker" / files[match[3]]).read_text(encoding="utf-8"))
        self.assertEqual(checked, 5)

    def test_installation_never_uses_the_stack(self):
        files = [*REPO_ROOT.glob("docker*/*"), *REPO_ROOT.glob("*.yml"), *(REPO_ROOT / "openshift").glob("*"), *(REPO_ROOT / "deploy").rglob("*.y*ml")]
        self.assertGreater(len(files), 10)
        for path in files:
            if path.is_file():
                self.assertNotIn("tests/login", path.read_text(encoding="utf-8"), path.name)

    def test_countercheck_names_existing_cases(self):
        cases = (STACK / "faelle.py").read_text(encoding="utf-8")
        for part, case, service, _change, message in _runner().GEGENPROBEN.values():
            self.assertRegex(cases, rf'@fall\("{part}", [^\n]+\ndef {case}\(')
            self.assertIn(service, self.services)
            self.assertRegex(message, "erwartet .+ erhalten |immer noch")

    def test_script_checks_what_compose_really_starts(self):
        deviations = _runner().abweichungen
        good = {"services": {
            "pruefer": {"networks": {"netz": None, "fremd": {}}, "volumes": [{"type": "volume", "source": "werkzeug"}]},
            "backend-standard": {"networks": {"netz": {}, "fremd": {}}},
            "proxy-eins": {"networks": {"netz": None}, "ports": [], "secrets": None},
        }}
        self.assertEqual(deviations(good), [])
        for field, value in (
            ("volumes", [{"type": "bind", "source": "/x"}]), ("ports", [{"target": 4180}]), ("secrets", [{"source": "x"}]),
            ("container_name", "kikokon-login-proxy"), ("networks", {"netz": None, "fremd": None}),
        ):
            with self.subTest(field):
                service = {**good["services"]["proxy-eins"], field: value}
                found = deviations({"services": {**good["services"], "proxy-eins": service}})
                self.assertEqual(len(found), 1)
                self.assertTrue(found[0].startswith("proxy-eins: "))

    def test_refuses_foreign_projects(self):
        runner = _runner()
        with self.assertRaises(runner.Abbruch):
            runner.raeume_auf("kikokon")

    @private_only(WORKFLOW)
    def test_ci_job_runs_where_docker_is_and_only_for_login_changes(self):
        workflow = yaml.safe_load((REPO_ROOT / WORKFLOW).read_text(encoding="utf-8"))
        trigger = workflow[True]  # YAML liest „on“ als Wahrheitswert
        self.assertNotIn("push", trigger)
        self.assertLessEqual({"tests/login/**", "docker/**", "openshift/**"}, set(trigger["pull_request"]["paths"]))
        for pattern in trigger["pull_request"]["paths"]:
            self.assertTrue(list(REPO_ROOT.glob(pattern)), pattern)
        job = workflow["jobs"]["login-tests"]
        # Eigenes Label: Auf einem Rechner mit laufender Installation bricht der Test ab.
        self.assertEqual(job["runs-on"], "login-test")
        cleanup = next(step for step in job["steps"] if step.get("if") == "always()")
        self.assertIn("--aufraeumen", cleanup["run"])
