"""Loopback-only release deployment for one explicitly provisioned ARM64 PROD stage."""

import argparse
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import stat

from digest_service import (
    ASSIGNMENT, DIGEST, IMAGE_MANIFEST_TYPES, DeployError, canonical_json, is_deployment_id,
    is_uuid, json_object, locked_database, make_server,
)
from portainer_prod import PLATFORM, RECONCILIATION_REASON, PortainerProdWriter, ProdProfile
from prod_runtime import ProdRuntimeVerifier


AUTHORIZATION_FIELDS = {"release_id", "stage_id", "role", "images"}


class VerifiedManifests:
    """Verify exact Registry response bytes supplied through private local configuration."""

    def __init__(self, documents):
        if not isinstance(documents, dict):
            raise ValueError("invalid PROD manifest evidence")
        self.documents = documents

    @staticmethod
    def document(raw, digest):
        if not isinstance(raw, str) or "sha256:" + hashlib.sha256(raw.encode()).hexdigest() != digest:
            raise ValueError
        result = json.loads(raw, object_pairs_hook=json_object)
        if not isinstance(result, dict):
            raise ValueError
        return result

    def resolve(self, images):
        digests = {}
        for name, ref in images.items():
            try:
                entry = self.documents[ref]
                manifest = self.document(entry["manifest"], ref.split("@")[1])
                if (
                    manifest["schemaVersion"] != 2 or manifest["mediaType"] not in IMAGE_MANIFEST_TYPES
                    or "manifests" in manifest or "artifactType" in manifest
                ):
                    raise ValueError
                config_digest = manifest["config"]["digest"]
                if not isinstance(config_digest, str) or not DIGEST.fullmatch(config_digest):
                    raise ValueError
                config = self.document(entry["config"], config_digest)
                if (config["os"], config["architecture"]) != ("linux", "arm64"):
                    raise ValueError
            except (KeyError, IndexError, TypeError, ValueError, RecursionError):
                raise DeployError(409, "image_not_verified") from None
            digests[name] = config_digest
        return digests


class ProdService:
    def __init__(
        self, profile, state_dir, writer, runtime, manifests, *,
        hostname, bootstrap_images, authorizations, write_enabled=False,
    ):
        self.profile = profile
        self.state_dir = state_dir
        self.writer = writer
        self.runtime = runtime
        self.manifests = manifests
        self.write_enabled = write_enabled
        self.authorizations = set()
        try:
            profile.validate_images(bootstrap_images)
            if type(write_enabled) is not bool or not isinstance(authorizations, list):
                raise ValueError
            for authorization in authorizations:
                self.validate_authorization(authorization)
                payload = canonical_json(authorization)
                if payload in self.authorizations:
                    raise ValueError
                self.authorizations.add(payload)
        except (DeployError, ValueError):
            raise ValueError("invalid PROD bootstrap or authorizations") from None
        self.bootstrap = dict(bootstrap_images)
        target = canonical_json([
            profile.stage_id, profile.origin, profile.stack_id, profile.endpoint_id, profile.entry_point,
            profile.repositories, profile.template, dict(profile.environment), hostname, self.bootstrap, PLATFORM,
        ])
        self.target = hashlib.sha256(target.encode()).hexdigest()

    def validate_authorization(self, body):
        if (
            not isinstance(body, dict) or body.keys() != AUTHORIZATION_FIELDS
            or not is_uuid(body["release_id"])
            or body["stage_id"] != self.profile.stage_id or body["role"] != "PROD"
        ):
            raise DeployError(400, "invalid_request")
        self.profile.validate_images(body["images"])

    def validate(self, body):
        if (
            not isinstance(body, dict) or body.keys() != AUTHORIZATION_FIELDS | {"deployment_id"}
            or not is_deployment_id(body["deployment_id"])
        ):
            raise DeployError(400, "invalid_request")
        authorization = {field: body[field] for field in AUTHORIZATION_FIELDS}
        self.validate_authorization(authorization)
        return authorization

    @contextmanager
    def journal(self, *, existing=False):
        check_state(self.state_dir)
        db_path = self.state_dir / "release-prod.sqlite3"
        if existing and not db_path.exists():
            raise DeployError(404, "deployment_not_found")
        with locked_database(self.state_dir / "release-prod.lock", db_path) as db:
            db.execute("PRAGMA synchronous = FULL")
            if not existing:
                db.execute(
                    "CREATE TABLE IF NOT EXISTS deployments (id TEXT PRIMARY KEY, target TEXT NOT NULL, "
                    "payload TEXT NOT NULL, expected_current TEXT NOT NULL, config_digests TEXT NOT NULL, runtime TEXT)"
                )
            yield db

    def read_payload(self, row):
        if row["target"] != self.target:
            raise DeployError(409, "prod_state_target_mismatch")
        body = json.loads(row["payload"], object_pairs_hook=json_object)
        self.validate(body)
        if body["deployment_id"] != row["id"]:
            raise DeployError(409, "deployment_conflict")
        return body

    def release_binding(self, body, expected_current, config_digests):
        return {
            **body, "target": self.target, "expected_current": expected_current, "config_digests": config_digests,
        }

    def deploy(self, body):
        authorization = self.validate(body)
        if not self.write_enabled:
            raise DeployError(403, "prod_write_disabled")
        deployment_id, payload = body["deployment_id"], canonical_json(body)
        if canonical_json(authorization) not in self.authorizations:
            raise DeployError(403, "deployment_not_authorized")
        with self.journal() as db:
            prior = db.execute("SELECT * FROM deployments WHERE id = ?", (deployment_id,)).fetchone()
            latest = db.execute("SELECT * FROM deployments ORDER BY rowid DESC LIMIT 1").fetchone()
            if prior is not None:
                self.read_payload(prior)
                if prior["payload"] != payload:
                    raise DeployError(409, "deployment_conflict")
                if latest["id"] != deployment_id:
                    raise DeployError(409, "deployment_superseded")
                return {**body, "status": "PENDING"}

            if latest is None:
                expected_current = self.bootstrap
            else:
                expected_current = self.read_payload(latest)["images"]
                if latest["runtime"] is None:
                    raise DeployError(409, "prod_attempt_unresolved")
            config_digests = self.manifests.resolve(body["images"])
            if latest is None:
                self.runtime.verify(expected_current, self.manifests.resolve(expected_current))

            def record_assignment():
                db.execute(
                    "INSERT INTO deployments (id, target, payload, expected_current, config_digests)"
                    " VALUES (?, ?, ?, ?, ?)",
                    (deployment_id, self.target, payload, canonical_json(expected_current), canonical_json(config_digests)),
                )
                db.commit()

            try:
                self.writer.apply(
                    deployment_id, body["images"], expected_current=expected_current, require_expected_current=True,
                    record_assignment=record_assignment, previous_deployment_id=latest["id"] if latest else None,
                    release_binding=canonical_json(self.release_binding(body, expected_current, config_digests)),
                )
            except DeployError as error:
                if str(error) != "prod_update_outcome_unknown":
                    raise
            return {**body, "status": "PENDING"}

    @staticmethod
    def latest_deployment(db, deployment_id):
        row = db.execute("SELECT * FROM deployments ORDER BY rowid DESC LIMIT 1").fetchone()
        if row is None or row["id"] != deployment_id:
            if db.execute("SELECT 1 FROM deployments WHERE id = ?", (deployment_id,)).fetchone():
                raise DeployError(409, "deployment_superseded")
            raise DeployError(404, "deployment_not_found")
        return row

    def reconcile(self, deployment_id, *, confirm, reason):
        if not is_deployment_id(deployment_id) or confirm != deployment_id or reason != RECONCILIATION_REASON:
            raise DeployError(400, "operator_confirmation_required")
        with self.journal(existing=True) as db:
            row = self.latest_deployment(db, deployment_id)
            body = self.read_payload(row)
            expected_current = json.loads(row["expected_current"], object_pairs_hook=json_object)
            self.profile.validate_images(expected_current)
            config_digests = self.manifests.resolve(body["images"])
            if canonical_json(config_digests) != row["config_digests"]:
                raise DeployError(409, "prod_state_journal_mismatch")
            return self.writer.reconcile(
                self.release_binding(body, expected_current, config_digests), reason=reason,
                verify_runtime=lambda: self.runtime.verify(body["images"], config_digests),
                pending=row["runtime"] is None,
            )

    def status(self, deployment_id):
        with self.journal(existing=True) as db:
            row = self.latest_deployment(db, deployment_id)
            body = self.read_payload(row)
            runtime = self.verified_runtime(body, row)
            if row["runtime"] != runtime:
                db.execute("UPDATE deployments SET runtime = ? WHERE id = ?", (runtime, deployment_id))
                db.commit()
            if runtime is None:
                return {**body, "status": "PENDING"}
            return {
                **{field: body[field] for field in ASSIGNMENT},
                "status": "SUCCEEDED", "deployed_images": body["images"],
            }

    def verified_runtime(self, body, row):
        images = body["images"]
        expected_current = json.loads(row["expected_current"])
        config_digests = json.loads(row["config_digests"])
        binding = self.release_binding(body, expected_current, config_digests)
        if not self.stack_verified(binding):
            return None
        try:
            evidence = self.runtime.verify(images, config_digests)
        except DeployError:
            return None
        if not self.stack_verified(binding):
            return None
        return canonical_json(evidence)

    def stack_verified(self, binding):
        try:
            observation = self.writer.status(
                binding["deployment_id"], images=binding["images"], expected_current=binding["expected_current"],
                release_binding=canonical_json(binding),
            )
        except DeployError as error:
            if error.status == 404:
                return False
            raise
        return (
            observation["status"] in ("ACCEPTED", "NO_CHANGE", "RECONCILED")
            and observation.get("stack_observation") == "TARGET_ACTIVE"
        )


def private_file(path):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as source:
        metadata = os.fstat(source.fileno())
        if (
            not stat.S_ISREG(metadata.st_mode) or metadata.st_uid != os.getuid()
            or metadata.st_mode & 0o077 or metadata.st_nlink != 1
        ):
            raise ValueError("expected a private file owned by the service user")
        return source.read()


def check_state(path):
    metadata = path.lstat()
    if not stat.S_ISDIR(metadata.st_mode) or metadata.st_uid != os.getuid() or metadata.st_mode & 0o077:
        raise ValueError("expected a private PROD state directory owned by the service user")
    for entry in path.iterdir():
        try:
            metadata = entry.lstat()
        except FileNotFoundError:
            continue
        if (
            not entry.name.startswith(("release-prod.", "portainer-prod."))
            or not stat.S_ISREG(metadata.st_mode) or metadata.st_uid != os.getuid() or metadata.st_mode & 0o077
            or metadata.st_nlink != 1
        ):
            raise ValueError("expected a dedicated private PROD state directory")


def load_service(options, *, operator=False):
    data = json.loads(private_file(options.config), object_pairs_hook=json_object)
    required = {"role", "platform", "portainer", "hostname", "bootstrap_images", "authorizations", "manifests"}
    if (
        not isinstance(data, dict) or not required <= data.keys() <= required | {"write_enabled"}
        or data["role"] != "PROD" or data["platform"] != PLATFORM
    ):
        raise ValueError("invalid PROD configuration")
    portainer = data["portainer"]
    if not isinstance(portainer, dict) or portainer.keys() != {
        "stage_id", "stack_id", "endpoint_id", "entry_point", "origin", "repositories", "template", "environment",
    } or not isinstance(portainer["repositories"], list):
        raise ValueError("invalid Portainer profile")
    profile = ProdProfile(**{**portainer, "repositories": tuple(portainer["repositories"])})
    write_enabled = data.get("write_enabled", False)
    if type(write_enabled) is not bool:
        raise ValueError("invalid PROD write setting")
    write_enabled = write_enabled and not operator
    bearer = private_file(options.token_file).decode("ascii").rstrip("\r\n")
    api_key = private_file(options.api_key_file).decode("ascii").rstrip("\r\n")
    if not re.fullmatch(r"[A-Za-z0-9._~+/-]{32,}={0,2}", bearer) or bearer == api_key:
        raise ValueError("invalid or reused PROD bearer token")
    if not operator:
        options.state_dir.mkdir(mode=0o700, exist_ok=True)
    check_state(options.state_dir)
    writer = PortainerProdWriter(
        profile, state_dir=options.state_dir, ca_file=options.ca_file, api_key=api_key, write_enabled=write_enabled,
    )
    runtime = ProdRuntimeVerifier(profile, hostname=data["hostname"])
    service = ProdService(
        profile, options.state_dir, writer, runtime, VerifiedManifests(data["manifests"]),
        hostname=data["hostname"], bootstrap_images=data["bootstrap_images"],
        authorizations=data["authorizations"], write_enabled=write_enabled,
    )
    return service, bearer


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--state-dir", type=Path, required=True)
    parser.add_argument("--token-file", type=Path, required=True)
    parser.add_argument("--api-key-file", type=Path, required=True)
    parser.add_argument("--ca-file", type=Path, required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--port", type=int)
    mode.add_argument("--reconcile", metavar="DEPLOYMENT_ID")
    parser.add_argument("--confirm-deployment-id")
    parser.add_argument("--reason", choices=(RECONCILIATION_REASON,))
    options = parser.parse_args()
    operator = options.reconcile is not None
    if operator:
        if (
            not is_deployment_id(options.reconcile) or options.confirm_deployment_id != options.reconcile
            or options.reason != RECONCILIATION_REASON
        ):
            parser.error("reconciliation requires the same deployment ID twice and --reason lost-put-response")
    elif options.confirm_deployment_id is not None or options.reason is not None:
        parser.error("operator options require --reconcile")
    os.umask(0o077)
    try:
        service, bearer = load_service(options, operator=operator)
        if operator:
            service.reconcile(options.reconcile, confirm=options.confirm_deployment_id, reason=options.reason)
            print(canonical_json({"deployment_id": options.reconcile, "status": "RECONCILED"}))
            return
        server = make_server(service, bearer, options.port)
    except DeployError as error:
        parser.error(str(error))
    except (OSError, ValueError, TypeError, RecursionError, sqlite3.Error):
        parser.error("could not load private PROD configuration, credentials or state, or complete the operation")
    with server:
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
