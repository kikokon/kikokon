"""Isolated PROD protocol rehearsal with real transports, handler and SQLite state."""

from contextlib import ExitStack, closing, redirect_stderr, redirect_stdout
import http.client
import io
import json
import os
from pathlib import Path
import sqlite3
import ssl
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from digest_service import DeployError, make_server
from portainer_prod import PortainerProdWriter, ProdProfile
from prod_service import ProdService, VerifiedManifests, main
from test_portainer_prod import API_KEY, CA_FILE, ENV, REPOSITORIES, STACK, STAGE, STATUS
from test_portainer_prod import TEMPLATE as PORTAINER_TEMPLATE
from test_prod_service import RELEASE, pinned_images


BEARER = "b" * 32
PUT_PATH = STACK + "?endpointId=3"
ROLLBACK_RELEASE = "33333333-3333-4333-8333-333333333333"
TEMPLATE = PORTAINER_TEMPLATE.replace('watchtower.enable: "true"', 'watchtower.enable: "false"')
STACK_ENV = [{"name": name, "value": value} for name, value in reversed(ENV)]


def render(images):
    return TEMPLATE.replace("${TW_BACKEND_PIN}", images["backend"]).replace(
        "${TW_FRONTEND_PIN}", images["frontend"],
    )


class MemorySocket:
    def __init__(self, data):
        self.input = io.BytesIO(data)
        self.output = bytearray()

    def makefile(self, mode, buffering=None):
        return self.input

    def sendall(self, data):
        self.output.extend(data)

    def settimeout(self, timeout):
        pass


def http_response(raw):
    response = http.client.HTTPResponse(MemorySocket(raw))
    response.begin()
    return response


def journal_rows(state, database, table):
    with closing(sqlite3.connect((state / database).as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        return [dict(row) for row in db.execute(f"SELECT * FROM {table} ORDER BY rowid")]


class FakePortainer:
    """State changes only when the transport actually sends a PUT to this fake."""

    def __init__(self, case, starting_images):
        self.case = case
        self.content = render(starting_images)
        self.env = STACK_ENV.copy()
        self.status = 1
        self.lose_reply = False
        self.requests = []
        self.puts = []
        self.journals_on_put = []

    def connect(self, host, port, *, timeout, context):
        self.case.assertEqual((host, port), ("127.0.0.1", 9443))
        self.case.assertTrue(context.check_hostname)
        self.case.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
        return FakeHTTPSConnection(self)

    def request(self, method, path, headers, body):
        self.requests.append((method, path))
        metadata = {
            "Id": 17, "EndpointId": 3, "Name": "threadweaver-pi", "Type": 2,
            "EntryPoint": "compose.yml", "Status": self.status, "Env": self.env,
        }
        self.case.assertNotIn("Authorization", headers)
        if (method, path) == ("GET", STATUS):
            self.case.assertNotIn("X-API-Key", headers)
            return {"Version": "2.45.4"}
        self.case.assertEqual(headers["X-API-Key"], API_KEY)
        if (method, path) == ("GET", STACK):
            return metadata
        if (method, path) == ("GET", STACK + "/file"):
            return {"StackFileContent": self.content}
        self.case.assertEqual((method, path), ("PUT", PUT_PATH))
        self.case.assertEqual(headers["Content-Type"], "application/json")
        payload = json.loads(body)
        self.puts.append(payload)
        self.journals_on_put.append(self.case.journals())
        self.content = payload["StackFileContent"]
        self.env = payload["Env"]
        self.status = 3  # Accepted, with the Compose rollout still in progress.
        return None if self.lose_reply else {**metadata, "Status": self.status}


class FakeHTTPSConnection:
    def __init__(self, portainer):
        self.portainer = portainer

    def request(self, method, path, *, headers, body=None):
        payload = self.portainer.request(method, path, headers, body)
        if payload is None:
            self.reply = b""
        else:
            body = json.dumps(payload).encode()
            self.reply = f"HTTP/1.1 200 OK\r\nContent-Length: {len(body)}\r\n\r\n".encode() + body

    def getresponse(self):
        return http_response(self.reply)

    def close(self):
        pass


class RuntimeDouble:
    def __init__(self, images, config_digests):
        self.images = images
        self.config_digests = config_digests
        self.healthy = True
        self.calls = []

    def verify(self, images, config_digests):
        self.calls.append((images, config_digests))
        if not self.healthy or (images, config_digests) != (self.images, self.config_digests):
            raise DeployError(409, "runtime_not_verified")
        return {
            name: {
                "image_id": digest, "container_id": digit * 64, "started_at": "2026-01-01T00:00:00Z",
            }
            for (name, digest), digit in zip(sorted(config_digests.items()), "12")
        }


class ProdIntegrationTests(TestCase):
    def setUp(self):
        self.addCleanup(os.umask, os.umask(0o077))
        resources = ExitStack()
        self.addCleanup(resources.close)
        self.state = Path(resources.enter_context(TemporaryDirectory()))
        self.profile = ProdProfile(
            stage_id=STAGE, stack_id=17, endpoint_id=3, entry_point="compose.yml",
            origin="https://127.0.0.1:9443", repositories=REPOSITORIES, template=TEMPLATE, environment=ENV,
        )
        self.a, docs_a = pinned_images(REPOSITORIES, "A")
        self.b, docs_b = pinned_images(REPOSITORIES, "B")
        self.manifests = VerifiedManifests({**docs_a, **docs_b})
        self.a_digests = self.manifests.resolve(self.a)
        self.b_digests = self.manifests.resolve(self.b)
        self.runtime = RuntimeDouble(self.a, self.a_digests)
        self.portainer = FakePortainer(self, self.a)
        resources.enter_context(patch.object(ssl.SSLContext, "load_verify_locations"))
        resources.enter_context(patch("http.client.HTTPSConnection", side_effect=self.portainer.connect))
        self.forward = {
            "deployment_id": "71", "release_id": RELEASE, "stage_id": STAGE, "role": "PROD", "images": self.b,
        }
        self.reverse = {
            **self.forward, "deployment_id": "72", "release_id": ROLLBACK_RELEASE, "images": self.a,
        }
        self.restart(self.forward)

    def restart(self, *approved, write_enabled=True):
        writer = PortainerProdWriter(
            self.profile, state_dir=self.state, ca_file=CA_FILE, api_key=API_KEY, write_enabled=write_enabled,
        )
        service = ProdService(
            self.profile, self.state, writer, self.runtime, self.manifests, hostname="pi-fixture",
            bootstrap_images=self.a, authorizations=[
                {key: value for key, value in assignment.items() if key != "deployment_id"}
                for assignment in approved
            ], write_enabled=write_enabled,
        )
        self.service = service
        with patch("socketserver.TCPServer.__init__", return_value=None) as bind:
            self.server = make_server(service, BEARER, 0)
        self.address, self.handler = bind.call_args.args
        self.assertEqual(self.address, ("127.0.0.1", 0))
        return writer

    def request(self, method, path, body=None, token=BEARER):
        payload = json.dumps(body).encode() if body is not None else b""
        headers = (
            f"{method} {path} HTTP/1.1\r\nAuthorization: Bearer {token}\r\n"
            f"Content-Type: application/json\r\nContent-Length: {len(payload)}\r\n\r\n"
        ).encode()
        connection = MemorySocket(headers + payload)
        self.handler(connection, self.address, self.server)
        with closing(http_response(connection.output)) as response:
            return response.status, json.loads(response.read())

    def journals(self):
        return (
            journal_rows(self.state, "release-prod.sqlite3", "deployments"),
            journal_rows(self.state, "portainer-prod.sqlite3", "attempts"),
        )

    def update_journal(self, database, statement, values=()):
        with closing(sqlite3.connect(self.state / database)) as db, db:
            db.execute(statement, values)

    def lost_reply(self):
        self.portainer.lose_reply = True
        self.assert_pending(self.request("POST", "/deploy", self.forward), self.forward)
        self.portainer.status = 1
        self.runtime = RuntimeDouble(self.b, self.b_digests)
        self.restart(write_enabled=False)

    def assert_pending(self, reply, assignment):
        self.assertEqual(reply, (200, {**assignment, "status": "PENDING"}))

    def assert_succeeded(self, reply, assignment):
        expected = {key: value for key, value in assignment.items() if key != "images"}
        self.assertEqual(reply, (200, {**expected, "status": "SUCCEEDED", "deployed_images": assignment["images"]}))

    def assert_put(self, index, assignment, previous, config_digests):
        self.assertEqual(self.portainer.puts[index], {
            "StackFileContent": render(assignment["images"]), "Env": STACK_ENV, "Prune": False,
        })
        self.assertIs(self.portainer.puts[index]["Prune"], False)
        releases, attempts = self.portainer.journals_on_put[index]
        self.assertEqual(len(releases), index + 1)
        self.assertEqual(len(attempts), index + 1)
        release, attempt = releases[-1], attempts[-1]
        self.assertEqual(release["id"], assignment["deployment_id"])
        self.assertEqual(json.loads(release["payload"]), assignment)
        self.assertEqual(json.loads(release["expected_current"]), previous)
        self.assertEqual(json.loads(release["config_digests"]), config_digests)
        self.assertIsNone(release["runtime"])
        self.assertEqual(attempt["id"], assignment["deployment_id"])
        self.assertEqual(json.loads(attempt["request"]), {"expected_current": previous, "images": assignment["images"]})
        self.assertEqual(attempt["status"], "PENDING")
        self.assertEqual(json.loads(attempt["release_binding"]), {
            **assignment, "target": release["target"], "expected_current": previous, "config_digests": config_digests,
        })

    def test_rollout_confirmation_after_restart_and_separately_approved_reverse(self):
        self.assertEqual(self.request("POST", "/deploy", self.forward, token="wrong"), (401, {"error": "unauthorized"}))
        self.assertEqual(self.request("GET", "/deploy/71"), (404, {"error": "deployment_not_found"}))
        self.assertEqual(self.portainer.requests, [])
        self.assert_pending(self.request("POST", "/deploy", self.forward), self.forward)
        self.assertEqual(self.runtime.calls, [(self.a, self.a_digests)])
        self.assertEqual(self.portainer.requests, [
            ("GET", STATUS), ("GET", STACK), ("GET", STACK + "/file"), ("GET", STATUS), ("PUT", PUT_PATH),
        ])
        self.assert_put(0, self.forward, self.a, self.b_digests)
        releases, attempts = self.journals()
        self.assertEqual(attempts[0]["status"], "ACCEPTED")
        self.assertIsNone(releases[0]["runtime"])

        self.restart(write_enabled=False)
        self.assertEqual(self.request("GET", "/deploy/71", token="wrong"), (401, {"error": "unauthorized"}))
        self.assert_pending(self.request("GET", "/deploy/71"), self.forward)
        self.assertEqual(len(self.runtime.calls), 1)
        self.portainer.status = 1
        self.assert_pending(self.request("GET", "/deploy/71"), self.forward)  # Still running A.
        self.runtime = RuntimeDouble(self.b, self.b_digests)
        self.runtime.healthy = False
        self.restart(write_enabled=False)
        self.assert_pending(self.request("GET", "/deploy/71"), self.forward)  # B is running but unhealthy.
        self.assertEqual(self.runtime.calls, [(self.b, self.b_digests)])
        self.runtime.healthy = True
        first_read = len(self.portainer.requests)
        self.assert_succeeded(self.request("GET", "/deploy/71"), self.forward)
        self.assertEqual(self.portainer.requests[first_read:], [
            ("GET", STATUS), ("GET", STACK), ("GET", STACK + "/file"),
        ] * 2)
        self.assertEqual(self.runtime.calls, [(self.b, self.b_digests)] * 2)
        releases, _ = self.journals()
        self.assertEqual(json.loads(releases[0]["runtime"])["backend"]["image_id"], self.b_digests["backend"])

        self.restart(self.forward)
        self.assert_pending(self.request("POST", "/deploy", self.forward), self.forward)
        self.assertEqual(
            self.request("POST", "/deploy", self.reverse), (403, {"error": "deployment_not_authorized"}),
        )
        self.assertEqual(len(self.portainer.puts), 1)
        self.restart(self.forward, self.reverse)
        self.assert_pending(self.request("POST", "/deploy", self.reverse), self.reverse)
        self.assert_put(1, self.reverse, self.b, self.a_digests)
        self.portainer.status = 1
        self.assert_pending(self.request("GET", "/deploy/72"), self.reverse)
        self.runtime = RuntimeDouble(self.a, self.a_digests)
        self.restart(write_enabled=False)
        self.assert_succeeded(self.request("GET", "/deploy/72"), self.reverse)
        self.assertEqual(self.runtime.calls, [(self.a, self.a_digests)])
        self.assertEqual(self.request("GET", "/deploy/71"), (409, {"error": "deployment_superseded"}))
        releases, attempts = self.journals()
        self.assertEqual([row["id"] for row in releases], ["71", "72"])
        self.assertTrue(all(row["runtime"] is not None for row in releases))
        self.assertEqual([(row["id"], row["status"]) for row in attempts], [("71", "ACCEPTED"), ("72", "ACCEPTED")])
        self.assertEqual(len(self.portainer.puts), 2)

    def test_lost_reply_after_fake_acceptance_stays_pending_with_visible_pins_and_healthy_runtime(self):
        self.portainer.lose_reply = True
        self.assert_pending(self.request("POST", "/deploy", self.forward), self.forward)
        self.assert_put(0, self.forward, self.a, self.b_digests)
        self.assertEqual(self.portainer.content, render(self.b))
        self.portainer.status = 1
        self.runtime = RuntimeDouble(self.b, self.b_digests)
        writer = self.restart(write_enabled=False)
        self.assertEqual(writer.status("71", images=self.b, expected_current=self.a), {
            "deployment_id": "71", "status": "PENDING", "stack_observation": "TARGET_ACTIVE",
        })
        self.assert_pending(self.request("GET", "/deploy/71"), self.forward)
        self.restart(self.forward, self.reverse)
        self.assert_pending(self.request("POST", "/deploy", self.forward), self.forward)
        self.assertEqual(self.request("POST", "/deploy", self.reverse), (409, {"error": "prod_attempt_unresolved"}))
        self.assert_pending(self.request("GET", "/deploy/71"), self.forward)
        self.assertEqual(self.request("GET", "/deploy/72"), (404, {"error": "deployment_not_found"}))
        self.assertEqual(self.runtime.calls, [])
        releases, attempts = self.journals()
        self.assertEqual([row["id"] for row in releases], ["71"])
        self.assertIsNone(releases[0]["runtime"])
        self.assertEqual([(row["id"], row["status"]) for row in attempts], [("71", "PENDING")])
        self.assertEqual(self.portainer.content, render(self.b))
        self.assertEqual(len(self.portainer.puts), 1)

    def test_pending_after_runtime_regression_blocks_separately_approved_reverse(self):
        self.assert_pending(self.request("POST", "/deploy", self.forward), self.forward)
        self.portainer.status = 1
        self.runtime = RuntimeDouble(self.b, self.b_digests)
        self.restart(self.forward, self.reverse)
        self.assert_succeeded(self.request("GET", "/deploy/71"), self.forward)

        self.runtime.healthy = False
        self.assert_pending(self.request("GET", "/deploy/71"), self.forward)
        self.assertIsNone(self.journals()[0][0]["runtime"])
        self.restart(self.forward, self.reverse)
        self.assertEqual(self.request("POST", "/deploy", self.reverse), (409, {"error": "prod_attempt_unresolved"}))
        self.assertEqual(len(self.portainer.puts), 1)

    def test_operator_confirms_lost_reply_with_read_only_proofs(self):
        self.lost_reply()
        self.assert_pending(self.request("GET", "/deploy/71"), self.forward)
        first_read = len(self.portainer.requests)

        audit = self.service.reconcile("71", confirm="71", reason="lost-put-response")

        self.assertEqual(self.portainer.requests[first_read:], [
            ("GET", STATUS), ("GET", STACK), ("GET", STACK + "/file"),
        ] * 2)
        self.assertEqual(self.runtime.calls, [(self.b, self.b_digests)])
        self.assertEqual(audit["deployment_id"], "71")
        self.assertEqual(audit["runtime"]["backend"]["image_id"], self.b_digests["backend"])
        self.assertEqual(audit["runtime"]["frontend"]["image_id"], self.b_digests["frontend"])
        self.assertEqual(audit["release_id"], RELEASE)
        self.assertEqual(audit["expected_current"], self.a)
        self.assertEqual(audit["images"], self.b)
        releases, attempts = self.journals()
        self.assertIsNone(releases[0]["runtime"])
        self.assertEqual(attempts[0]["status"], "RECONCILED")
        serialized = attempts[0]["operator_evidence"]
        self.assertEqual(json.loads(serialized), audit)
        self.assertEqual(audit["operator_uid"], os.getuid())
        self.assertEqual(audit["reason"], "lost-put-response")
        for secret in (API_KEY, BEARER, *(value for _, value in ENV if value)):
            self.assertNotIn(secret, serialized)

        # Restart after the durable operator decision, before any HTTP status has caught up.
        self.restart(write_enabled=False)
        first_read = len(self.portainer.requests)
        self.assertEqual(self.service.reconcile("71", confirm="71", reason="lost-put-response"), audit)
        self.assertEqual(len(self.portainer.requests), first_read)
        self.restart(self.forward, self.reverse)
        self.assertEqual(self.request("POST", "/deploy", self.reverse), (409, {"error": "prod_attempt_unresolved"}))
        self.runtime.healthy = False
        self.assert_pending(self.request("GET", "/deploy/71"), self.forward)
        self.runtime.healthy = True
        self.assert_succeeded(self.request("GET", "/deploy/71"), self.forward)
        self.assertEqual(len(self.portainer.puts), 1)

    def test_operator_rejects_wrong_id_confirmation_and_reason_before_external_reads(self):
        self.lost_reply()
        count = len(self.portainer.requests)
        for deployment_id, confirm, reason, error in (
            ("72", "72", "lost-put-response", "deployment_not_found"),
            ("71", "72", "lost-put-response", "operator_confirmation_required"),
            ("71", "71", "override", "operator_confirmation_required"),
        ):
            with self.subTest(error=error), self.assertRaisesRegex(DeployError, f"^{error}$"):
                self.service.reconcile(deployment_id, confirm=confirm, reason=reason)
        self.assertEqual(len(self.portainer.requests), count)
        self.assertEqual(self.runtime.calls, [])
        self.assertIsNone(self.journals()[1][0]["operator_evidence"])

    def test_operator_blocks_on_old_pins_either_side_of_runtime(self):
        self.lost_reply()
        self.portainer.content = render(self.a)
        with self.assertRaisesRegex(DeployError, "^prod_target_not_verified$"):
            self.service.reconcile("71", confirm="71", reason="lost-put-response")
        self.assertEqual(self.runtime.calls, [])
        self.portainer.content = render(self.b)
        verify = self.runtime.verify

        def verify_then_drift(*args):
            proof = verify(*args)
            self.portainer.content = render(self.a)
            return proof

        with patch.object(self.runtime, "verify", side_effect=verify_then_drift), self.assertRaisesRegex(
            DeployError, "^prod_target_not_verified$",
        ):
            self.service.reconcile("71", confirm="71", reason="lost-put-response")
        self.assert_pending(self.request("GET", "/deploy/71"), self.forward)
        self.assertIsNone(self.journals()[1][0]["operator_evidence"])
        self.assertEqual(len(self.portainer.puts), 1)

    def test_operator_blocks_unhealthy_missing_or_wrong_runtime(self):
        self.lost_reply()
        self.runtime.healthy = False
        with self.assertRaisesRegex(DeployError, "^runtime_not_verified$"):
            self.service.reconcile("71", confirm="71", reason="lost-put-response")
        self.runtime.healthy = True
        evidence = self.runtime.verify(self.b, self.b_digests)
        for invalid in (
            None, {"backend": evidence["backend"]},
            {**evidence, "frontend": {**evidence["frontend"], "image_id": self.a_digests["frontend"]}},
            {**evidence, "frontend": {**evidence["frontend"], "env": API_KEY}},
        ):
            with patch.object(self.runtime, "verify", return_value=invalid), self.assertRaisesRegex(
                DeployError, "^runtime_not_verified$",
            ):
                self.service.reconcile("71", confirm="71", reason="lost-put-response")
        self.assertIsNone(self.journals()[1][0]["operator_evidence"])
        self.assertEqual(len(self.portainer.puts), 1)

    def test_operator_blocks_missing_unbound_or_contradictory_writer_intent(self):
        self.lost_reply()
        count = len(self.portainer.requests)
        attempt = self.journals()[1][0]
        for field, value in (
            ("release_binding", None),
            ("release_binding", attempt["release_binding"].replace(RELEASE, ROLLBACK_RELEASE)),
            ("release_binding", attempt["release_binding"].replace(STAGE, ROLLBACK_RELEASE)),
            ("target", "different-server"),
            ("request", json.dumps({"images": self.b, "expected_current": self.b})),
            ("request", json.dumps({"images": self.a, "expected_current": self.a})),
        ):
            with self.subTest(field=field):
                statement = f"UPDATE attempts SET {field} = ? WHERE id = '71'"
                self.update_journal("portainer-prod.sqlite3", statement, (value,))
                with self.assertRaisesRegex(DeployError, "^prod_state_journal_mismatch$"):
                    self.service.reconcile("71", confirm="71", reason="lost-put-response")
                self.update_journal("portainer-prod.sqlite3", statement, (attempt[field],))
        self.update_journal("portainer-prod.sqlite3", "UPDATE attempts SET status = 'ACCEPTED'")
        with self.assertRaisesRegex(DeployError, "^prod_attempt_not_pending$"):
            self.service.reconcile("71", confirm="71", reason="lost-put-response")
        self.update_journal("portainer-prod.sqlite3", """
            INSERT INTO attempts (id, target, request, status)
            SELECT '72', target, request, 'PENDING' FROM attempts WHERE id = '71'
        """)
        with self.assertRaisesRegex(DeployError, "^prod_state_journal_mismatch$"):
            self.service.reconcile("71", confirm="71", reason="lost-put-response")
        self.update_journal("portainer-prod.sqlite3", "DELETE FROM attempts")
        with self.assertRaisesRegex(DeployError, "^prod_state_journal_mismatch$"):
            self.service.reconcile("71", confirm="71", reason="lost-put-response")
        self.assertEqual(len(self.portainer.requests), count)
        self.assertEqual(self.runtime.calls, [])
        self.assertIsNone(self.journals()[0][0]["runtime"])

    def test_operator_retries_after_local_audit_write_failure(self):
        self.lost_reply()
        self.update_journal("portainer-prod.sqlite3", """
            CREATE TRIGGER abort_audit BEFORE UPDATE ON attempts
            BEGIN SELECT RAISE(ABORT, 'fixture'); END
        """)
        with self.assertRaisesRegex(DeployError, "^prod_state_unavailable$"):
            self.service.reconcile("71", confirm="71", reason="lost-put-response")
        releases, attempts = self.journals()
        self.assertEqual(attempts[0]["status"], "PENDING")
        self.assertIsNone(attempts[0]["operator_evidence"])
        self.assertIsNone(releases[0]["runtime"])
        self.update_journal("portainer-prod.sqlite3", "DROP TRIGGER abort_audit")
        self.restart(write_enabled=False)
        self.service.reconcile("71", confirm="71", reason="lost-put-response")
        self.assert_succeeded(self.request("GET", "/deploy/71"), self.forward)
        self.assertEqual(len(self.portainer.puts), 1)

    def test_operator_rejects_a_contradictory_saved_runtime_proof(self):
        self.lost_reply()
        audit = self.service.reconcile("71", confirm="71", reason="lost-put-response")
        audit["runtime"]["frontend"]["image_id"] = self.a_digests["frontend"]
        self.update_journal(
            "portainer-prod.sqlite3", "UPDATE attempts SET operator_evidence = ?", (json.dumps(audit),),
        )
        self.restart(write_enabled=False)
        with self.assertRaisesRegex(DeployError, "^prod_state_journal_mismatch$"):
            self.service.reconcile("71", confirm="71", reason="lost-put-response")
        self.assertEqual(len(self.portainer.puts), 1)

    def test_operator_cli_uses_private_config_and_does_not_bind_http(self):
        self.lost_reply()
        with TemporaryDirectory() as directory:
            config = Path(directory) / "config"
            token = config.with_name("token")
            api_key = config.with_name("key")
            config.write_text(json.dumps({
                "role": "PROD", "platform": "linux/arm64", "hostname": "pi-fixture",
                "portainer": {field: getattr(self.profile, field) for field in (
                    "stage_id", "stack_id", "endpoint_id", "entry_point", "origin",
                    "repositories", "template", "environment",
                )},
                "bootstrap_images": self.a, "authorizations": [],
                "manifests": self.manifests.documents, "write_enabled": True,
            }))
            token.write_text(BEARER)
            api_key.write_text(API_KEY)
            argv = [
                "prod_service.py", "--config", str(config), "--state-dir", str(self.state),
                "--token-file", str(token), "--api-key-file", str(api_key), "--ca-file", CA_FILE,
                "--reconcile", "71", "--confirm-deployment-id", "71", "--reason", "lost-put-response",
            ]
            count = len(self.portainer.requests)
            token.chmod(0o644)
            with patch("sys.argv", argv), redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                main()
            self.assertEqual(len(self.portainer.requests), count)
            token.chmod(0o600)
            with (
                patch("sys.argv", argv), patch("prod_service.ProdRuntimeVerifier", return_value=self.runtime),
                patch("prod_service.make_server") as bind, redirect_stdout(io.StringIO()) as output,
            ):
                main()
            bind.assert_not_called()
            self.assertEqual(json.loads(output.getvalue()), {"deployment_id": "71", "status": "RECONCILED"})
            self.assertEqual(len(self.portainer.puts), 1)
