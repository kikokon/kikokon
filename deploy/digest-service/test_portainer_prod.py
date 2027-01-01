from contextlib import closing
import http.client
import json
from pathlib import Path
import sqlite3
import ssl
import tempfile
import traceback
import unittest
from dataclasses import replace
from unittest.mock import MagicMock, Mock, call, patch

from digest_service import DeployError
import portainer_prod
from portainer_prod import PortainerAdapter, ProdProfile


STAGE = "11111111-1111-4111-8111-111111111111"
REPOSITORIES = (
    "forgejo.example.test/team/backend",
    "forgejo.example.test/team/frontend",
)
PREVIOUS = {
    name: f"{repo}@sha256:{digit * 64}"
    for name, repo, digit in zip(("backend", "frontend"), REPOSITORIES, "ab")
}
TARGET = {
    name: f"{repo}@sha256:{digit * 64}"
    for name, repo, digit in zip(("backend", "frontend"), REPOSITORIES, "cd")
}
TEMPLATE = """services:
  backend:
    image: ${TW_BACKEND_PIN}
    network_mode: host
    volumes:
      - threadweaver-data:/app/data
      - threadweaver-docs:/app/docs
    labels:
      com.centurylinklabs.watchtower.enable: "true"
  frontend:
    image: ${TW_FRONTEND_PIN}
    labels:
      com.centurylinklabs.watchtower.enable: "true"
volumes:
  threadweaver-data:
  threadweaver-docs:
"""
ENV = (("EXAMPLE_SECRET", "fixture"), ("EMPTY", ""))
API_KEY = "mock-private-api-key"
CA_FILE = "mock-ca.pem"
STATUS = "/api/system/status"
STACK = "/api/stacks/17"


def render(images):
    return TEMPLATE.replace("${TW_BACKEND_PIN}", images["backend"]).replace(
        "${TW_FRONTEND_PIN}", images["frontend"],
    )


class PreflightTests(unittest.TestCase):
    def setUp(self):
        self.profile = ProdProfile(
            stage_id=STAGE, stack_id=17, endpoint_id=3, entry_point="compose.yml",
            origin="https://portainer.example.test", repositories=REPOSITORIES,
            template=TEMPLATE, environment=ENV,
        )
        self.metadata = {
            "Id": 17, "EndpointId": 3, "Name": "threadweaver-pi", "Type": 2, "Status": 1,
            "EntryPoint": "compose.yml", "Env": [{"name": name, "value": value} for name, value in ENV],
            "GitConfig": None, "AutoUpdate": None, "AdditionalFiles": None,
        }
        self.stack_file = {"StackFileContent": render(PREVIOUS)}
        self.transport = Mock(side_effect=lambda method, path, **kwargs: {
            ("GET", "/api/stacks/17"): self.metadata,
            ("GET", "/api/stacks/17/file"): self.stack_file,
        }[method, path])
        self.adapter = PortainerAdapter(self.profile, self.transport)

    def test_explicit_https_preflight_reads_status_then_stack_and_file(self):
        with patch.object(ssl.SSLContext, "load_verify_locations"), patch(
            "http.client.HTTPSConnection",
        ) as https:
            connection = https.return_value
            connection.getresponse.side_effect = [
                response({"Version": "2.45.4"}), response(self.metadata), response(self.stack_file),
            ]
            adapter = PortainerAdapter.from_https(self.profile, ca_file=CA_FILE, api_key=API_KEY)
            connection.request.assert_not_called()
            plan = adapter.preflight(TARGET)
        self.assertFalse(adapter.profile.enabled)
        self.assertEqual(plan.previous_images, PREVIOUS)
        self.assertEqual(connection.request.call_args_list, [
            get(STATUS), get(STACK, authenticated=True), get(STACK + "/file", authenticated=True),
        ])

    def test_reused_https_adapter_checks_version_before_each_preflight(self):
        with patch.object(ssl.SSLContext, "load_verify_locations"), patch(
            "http.client.HTTPSConnection",
        ) as https:
            connection = https.return_value
            connection.getresponse.side_effect = [
                response({"Version": "2.45.4"}), response(self.metadata), response(self.stack_file),
                response({"Version": "2.45.3"}),
            ]
            adapter = PortainerAdapter.from_https(self.profile, ca_file=CA_FILE, api_key=API_KEY)
            adapter.preflight(TARGET)
            connection.request.reset_mock()
            with self.assertRaisesRegex(DeployError, "^portainer_version_unsupported$"):
                adapter.preflight(TARGET)
            self.assertEqual(connection.request.call_args_list, [get(STATUS)])

    def test_preflight_changes_two_pins_and_preserves_everything_else(self):
        plan = self.adapter.preflight(TARGET)
        self.assertEqual(plan.previous_images, PREVIOUS)
        self.assertEqual(plan.images, TARGET)
        self.assertEqual(plan.update_payload(), {
            "StackFileContent": render(TARGET),
            "Env": self.metadata["Env"],
            "Prune": False,
        })
        self.assertEqual([call.args for call in self.transport.call_args_list], [
            ("GET", "/api/stacks/17"), ("GET", "/api/stacks/17/file"),
        ])
        self.assertNotIn(TEMPLATE, repr(self.profile))
        self.assertNotIn("fixture", repr(plan))

    def test_preflight_rejects_mismatched_stack_or_environment_id(self):
        for field in ("Id", "EndpointId"):
            for value in (99, str(self.metadata[field])):
                with self.subTest(field=field, value=value), patch.dict(self.metadata, {field: value}):
                    self.transport.reset_mock()
                    with self.assertRaisesRegex(DeployError, "^stack_assignment_mismatch$") as error:
                        self.adapter.preflight(TARGET)
                    self.assertEqual(error.exception.status, 409)
                    self.transport.assert_called_once_with("GET", "/api/stacks/17")

    def test_preflight_rejects_compose_changes_outside_image_pins(self):
        self.stack_file["StackFileContent"] = render(PREVIOUS).replace(
            "network_mode: host", "network_mode: bridge",
        )
        with self.assertRaisesRegex(DeployError, "^stack_template_mismatch$") as error:
            self.adapter.preflight(TARGET)
        self.assertEqual(error.exception.status, 409)
        self.assertEqual(self.transport.call_args_list, [
            call("GET", "/api/stacks/17"), call("GET", "/api/stacks/17/file"),
        ])

    def test_preflight_rejects_changed_environment(self):
        env = self.metadata["Env"]
        for changed in (
            [{**env[0], "value": "changed"}, env[1]],
            env[:1],
            [*env, {"name": "EXTRA", "value": ""}],
            [*env, env[0]],
        ):
            with self.subTest(environment=changed):
                self.metadata["Env"] = changed
                self.transport.reset_mock()
                with self.assertRaisesRegex(DeployError, "^stack_environment_mismatch$") as error:
                    self.adapter.preflight(TARGET)
                self.assertEqual(error.exception.status, 409)
                self.transport.assert_called_once_with("GET", "/api/stacks/17")

    def test_preflight_rejects_invalid_requested_pins_before_get(self):
        for pin in (
            f"{REPOSITORIES[0]}:latest",
            f"{REPOSITORIES[0]}@sha256:{'a' * 63}",
            f"{REPOSITORIES[0]}@sha256:{'A' * 64}",
            TARGET["frontend"],
        ):
            invalid = {**TARGET, "backend": pin}
            for kwargs in ({"images": invalid}, {"images": TARGET, "expected_current": invalid}):
                with self.subTest(**kwargs):
                    self.transport.reset_mock()
                    with self.assertRaisesRegex(DeployError, "^invalid_prod_images$") as error:
                        self.adapter.preflight(**kwargs)
                    self.assertEqual(error.exception.status, 400)
                    self.transport.assert_not_called()

    def test_preflight_rejects_invalid_pin_in_stack_file(self):
        self.stack_file["StackFileContent"] = render({
            **PREVIOUS, "backend": f"{REPOSITORIES[0]}@sha256:{'g' * 64}",
        })
        with self.assertRaisesRegex(DeployError, "^stack_template_mismatch$") as error:
            self.adapter.preflight(TARGET)
        self.assertEqual(error.exception.status, 409)

    def test_rollback_plan_checks_expected_current_pins(self):
        reads = [call("GET", "/api/stacks/17"), call("GET", "/api/stacks/17/file")]
        forward = self.adapter.preflight(TARGET)

        for component in TARGET:
            with self.subTest(changed_component=component):
                self.stack_file["StackFileContent"] = render({**TARGET, component: PREVIOUS[component]})
                self.transport.reset_mock()
                with self.assertRaisesRegex(DeployError, "^stack_pins_changed$") as error:
                    self.adapter.preflight(forward.previous_images, expected_current=forward.images)
                self.assertEqual(error.exception.status, 409)
                self.assertEqual(self.transport.call_args_list, reads)

        self.stack_file["StackFileContent"] = forward.update_payload()["StackFileContent"]
        self.transport.reset_mock()
        rollback = self.adapter.preflight(forward.previous_images, expected_current=forward.images)
        self.assertEqual(rollback.previous_images, TARGET)
        self.assertEqual(rollback.images, PREVIOUS)
        self.assertEqual(rollback.update_payload(), {
            "StackFileContent": render(PREVIOUS),
            "Env": self.metadata["Env"],
            "Prune": False,
        })
        self.assertEqual(self.transport.call_args_list, reads)


def get(path, *, authenticated=False):
    headers = {"Accept": "application/json"}
    if authenticated:
        headers["X-API-Key"] = API_KEY
    return call("GET", path, headers=headers)


def response(payload=None, *, status=200, raw=None):
    result = Mock(status=status, length=0)
    result.read.return_value = raw if raw is not None else json.dumps(payload).encode()
    return result


class HTTPSTransportTests(unittest.TestCase):
    def setUp(self):
        self.profile = ProdProfile(
            stage_id=STAGE, stack_id=17, endpoint_id=3, entry_point="compose.yml",
            origin="https://192.0.2.17:9443", repositories=REPOSITORIES,
            template=TEMPLATE, environment=ENV,
        )
        ca_patch = patch.object(ssl.SSLContext, "load_verify_locations")
        https_patch = patch("http.client.HTTPSConnection")
        self.addCleanup(ca_patch.stop)
        self.addCleanup(https_patch.stop)
        self.load_ca = ca_patch.start()
        self.https = https_patch.start()
        self.connection = self.https.return_value

    def transport(self, **settings):
        options = {"ca_file": CA_FILE, "api_key": API_KEY, **settings}
        return portainer_prod.PortainerHTTPSTransport(self.profile, **options)

    def test_explicit_ca_verified_tls_fixed_origin_and_short_timeout(self):
        self.connection.getresponse.return_value = response({"Version": "2.45.4"})
        with patch("ssl.create_default_context", wraps=ssl.create_default_context) as create_context:
            self.transport()("GET", STATUS)
        self.assertEqual(create_context.call_args.kwargs["cafile"], CA_FILE)
        self.load_ca.assert_called_once()
        host, port = self.https.call_args.args
        self.assertEqual((host, port), ("192.0.2.17", 9443))
        options = self.https.call_args.kwargs
        self.assertTrue(options["context"].check_hostname)
        self.assertEqual(options["context"].verify_mode, ssl.CERT_REQUIRED)
        self.assertGreater(options["timeout"], 0)
        self.assertLessEqual(options["timeout"], 5)
        self.assertEqual(self.connection.request.call_args, get(STATUS))
        self.connection.close.assert_called_once()

    def test_rejects_missing_ca_invalid_credentials_and_unusable_ca(self):
        empty_path = MagicMock()
        empty_path.__fspath__.return_value = ""
        for settings in (
            {"ca_file": None}, {"ca_file": ""}, {"ca_file": empty_path}, {"api_key": ""},
            {"api_key": f"{API_KEY}\r\nInjected: secret"},
        ):
            with self.subTest(settings=tuple(settings)):
                with patch.object(ssl.SSLContext, "load_default_certs") as system_cas, self.assertRaisesRegex(
                    ValueError, "^invalid Portainer HTTPS configuration$",
                ):
                    self.transport(**settings)
                system_cas.assert_not_called()
        self.load_ca.assert_not_called()
        self.load_ca.side_effect = ssl.SSLError(f"bad CA {CA_FILE} {API_KEY}")
        with self.assertRaisesRegex(ValueError, "^invalid Portainer TLS configuration$") as error:
            self.transport()
        self.assert_sanitized(error.exception, API_KEY, CA_FILE)
        self.https.assert_not_called()

    def test_rejects_origins_with_request_data(self):
        for origin in ("http://portainer.example.test", "https://portainer.example.test/",
                       "https://user:pass@portainer.example.test", "https://portainer.example.test?x=1",
                       "https://portainer.example.test#status", "https://portainer.example.test:65536"):
            with self.subTest(origin=origin), self.assertRaises(ValueError):
                replace(self.profile, origin=origin)
        self.https.assert_not_called()

    def test_rejects_any_method_or_path_outside_the_allowlist(self):
        transport = self.transport()
        for method, path in (
            ("PUT", STACK), ("POST", STACK), ("HEAD", STATUS), ("get", STACK),
            ("GET", "/api/stacks"), ("GET", "/api/stacks/18"), ("GET", "/api/stacks/18/file"),
            ("GET", STACK + "/file/"), ("GET", STACK + "?endpointId=3"),
            ("GET", STATUS + "#fragment"), ("GET", STACK + "/../18"),
            ("GET", "/api/stacks/%31%37"), ("GET", "//elsewhere.example.test" + STACK),
            ("GET", self.profile.origin + STACK),
        ):
            with self.subTest(method=method, path=path):
                with self.assertRaisesRegex(DeployError, "^portainer_request_out_of_scope$"):
                    transport(method, path)
        self.https.assert_not_called()

    def test_rejects_old_unknown_and_ambiguous_versions_before_auth(self):
        for payload in (
            {"Version": version} for version in (
                "2.44.99", "2.45.3", "2.46.0", "3.45.4", "2.45.4-rc.1", "2.45.4+ee",
                "2.45.04", "2.45.4 ", "v2.45.4", "2.45", "2.45.٤", None, 2.45,
            )
        ):
            with self.subTest(payload=payload):
                self.connection.reset_mock()
                self.connection.getresponse.return_value = response(payload)
                with self.assertRaisesRegex(DeployError, "^portainer_version_unsupported$"):
                    self.transport()("GET", STACK + "/file")
                self.assertEqual(self.connection.request.call_args_list, [get(STATUS)])
        for raw in (b'{"version":"2.45.4"}', b'{"Version":"2.45.3","Version":"2.45.4"}', b'[]'):
            with self.subTest(raw=raw):
                self.connection.reset_mock()
                self.connection.getresponse.return_value = response(raw=raw)
                with self.assertRaises(DeployError):
                    self.transport()("GET", STACK)
                self.assertEqual(self.connection.request.call_args_list, [get(STATUS)])

    def test_newer_patch_in_same_minor_allows_protected_read(self):
        self.connection.getresponse.side_effect = [response({"Version": "2.45.12"}), response({})]
        self.assertEqual(self.transport()("GET", STACK + "/file"), {})
        self.assertEqual(self.connection.request.call_args_list, [get(STATUS), get(STACK + "/file", authenticated=True)])

    def test_never_follows_redirects_from_status_or_stack(self):
        for status in (301, 302, 307, 308):
            for protected in (False, True):
                with self.subTest(status=status, protected=protected):
                    self.connection.reset_mock()
                    redirect = response(status=status)
                    redirect.getheader.return_value = "https://elsewhere.example.test" + STACK
                    replies = [response({"Version": "2.45.4"})] if protected else []
                    self.connection.getresponse.side_effect = [*replies, redirect]
                    with self.assertRaisesRegex(DeployError, "^portainer_http_error$"):
                        self.transport()("GET", STACK)
                    requests = [get(STATUS), get(STACK, authenticated=True)] if protected else [get(STATUS)]
                    self.assertEqual(self.connection.request.call_args_list, requests)
                    redirect.read.assert_not_called()

    def test_tls_mismatch_and_timeout_fail_before_api_key(self):
        for failure in (ssl.SSLCertVerificationError("IP address mismatch"), TimeoutError(API_KEY)):
            with self.subTest(failure=type(failure)):
                self.connection.reset_mock()
                self.connection.request.side_effect = failure
                with self.assertRaisesRegex(DeployError, "^portainer_transport_error$") as error:
                    self.transport()("GET", STACK)
                self.assertEqual(self.connection.request.call_args_list, [get(STATUS)])
                self.assert_sanitized(error.exception, API_KEY, str(failure))
                self.connection.close.assert_called_once()

    def test_http_and_json_errors_keep_token_compose_and_env_out_of_tracebacks(self):
        secrets = (API_KEY, "private-compose-data", "private-env-data")
        raw = " ".join(secrets).encode()
        for reply, code in (
            (response(status=403, raw=raw), "portainer_http_error"),
            (response(raw=raw), "portainer_invalid_response"),
            (response(raw=b"[" * 2000 + raw), "portainer_invalid_response"),
        ):
            with self.subTest(code=code):
                transport = self.transport()
                self.connection.getresponse.side_effect = [response({"Version": "2.45.4"}), reply]
                with self.assertRaisesRegex(DeployError, f"^{code}$") as error:
                    transport("GET", STACK)
                self.assert_sanitized(error.exception, *secrets)
                self.assertNotIn(API_KEY, repr(transport))

    def assert_sanitized(self, error, *secrets):
        rendered = "".join(traceback.format_exception(error))
        for secret in secrets:
            self.assertNotIn(secret, rendered)


class ProdWriterTests(unittest.TestCase):
    def setUp(self):
        fixture = PreflightTests()
        fixture.setUp()
        self.profile = fixture.profile
        self.metadata = fixture.metadata
        state = tempfile.TemporaryDirectory()
        self.addCleanup(state.cleanup)
        self.state = Path(state.name)
        ca_patch = patch.object(ssl.SSLContext, "load_verify_locations")
        https_patch = patch("http.client.HTTPSConnection")
        self.addCleanup(ca_patch.stop)
        self.addCleanup(https_patch.stop)
        ca_patch.start()
        self.connection = https_patch.start().return_value

    def writer(self, profile=None, **settings):
        return portainer_prod.PortainerProdWriter(
            profile or self.profile, state_dir=self.state, ca_file=CA_FILE, api_key=API_KEY, **settings,
        )

    def preflight_replies(self, images=PREVIOUS, *, version="2.45.4"):
        return [
            response({"Version": version}), response(self.metadata),
            response({"StackFileContent": render(images)}),
        ]

    def apply(self, writer, deployment_id="1", *, images=TARGET, expected=PREVIOUS):
        return writer.apply(deployment_id, images, expected_current=expected)

    def requests(self):
        return [entry.args[:2] for entry in self.connection.request.call_args_list]

    def test_writer_is_inactive_by_default(self):
        with self.assertRaisesRegex(DeployError, "^prod_write_disabled$"):
            self.apply(self.writer())
        self.connection.request.assert_not_called()
        self.assertEqual(list(self.state.iterdir()), [])

    def test_rejects_mismatched_target_assignment_and_changed_expected_pins(self):
        writer = self.writer(write_enabled=True)
        for field in ("Id", "EndpointId"):
            with self.subTest(field=field), patch.dict(self.metadata, {field: 99}):
                self.connection.getresponse.side_effect = self.preflight_replies()
                with self.assertRaisesRegex(DeployError, "^stack_assignment_mismatch$"):
                    self.apply(writer)
        for field, value in (("Status", 3), ("WorkflowID", 5)):
            with self.subTest(field=field), patch.dict(self.metadata, {field: value}):
                self.connection.getresponse.side_effect = self.preflight_replies()
                with self.assertRaisesRegex(DeployError, "^stack_assignment_mismatch$"):
                    self.apply(writer)
        mixed = {**PREVIOUS, "backend": TARGET["backend"]}
        self.connection.getresponse.side_effect = self.preflight_replies(mixed)
        with self.assertRaisesRegex(DeployError, "^stack_pins_changed$"):
            self.apply(writer)
        self.assertTrue(all(method == "GET" for method, _ in self.requests()))

    def test_rechecks_portainer_version_after_preflight_before_put(self):
        self.connection.getresponse.side_effect = [
            *self.preflight_replies(), response({"Version": "2.45.3"}),
        ]
        with self.assertRaisesRegex(DeployError, "^portainer_version_unsupported$"):
            self.apply(self.writer(write_enabled=True))
        self.assertEqual(self.requests(), [("GET", p) for p in (STATUS, STACK, STACK + "/file", STATUS)])

    def test_put_uses_fresh_plan_and_persists_intent_before_network_write(self):
        env = list(reversed(self.metadata["Env"]))
        self.metadata["Env"] = env
        self.connection.getresponse.side_effect = [
            *self.preflight_replies(), response({"Version": "2.45.4"}),
            response({**self.metadata, "Status": 3}),
        ]

        def verify_intent(method, path, **kwargs):
            if method == "PUT":
                db_path, = self.state.glob("*.sqlite3")
                with closing(sqlite3.connect(db_path)) as db:
                    dump = "\n".join(db.iterdump())
                self.assertIn("PENDING", dump)
                self.assertIn(TARGET["backend"], dump)
                self.assertNotIn("fixture", dump)
                self.assertNotIn(API_KEY, dump)
                with self.assertRaisesRegex(DeployError, "^deployment_busy$"):
                    self.apply(self.writer(write_enabled=True), "2")

        self.connection.request.side_effect = verify_intent
        result = self.apply(self.writer(write_enabled=True))
        self.assertEqual(result["deployment_id"], "1")
        self.assertEqual(result["status"], "ACCEPTED")
        self.assertNotIn("deployed_images", result)
        self.assertEqual(self.requests(), [
            ("GET", STATUS), ("GET", STACK), ("GET", STACK + "/file"), ("GET", STATUS),
            ("PUT", STACK + "?endpointId=3"),
        ])
        self.assertEqual(self.connection.request.call_args_list[-2], get(STATUS))
        request = self.connection.request.call_args.kwargs
        self.assertEqual(request["headers"], {
            "X-API-Key": API_KEY, "Accept": "application/json", "Content-Type": "application/json",
        })
        self.assertEqual(json.loads(request["body"]), {
            "StackFileContent": render(TARGET), "Env": env, "Prune": False,
        })

    def test_current_target_never_puts_even_with_old_expected_pins(self):
        self.connection.getresponse.side_effect = self.preflight_replies(TARGET)
        writer = self.writer(write_enabled=True)
        self.assertEqual(self.apply(writer)["status"], "NO_CHANGE")
        self.connection.getresponse.side_effect = self.preflight_replies()
        self.assertEqual(self.apply(writer)["status"], "NO_CHANGE")
        self.assertTrue(all(method == "GET" for method, _ in self.requests()))

    def test_unknown_write_is_only_observed_after_restart_and_blocks_new_id(self):
        secret = "private-response-value"
        truncated = response({**self.metadata, "Status": 3})
        truncated.length = 5
        for deployment_id, failure in enumerate((
            TimeoutError(secret), http.client.RemoteDisconnected(secret),
            response(status=307, raw=secret.encode()), response(raw=secret.encode()),
            response({**self.metadata, "EndpointId": 99}), truncated,
        ), 1):
            with self.subTest(failure=type(failure)), tempfile.TemporaryDirectory() as state:
                self.state = Path(state)
                self.connection.request.reset_mock()
                self.connection.getresponse.side_effect = [
                    *self.preflight_replies(), response({"Version": "2.45.4"}), failure,
                ]
                with self.assertRaisesRegex(DeployError, "^prod_update_outcome_unknown$") as error:
                    self.apply(self.writer(write_enabled=True), str(deployment_id))
                rendered = "".join(traceback.format_exception(error.exception))
                for forbidden in (API_KEY, secret, ENV[0][1]):
                    self.assertNotIn(forbidden, rendered)
                db_path, = self.state.glob("*.sqlite3")
                stored = db_path.read_bytes()
                for pins, observation in ((PREVIOUS, "OTHER_ACTIVE_PINS"), (TARGET, "TARGET_ACTIVE")):
                    self.connection.getresponse.side_effect = self.preflight_replies(pins)
                    result = self.writer().status(str(deployment_id))
                    self.assertEqual(result["status"], "PENDING")
                    self.assertEqual(result["stack_observation"], observation)
                self.assertEqual(db_path.read_bytes(), stored)
                self.connection.getresponse.side_effect = self.preflight_replies()
                self.assertEqual(self.apply(self.writer(write_enabled=True), str(deployment_id))["status"], "PENDING")
                with self.assertRaisesRegex(DeployError, "^prod_attempt_unresolved$"):
                    self.apply(self.writer(write_enabled=True), "99")
                self.assertEqual(self.requests().count(("PUT", STACK + "?endpointId=3")), 1)

    def test_journal_id_and_target_are_bound_before_any_network_on_replay(self):
        self.connection.getresponse.side_effect = self.preflight_replies(TARGET)
        self.apply(self.writer(write_enabled=True))
        self.connection.request.reset_mock()
        with self.assertRaisesRegex(DeployError, "^deployment_conflict$"):
            self.apply(self.writer(write_enabled=True), expected=TARGET)
        changed_target = replace(self.profile, origin="https://elsewhere.example.test")
        with self.assertRaisesRegex(DeployError, "^prod_state_target_mismatch$"):
            self.apply(self.writer(changed_target, write_enabled=True), "2")
        self.connection.request.assert_not_called()

    def test_failure_to_commit_intent_prevents_put(self):
        self.connection.getresponse.side_effect = [
            *self.preflight_replies(), response({"Version": "2.45.4"}),
        ]
        with patch.object(portainer_prod.PortainerProdWriter, "_record", side_effect=sqlite3.OperationalError(API_KEY)):
            with self.assertRaisesRegex(DeployError, "^prod_state_unavailable$") as error:
                self.apply(self.writer(write_enabled=True))
        self.assertNotIn(API_KEY, "".join(traceback.format_exception(error.exception)))
        self.assertTrue(all(method == "GET" for method, _ in self.requests()))

    def test_accepted_attempt_requires_active_target_before_explicit_reverse(self):
        self.connection.getresponse.side_effect = [
            *self.preflight_replies(), response({"Version": "2.45.4"}),
            response({**self.metadata, "Status": 3}),
        ]
        writer = self.writer(write_enabled=True)
        self.apply(writer)
        with patch.dict(self.metadata, {"Status": 3}):
            self.connection.getresponse.side_effect = self.preflight_replies(TARGET)
            with self.assertRaisesRegex(DeployError, "^stack_assignment_mismatch$"):
                self.apply(writer, "2", images=PREVIOUS, expected=TARGET)
        self.connection.getresponse.side_effect = self.preflight_replies()
        with self.assertRaisesRegex(DeployError, "^prod_attempt_unresolved$"):
            self.apply(writer, "2", images=PREVIOUS, expected=TARGET)
        self.connection.getresponse.side_effect = [
            *self.preflight_replies(TARGET), response({"Version": "2.45.4"}),
            response({**self.metadata, "Status": 3}),
        ]
        self.assertEqual(self.apply(writer, "2", images=PREVIOUS, expected=TARGET)["status"], "ACCEPTED")
        self.assertEqual(json.loads(self.connection.request.call_args.kwargs["body"])["StackFileContent"], render(PREVIOUS))
