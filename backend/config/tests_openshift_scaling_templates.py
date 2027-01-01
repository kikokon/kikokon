"""TW-769: Vorlagen für automatisches Skalieren mit KEDA. Ohne Cluster geprüft, Adresse und Werte gegen das Backend selbst."""
from __future__ import annotations

import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import urlsplit

import yaml
from django.test import Client, SimpleTestCase, override_settings

from apps.ai_assistant import worker_scaling

from .tests_openshift_templates import BACKEND_DIR, REQUEST_RUNNER
from .tests_openshift_worker_templates import (
    OPENSHIFT_DIR, PLACEHOLDER, REPO_ROOT, _all_objects, _load, _matches, _named, _one, _process, _worker,
)

SCALER = "worker-scaledobject.yaml"
ACCESS = "scaling-secret.example.yaml"
VARIABLE = "KIKOKON_SCALING_TOKEN"
NAMESPACE = "beispiel"
WORKERS = {"1": "3", "team-a": "7"}


def _scaled(worker: str, **given: str) -> dict:
    (template,) = _load(SCALER)
    (item,) = _process(template, {"WORKER": worker, "WORKER_ID": WORKERS[worker], "NAMESPACE": NAMESPACE, **given})
    return item


def _trigger(worker: str = "1") -> dict:
    (trigger,) = _scaled(worker)["spec"]["triggers"]
    return trigger


def _backend() -> dict:
    return _named(_load("backend-deployment.yaml"), "Deployment")["kikokon-backend"]["spec"]["template"]


def _guide() -> str:
    text = (OPENSHIFT_DIR / "README.md").read_text(encoding="utf-8")
    return text.split("### Worker automatisch skalieren\n")[1].split("\n### ")[0]


class ScaledObjectTests(SimpleTestCase):
    def test_each_worker_gets_exactly_one_object_for_its_own_statefulset(self):
        names = set()
        for worker in WORKERS:
            with self.subTest(worker=worker):
                item = _scaled(worker)
                self.assertEqual((item["apiVersion"], item["kind"]), ("keda.sh/v1alpha1", "ScaledObject"))
                target = _one(_worker(worker), "StatefulSet")
                self.assertEqual(item["spec"]["scaleTargetRef"], {
                    "apiVersion": target["apiVersion"], "kind": "StatefulSet", "name": target["metadata"]["name"],
                })
                # Gleicher Name wie das StatefulSet: Ein zweites Objekt für denselben Worker kann nicht entstehen.
                self.assertEqual(item["metadata"]["name"], target["metadata"]["name"])
                names.add(item["metadata"]["name"])
        self.assertEqual(len(names), len(WORKERS))

    def test_worker_id_is_a_required_choice_and_names_the_value_of_the_backend(self):
        (template,) = _load(SCALER)
        parameters = {parameter["name"]: parameter for parameter in template["parameters"]}
        self.assertEqual(parameters.keys(), {"WORKER", "WORKER_ID", "NAMESPACE", "PAUSE_SCALE_IN"})
        for name in ("WORKER", "WORKER_ID", "NAMESPACE"):
            parameter = parameters[name]
            with self.subTest(name=name):
                self.assertTrue(parameter["required"])
                self.assertNotIn("value", parameter)
        for worker, worker_id in WORKERS.items():
            self.assertEqual(_trigger(worker)["metadata"]["valueLocation"], worker_scaling.value_key(int(worker_id)))

    def test_zero_stays_zero_and_one_stays_one(self):
        spec, trigger = _scaled("1")["spec"], _trigger()
        self.assertEqual((spec["minReplicaCount"], spec["maxReplicaCount"]), (0, 1))
        self.assertEqual(trigger["type"], "metrics-api")
        # AverageValue ist die Vorgabe von KEDA: gewünschte Zahl = aufgerundet Wert / targetValue.
        self.assertNotIn("metricType", trigger)
        active = [value > float(trigger["metadata"]["activationTargetValue"]) for value in (0, 1)]
        self.assertEqual(active, [False, True])
        self.assertEqual(1 / float(trigger["metadata"]["targetValue"]), 1)

    def test_every_trigger_value_is_text(self):
        # KEDA nimmt in metadata nur Zeichenketten an.
        for name, value in _trigger()["metadata"].items():
            with self.subTest(name=name):
                self.assertIsInstance(value, str)

    def test_outage_changes_nothing(self):
        # Ohne fallback lässt KEDA bei einem Fehler die Zahl, wie sie ist (Quellen: openshift/README.md).
        # Mit replicas 0 beendet es laufende Worker, mit 1 startet es bis Version 2.16 alle ausgeschalteten.
        spec = _scaled("1")["spec"]
        self.assertNotIn("fallback", spec)
        self.assertNotIn("idleReplicaCount", spec)
        self.assertNotIn("ignoreNullValues", _trigger()["metadata"])
        # Sonst setzt das Löschen die Zahl vom Zeitpunkt des Anlegens, und die kann 0 sein.
        self.assertIs(spec["advanced"]["restoreToOriginalReplicaCount"], False)

    def test_stopping_workers_is_a_deliberate_choice(self):
        # KEDA 2.20.0 bis 2.21.0 wertet eine abgebrochene Abfrage als 0. Nur diese Angabe verhindert dann das Beenden.
        name = "autoscaling.keda.sh/paused-scale-in"
        self.assertEqual(_scaled("1")["metadata"]["annotations"], {name: "true"})
        self.assertEqual(_scaled("1", PAUSE_SCALE_IN="false")["metadata"]["annotations"], {name: "false"})

    def test_cluster_waits_after_a_zero(self):
        spec = _scaled("1")["spec"]
        for name in ("cooldownPeriod", "initialCooldownPeriod"):
            with self.subTest(name=name):
                self.assertGreaterEqual(spec[name], 300)
                self.assertGreater(spec[name], spec["pollingInterval"])
        # Ein angeforderter Worker muss starten können, bevor KIKokon die Anforderung vergisst.
        self.assertLess(spec["pollingInterval"] * 10, worker_scaling.DEMAND_FOR.total_seconds())

    def test_certificates_are_never_ignored(self):
        self.assertNotIn("unsafeSsl", _trigger()["metadata"])


class ScalingAccessTests(SimpleTestCase):
    def setUp(self):
        self.objects = _load(ACCESS)
        self.secret = _one(self.objects, "Secret")

    def test_cluster_and_backend_use_the_same_secret(self):
        self.assertEqual(self.secret["stringData"].keys(), {VARIABLE})
        self.assertRegex(self.secret["stringData"][VARIABLE], rf"^{PLACEHOLDER.pattern}$")
        access = _one(self.objects, "TriggerAuthentication")
        self.assertEqual(access["apiVersion"], "keda.sh/v1alpha1")
        self.assertEqual(access["spec"], {"secretTargetRef": [
            {"parameter": "token", "name": self.secret["metadata"]["name"], "key": VARIABLE},
        ]})
        self.assertEqual(_trigger()["authenticationRef"], {"name": access["metadata"]["name"]})
        self.assertEqual(_trigger()["metadata"]["authMode"], "bearer")
        (container,) = _backend()["spec"]["containers"]
        self.assertIn({"secretRef": {"name": self.secret["metadata"]["name"], "optional": True}}, container["envFrom"])

    def test_installation_without_these_templates_stays_as_it_is(self):
        (container,) = _backend()["spec"]["containers"]
        required = [s for s in container["envFrom"] if not next(iter(s.values())).get("optional")]
        self.assertEqual(required, [
            {"configMapRef": {"name": "kikokon-config"}}, {"secretRef": {"name": "kikokon-secrets"}},
        ])
        for worker in WORKERS:
            self.assertEqual(_one(_worker(worker), "StatefulSet")["spec"]["replicas"], 1)
        for file, item in _all_objects():
            if item["apiVersion"].startswith("keda.sh/"):
                self.assertIn(file, (SCALER, ACCESS))
        self.assertNotIn(VARIABLE, (OPENSHIFT_DIR / "config-secrets.example.yaml").read_text(encoding="utf-8"))

    def test_filled_copy_cannot_be_committed(self):
        ignored = (REPO_ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
        self.assertIn("openshift/scaling-secret.yaml", ignored)

    def test_volumes_are_kept(self):
        policy = _one(_worker("1"), "StatefulSet")["spec"]["persistentVolumeClaimRetentionPolicy"]
        self.assertEqual(policy, {"whenDeleted": "Retain", "whenScaled": "Retain"})


class ScalingAddressTests(SimpleTestCase):
    def setUp(self):
        self.url = urlsplit(_trigger()["metadata"]["url"])

    def test_address_is_the_backend_service_and_not_the_route(self):
        service = _named(_load("backend-deployment.yaml"), "Service")["kikokon-backend"]
        (port,) = service["spec"]["ports"]
        self.assertEqual(self.url.netloc, f"{service['metadata']['name']}.{NAMESPACE}.svc:{port['port']}")
        self.assertEqual(self.url.scheme, "http")

    def test_backend_answers_the_cluster_only_with_the_host_from_the_guide(self):
        """Echter Django-Start im Profil organisation. Ohne Tabellen gibt es keinen Wert: 503 und nie 0."""
        config = _named(_load("config-secrets.example.yaml"), "ConfigMap")["kikokon-config"]["data"]
        host = "kikokon-backend.<namespace>.svc"
        self.assertIn(host, _guide())
        hosts = config["DJANGO_ALLOWED_HOSTS"]
        with_host = f"{hosts},{host.replace('<namespace>', NAMESPACE)}"
        good, bad = ({"Host": self.url.netloc, "Authorization": f"Bearer {token}"} for token in ("t" * 40, "falsch"))
        calls = [{"path": self.url.path, "headers": headers} for headers in (good, bad)]
        self.assertEqual(self._statuses(calls, {**config, "DJANGO_ALLOWED_HOSTS": with_host}), [503, 401])
        self.assertEqual(self._statuses(calls, config), [400, 400])

    def _statuses(self, calls, config) -> list[int]:
        with tempfile.TemporaryDirectory() as directory:
            key_file = Path(directory, "secrets.key")
            key_file.write_text("testwert-" + "y" * 40, encoding="utf-8")
            with closing(sqlite3.connect(Path(directory, "db.sqlite3"))) as db:
                db.execute("CREATE TABLE probe (id INTEGER)")
                db.commit()
            system = {key: os.environ[key] for key in ("PATH", "SYSTEMROOT", "TEMP") if key in os.environ}
            secrets = {name: f"testwert-{name.lower()}-" + "x" * 32
                       for name in ("DJANGO_SECRET_KEY", "KIKOKON_API_TOKEN", "LITELLM_API_KEY", "WEBHOOK_SECRET")}
            result = subprocess.run(
                [sys.executable, "-c", REQUEST_RUNNER], cwd=BACKEND_DIR, input=json.dumps(calls),
                env={**system, **config, **secrets, VARIABLE: "t" * 40, "KIKOKON_TRUSTED_PROXIES": "",
                     "KIKOKON_SECRETS_KEY_FILE": str(key_file), "KIKOKON_DATA_DIR": directory,
                     "PYTHONIOENCODING": "utf-8"},
                capture_output=True, encoding="utf-8", timeout=120,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        (line,) = [line for line in result.stdout.splitlines() if line.startswith("ERGEBNIS ")]
        return json.loads(line.removeprefix("ERGEBNIS "))

    @override_settings(KIKOKON_SCALING_TOKEN="testwert")
    def test_answer_has_a_number_where_the_trigger_looks(self):
        workers = [SimpleNamespace(pk=int(worker_id)) for worker_id in WORKERS.values()]
        with patch.object(worker_scaling, "_checked", return_value=(None, {w.pk: i for i, w in enumerate(workers)})):
            answer = Client().get(self.url.path, headers={"Authorization": "Bearer testwert"})
        self.assertEqual(answer.status_code, 200)
        values = [answer.json()[_trigger(worker)["metadata"]["valueLocation"]] for worker in WORKERS]
        self.assertEqual(values, [0, 1])


class ScalingGuideTests(SimpleTestCase):
    def test_guide_leads_from_the_secret_to_the_way_back(self):
        guide = _guide()
        steps = [guide.index(text) for text in (
            "**Einrichten**", "scaling-secret.yaml\n", "openshift/worker-scaledobject.yaml", "**Wartezeiten**", "**Grenzen**",
            "**Skalieren ausschalten**", "oc delete scaledobject", "oc scale statefulset -l", "**Fehlersuche**", "**Geprüfte Versionen**",
        )]
        self.assertEqual(steps, sorted(steps))
        for fragment in ("WORKER_ID", "worker_3", "minReplicaCount", "TERMINATION_GRACE_SEC", "openshift-keda", "2.20",
                         "https://keda.sh/docs/2.20/", "metrics-api", "503", "401", "PAUSE_SCALE_IN=false", "2.21.0", "erst ab KEDA 2.18.0", "installPlanApproval", "Offen für die Abnahme"):
            with self.subTest(fragment=fragment):
                self.assertIn(fragment, guide)

    def test_times_in_the_guide_match_the_template(self):
        spec = _scaled("1")["spec"]
        guide = _guide()
        self.assertIn(f"alle {spec['pollingInterval']} Sekunden", guide)
        self.assertIn(f"{spec['cooldownPeriod'] // 60} Minuten", guide)

    def test_network_rule_in_the_guide_lets_only_keda_reach_the_backend(self):
        (rule,) = [doc for doc in map(yaml.safe_load, re.findall(r"```yaml\n(.*?)```", _guide(), re.DOTALL))
                   if doc["kind"] == "NetworkPolicy"]
        self.assertTrue(_matches(rule["spec"]["podSelector"]["matchLabels"], _backend()["metadata"]["labels"]))
        self.assertFalse(_matches(rule["spec"]["podSelector"]["matchLabels"],
                                  _one(_worker("1"), "StatefulSet")["spec"]["template"]["metadata"]["labels"]))
        self.assertEqual(rule["spec"]["policyTypes"], ["Ingress"])
        self.assertEqual(rule["spec"]["ingress"], [{
            "from": [{"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "openshift-keda"}}}],
            "ports": [{"port": 8000, "protocol": "TCP"}],
        }])

    def test_compose_offers_the_variable_as_optional(self):
        template = (REPO_ROOT / "deploy" / "compose.env.example").read_text(encoding="utf-8")
        self.assertIn(f"\n{VARIABLE}=\n", template)
        for name in ("docker-compose.portainer.yml", "docker/docker-compose.yml"):
            with self.subTest(name=name):
                compose = yaml.safe_load((REPO_ROOT / name).read_text(encoding="utf-8"))
                self.assertIn(f"{VARIABLE}=${{{VARIABLE}:-}}", compose["services"]["backend"]["environment"])
