"""TW-846, TW-847: KIKokon unter einem Unterpfad (KIKOKON_BASE_PATH).

Hier stehen Startskript und erzeugte Konfiguration. Das Verhalten am echten nginx prüft docker/base-path-probe.sh, die Oberfläche
prüfen frontend/src/utils/basePath*.test.ts und serviceWorkerPath.test.js.
"""
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from unittest import skipUnless
from urllib.parse import urlsplit

import yaml
from django.contrib.auth.models import User
from django.core.exceptions import ImproperlyConfigured
from django.http import parse_cookie
from django.test import Client, SimpleTestCase, TestCase, override_settings

from config.hosts import split_lan
from config.profiles import load_config, validate_startup_config

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = "docker/nginx-base-path.sh"
PATH = "/org.example.kikokon-t"
FILES = ("base-path.inc", "base-path.conf", "base-cookies.inc")


def _text(name: str) -> str:
    return (REPO_ROOT / name).read_text(encoding="utf-8")


@skipUnless(shutil.which("sh"), "braucht eine Shell")
class BasePathScriptTests(SimpleTestCase):
    def run_script(self, value: str | None, target: str = "base-path.inc") -> tuple[subprocess.CompletedProcess, str | None]:
        """Startet das Skript. Dateien von einem früheren Start liegen schon da. self.files enthält danach alle."""
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            (folder / "script.sh").write_text(_text(SCRIPT), encoding="utf-8", newline="\n")
            for name in FILES:
                (folder / name).write_text("alt", encoding="utf-8")
            # Unter Windows schreibt Git Bash Werte um, die wie ein Pfad aussehen
            env = {**os.environ, "MSYS2_ENV_CONV_EXCL": "KIKOKON_BASE_PATH"}
            env.pop("KIKOKON_BASE_PATH", None)
            if value is not None:
                env["KIKOKON_BASE_PATH"] = value
            result = subprocess.run(
                [shutil.which("sh"), "script.sh", target], cwd=folder, env=env, capture_output=True, encoding="utf-8", timeout=30,
            )
            self.files = {name: (folder / name).read_text(encoding="utf-8") for name in FILES if (folder / name).exists()}
            return result, self.files.get("base-path.inc")

    def test_without_the_value_nothing_is_added(self):
        for value in (None, "", "/"):
            with self.subTest(value):
                result, config = self.run_script(value)
                self.assertEqual((result.returncode, result.stdout, config, self.files), (0, "", None, {}))

    def test_requests_lose_the_path_and_pass_the_usual_blocks(self):
        for value in (PATH, f"{PATH}/"):
            result, config = self.run_script(value)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn(f"location ^~ {PATH}/ {{", config)
            rules = [(re.compile(rule), flag) for rule, flag in re.findall(r'rewrite "(.*)" \$1 (last|break);', config)]
            self.assertEqual([flag for _, flag in rules], ["last", "break"])

            def target(path):
                return next(((match[1], flag) for rule, flag in rules if (match := rule.search(path))), None)

            for path in ("/api/v1/tasks", "/api/a\nb\n", "/media/a.png", "/sw.js", "/manifest.webmanifest"):
                self.assertEqual(target(PATH + path), (path, "last"))
            for path in ("/", "/tasks", "/assets/index.js", "/sw.json", "/api", f"{PATH}/api/v1/tasks"):
                self.assertEqual(target(PATH + path), (path, "break"))
            self.assertIsNone(target("/orgXexample.kikokon-t/api/"))
        # Jeder eigene Block aus nginx.conf gilt auch unter dem Pfad
        blocks = re.findall(r"^    location (?:= )?(/\S*) \{", _text("docker/nginx.conf"), re.MULTILINE)
        self.assertGreaterEqual(len(blocks), 5)
        for block in blocks:
            self.assertEqual(target(PATH + block)[1], "break" if block == "/" else "last", block)

    def test_login_proxy_rules_exist_only_once(self):
        _, config = self.run_script(PATH)
        for content in self.files.values():
            self.assertNotRegex(content, r"proxy_pass|X-|include")
            # Die Grenzen für lange Kopfzeilen (TW-854) gelten für den ganzen Server und damit auch unter dem Pfad
            self.assertNotRegex(content, r"client_header|large_client|error_page")

    def test_check_only_reports_an_invalid_value_and_writes_nothing(self):
        for value, code in ((PATH, 0), (None, 0), ("/api", 1), ("/a;b", 1)):
            with self.subTest(value):
                self.assertEqual(self.run_script(value, "--check")[0].returncode, code)
                self.assertEqual(set(self.files.values()), {"alt"})

    def test_cookies_belong_to_the_path_only_when_the_request_came_below_it(self):
        _, config = self.run_script(f"{PATH}/")
        server, below = config.split(f"location ^~ {PATH}/ {{")
        self.assertIn("set $kikokon_cookie_path /;\nproxy_cookie_path / $kikokon_cookie_path;\n", server)
        # Vor dem ersten rewrite, denn danach sucht nginx schon den nächsten Block
        self.assertLess(below.index(f"set $kikokon_cookie_path {PATH}/;"), below.index("rewrite"))
        self.assertNotIn("proxy_cookie_domain", config)
        # Ein eigener Wert in nginx.conf würde die Regel dort aufheben
        self.assertNotIn("proxy_cookie", _text("docker/nginx.conf"))

    def cookie_header(self, sent: str) -> str:
        """Rechnet nach, was nginx aus dieser Kopfzeile macht. Dass nginx genauso rechnet, prüft docker/base-path-probe.sh."""
        _, config = self.run_script(PATH)
        self.assertEqual(self.files["base-cookies.inc"], 'proxy_set_header Cookie "$http_cookie$kikokon_own_cookies";\n')
        server, location = config.split(f"location ^~ {PATH}/ {{")
        self.assertIn('set $kikokon_own_cookies "";\n', server)
        (names,) = re.findall(r'set \$kikokon_own_cookies "(.+)";', location)
        # Vor dem ersten rewrite, denn danach sucht nginx schon den nächsten Block
        self.assertLess(location.index("$kikokon_own_cookies"), location.index("rewrite"))
        maps = re.findall(
            r'map \$http_cookie (\$\w+) \{\n    default "";\n    "~(.+)" "(.+)\$(\w+)";\n\}', self.files["base-path.conf"],
        )
        self.assertEqual("".join(variable for variable, *_ in maps), names)
        for _, rule, start, group in maps:
            if match := re.search(rule.replace("(?<", "(?P<"), sent):
                sent += start + match[group]
        return sent

    def test_cookie_of_the_path_wins_over_one_for_the_whole_address(self):
        # Der Browser nennt das genauere zuerst, Django nimmt das letzte
        for sent, wanted in (
            ("csrftoken=pfad; sessionid=pfad; a=b; csrftoken=wurzel; sessionid=wurzel", {"csrftoken": "pfad", "sessionid": "pfad", "a": "b"}),
            # nginx liest $cookie_csrftoken ohne Groß- und Kleinschreibung, Django unterscheidet
            ("csrfToken=fremd; SessionId=fremd; csrftoken=eigen; sessionid=eigen",
             {"csrfToken": "fremd", "SessionId": "fremd", "csrftoken": "eigen", "sessionid": "eigen"}),
            ("xcsrftoken=fremd; a=csrftoken=fremd; csrftoken=eigen", {"xcsrftoken": "fremd", "a": "csrftoken=fremd", "csrftoken": "eigen"}),
            ("xsessionid=fremd; a=sessionid=fremd; sessionid=eigen", {"xsessionid": "fremd", "a": "sessionid=fremd", "sessionid": "eigen"}),
            ("a=b", {"a": "b"}), ("csrftoken=pfad", {"csrftoken": "pfad"}), ("", {}),
        ):
            with self.subTest(sent):
                self.assertEqual(parse_cookie(self.cookie_header(sent)), wanted)

    def test_cookie_header_is_set_only_once(self):
        # Zwei Regeln für Cookie im selben Block ergäben zwei Kopfzeilen
        nginx = _text("docker/nginx.conf")
        self.assertNotRegex(nginx, r"(?i)proxy_set_header\s+cookie")
        self.assertNotRegex(_text("docker/nginx-login-proxy.sh"), r"(?i)proxy_set_header\s+cookie")
        blocks = re.findall(r"^    location /(?:api|media)/ \{(.*?)^    \}", nginx, re.MULTILINE | re.DOTALL)
        self.assertEqual([block.count("include /etc/nginx/conf.d/base-cookies*.inc;") for block in blocks], [1, 1])

    def test_only_index_html_below_the_path_is_changed(self):
        _, config = self.run_script(PATH)
        self.assertIn(f"""sub_filter '="/' '="{PATH}/';""", config)
        self.assertEqual(config.count("sub_filter '"), 1)
        self.assertLess(config.index(f"location = {PATH}/index.html {{"), config.index("sub_filter"))
        self.assertIn("absolute_redirect off;", config)
        self.assertNotIn("sub_filter", _text("docker/nginx.conf"))

    def test_invalid_values_stop_the_start(self):
        cases = {
            "org.example": "mit / beginnen", "https:/portal.example.org/x": "Erlaubt sind nur", "//example.org": "leer sein",
            "/a//b": "leer sein", "/a//": "leer sein", "/..": "Punkt beginnen", "/a/../b": "Punkt beginnen", "/./a": "Punkt beginnen",
            "/a b": "Erlaubt sind nur", "/a;b": "Erlaubt sind nur", "/a{": "Erlaubt sind nur", "/a$uri": "Erlaubt sind nur",
            '/a"b': "Erlaubt sind nur", "/a'b": "Erlaubt sind nur", "/<script>": "Erlaubt sind nur", "/a\nb": "Erlaubt sind nur",
            "/a\n": "Erlaubt sind nur", "/a%2Fb": "Erlaubt sind nur", "/a\\b": "Erlaubt sind nur", "/a?b": "Erlaubt sind nur",
            "/ämter": "Erlaubt sind nur", "/" + "a" * 100: "Höchstens 100", "/api": "KIKokon selbst", "/api/kikokon": "KIKokon selbst",
            "/media/": "KIKokon selbst", "/tasks": "schon eine Seite",
        }
        for value, message in cases.items():
            with self.subTest(value):
                result, config = self.run_script(value)
                self.assertEqual((result.returncode, config), (1, "alt"))
                self.assertIn(message, result.stderr)
                self.assertIn("KIKOKON_BASE_PATH ist ungültig", result.stderr)
        self.assertEqual(self.run_script("/" + "a" * 99)[0].returncode, 0)
        self.assertEqual(self.run_script("/projects/kikokon")[0].returncode, 0)

    def test_a_folder_that_cannot_be_written_stops_the_start(self):
        result, _ = self.run_script(PATH, "fehlt/base-path.inc")
        self.assertEqual(result.returncode, 1)
        self.assertIn("nicht beschreibbar", result.stderr)


class BasePathFilesTests(SimpleTestCase):
    def test_every_page_and_folder_of_the_app_is_reserved(self):
        script = _text(SCRIPT)
        for route in re.findall(r'<Route path="(/[a-z-]+)(?:/\*)?"', _text("frontend/src/App.tsx")):
            self.assertRegex(script, rf"[ (]{re.escape(route)}/(\*? \||\))", route)
        for folder in (REPO_ROOT / "frontend/public").iterdir():
            if folder.is_dir():
                self.assertIn(f" /{folder.name}/* |", script)

    def test_image_runs_the_script_after_the_login_proxy(self):
        dockerfile = _text("docker/frontend.Dockerfile")
        self.assertIn(f"COPY {SCRIPT} /docker-entrypoint.d/27-nginx-base-path.sh", dockerfile)
        self.assertEqual(dockerfile.count("/docker-entrypoint.d/27-nginx-base-path.sh"), 3)
        self.assertIn("include /etc/nginx/conf.d/base-path*.inc;", _text("docker/nginx.conf"))


class BasePathTemplateTests(TestCase):
    def test_one_value_reaches_every_container_that_needs_it(self):
        entry = "KIKOKON_BASE_PATH=${KIKOKON_BASE_PATH:-}"
        for file, service in (("docker-compose.yml", "frontend"), ("docker-compose.portal-bridge.yml", "portal-bridge")):
            services = yaml.safe_load(_text(f"docker/{file}"))["services"]
            self.assertIn(entry, services[service]["environment"], file)
        self.assertIn("\nKIKOKON_BASE_PATH=\n", _text("deploy/compose.env.example"))
        config = next(doc for doc in yaml.safe_load_all(_text("openshift/config-secrets.example.yaml")) if doc["kind"] == "ConfigMap")
        self.assertEqual(config["data"]["KIKOKON_BASE_PATH"], "")
        for file in ("frontend-deployment.yaml", "portal-bridge.example.yaml"):
            (deployment,) = [doc for doc in yaml.safe_load_all(_text(f"openshift/{file}")) if doc and doc["kind"] == "Deployment"]
            (container,) = deployment["spec"]["template"]["spec"]["containers"]
            (value,) = [item for item in container["env"] if item["name"] == "KIKOKON_BASE_PATH"]
            # optional: Eine ältere ConfigMap ohne den Wert startet wie bisher
            self.assertEqual(
                value["valueFrom"]["configMapKeyRef"], {"name": "kikokon-config", "key": "KIKOKON_BASE_PATH", "optional": True}, file,
            )

    def test_health_checks_do_not_depend_on_the_path(self):
        for file, paths in (("frontend-deployment.yaml", {"/"}), ("oauth2-proxy.example.yaml", {"/ping"})):
            (deployment,) = [doc for doc in yaml.safe_load_all(_text(f"openshift/{file}")) if doc and doc["kind"] == "Deployment"]
            (container,) = deployment["spec"]["template"]["spec"]["containers"]
            self.assertEqual({container[probe]["httpGet"]["path"] for probe in ("livenessProbe", "readinessProbe")}, paths)
        backend = yaml.safe_load(_text("docker/docker-compose.yml"))["services"]["backend"]
        self.assertIn("http://localhost:8000/api/v1/health", backend["healthcheck"]["test"])

    def compose_hosts(self, value: str) -> list[str]:
        """DJANGO_ALLOWED_HOSTS im Backend, wenn dieser Wert in der .env steht."""
        environment = {}
        for file in ("docker-compose.yml", "docker-compose.login-proxy.yml"):
            environment |= dict(entry.split("=", 1) for entry in yaml.safe_load(_text(f"docker/{file}"))["services"]["backend"]["environment"])
        resolved = re.sub(r"\$\{DJANGO_ALLOWED_HOSTS:-([^}]*)\}", lambda match: value or match[1], environment["DJANGO_ALLOWED_HOSTS"])
        self.assertNotIn("$", resolved)
        return load_config(environ={"DJANGO_ALLOWED_HOSTS": resolved}).get_list("DJANGO_ALLOWED_HOSTS")

    def test_compose_health_check_works_with_every_target_address(self):
        (url,) = [part for part in yaml.safe_load(_text("docker/docker-compose.yml"))["services"]["backend"]["healthcheck"]["test"] if "://" in part]
        address = urlsplit(url)
        for value in ("", "kikokon.example.org", "kikokon.example.org,localhost"):
            allowed, lan = split_lan(self.compose_hosts(value), [])
            with self.subTest(value), override_settings(ALLOWED_HOSTS=allowed, LAN_HOSTS=lan):
                self.assertEqual(Client().get(address.path, headers={"Host": address.netloc}).status_code, 200)
                own = value.split(",")[0] or "192.0.2.10"
                self.assertEqual(Client().get(address.path, headers={"Host": own}).status_code, 200)
                self.assertEqual(Client().get(address.path, headers={"Host": "fremd.example.org"}).status_code, 400)
        self.assertIn("\nDJANGO_ALLOWED_HOSTS=\n", _text("deploy/compose.env.example"))

    def test_organisation_still_demands_a_target_address(self):
        from config.tests_organisation_profile import _valid_org_env

        def start(value):
            validate_startup_config(load_config(environ={**_valid_org_env(self), "DJANGO_ALLOWED_HOSTS": ",".join(self.compose_hosts(value))}))

        start("kikokon.example.org")
        for value in ("", "localhost", "*"):
            with self.subTest(value), self.assertRaisesRegex(ImproperlyConfigured, "DJANGO_ALLOWED_HOSTS"):
                start(value)

    def test_guide_separates_portal_and_target_address(self):
        guide = _text("docs/installation/organisation.md")
        self.assertIn("KIKOKON_BASE_PATH: /org.example.kikokon-t\n", guide)
        self.assertIn("DJANGO_ALLOWED_HOSTS: kikokon.example.org", guide)
        self.assertIn("CSRF_TRUSTED_ORIGINS: https://portal.example.org\n", guide)
        for outdated in ("Unterpfad des Portals geht nicht", "die Brücke noch nicht", "Noch nicht fertig", "Adresse aus Punkt 5, bei der zweiten"):
            self.assertNotIn(outdated, guide)


@override_settings(ALLOWED_HOSTS=["kikokon.example.org"], KIKOKON_API_TOKEN="", KIKOKON_TRUSTED_PROXIES=[])
class CookieAndRedirectTests(TestCase):
    def test_cookies_have_the_form_nginx_rewrites(self):
        response = Client().get("/api/v1/auth/status", headers={"Host": "kikokon.example.org"})
        self.assertIn("csrftoken", response.cookies)
        for name, cookie in response.cookies.items():
            self.assertEqual((cookie["path"], cookie["domain"]), ("/", ""), name)

    def test_redirects_never_name_the_target_server(self):
        response = Client().get("/api/v1", headers={"Host": "kikokon.example.org"})
        self.assertEqual((response.status_code, response["Location"]), (301, "/api/v1/"))

    def test_old_session_for_the_whole_address_would_undo_every_login(self):
        """Grund, warum nginx auch sessionid anhängt: Django löscht sonst mit dem alten Cookie gleich das neue."""
        browser = Client()
        browser.force_login(User.objects.create(username="anna"))
        own = browser.cookies["sessionid"].value

        def status(cookies):
            return Client().get("/api/v1/auth/status", headers={"Host": "kikokon.example.org", "Cookie": cookies})

        response = status(f"sessionid={own}; sessionid=abgelaufen")
        self.assertFalse(response.json()["authenticated"])
        self.assertEqual(response.cookies["sessionid"]["max-age"], 0)
        response = status(f"sessionid={own}; sessionid=abgelaufen; sessionid={own}")
        self.assertTrue(response.json()["authenticated"])
