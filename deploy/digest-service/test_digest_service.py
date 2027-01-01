import copy
from contextlib import closing, redirect_stderr, redirect_stdout
import hmac
import io
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from digest_service import Config, DeployError, Docker, Service, make_server


STAGE = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
RELEASE = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
DEPLOYMENT = "cccccccc-cccc-4ccc-8ccc-cccccccccccc"
NAMESPACE = "tw155-test"
TOKEN = "fixture-token-with-at-least-32-characters"


def image_id(character):
    return "sha256:" + character * 64


def config_data():
    return {
        "stage_id": STAGE,
        "role": "TEST",
        "namespace": NAMESPACE,
        "platform": "linux/amd64",
        "docker_binary": "/test/bin/docker",
        "docker_socket": "/test/docker.sock",
        "components": {
            name: {
                "repository": f"registry.test/team/{name}",
                "args": ["serve"],
                "env": {"STAGE": "test"},
                "ports": {"8080": host_port},
                "probe": ["healthcheck", "--ready"],
            }
            for name, host_port in (("web", 31081), ("api", 31082))
        },
    }


def request():
    return {
        "deployment_id": DEPLOYMENT,
        "release_id": RELEASE,
        "stage_id": STAGE,
        "role": "TEST",
        "images": {
            name: f"registry.test/team/{name}@{image_id(digest)}"
            for name, digest in (("api", "a"), ("web", "b"))
        },
    }


class FakeDocker:
    def __init__(self):
        self.calls = []
        self.images = {}
        self.containers = {}
        self.fail_pull = None
        self.fail_create = None
        self.fail_probe = None
        self.after_probe = None
        self.bad_digest = None
        self.wrong_image = None
        self.index = None
        self.manifest_overrides = {}
        self.wrong_local_id = None
        self.network_label = STAGE
        self.counter = 0

    def __call__(self, *args):
        self.calls.append(args)
        match args:
            case ("network", "inspect", name):
                return json.dumps([{
                    "Name": name, "Id": "f" * 64, "Driver": "bridge", "Internal": True,
                    "Labels": {"io.threadweaver.digest-stage": self.network_label},
                }])
            case ("manifest", "inspect", *options):
                ref = options[-1]
                name = ref.split("@")[0].rsplit("/", 1)[1]
                return json.dumps(self.manifest_overrides.get(name, {
                    "schemaVersion": 2,
                    "mediaType": (
                        "application/vnd.oci.image.manifest.v1+json" if name == "api"
                        else "application/vnd.docker.distribution.manifest.v2+json"
                    ),
                    "config": {"digest": image_id("1" if name == "api" else "2")},
                }))
            case ("image", "pull", "--platform", "linux/amd64", ref):
                name = ref.split("@")[0].rsplit("/", 1)[1]
                if name == self.fail_pull:
                    raise DeployError(502, "docker_command_failed")
                local_id = image_id("1" if name == "api" else "2")
                self.images[ref] = {
                    "Id": image_id("9") if name == self.wrong_local_id else local_id,
                    "RepoDigests": [] if name == self.bad_digest else [ref],
                    "Os": "linux", "Architecture": "amd64",
                }
                if name == self.index:
                    self.images[ref]["Descriptor"] = {
                        "mediaType": "application/vnd.oci.image.index.v1+json",
                        "digest": ref.split("@")[1],
                    }
                return ""
            case ("image", "inspect", ref):
                return json.dumps([self.images[ref]])
            case ("container", "ls", "--all", "--no-trunc", "--filter", pattern, "--format", "{{.ID}}"):
                name = pattern.removeprefix("name=^/").removesuffix("$")
                return next(
                    (item["Id"] for item in self.containers.values() if item["Name"] == "/" + name),
                    "",
                )
            case ("container", "inspect", container_id):
                return json.dumps([self.containers[container_id]])
            case ("container", "rm", "--force", container_id):
                del self.containers[container_id]
                return ""
            case ("container", "create", *options):
                name = options[options.index("--name") + 1]
                if name == self.fail_create:
                    raise DeployError(502, "docker_command_failed")
                self.counter += 1
                container_id = f"{self.counter:064x}"
                labels = dict(options[i + 1].split("=", 1) for i, opt in enumerate(options) if opt == "--label")
                pinned_id = next(opt for opt in options if opt.startswith("sha256:"))
                self.containers[container_id] = {
                    "Id": container_id, "Name": "/" + name,
                    "Image": image_id("9") if name == self.wrong_image else pinned_id,
                    "Config": {"Labels": labels}, "State": {"Running": False},
                    "NetworkSettings": {"Networks": {
                        f"{NAMESPACE}-net": {"NetworkID": options[options.index("--network") + 1]},
                    }},
                }
                return container_id + "\n"
            case ("container", "start", container_id):
                self.containers[container_id]["State"] = {
                    "Running": True, "StartedAt": "2026-01-01T00:00:00.000000000Z",
                }
                return ""
            case ("container", "exec", container_id, "healthcheck", "--ready"):
                if self.containers[container_id]["Name"] == self.fail_probe:
                    raise DeployError(502, "docker_command_failed")
                if self.after_probe:
                    self.after_probe(container_id)
                return ""
            case _:
                raise AssertionError(args)


class DeploymentTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.state = Path(directory.name)
        self.config = Config.from_dict(config_data())
        self.docker = FakeDocker()
        self.service = Service(self.config, self.state, self.docker)

    def rejected(self, body, status, code, service=None):
        with self.assertRaises(DeployError) as error:
            (service or self.service).deploy(body)
        self.assertEqual((error.exception.status, str(error.exception)), (status, code))

    def mutations(self):
        return [args for args in self.docker.calls if args[1] in {"rm", "create", "start"}]

    def test_request_rejects_extra_targets_bad_ids_role_and_image_refs(self):
        invalid = (
            ("docker_host", "tcp://foreign:2375"), ("insecure_registry", "registry.test"),
            ("release_id", "not-a-uuid"),
            ("stage_id", RELEASE), ("role", "PROD"), ("images", {"web": request()["images"]["web"]}),
            ("images", {**request()["images"], "worker": request()["images"]["web"]}),
            ("images", {**request()["images"], "web": "registry.test/team/web:latest"}),
            ("images", {**request()["images"], "web": "registry.test/team/web:latest@" + image_id("b")}),
            ("images", {**request()["images"], "web": "other.test/team/web@" + image_id("b")}),
        )
        for field, value in invalid:
            with self.subTest(field=field, value=value):
                self.rejected({**request(), field: value}, 400, "invalid_request")
        self.assertEqual(self.docker.calls, [])

    def test_complete_set_is_pulled_before_changes_then_pinned_and_probed(self):
        body = request()
        response = self.service.deploy(body)
        self.assertEqual(response, {
            **{key: value for key, value in body.items() if key != "images"},
            "status": "SUCCEEDED", "deployed_images": body["images"],
        })
        calls = self.docker.calls
        first_mutation = calls.index(self.mutations()[0])
        first_pull = next(i for i, args in enumerate(calls) if args[:2] == ("image", "pull"))
        for ref in body["images"].values():
            self.assertLess(calls.index(("manifest", "inspect", ref)), first_pull)
            self.assertNotIn("Descriptor", self.docker.images[ref])
            self.assertLess(calls.index(("image", "inspect", ref)), first_mutation)
        creates = [args for args in self.mutations() if args[1] == "create"]
        self.assertEqual({args[-2] for args in creates}, {image_id("1"), image_id("2")})
        self.assertTrue(all("--pull=never" in args for args in creates))
        self.assertTrue(all("127.0.0.1:" in " ".join(args) for args in creates))
        self.assertEqual(sum(args[:2] == ("container", "exec") for args in calls), 2)

    def test_later_pull_or_digest_failure_leaves_existing_set_unchanged(self):
        self.service.deploy(request())
        before = copy.deepcopy(self.docker.containers)
        target = {**request(), "deployment_id": RELEASE}
        for field, code in (("fail_pull", "docker_command_failed"), ("bad_digest", "image_not_verified")):
            with self.subTest(field=field):
                self.docker.images.clear()
                setattr(self.docker, field, "web")
                self.docker.calls.clear()
                self.rejected(target, 502, code)
                self.assertEqual(self.mutations(), [])
                self.assertEqual(self.docker.containers, before)
                setattr(self.docker, field, None)

    def test_foreign_container_with_matching_name_is_never_mutated(self):
        container_id = "8" * 64
        self.docker.containers[container_id] = {
            "Id": container_id, "Name": f"/{NAMESPACE}-web", "Config": {"Labels": {}},
        }
        original = copy.deepcopy(self.docker.containers)
        self.rejected(request(), 409, "container_conflict")
        self.assertEqual(self.mutations(), [])
        self.assertEqual(self.docker.containers, original)

    def test_foreign_network_is_rejected_before_docker_mutation(self):
        self.docker.network_label = RELEASE
        self.rejected(request(), 409, "network_conflict")
        self.assertEqual(self.docker.calls, [("network", "inspect", f"{NAMESPACE}-net")])

    def test_registry_index_is_rejected_when_docker_reports_descriptor(self):
        self.docker.index = "web"
        self.rejected(request(), 502, "image_not_verified")
        self.assertEqual(self.mutations(), [])

    def test_registry_index_is_rejected_before_any_pull_without_local_descriptor(self):
        for media_type in (
            "application/vnd.oci.image.index.v1+json",
            "application/vnd.docker.distribution.manifest.list.v2+json",
        ):
            with self.subTest(media_type=media_type):
                self.docker.manifest_overrides["web"] = {
                    "schemaVersion": 2, "mediaType": media_type, "manifests": [],
                }
                self.rejected(request(), 502, "image_not_verified")
        self.assertEqual(self.docker.images, {})
        self.assertFalse(any(args[:2] == ("image", "pull") for args in self.docker.calls))
        self.assertEqual(self.mutations(), [])

    def test_invalid_manifest_shape_and_config_digest_are_rejected_before_pull(self):
        for manifest in (
            [],
            {"config": {"digest": image_id("2")}},
            {"mediaType": [], "config": {"digest": image_id("2")}},
            {"mediaType": "application/vnd.oci.image.manifest.v1+json", "config": None},
            {"mediaType": "application/vnd.oci.image.manifest.v1+json", "config": {"digest": "sha256:bad"}},
        ):
            with self.subTest(manifest=manifest):
                self.docker.manifest_overrides["web"] = manifest
                self.rejected(request(), 502, "image_not_verified")
        self.assertFalse(any(args[:2] == ("image", "pull") for args in self.docker.calls))
        self.assertEqual(self.mutations(), [])

    def test_matching_repo_digest_with_wrong_local_config_id_is_rejected(self):
        self.docker.wrong_local_id = "web"
        self.rejected(request(), 502, "image_not_verified")
        self.assertEqual(self.mutations(), [])

    def test_insecure_manifest_inspect_is_enabled_only_for_exact_configured_registry(self):
        data = config_data()
        data["insecure_registry"] = "registry.test:5443"
        data["components"]["api"]["repository"] = "registry.test:5443/team/api"
        body = request()
        body["images"]["api"] = "registry.test:5443/team/api@" + image_id("a")
        service = Service(Config.from_dict(data), self.state, self.docker)
        self.assertEqual(service.deploy(body)["status"], "SUCCEEDED")
        self.assertIn(("manifest", "inspect", "--insecure", body["images"]["api"]), self.docker.calls)
        self.assertIn(("manifest", "inspect", body["images"]["web"]), self.docker.calls)

    def test_invalid_insecure_registry_configuration_is_rejected(self):
        for registry in ("https://registry.test", "registry.test/team", "other.test", "registry.test:5443", True):
            with self.subTest(registry=registry):
                with self.assertRaisesRegex(ValueError, "insecure_registry"):
                    Config.from_dict({**config_data(), "insecure_registry": registry})

    def test_conflict_after_name_preflight_cannot_start_foreign_id(self):
        foreign = {
            "Id": "8" * 64, "Name": f"/{NAMESPACE}-api", "Config": {"Labels": {}},
        }

        def colliding_docker(*args):
            if args[:2] == ("container", "create"):
                self.docker.calls.append(args)
                self.docker.containers[foreign["Id"]] = foreign
                return foreign["Id"]
            return self.docker(*args)

        service = Service(self.config, self.state, colliding_docker)
        self.rejected(request(), 409, "container_conflict", service)
        self.assertEqual([args[1] for args in self.mutations()], ["create"])

    def test_create_failure_can_resume_only_with_same_binding(self):
        self.docker.fail_create = f"{NAMESPACE}-web"
        self.rejected(request(), 502, "docker_command_failed")
        api = next(iter(self.docker.containers))
        restarted = Service(self.config, self.state, self.docker)
        self.rejected({**request(), "release_id": STAGE}, 409, "deployment_conflict", restarted)
        self.docker.fail_create = None
        self.assertEqual(restarted.deploy(request())["status"], "SUCCEEDED")
        self.assertIn(api, self.docker.containers)
        self.assertNotIn(("container", "rm", "--force", api), self.docker.calls)

    def test_wrong_actual_image_and_failed_probe_prevent_success(self):
        self.docker.wrong_image = f"{NAMESPACE}-web"
        self.rejected(request(), 502, "runtime_not_verified")
        self.docker.wrong_image = None
        self.docker.fail_probe = f"/{NAMESPACE}-web"
        self.rejected(request(), 502, "probe_failed")
        self.docker.fail_probe = None
        self.assertEqual(self.service.deploy(request())["status"], "SUCCEEDED")

    def test_post_probe_runtime_drift_prevents_success(self):
        def stop_after_probe(container_id):
            self.docker.containers[container_id]["State"]["Running"] = False

        self.docker.after_probe = stop_after_probe
        self.rejected(request(), 502, "runtime_not_verified")

    def test_same_container_restart_invalidates_probe(self):
        def restart_after_probe(container_id):
            self.docker.containers[container_id]["State"]["StartedAt"] = "2026-01-01T00:00:01.000000000Z"

        self.docker.after_probe = restart_after_probe
        self.rejected(request(), 502, "runtime_not_verified")

    def test_old_incomplete_deployment_cannot_replace_newer_deployment(self):
        self.docker.fail_create = f"{NAMESPACE}-web"
        self.rejected(request(), 502, "docker_command_failed")
        self.docker.fail_create = None
        self.service.deploy({**request(), "deployment_id": RELEASE})
        self.docker.calls.clear()
        self.rejected(request(), 409, "deployment_superseded")
        self.assertEqual(self.docker.calls, [])

    def test_successful_replay_has_fresh_probes_and_is_read_only_on_drift(self):
        expected = self.service.deploy(request())
        restarted = Service(self.config, self.state, self.docker)
        self.docker.calls.clear()
        self.assertEqual(restarted.deploy(request()), expected)
        self.assertEqual(sum(args[:2] == ("manifest", "inspect") for args in self.docker.calls), 2)
        self.assertEqual(sum(args[:2] == ("container", "exec") for args in self.docker.calls), 2)
        self.assertEqual(self.mutations(), [])
        self.assertFalse(any(args[:2] == ("image", "pull") for args in self.docker.calls))
        self.docker.calls.clear()
        next(iter(self.docker.containers.values()))["State"]["Running"] = False
        self.rejected(request(), 409, "runtime_not_verified", restarted)
        self.assertEqual(self.mutations(), [])
        self.rejected({**request(), "release_id": STAGE}, 409, "deployment_conflict", restarted)

    def test_lock_rejects_simultaneous_service_instance(self):
        entered = threading.Event()
        release = threading.Event()
        errors = []

        def blocked_docker(*args):
            if args[:2] == ("image", "pull"):
                entered.set()
                if not release.wait(5):
                    raise AssertionError("test lock wait timed out")
            return self.docker(*args)

        def deploy_first():
            try:
                Service(self.config, self.state, blocked_docker).deploy(request())
            except Exception as error:
                errors.append(error)

        worker = threading.Thread(target=deploy_first)
        worker.start()
        try:
            self.assertTrue(entered.wait(5))
            self.rejected({**request(), "deployment_id": RELEASE}, 409, "deployment_busy")
        finally:
            release.set()
            worker.join(5)
        self.assertFalse(worker.is_alive())
        self.assertEqual(errors, [])

    def http_post(self, *, method="POST"):
        with patch("socketserver.TCPServer.__init__", return_value=None) as bind:
            server = make_server(self.service, TOKEN, 8765)
        bind.assert_called_once()
        address, handler = bind.call_args.args
        self.assertEqual(address, ("127.0.0.1", 8765))

        def post(body, token=TOKEN, path="/deploy"):
            payload = body.encode()
            headers = (
                f"{method} {path} HTTP/1.1\r\nAuthorization: Bearer {token}\r\n"
                f"Content-Type: application/json\r\nContent-Length: {len(payload)}\r\n\r\n"
            ).encode()
            connection = Mock()
            connection.makefile.return_value = io.BytesIO(headers + payload)
            handler(connection, address, server)
            written = b"".join(call.args[0] for call in connection.sendall.call_args_list)
            headers, _, body = written.partition(b"\r\n\r\n")
            return int(headers.split()[1]), json.loads(body) if body.startswith(b"{") else None

        return post

    def test_authenticated_status_after_restart_only_inspects_verified_runtime(self):
        body = {**request(), "deployment_id": "42"}
        expected = self.service.deploy(body)
        self.service = Service(self.config, self.state, self.docker)
        get = self.http_post(method="GET")
        path = "/deploy/42"
        self.docker.calls.clear()
        self.assertEqual(get("", "wrong", path)[0], 401)
        self.assertEqual(get("", path="/deploy/43")[0], 404)
        self.assertEqual(get("", path="/deploy/042")[0], 404)
        self.assertEqual(self.docker.calls, [])
        self.assertEqual(get("", path=path), (200, expected))
        self.assertTrue(self.docker.calls)
        self.assertTrue(all(call[1] in ("ls", "inspect") for call in self.docker.calls))
        ref = body["images"]["api"]
        self.docker.images[ref]["RepoDigests"] = []
        self.assertEqual(get("", path=path), (409, {"error": "image_not_verified"}))
        self.docker.images[ref]["RepoDigests"] = [ref]
        next(iter(self.docker.containers.values()))["State"]["StartedAt"] = "2026-01-02T00:00:00Z"
        self.assertEqual(get("", path=path)[0], 409)

    def test_status_of_incomplete_rollout_stays_pending_even_with_matching_images(self):
        body = request()
        self.docker.fail_probe = f"/{NAMESPACE}-web"
        self.rejected(body, 502, "probe_failed")
        self.docker.calls.clear()
        get = self.http_post(method="GET")
        self.assertEqual(get("", path=f"/deploy/{DEPLOYMENT}"), (200, {**body, "status": "PENDING"}))
        self.assertEqual(self.docker.calls, [])

    def test_status_rejects_superseded_id_even_when_images_are_identical(self):
        self.service.deploy(request())
        self.service.deploy({**request(), "deployment_id": RELEASE})
        self.docker.calls.clear()
        get = self.http_post(method="GET")
        self.assertEqual(get("", path=f"/deploy/{DEPLOYMENT}")[0], 409)
        self.assertEqual(self.docker.calls, [])

    def test_status_leaves_old_database_schema_and_payload_untouched(self):
        body = request()
        db_path = self.state / "deployments.sqlite3"
        (self.state / "deploy.lock").touch()
        # „with connect()“ beendet nur die Transaktion; closing() schließt auch die Verbindung
        with closing(sqlite3.connect(db_path)) as db, db:
            db.execute(
                "CREATE TABLE deployments "
                "(id TEXT PRIMARY KEY, payload TEXT NOT NULL, succeeded INTEGER NOT NULL DEFAULT 0)"
            )
            db.execute("INSERT INTO deployments VALUES (?, ?, ?)", (DEPLOYMENT, json.dumps(body), 1))
        original = db_path.read_bytes()
        get = self.http_post(method="GET")
        self.assertEqual(get("", path=f"/deploy/{DEPLOYMENT}")[0], 409)
        self.assertEqual(db_path.read_bytes(), original)
        self.assertEqual(self.docker.calls, [])
        self.assertEqual(self.service.deploy({**body, "deployment_id": RELEASE})["status"], "SUCCEEDED")
        self.assertEqual(get("", path=f"/deploy/{RELEASE}")[0], 200)

    def test_http_auth_exact_payload_and_no_request_logging(self):
        post = self.http_post()
        payload = json.dumps(request())
        with patch("digest_service.hmac.compare_digest", wraps=hmac.compare_digest) as compare:
            self.assertEqual(post(payload, "wrong")[0], 401)
            self.assertEqual(compare.call_count, 1)
        self.assertEqual(post(payload[:-1] + ', "role": "TEST"}')[0], 400)
        self.assertEqual(self.docker.calls, [])
        self.assertEqual(post(payload)[0], 200)
        with redirect_stdout(io.StringIO()) as stdout, redirect_stderr(io.StringIO()) as stderr:
            self.assertEqual(post(payload, path=f"/{TOKEN}"), (404, {"error": "not_found"}))
        self.assertEqual(stdout.getvalue() + stderr.getvalue(), "")

    def test_http_accepts_decimal_deployment_id_and_preserves_its_binding(self):
        post = self.http_post()
        for deployment_id in ("1", "9223372036854775807"):
            with self.subTest(deployment_id=deployment_id):
                body = {**request(), "deployment_id": deployment_id}
                payload = json.dumps(body)
                expected = {
                    **{key: value for key, value in body.items() if key != "images"},
                    "status": "SUCCEEDED", "deployed_images": body["images"],
                }
                self.assertEqual(post(payload), (200, expected))
                self.assertEqual(post(payload), (200, expected))
                self.docker.calls.clear()
                self.assertEqual(
                    post(json.dumps({**body, "release_id": STAGE})),
                    (409, {"error": "deployment_conflict"}),
                )
                self.assertEqual(self.docker.calls, [])

    def test_http_rejects_noncanonical_or_out_of_range_decimal_ids(self):
        post = self.http_post()
        invalid = (
            ("deployment_id", value) for value in (
                1, 1.0, True, None, "", "+1", "-1", "01", "0", " 1", "1\n", "１",
                "9223372036854775808", "1" * 5000,
            )
        )
        for field, value in (*invalid, ("release_id", "1"), ("stage_id", "1")):
            with self.subTest(field=field, value=repr(value)[:80]):
                self.assertEqual(
                    post(json.dumps({**request(), field: value})),
                    (400, {"error": "invalid_request"}),
                )
        self.assertEqual(self.docker.calls, [])

    def test_lock_is_respected_across_processes(self):
        program = (
            "import fcntl, sys\n"
            "with open(sys.argv[1], 'a') as lock:\n"
            "    fcntl.flock(lock, fcntl.LOCK_EX)\n"
            "    print('locked', flush=True)\n"
            "    sys.stdin.read()\n"
        )
        with subprocess.Popen(
            [sys.executable, "-B", "-c", program, str(self.state / "deploy.lock")],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
        ) as holder:
            try:
                self.assertEqual(holder.stdout.readline().strip(), "locked")
                self.rejected(request(), 409, "deployment_busy")
                self.assertEqual(self.docker.calls, [])
            finally:
                holder.communicate(timeout=5)

    def test_cli_uses_local_socket_argv_and_sanitizes_remote_overrides(self):
        with patch.dict("os.environ", {"DOCKER_HOST": "tcp://foreign", "DOCKER_CONTEXT": "foreign"}):
            with patch("digest_service.subprocess.run") as run:
                run.return_value.stdout = "test output"
                self.assertEqual(Docker(self.config)("container", "exec", "abc", "arg; false"), "test output")
        self.assertEqual(run.call_args.args[0], [
            "/test/bin/docker", "--host", "unix:///test/docker.sock", "container", "exec", "abc", "arg; false",
        ])
        self.assertFalse(run.call_args.kwargs.get("shell", False))
        self.assertNotIn("DOCKER_CONTEXT", run.call_args.kwargs["env"])
        self.assertNotIn("DOCKER_HOST", run.call_args.kwargs["env"])


if __name__ == "__main__":
    unittest.main()
