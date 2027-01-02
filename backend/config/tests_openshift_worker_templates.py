"""TW-761: Vorlagen je Worker. Ohne Cluster geprüft, die Variablen kommen aus worker/src/config.rs selbst."""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from unittest.mock import patch

import yaml
from django.test import SimpleTestCase

from apps.projects.repo_paths import resolve_repo_path
from config.outbound_http import valid_url

REPO_ROOT = Path(__file__).resolve().parents[2]
OPENSHIFT_DIR = REPO_ROOT / "openshift"
CONFIG_RS = REPO_ROOT / "worker" / "src" / "config.rs"
PROVIDERS_RS = REPO_ROOT / "worker" / "src" / "providers.rs"
WORKLOAD = "worker-statefulset.yaml"
SETTINGS = "worker-config.example.yaml"
PREFIX = "KIKOKON_WORKER_"
IMAGE = {"KIKOKON_IMAGE_REGISTRY": "registry.example.org/example-org", "KIKOKON_IMAGE_TAG": "1.2.3"}
CLUSTER_KINDS = {"PersistentVolumeClaim", "Deployment", "StatefulSet", "Service", "Route", "ConfigMap", "Secret",
                 "NetworkPolicy", "ServiceMonitor", "ScaledObject", "TriggerAuthentication"}
PLACEHOLDER = re.compile(r"<[^<>]+>")
REFERENCE = re.compile(r"\$\{(\w+)\}")


def _load(name: str) -> list[dict]:
    return [doc for doc in yaml.safe_load_all((OPENSHIFT_DIR / name).read_text(encoding="utf-8")) if doc]


def _process(template: dict, given: dict[str, str]) -> list[dict]:
    """Wie `oc process`: ${NAME} wird Text, ${{NAME}} ein Wert ohne Anführungszeichen, Pflichtangaben müssen da sein."""
    declared = {parameter["name"]: parameter for parameter in template["parameters"]}
    if unknown := given.keys() - declared.keys():
        raise ValueError(f"Unbekannte Parameter: {unknown}")
    values = {name: given.get(name, parameter.get("value", "")) for name, parameter in declared.items()}
    if missing := [name for name, p in declared.items() if p.get("required") and not values[name]]:
        raise ValueError(f"Pflichtangaben fehlen: {missing}")

    def fill(node):
        if isinstance(node, dict):
            return {fill(key): fill(value) for key, value in node.items()}
        if isinstance(node, list):
            return [fill(value) for value in node]
        if not isinstance(node, str):
            return node
        if whole := re.fullmatch(r"\$\{\{(\w+)\}\}", node):
            return yaml.safe_load(values[whole[1]])
        return REFERENCE.sub(lambda match: values[match[1]], node)

    return fill(template["objects"])


def _worker(name: str) -> list[dict]:
    (settings,), (workload,) = _load(SETTINGS), _load(WORKLOAD)
    return _process(settings, {"WORKER": name}) + _process(workload, {"WORKER": name, **IMAGE})


def _all_objects() -> list[tuple[str, dict]]:
    found = []
    for file in sorted(OPENSHIFT_DIR.glob("*.yaml")):
        for document in _load(file.name):
            if document["kind"] == "Template":
                given = {"WORKER": "1", "WORKER_ID": "1", "NAMESPACE": "beispiel", **IMAGE}
                known = {parameter["name"] for parameter in document["parameters"]}
                objects = _process(document, {key: value for key, value in given.items() if key in known})
            else:
                objects = [document]
            found += [(file.name, item) for item in objects]
    return found


def _one(objects: list[dict], kind: str) -> dict:
    (found,) = [item for item in objects if item["kind"] == kind]
    return found


def _named(objects: list[dict], kind: str) -> dict[str, dict]:
    return {item["metadata"]["name"]: item for item in objects if item["kind"] == kind}


def _pod(objects: list[dict]) -> dict:
    return _one(objects, "StatefulSet")["spec"]["template"]


def _container(objects: list[dict]) -> dict:
    (container,) = _pod(objects)["spec"]["containers"]
    return container


def _env(objects: list[dict]) -> dict[str, str]:
    """Umgebung des Containers, zusammengesetzt wie im Cluster: envFrom zuerst, env hat Vorrang."""
    container, values = _container(objects), {}
    for source in container["envFrom"]:
        if "secretRef" in source:
            values |= _named(objects, "Secret")[source["secretRef"]["name"]]["stringData"]
        else:
            values |= _named(objects, "ConfigMap")[source["configMapRef"]["name"]]["data"]
    return values | {entry["name"]: entry["value"] for entry in container["env"]}


def _providers(objects: list[dict]) -> list[dict]:
    (volume,) = [v for v in _pod(objects)["spec"]["volumes"] if "configMap" in v]
    (mount,) = [m for m in _container(objects)["volumeMounts"] if m["name"] == volume["name"]]
    folder, _, file = _env(objects)[PREFIX + "PROVIDERS_FILE"].rpartition("/")
    assert (mount["mountPath"], mount["readOnly"]) == (folder, True)
    return json.loads(_named(objects, "ConfigMap")[volume["configMap"]["name"]]["data"][file])["providers"]


def _matches(selector: dict, labels: dict) -> bool:
    return bool(selector) and selector.items() <= labels.items()


def _variables_read() -> set[str]:
    source = CONFIG_RS.read_text(encoding="utf-8")
    return {PREFIX + name for name in re.findall(r'\b(?:var|address|number|millis)\(\s*"([A-Z_]+)"', source)}


def _default_number(name: str) -> int:
    return int(re.search(rf'(?:number|millis)\("{name}", (\d+)\)', CONFIG_RS.read_text(encoding="utf-8"))[1])


class AllTemplatesTests(SimpleTestCase):
    def test_every_template_is_complete(self):
        objects = _all_objects()
        self.assertLessEqual({SETTINGS, WORKLOAD}, {file for file, _ in objects})
        for file, item in objects:
            with self.subTest(file=file, kind=item["kind"], name=item["metadata"]["name"]):
                self.assertIn(item["kind"], CLUSTER_KINDS)
                self.assertRegex(item["apiVersion"], r"^([a-z0-9.]+/v1|v1|keda\.sh/v1alpha1)$")
                self.assertRegex(item["metadata"]["name"], r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$")
                if item["kind"] in ("Deployment", "StatefulSet"):
                    labels = item["spec"]["template"]["metadata"]["labels"]
                    self.assertTrue(_matches(item["spec"]["selector"]["matchLabels"], labels))

    def test_no_pod_asks_for_root_capabilities_or_the_host(self):
        pods = [(f, i["spec"]["template"]["spec"]) for f, i in _all_objects() if i["kind"] in ("Deployment", "StatefulSet")]
        self.assertGreaterEqual(len(pods), 4)
        for file, pod in pods:
            with self.subTest(file=file):
                self.assertTrue({"hostNetwork", "hostPID", "hostIPC"}.isdisjoint(pod))
                self.assertFalse([volume for volume in pod.get("volumes", []) if "hostPath" in volume])
                for container in pod["containers"] + pod.get("initContainers", []):
                    context = {**pod.get("securityContext", {}), **container["securityContext"]}
                    self.assertTrue({"privileged", "runAsUser", "runAsGroup"}.isdisjoint(context))
                    self.assertTrue(context["runAsNonRoot"])
                    self.assertFalse(context["allowPrivilegeEscalation"])
                    self.assertEqual(context["capabilities"], {"drop": ["ALL"]})
                    self.assertFalse([port for port in container.get("ports", []) if "hostPort" in port])

    def test_templates_declare_exactly_the_parameters_they_use(self):
        for name in (SETTINGS, WORKLOAD, "worker-scaledobject.yaml"):
            with self.subTest(name=name):
                (template,) = _load(name)
                used = set(re.findall(r"\$\{\{?(\w+)\}", json.dumps(template["objects"])))
                self.assertEqual(used, {parameter["name"] for parameter in template["parameters"]})
                with self.assertRaisesRegex(ValueError, "WORKER"):
                    _process(template, {})


    def test_every_environment_value_is_text(self):
        # Zahlen und Wahrheitswerte lehnt die Cluster-API in env, ConfigMap und Secret ab.
        for file, item in _all_objects():
            values = {**item.get("data", {}), **item.get("stringData", {})}
            if item["kind"] in ("Deployment", "StatefulSet"):
                for container in item["spec"]["template"]["spec"]["containers"]:
                    values |= {entry["name"]: entry["value"] for entry in container.get("env", []) if "valueFrom" not in entry}
            for name, value in values.items():
                with self.subTest(file=file, name=name):
                    self.assertIsInstance(value, str)

    def test_identifier_rule_is_documented_and_fits_the_longest_name(self):
        for name in (SETTINGS, WORKLOAD):
            (template,) = _load(name)
            (worker,) = [parameter for parameter in template["parameters"] if parameter["name"] == "WORKER"]
            with self.subTest(name=name):
                for part in ("Kleinbuchstaben, Ziffern und Bindestrich", "Buchstabe oder Ziffer am Anfang und Ende"):
                    self.assertIn(part, worker["description"])
                limit = int(re.search(r"höchstens (\d+) Zeichen", worker["description"])[1])
                # Das Label controller-revision-hash hängt bis zu 11 Zeichen an den Namen des StatefulSets, erlaubt sind 63.
                stateful = _one(_worker("a" * limit), "StatefulSet")["metadata"]["name"]
                self.assertLessEqual(len(stateful) + 11, 63)


class WorkerPodTests(SimpleTestCase):
    def setUp(self):
        self.objects = _worker("1")
        self.pod = _pod(self.objects)["spec"]
        self.container = _container(self.objects)
        self.mounts = {mount["mountPath"]: mount["name"] for mount in self.container["volumeMounts"]}

    def test_exactly_one_replica_with_its_own_volume(self):
        spec = _one(self.objects, "StatefulSet")["spec"]
        self.assertEqual(spec["replicas"], 1)
        (claim,) = spec["volumeClaimTemplates"]
        self.assertEqual(self.mounts["/work"], claim["metadata"]["name"])
        (mount,) = [mount for mount in self.container["volumeMounts"] if mount["mountPath"] == "/work"]
        self.assertFalse(mount.get("readOnly", False))
        self.assertEqual(claim["spec"]["accessModes"], ["ReadWriteOnce"])
        self.assertEqual(spec["serviceName"], _one(self.objects, "Service")["metadata"]["name"])

    def test_read_only_root_leaves_work_and_tmp_writable(self):
        self.assertTrue(self.container["securityContext"]["readOnlyRootFilesystem"])
        (tmp,) = [volume for volume in self.pod["volumes"] if volume["name"] == self.mounts["/tmp"]]
        self.assertIn("sizeLimit", tmp["emptyDir"])

    def test_user_and_groups_come_from_the_cluster(self):
        # Feste Werte liegen außerhalb des Bereichs, den OpenShift dem Namespace zuteilt. Der Pod würde abgelehnt.
        fixed = {"runAsUser", "runAsGroup", "fsGroup", "supplementalGroups"}
        self.assertTrue(fixed.isdisjoint({**self.pod["securityContext"], **self.container["securityContext"]}))

    def test_jobs_get_no_access_to_the_cluster(self):
        self.assertIs(self.pod["automountServiceAccountToken"], False)
        self.assertIs(self.pod["enableServiceLinks"], False)

    def test_probes_use_the_open_status_and_carry_no_credentials(self):
        for name in ("startupProbe", "livenessProbe", "readinessProbe"):
            with self.subTest(probe=name):
                self.assertEqual(self.container[name]["httpGet"], {"path": "/status", "port": "http"})

    def test_cluster_waits_longer_than_the_worker_needs_to_stop(self):
        # Regel aus worker/README.md, „Beenden“: Frist + KILL_GRACE_MS + 20 s
        grace = int(_env(self.objects)[PREFIX + "SHUTDOWN_GRACE_SEC"])
        needed = grace + _default_number("KILL_GRACE_MS") // 1000 + 20
        self.assertEqual(_default_number("JOB_POLL_MS"), 1000, "Der Zuschlag von 20 s rechnet mit 1 s Prüfabstand.")
        self.assertGreaterEqual(self.pod["terminationGracePeriodSeconds"], needed)


class WorkerVariablesTests(SimpleTestCase):
    def setUp(self):
        self.objects = _worker("1")
        self.env = _env(self.objects)

    def test_worker_reads_every_variable_of_the_template(self):
        read = _variables_read()
        own = {name for name in self.env if name.startswith(PREFIX)}
        self.assertLessEqual(own, read)
        needed = ("BIND", "TOKEN", "GIT_HOSTS", "GIT_USER", "GIT_TOKEN", "PROVIDERS_FILE", "REPO_ROOTS", "HOST_NAME",
                  "SHUTDOWN_GRACE_SEC")
        self.assertLessEqual({PREFIX + name for name in needed}, own)

    def test_config_rs_has_no_second_way_to_read_variables(self):
        # Sonst übersieht der Abgleich oben neue Variablen.
        self.assertEqual(CONFIG_RS.read_text(encoding="utf-8").count("env::var("), 1)

    def test_other_variables_are_exactly_the_model_keys(self):
        # Nur Schlüssel, die in der Anbieterdatei stehen, entfernt der Worker aus der Umgebung der Jobs.
        keys = {provider["api_key_env"] for provider in _providers(self.objects)}
        self.assertEqual({name for name in self.env if not name.startswith(PREFIX)}, keys)
        self.assertLessEqual(keys, _one(self.objects, "Secret")["stringData"].keys())

    def test_provider_file_has_only_fields_the_worker_knows(self):
        source = PROVIDERS_RS.read_text(encoding="utf-8")
        entry = re.search(r"deny_unknown_fields\)\]\s*struct Entry \{(.*?)\n\}", source, re.DOTALL)[1]
        fields = dict(re.findall(r"^\s*(\w+): (.+),$", entry, re.MULTILINE))
        required = {name for name, kind in fields.items() if not kind.startswith("Option<")}
        self.assertLessEqual({"id", "base_url", "models"}, required)
        for provider in _providers(self.objects):
            self.assertLessEqual(provider.keys(), fields.keys())
            self.assertLessEqual(required, provider.keys())

    def test_git_hosts_have_the_form_the_worker_accepts(self):
        schemes = re.search(r"scheme @ \(([^)]+)\)", CONFIG_RS.read_text(encoding="utf-8"))[1]
        accepted = "|".join(re.findall(r'"(\w+)"', schemes))
        hosts = self.env[PREFIX + "GIT_HOSTS"].split()
        self.assertTrue(hosts)
        for host in hosts:
            with self.subTest(host=host):
                self.assertRegex(host, rf"^({accepted})://[A-Za-z0-9.][A-Za-z0-9.-]*(:\d+)?$")
                # Für ssh fehlen den Vorlagen Schlüssel und known_hosts, http gäbe das Token preis.
                self.assertTrue(host.startswith("https://"))

    def test_port_and_folders_fit_together(self):
        (port,) = _container(self.objects)["ports"]
        (service_port,) = _one(self.objects, "Service")["spec"]["ports"]
        self.assertEqual(self.env[PREFIX + "BIND"], f"0.0.0.0:{port['containerPort']}")
        self.assertEqual((service_port["port"], service_port["targetPort"]), (port["containerPort"], port["name"]))
        self.assertTrue(self.env[PREFIX + "REPO_ROOTS"].startswith("/work/"))

    def test_backend_example_knows_the_first_worker(self):
        config = _named(_load("config-secrets.example.yaml"), "ConfigMap")["kikokon-config"]["data"]
        service = _one(self.objects, "Service")
        address = f"http://{service['metadata']['name']}:{service['spec']['ports'][0]['port']}"
        self.assertTrue(valid_url(address))
        self.assertEqual(config["WORKER_ALLOWED_URLS"], address)
        self.assertEqual(config["WORKER_REPOS_BASE_DIR"], self.env[PREFIX + "REPO_ROOTS"])
        with patch.dict(os.environ, {"WORKER_REPOS_BASE_DIR": config["WORKER_REPOS_BASE_DIR"]}), \
                patch("apps.projects.repo_paths._worker_for", return_value=(None, False)):
            path = resolve_repo_path("Test", "https://git.example.org/team/projekt.git", "")
        self.assertEqual(path, "/work/repos/projekt")


class TwoWorkersTests(SimpleTestCase):
    def setUp(self):
        self.workers = [_worker("1"), _worker("team-a")]

    def test_names_volumes_tokens_and_services_are_separate(self):
        first, second = [{(item["kind"], item["metadata"]["name"]) for item in objects} for objects in self.workers]
        self.assertEqual(len(first), 6)
        self.assertEqual(first & second, set())
        claims, tokens = set(), set()
        for objects in self.workers:
            stateful = _one(objects, "StatefulSet")
            claims.add(f"{stateful['spec']['volumeClaimTemplates'][0]['metadata']['name']}-{stateful['metadata']['name']}-0")
            tokens |= {source["secretRef"]["name"] for source in _container(objects)["envFrom"] if "secretRef" in source}
        self.assertEqual((len(claims), len(tokens)), (2, 2))

    def test_service_and_policy_select_only_their_own_pod(self):
        backend = _named(_load("backend-deployment.yaml"), "Deployment")["kikokon-backend"]["spec"]["template"]
        for own, objects in enumerate(self.workers):
            selectors = {
                "Service": _one(objects, "Service")["spec"]["selector"],
                "NetworkPolicy": _one(objects, "NetworkPolicy")["spec"]["podSelector"]["matchLabels"],
                "StatefulSet": _one(objects, "StatefulSet")["spec"]["selector"]["matchLabels"],
            }
            for kind, selector in selectors.items():
                with self.subTest(worker=own, kind=kind):
                    hits = [_matches(selector, _pod(other)["metadata"]["labels"]) for other in self.workers]
                    self.assertEqual(hits, [own == 0, own == 1])
                    self.assertFalse(_matches(selector, backend["metadata"]["labels"]))

    def test_backend_service_never_leads_to_a_worker(self):
        selector = _named(_load("backend-deployment.yaml"), "Service")["kikokon-backend"]["spec"]["selector"]
        for objects in self.workers:
            self.assertFalse(_matches(selector, _pod(objects)["metadata"]["labels"]))


class NetworkPolicyTests(SimpleTestCase):
    def setUp(self):
        self.objects = _worker("1")
        self.spec = _one(self.objects, "NetworkPolicy")["spec"]

    def test_only_the_backend_reaches_the_worker_port(self):
        self.assertEqual(set(self.spec["policyTypes"]), {"Ingress", "Egress"})
        (rule,) = self.spec["ingress"]
        (source,) = rule["from"]
        self.assertEqual(source.keys(), {"podSelector"})
        backend = _named(_load("backend-deployment.yaml"), "Deployment")["kikokon-backend"]["spec"]["template"]
        frontend = _named(_load("frontend-deployment.yaml"), "Deployment")["kikokon-frontend"]["spec"]["template"]
        self.assertTrue(_matches(source["podSelector"]["matchLabels"], backend["metadata"]["labels"]))
        self.assertFalse(_matches(source["podSelector"]["matchLabels"], frontend["metadata"]["labels"]))
        port = _container(self.objects)["ports"][0]["containerPort"]
        self.assertEqual(rule["ports"], [{"port": port, "protocol": "TCP"}])

    def test_worker_reaches_only_dns_git_and_the_gateway(self):
        dns = {"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "openshift-dns"}}}
        dns_ports = [{"port": port, "protocol": protocol} for port in (53, 5353) for protocol in ("UDP", "TCP")]
        https = [{"port": 443, "protocol": "TCP"}]
        self.assertEqual(self.spec["egress"], [
            {"to": [dns], "ports": dns_ports},
            {"to": [{"ipBlock": {"cidr": "<ip-des-git-servers>/32"}}], "ports": https},
            {"to": [{"ipBlock": {"cidr": "<ip-des-modell-gateways>/32"}}], "ports": https},
        ])


class NeutralValuesTests(SimpleTestCase):
    def test_credentials_are_placeholders_and_stand_only_in_the_secret(self):
        objects = _worker("1")
        secret = _one(objects, "Secret")["stringData"]
        for name, value in secret.items():
            with self.subTest(name=name):
                self.assertRegex(value, rf"^{PLACEHOLDER.pattern}$")
        rest = [item for item in objects if item["kind"] != "Secret"]
        names = {entry["name"] for entry in _container(objects)["env"]}
        for item in rest:
            if item["kind"] == "ConfigMap":
                names |= item["data"].keys()
        self.assertFalse({name for name in names if re.search(r"TOKEN|KEY|SECRET|PASSW|SCHLUESSEL", name.upper())})
        self.assertFalse([value for value in secret.values() if value in json.dumps(rest)])

    def test_image_comes_only_from_the_parameters(self):
        # Hostnamen, Adressen und Kontonamen prüft tests_deploy_templates.
        image = {p["name"]: p for p in _load(WORKLOAD)[0]["parameters"]}
        self.assertNotIn("value", image["KIKOKON_IMAGE_REGISTRY"])
        self.assertEqual(_container(_worker("1"))["image"], "registry.example.org/example-org/kikokon-worker:1.2.3")


class WorkerGuideTests(SimpleTestCase):
    def test_guide_leads_from_the_first_to_the_next_worker_and_names_the_limits(self):
        guide = (OPENSHIFT_DIR / "README.md").read_text(encoding="utf-8")
        section = guide[guide.index("## 4. Worker"):guide.index("## 5.")]
        steps = [section.index(heading) for heading in (
            "### Ersten Worker anlegen", "### In KIKokon eintragen", "### Modellprofil wählen", "### Weiteren Worker ergänzen",
            "### Nicht auf einem echten Cluster geprüft",
        )]
        self.assertEqual(steps, sorted(steps))
        for fragment in ("WORKER_ALLOWED_URLS", "WORKER_REPOS_BASE_DIR", "/work/repos", "NetworkPolicy", "Hostnamen",
                         "replicas", "Anmelde-Proxy", "nur `https://`", "podSelector", "Route", WORKLOAD, SETTINGS):
            with self.subTest(fragment=fragment):
                self.assertIn(fragment, section)
        organisation = (REPO_ROOT / "docs" / "installation" / "organisation.md").read_text(encoding="utf-8")
        self.assertNotIn("liegt den Vorlagen noch nicht bei", organisation)
