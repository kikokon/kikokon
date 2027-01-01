import hashlib
import io
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from digest_service import DeployError, make_server
import test_portainer_prod as portainer_fixture


PREVIOUS, STACK, STAGE = portainer_fixture.PREVIOUS, portainer_fixture.STACK, portainer_fixture.STAGE
response = portainer_fixture.response


RELEASE = "22222222-2222-4222-8222-222222222222"


def pinned_images(repositories, variant, architecture="arm64"):
    images, evidence = {}, {}
    for name, repo in zip(("backend", "frontend"), repositories):
        config = json.dumps({"os": "linux", "architecture": architecture, "variant": variant + name})
        manifest = json.dumps({
            "schemaVersion": 2, "mediaType": "application/vnd.oci.image.manifest.v1+json",
            "config": {"digest": "sha256:" + hashlib.sha256(config.encode()).hexdigest()},
        })
        ref = f"{repo}@sha256:{hashlib.sha256(manifest.encode()).hexdigest()}"
        images[name] = ref
        evidence[ref] = {"manifest": manifest, "config": config}
    return images, evidence


class ProdServiceTests(TestCase):
    def setUp(self):
        self.addCleanup(os.umask, os.umask(0o077))
        fixture = portainer_fixture.ProdWriterTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.fixture = fixture
        self.profile = fixture.profile
        self.before, previous_evidence = pinned_images(self.profile.repositories, "before")
        self.target, target_evidence = pinned_images(self.profile.repositories, "after")
        self.evidence = {**previous_evidence, **target_evidence}
        self.body = {
            "deployment_id": "1", "release_id": RELEASE, "stage_id": STAGE,
            "role": "PROD", "images": self.target,
        }
        self.rollback = {**self.body, "deployment_id": "2", "images": self.before}
        self.authorizations = [
            {key: value for key, value in body.items() if key != "deployment_id"}
            for body in (self.body, self.rollback)
        ]
        self.runtime = Mock()
        self.runtime.verify.return_value = {"mock": "runtime-evidence"}

    def service(self, *, write_enabled=True, evidence=None):
        from prod_service import ProdService, VerifiedManifests

        return ProdService(
            self.profile, self.fixture.state, self.fixture.writer(write_enabled=write_enabled),
            self.runtime, VerifiedManifests(self.evidence if evidence is None else evidence),
            hostname="pi-fixture", bootstrap_images=self.before,
            authorizations=self.authorizations, write_enabled=write_enabled,
        )

    def replies(self, *replies):
        self.fixture.connection.getresponse.side_effect = replies

    def accepted(self, previous=None, reply=None):
        self.replies(
            *self.fixture.preflight_replies(previous or self.before),
            response({"Version": "2.45.4"}),
            reply if reply is not None else response({**self.fixture.metadata, "Status": 3}),
        )

    def test_exact_release_contract_and_disabled_default(self):
        with self.assertRaisesRegex(DeployError, "^prod_write_disabled$"):
            self.service(write_enabled=False).deploy(self.body)
        service = self.service()
        unapproved_images, _ = pinned_images(self.profile.repositories, "unapproved")
        for field, value, error in (
            ("deployment_id", "0", "invalid_request"),
            ("release_id", STAGE, "deployment_not_authorized"),
            ("stage_id", RELEASE, "invalid_request"),
            ("role", "TEST", "invalid_request"),
            ("images", unapproved_images, "deployment_not_authorized"),
        ):
            with self.subTest(field=field), self.assertRaisesRegex(DeployError, f"^{error}$"):
                service.deploy({**self.body, field: value})
        self.runtime.verify.assert_not_called()
        self.fixture.connection.request.assert_not_called()

    def test_accepted_is_pending_until_same_id_stack_and_runtime_match_after_restart(self):
        self.accepted()
        self.assertEqual(self.service().deploy(self.body), {**self.body, "status": "PENDING"})
        self.assertEqual(self.service().deploy(self.body), {**self.body, "status": "PENDING"})
        with self.assertRaisesRegex(DeployError, "^deployment_conflict$"):
            self.service().deploy({**self.body, "images": self.before})
        with self.assertRaisesRegex(DeployError, "^prod_attempt_unresolved$"):
            self.service().deploy(self.rollback)
        self.replies(*self.fixture.preflight_replies(self.before))
        self.runtime.verify.reset_mock()
        self.assertEqual(self.service(write_enabled=False).status("1")["status"], "PENDING")
        self.runtime.verify.assert_not_called()
        self.replies(*self.fixture.preflight_replies(self.target))
        self.runtime.verify.side_effect = DeployError(409, "runtime_not_verified")
        self.assertEqual(self.service().status("1")["status"], "PENDING")
        self.replies(*self.fixture.preflight_replies(self.target), *self.fixture.preflight_replies(self.target))
        self.runtime.verify.side_effect = None
        self.assertEqual(self.service(write_enabled=False).status("1"), {
            **{key: self.body[key] for key in ("deployment_id", "release_id", "stage_id", "role")},
            "status": "SUCCEEDED", "deployed_images": self.target,
        })
        expected = {
            name: json.loads(self.evidence[ref]["manifest"])["config"]["digest"]
            for name, ref in self.target.items()
        }
        self.runtime.verify.assert_called_with(self.target, expected)
        self.assertEqual(self.fixture.requests().count(("PUT", STACK + "?endpointId=3")), 1)
        self.accepted(previous=self.target)
        self.assertEqual(self.service().deploy(self.rollback)["status"], "PENDING")
        self.assertEqual(self.fixture.requests().count(("PUT", STACK + "?endpointId=3")), 2)

    def test_stack_change_during_runtime_verification_cannot_be_confirmed(self):
        self.accepted()
        self.service().deploy(self.body)
        self.replies(*self.fixture.preflight_replies(self.target), *self.fixture.preflight_replies(self.before))
        self.assertEqual(self.service().status("1")["status"], "PENDING")
        with self.assertRaisesRegex(DeployError, "^prod_attempt_unresolved$"):
            self.service().deploy(self.rollback)

    def test_timeout_remains_pending_and_blocks_any_further_put_after_restart(self):
        self.accepted(reply=TimeoutError("fixture"))
        self.assertEqual(self.service().deploy(self.body)["status"], "PENDING")
        self.replies(*self.fixture.preflight_replies(self.target))
        self.assertEqual(self.service().status("1")["status"], "PENDING")
        self.assertEqual(self.service().deploy(self.body)["status"], "PENDING")
        with self.assertRaisesRegex(DeployError, "^prod_attempt_unresolved$"):
            self.service().deploy(self.rollback)
        self.assertEqual(self.fixture.requests().count(("PUT", STACK + "?endpointId=3")), 1)

    def test_restart_after_assignment_commit_before_writer_intent_fails_closed(self):
        self.accepted()
        service = self.service()
        with patch.object(service.writer, "_record", side_effect=OSError), self.assertRaisesRegex(
            DeployError, "^prod_state_unavailable$",
        ):
            service.deploy(self.body)
        self.assertEqual(self.service().status("1")["status"], "PENDING")
        self.assertEqual(self.service().deploy(self.body)["status"], "PENDING")
        with self.assertRaisesRegex(DeployError, "^prod_attempt_unresolved$"):
            self.service().deploy(self.rollback)
        self.assertTrue(all(method == "GET" for method, _ in self.fixture.requests()))

    def test_existing_unbound_writer_attempt_cannot_be_adopted(self):
        self.accepted()
        self.fixture.writer(write_enabled=True).apply("1", self.target, expected_current=self.before)
        self.replies(*self.fixture.preflight_replies(self.target))
        with self.assertRaisesRegex(DeployError, "^prod_state_journal_mismatch$"):
            self.service().deploy(self.body)
        self.assertEqual(self.fixture.requests().count(("PUT", STACK + "?endpointId=3")), 1)

    def test_live_stack_drift_even_to_target_cannot_replace_bootstrap(self):
        self.replies(*self.fixture.preflight_replies(self.target))
        with self.assertRaisesRegex(DeployError, "^stack_pins_changed$"):
            self.service().deploy(self.body)
        self.assertTrue(all(method == "GET" for method, _ in self.fixture.requests()))
        with self.assertRaisesRegex(DeployError, "^deployment_not_found$"):
            self.service().status("1")
        self.accepted()
        self.assertEqual(self.service().deploy(self.body)["status"], "PENDING")

    def test_bootstrap_runtime_must_be_verified_before_put(self):
        self.runtime.verify.side_effect = DeployError(409, "runtime_not_verified")
        with self.assertRaisesRegex(DeployError, "^runtime_not_verified$"):
            self.service().deploy(self.body)
        self.fixture.connection.request.assert_not_called()

    def test_local_profile_defaults_to_disabled_and_requires_private_access(self):
        from prod_service import load_service

        # Keep test configuration outside the dedicated state directory.
        with TemporaryDirectory() as directory:
            config_dir = Path(directory)
            options = SimpleNamespace(
                config=config_dir / "config", token_file=config_dir / "bearer", api_key_file=config_dir / "key",
                ca_file=portainer_fixture.CA_FILE, state_dir=self.fixture.state,
            )
            profile = self.profile
            options.config.write_text(json.dumps({
                "role": "PROD", "platform": "linux/arm64", "hostname": "pi-fixture",
                "portainer": {field: getattr(profile, field) for field in (
                    "stage_id", "stack_id", "endpoint_id", "entry_point", "origin",
                    "repositories", "template", "environment",
                )},
                "bootstrap_images": self.before, "authorizations": self.authorizations, "manifests": self.evidence,
            }))
            options.token_file.write_text("a" * 32)
            options.api_key_file.write_text(portainer_fixture.API_KEY)
            service, token = load_service(options)
            self.assertEqual(token, "a" * 32)
            with self.assertRaisesRegex(DeployError, "^prod_write_disabled$"):
                service.deploy(self.body)
            for entry in (options.config, options.token_file, options.api_key_file, options.state_dir):
                with self.subTest(entry=entry.name):
                    mode = entry.stat().st_mode & 0o777
                    entry.chmod(mode | 0o040)
                    with self.assertRaises(ValueError):
                        load_service(options)
                    entry.chmod(mode)
            (options.state_dir / "deploy.lock").touch()
            with self.assertRaisesRegex(ValueError, "dedicated private PROD state"):
                load_service(options)
        self.fixture.connection.request.assert_not_called()

    def test_loopback_handler_preserves_bearer_and_pending_status_contract(self):
        service = self.service()
        token = "a" * 32
        with patch("socketserver.TCPServer.__init__", return_value=None) as bind:
            server = make_server(service, token, 8765)
        address, handler = bind.call_args.args
        self.assertEqual(address, ("127.0.0.1", 8765))

        def request(method, path, credential, payload=b""):
            headers = (
                f"{method} {path} HTTP/1.1\r\nAuthorization: Bearer {credential}\r\n"
                f"Content-Type: application/json\r\nContent-Length: {len(payload)}\r\n\r\n"
            ).encode()
            connection = Mock()
            connection.makefile.return_value = io.BytesIO(headers + payload)
            handler(connection, address, server)
            written = b"".join(call.args[0] for call in connection.sendall.call_args_list)
            headers, _, body = written.partition(b"\r\n\r\n")
            return int(headers.split()[1]), json.loads(body)

        body = {**self.body, "deployment_id": "12345"}
        payload = json.dumps(body).encode()
        self.assertEqual(request("POST", "/deploy", "wrong", payload)[0], 401)
        self.assertEqual(request("GET", "/deploy/12345", token)[0], 404)
        self.accepted()
        self.assertEqual(request("POST", "/deploy", token, payload), (200, {**body, "status": "PENDING"}))
        self.assertEqual(request("GET", "/deploy/12345", "wrong")[0], 401)
        self.replies(*self.fixture.preflight_replies(self.target), *self.fixture.preflight_replies(self.target))
        self.assertEqual(request("GET", "/deploy/12345", token), (200, {
            **{key: value for key, value in body.items() if key != "images"},
            "status": "SUCCEEDED", "deployed_images": self.target,
        }))
        self.assertEqual(self.fixture.requests().count(("PUT", STACK + "?endpointId=3")), 1)

    def test_manifest_config_is_bound_by_hash_and_arm64(self):
        from prod_service import VerifiedManifests

        invalid = dict(self.evidence)
        ref = self.target["backend"]
        invalid[ref] = {**invalid[ref], "config": invalid[ref]["config"] + " "}
        with self.assertRaisesRegex(DeployError, "^image_not_verified$"):
            VerifiedManifests(invalid).resolve(self.target)
        images, evidence = pinned_images(self.profile.repositories, "other", architecture="amd64")
        with self.assertRaisesRegex(DeployError, "^image_not_verified$"):
            VerifiedManifests(evidence).resolve(images)
        with self.assertRaisesRegex(DeployError, "^image_not_verified$"):
            VerifiedManifests(self.evidence).resolve(PREVIOUS)
