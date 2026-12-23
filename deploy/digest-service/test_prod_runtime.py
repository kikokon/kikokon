from contextlib import ExitStack
import json
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

from digest_service import DeployError
from portainer_prod import ProdProfile
from prod_runtime import ProdRuntimeVerifier


REPOSITORIES = ("forgejo.example.test/team/backend", "forgejo.example.test/team/frontend")
TARGET = {
    name: f"{repository}@sha256:{digit * 64}"
    for name, repository, digit in zip(("backend", "frontend"), REPOSITORIES, "ab")
}
IDS = {"backend": "1" * 64, "frontend": "2" * 64}
CONFIGS = {"backend": "sha256:" + "3" * 64, "frontend": "sha256:" + "4" * 64}
NETWORK = "threadweaver-pi_default"
NETWORK_ID = "5" * 64
START = "2026-12-07T08:01:00Z"
HOST = SimpleNamespace(nodename="test-prod-pi", sysname="Linux", machine="aarch64")


class ProdRuntimeTests(unittest.TestCase):
    def setUp(self):
        profile = ProdProfile(
            stage_id="11111111-1111-4111-8111-111111111111",
            stack_id=17, endpoint_id=3, entry_point="compose.yml",
            origin="https://portainer.example.test", repositories=REPOSITORIES,
            template="services:\n  backend:\n    image: ${TW_BACKEND_PIN}\n"
            "  frontend:\n    image: ${TW_FRONTEND_PIN}\n",
            environment=(),
        )
        self.containers = {}
        self.container_prefix = "kikokon"
        self.images = {}
        for name in IDS:
            network = "host" if name == "backend" else NETWORK
            self.containers[name] = {
                "Id": IDS[name], "Name": "/kikokon-" + name, "Image": CONFIGS[name],
                "Config": {
                    "Image": TARGET[name], "Env": ["PORT=8008"] if name == "backend" else [],
                    "Labels": {
                        "com.docker.compose.project": "threadweaver-pi",
                        "com.docker.compose.service": name,
                        "com.centurylinklabs.watchtower.enable": "false",
                    },
                },
                "HostConfig": {"NetworkMode": network},
                "NetworkSettings": {
                    "Networks": {network: {"NetworkID": NETWORK_ID}},
                    "Ports": {"80/tcp": [{"HostIp": "0.0.0.0", "HostPort": "3080"}]},
                },
                "State": {
                    "Status": "running", "Running": True, "Paused": False,
                    "Restarting": False, "Dead": False, "StartedAt": START,
                },
            }
            self.images[name] = {
                "Id": CONFIGS[name], "Os": "linux", "Architecture": "arm64", "RepoDigests": [TARGET[name]],
                "Descriptor": {
                    "mediaType": "application/vnd.oci.image.manifest.v1+json",
                    "digest": TARGET[name].split("@")[1],
                },
            }
        self.network = {
            "Id": NETWORK_ID, "Name": NETWORK, "Driver": "bridge", "Scope": "local",
            "Labels": {"com.docker.compose.project": "threadweaver-pi", "com.docker.compose.network": "default"},
        }
        self.docker = Mock(side_effect=self.inspect)
        patches = ExitStack()
        self.addCleanup(patches.close)
        docker = patches.enter_context(patch("prod_runtime.Docker", return_value=self.docker))
        self.host = patches.enter_context(patch("prod_runtime.os.uname", return_value=HOST))
        self.http = patches.enter_context(patch("prod_runtime.http.client.HTTPConnection"))
        self.http.return_value.getresponse.side_effect = [
            self.response(body=b'{"status":"ok","service":"KIKokon Backend","instance_mode":"raspberry-pi"}'),
            self.response(content_type="text/html", body=b"<!doctype html>"),
        ]
        self.verifier = ProdRuntimeVerifier(profile, hostname=HOST.nodename)
        docker_config = docker.call_args.args[0]
        self.assertEqual(docker_config.docker_binary, "/usr/bin/docker")
        self.assertEqual(docker_config.docker_socket, "/var/run/docker.sock")

    @staticmethod
    def response(status=200, *, content_type="application/json", body=b""):
        response = Mock(status=status)
        response.getheader.return_value = content_type
        response.read.return_value = body
        return response

    def inspect(self, kind, operation, ref):
        self.assertEqual(operation, "inspect")
        if kind == "network":
            self.assertEqual(ref, NETWORK)
            record = self.network
        elif kind == "container":
            records = {f"{self.container_prefix}-{name}": item for name, item in self.containers.items()}
            if ref not in records:
                raise DeployError(502, "docker_command_failed")
            record = records[ref]
        else:
            self.assertEqual(kind, "image")
            record = {CONFIGS[name]: item for name, item in self.images.items()}[ref]
        return json.dumps([record])

    def test_verifies_both_pinned_instances_around_direct_loopback_checks(self):
        timeline = Mock()
        timeline.attach_mock(self.docker, "docker")
        timeline.attach_mock(self.http, "http")
        self.assertEqual(self.verifier.verify(TARGET, CONFIGS), {
            name: {"image_id": CONFIGS[name], "container_id": IDS[name], "started_at": START}
            for name in IDS
        })
        snapshot = [
            call.docker("network", "inspect", NETWORK),
            call.docker("container", "inspect", "kikokon-backend"),
            call.docker("image", "inspect", CONFIGS["backend"]),
            call.docker("container", "inspect", "kikokon-frontend"),
            call.docker("image", "inspect", CONFIGS["frontend"]),
        ]
        self.assertEqual(timeline.mock_calls[0:5], snapshot)
        self.assertEqual(timeline.mock_calls[-5:], snapshot)
        self.assertEqual(self.http.call_args_list, [
            call("127.0.0.1", 8008, timeout=3), call("127.0.0.1", 3080, timeout=3),
        ])
        self.assertEqual(self.http.return_value.request.call_args_list, [
            call("GET", "/api/v1/health"), call("GET", "/"),
        ])

    def rejected(self, code, images=TARGET, config_digests=CONFIGS):
        with self.assertRaises(DeployError) as raised:
            self.verifier.verify(images, config_digests)
        self.assertEqual(str(raised.exception), code)

    def test_accepts_legacy_container_names_until_stack_switch(self):
        # TW-491-Übergang: Der Portainer-Stack behält die alten Containernamen bis zur PO-Freigabe.
        self.container_prefix = "threadweaver"
        for name, item in self.containers.items():
            item["Name"] = "/threadweaver-" + name
        self.assertTrue(self.verifier.verify(TARGET, CONFIGS))
        self.assertIn(call("container", "inspect", "kikokon-backend"), self.docker.call_args_list)
        self.assertIn(call("container", "inspect", "threadweaver-backend"), self.docker.call_args_list)

    def test_accepts_legacy_backend_during_upgrade_or_rollback(self):
        self.http.return_value.getresponse.side_effect = [
            self.response(body=b'{"status":"ok","service":"ThreadWeaver Backend","instance_mode":"raspberry-pi"}'),
            self.response(content_type="text/html", body=b"<!doctype html>"),
        ]
        self.assertTrue(self.verifier.verify(TARGET, CONFIGS))

    def test_refuses_wrong_host_before_inspection(self):
        for field, value in (("nodename", "another-pi"), ("sysname", "Darwin"), ("machine", "x86_64")):
            with self.subTest(field=field):
                self.host.return_value = SimpleNamespace(**(vars(HOST) | {field: value}))
                self.rejected("prod_host_mismatch")
        self.docker.assert_not_called()
        self.http.assert_not_called()

    def test_rejects_unpinned_refs_and_invalid_config_digest_pairs_before_inspection(self):
        self.rejected("invalid_prod_images", TARGET | {"backend": REPOSITORIES[0] + ":latest"})
        self.rejected("invalid_prod_images", TARGET | {"frontend": TARGET["backend"]})
        self.rejected("invalid_prod_config_digests", config_digests={"backend": CONFIGS["backend"]})
        self.rejected("invalid_prod_config_digests", config_digests=CONFIGS | {"backend": "sha256:123"})
        self.docker.assert_not_called()
        self.http.assert_not_called()

    def test_rejects_wrong_stack_service_and_watchtower_label(self):
        labels = self.containers["backend"]["Config"]["Labels"]
        for label, wrong in (
            ("com.docker.compose.project", "another-stack"),
            ("com.docker.compose.service", "frontend"),
            ("com.centurylinklabs.watchtower.enable", "true"),
            ("com.centurylinklabs.watchtower.enable", None),
        ):
            with self.subTest(label=label, wrong=wrong), patch.dict(labels):
                if wrong is None:
                    del labels[label]
                else:
                    labels[label] = wrong
                self.rejected("runtime_not_verified")
        self.http.assert_not_called()

    def test_rejects_wrong_container_ref_config_id_and_state(self):
        backend = self.containers["backend"]
        for record, changes in (
            (backend, {"Name": "/another-backend"}),
            (backend, {"Id": "invalid"}),
            (backend, {"Image": CONFIGS["frontend"]}),
            (backend["Config"], {"Image": TARGET["frontend"]}),
            (backend["Config"], {"Env": ["PORT=9999"]}),
            (backend["State"], {"Running": False}),
            (backend["State"], {"Paused": True}),
            (backend["State"], {"Restarting": True}),
            (backend["State"], {"StartedAt": ""}),
            (backend["State"], {"Health": {"Status": "unhealthy"}}),
        ):
            with self.subTest(changes=changes), patch.dict(record, changes):
                self.rejected("runtime_not_verified")
        self.http.assert_not_called()

    def test_rejects_wrong_image_architecture_os_pin_or_config(self):
        frontend = self.images["frontend"]
        for changes in (
            {"Architecture": "amd64"},
            {"Os": "windows"},
            {"RepoDigests": [TARGET["backend"]]},
            {"Id": CONFIGS["backend"]},
            {"Descriptor": {"mediaType": "application/vnd.oci.image.index.v1+json",
                            "digest": TARGET["frontend"].split("@")[1]}},
        ):
            with self.subTest(changes=changes), patch.dict(frontend, changes):
                self.rejected("image_not_verified")
        self.http.assert_not_called()

    def test_rejects_unexpected_networks_and_frontend_port(self):
        backend = self.containers["backend"]
        frontend = self.containers["frontend"]
        for record, changes in (
            (self.network["Labels"], {"com.docker.compose.project": "another-stack"}),
            (backend["HostConfig"], {"NetworkMode": "bridge"}),
            (frontend["HostConfig"], {"NetworkMode": "host"}),
            (frontend["NetworkSettings"]["Networks"][NETWORK], {"NetworkID": "6" * 64}),
            (frontend["NetworkSettings"]["Networks"], {"another-network": {}}),
            (frontend["NetworkSettings"], {"Ports": {"80/tcp": [{"HostIp": "192.0.2.1", "HostPort": "3080"}]}}),
        ):
            with self.subTest(changes=changes), patch.dict(record, changes):
                self.rejected("runtime_not_verified")
        self.http.assert_not_called()

    def test_backend_requires_healthy_pi_response_and_rejects_redirect(self):
        for response in (
            self.response(302),
            self.response(503),
            self.response(body=b'{"status":"ok","service":"KIKokon Backend","instance_mode":"imac"}'),
            self.response(body=b'{"status":"unhealthy"}'),
            self.response(body=b"invalid JSON"),
            TimeoutError(),
        ):
            with self.subTest(response=response):
                self.http.reset_mock()
                self.http.return_value.getresponse.side_effect = [response]
                self.rejected("probe_failed")
                self.http.assert_called_once_with("127.0.0.1", 8008, timeout=3)
                self.http.return_value.close.assert_called_once()

    def test_frontend_must_serve_html_and_rejects_redirect(self):
        for response in (
            self.response(301), self.response(500), self.response(body=b"not html"),
            self.response(content_type="text/html"), ConnectionError(),
        ):
            with self.subTest(response=response):
                self.http.reset_mock()
                self.http.return_value.getresponse.side_effect = [
                    self.response(body=b'{"status":"ok","service":"KIKokon Backend","instance_mode":"raspberry-pi"}'),
                    response,
                ]
                self.rejected("probe_failed")
                self.assertEqual(self.http.call_count, 2)
                self.assertEqual(self.http.return_value.close.call_count, 2)

    def test_rejects_replaced_restarted_or_stopped_container_during_health_checks(self):
        backend = self.containers["backend"]
        state = backend["State"]
        for record, changes in (
            (backend, {"Id": "7" * 64}),
            (state, {"StartedAt": "2026-12-07T08:02:00Z"}),
            (state, {"Running": False}),
        ):
            with self.subTest(changes=changes), patch.dict(record):
                responses = self.http.return_value.getresponse
                responses.side_effect = None

                def respond():
                    if self.http.call_args.args[1] == 8008:
                        return self.response(body=b'{"status":"ok","service":"KIKokon Backend","instance_mode":"raspberry-pi"}')
                    record.update(changes)
                    return self.response(content_type="text/html", body=b"<!doctype html>")

                responses.side_effect = respond
                self.rejected("runtime_not_verified")
