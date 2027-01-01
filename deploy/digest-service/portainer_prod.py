"""Portainer preflight and opt-in updates for one prepared ARM64 PROD stack."""

from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
import http.client
import json
import os
from pathlib import Path
import re
import sqlite3
import ssl
import stat
from urllib.parse import urlsplit

from digest_service import (
    DIGEST, ENV_VAR, HEX_ID, REPOSITORY, DeployError, canonical_json, is_deployment_id, is_text, is_uuid,
    json_object, locked_database,
)


COMPONENTS = ("backend", "frontend")
MARKERS = {name: "${TW_" + name.upper() + "_PIN}" for name in COMPONENTS}
# TW-491: dauerhafte Ausnahme (docs/TW-491_TECHNISCHE_BEZEICHNER.md, Abschnitt 3): Name des bestehenden Portainer-Stacks.
STACK_NAME = "threadweaver-pi"
PLATFORM = "linux/arm64"
STATUS_PATH = "/api/system/status"
RECONCILIATION_REASON = "lost-put-response"
DOCKER_START_TIME = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,9})?Z")
CE_VERSION = re.compile(r"2\.45\.(?:[4-9]|[1-9][0-9]+)")
HTTPS_TIMEOUT = 3
MAX_PORTAINER_RESPONSE = 4 * 1024 * 1024


def environment_pairs(pairs):
    if not isinstance(pairs, (tuple, list)) or any(
        not isinstance(pair, (tuple, list)) or len(pair) != 2
        or not isinstance(pair[0], str) or not ENV_VAR.fullmatch(pair[0]) or not is_text(pair[1])
        for pair in pairs
    ):
        raise ValueError("invalid environment contract")
    result = tuple(tuple(pair) for pair in pairs)
    if len(dict(result)) != len(result):
        raise ValueError("duplicate environment variable")
    return result


@dataclass(frozen=True)
class ProdProfile:
    stage_id: str
    stack_id: int
    endpoint_id: int
    entry_point: str
    origin: str
    repositories: tuple
    template: str = field(repr=False)
    environment: tuple = field(repr=False)
    enabled: bool = False

    def __post_init__(self):
        if (
            not is_uuid(self.stage_id)
            or any(type(value) is not int or value <= 0 for value in (self.stack_id, self.endpoint_id))
            or not isinstance(self.entry_point, str)
            or not re.fullmatch(r"[a-zA-Z0-9_-][a-zA-Z0-9_.-]*\.ya?ml", self.entry_point)
            or type(self.enabled) is not bool
        ):
            raise ValueError("invalid PROD stack assignment")
        if not isinstance(self.origin, str) or not re.fullmatch(r"https://[a-zA-Z0-9.-]+(?::[0-9]{1,5})?", self.origin):
            raise ValueError("expected a dedicated Portainer HTTPS origin")
        if urlsplit(self.origin).port == 0:
            raise ValueError("invalid Portainer port")
        if (
            not isinstance(self.repositories, tuple) or len(self.repositories) != len(COMPONENTS)
            or len(set(self.repositories)) != len(COMPONENTS)
            or any(
                not isinstance(repo, str) or not REPOSITORY.fullmatch(repo)
                or repo.startswith(("ghcr.io/", "docker.io/"))
                or not any(sep in repo.split("/", 1)[0] for sep in (".", ":"))
                for repo in self.repositories
            )
            or len({repo.split("/", 1)[0] for repo in self.repositories}) != 1
        ):
            raise ValueError("expected two distinct repositories in the local Forgejo registry")
        if not is_text(self.template):
            raise ValueError("invalid compose template")
        sections = re.split(r"(?m)^services:\r?$", self.template)
        services = re.split(r"(?m)^[^\s#]", sections[1], maxsplit=1)[0] if len(sections) == 2 else ""
        for name, marker in MARKERS.items():
            slot = rf"^  {name}:\r?\n    image: {re.escape(marker)}\r?$"
            if self.template.count(marker) != 1 or not re.search(slot, services, re.MULTILINE):
                raise ValueError("expected one prepared image line per service")
        object.__setattr__(self, "environment", environment_pairs(self.environment))

    def validate_images(self, images):
        if not isinstance(images, dict) or images.keys() != MARKERS.keys():
            raise DeployError(400, "invalid_prod_images")
        for (name, ref), repository in zip(((name, images[name]) for name in COMPONENTS), self.repositories):
            if not isinstance(ref, str) or not ref.startswith(repository + "@") or not DIGEST.fullmatch(
                ref[len(repository) + 1:],
            ):
                raise DeployError(400, "invalid_prod_images")


@dataclass(frozen=True)
class StackPlan:
    previous_images: dict
    images: dict
    _content: str = field(repr=False)
    _env: tuple = field(repr=False)

    def update_payload(self):
        return {
            "StackFileContent": self._content,
            "Env": [{"name": name, "value": value} for name, value in self._env],
            "Prune": False,
        }


class PortainerHTTPSTransport:
    """Read one stack on the server-configured, confirmed CE origin."""

    def __init__(self, profile, *, ca_file, api_key):
        try:
            ca_path = os.fspath(ca_file)
        except TypeError:
            raise ValueError("invalid Portainer HTTPS configuration") from None
        if not ca_path or not isinstance(api_key, str) or not re.fullmatch(r"[!-~]+", api_key):
            raise ValueError("invalid Portainer HTTPS configuration")
        try:
            self._context = ssl.create_default_context(cafile=ca_path)
        except (OSError, ValueError):
            raise ValueError("invalid Portainer TLS configuration") from None

        origin = urlsplit(profile.origin)
        self._host = origin.hostname
        self._port = origin.port
        self._stack_path = f"/api/stacks/{profile.stack_id}"
        self._file_path = self._stack_path + "/file"
        self._api_key = api_key
        self._file_version_verified = False

    def __call__(self, method, path):
        if method != "GET" or path not in (STATUS_PATH, self._stack_path, self._file_path):
            raise DeployError(400, "portainer_request_out_of_scope")
        # A successful metadata read covers the next file read in the same preflight.
        file_version_verified = self._file_version_verified
        self._file_version_verified = False
        if path == STATUS_PATH:
            return self._get(STATUS_PATH)
        if path == self._stack_path or not file_version_verified:
            self._verify_version()
        payload = self._get(path)
        self._file_version_verified = path == self._stack_path
        return payload

    def _get(self, path):
        return self._request_json("GET", path, authenticated=path in (self._stack_path, self._file_path))

    def _verify_version(self):
        version = self._get(STATUS_PATH).get("Version")
        if not isinstance(version, str) or not CE_VERSION.fullmatch(version):
            raise DeployError(502, "portainer_version_unsupported")

    def _request_json(self, method, path, *, authenticated, body=None):
        headers = {"Accept": "application/json"}
        if authenticated:
            headers["X-API-Key"] = self._api_key
        options = {"headers": headers}
        if body is not None:
            headers["Content-Type"] = "application/json"
            options["body"] = body
        try:
            with closing(http.client.HTTPSConnection(
                self._host, self._port, timeout=HTTPS_TIMEOUT, context=self._context,
            )) as connection:
                connection.request(method, path, **options)
                with closing(connection.getresponse()) as response:
                    if response.status != 200:
                        raise DeployError(502, "portainer_http_error")
                    body = response.read(MAX_PORTAINER_RESPONSE + 1)
                    if response.length not in (None, 0):
                        raise DeployError(502, "portainer_invalid_response")
        except (OSError, http.client.HTTPException, ValueError):
            raise DeployError(502, "portainer_transport_error") from None

        if len(body) > MAX_PORTAINER_RESPONSE:
            raise DeployError(502, "portainer_invalid_response")
        try:
            payload = json.loads(body.decode("utf-8"), object_pairs_hook=json_object)
        except (ValueError, RecursionError):
            raise DeployError(502, "portainer_invalid_response") from None
        if not isinstance(payload, dict):
            raise DeployError(502, "portainer_invalid_response")
        return payload


class _PortainerWriteTransport(PortainerHTTPSTransport):
    def __init__(self, profile, *, ca_file, api_key):
        super().__init__(profile, ca_file=ca_file, api_key=api_key)
        self._update_path = self._stack_path + f"?endpointId={profile.endpoint_id}"

    def submit(self, plan, *, record_attempt):
        body = canonical_json(plan.update_payload()).encode("utf-8")
        self._verify_version()
        record_attempt()
        try:
            return self._request_json("PUT", self._update_path, authenticated=True, body=body)
        except DeployError:
            raise DeployError(502, "prod_update_outcome_unknown") from None


class PortainerAdapter:
    def __init__(self, profile, transport):
        self.profile = profile
        self._transport = transport
        self._path = f"/api/stacks/{profile.stack_id}"

    @classmethod
    def from_https(cls, profile, *, ca_file, api_key):
        return cls(profile, PortainerHTTPSTransport(profile, ca_file=ca_file, api_key=api_key))

    def preflight(self, images, *, expected_current=None):
        """Read and compare against the locally reviewed template and full environment."""
        self.profile.validate_images(images)
        if expected_current is not None:
            self.profile.validate_images(expected_current)
        metadata = self._transport("GET", self._path)
        env = self._check_metadata(metadata)
        file_response = self._transport("GET", self._path + "/file")
        content = file_response.get("StackFileContent") if isinstance(file_response, dict) else None
        before = self._current_images(content)
        if expected_current is not None and before != expected_current:
            raise DeployError(409, "stack_pins_changed")
        updated = self.profile.template
        for name, ref in images.items():
            updated = updated.replace(MARKERS[name], ref)
        return StackPlan(before, dict(images), updated, env)

    def _check_metadata(self, metadata, *, allowed_statuses=(1,)):
        expected = {
            "Id": self.profile.stack_id, "EndpointId": self.profile.endpoint_id,
            "Name": STACK_NAME, "Type": 2, "EntryPoint": self.profile.entry_point,
        }
        if (
            not isinstance(metadata, dict)
            or any(type(metadata.get(key)) is not type(value) or metadata[key] != value for key, value in expected.items())
            or type(metadata.get("Status")) is not int or metadata["Status"] not in allowed_statuses
            or metadata.get("GitConfig") is not None or metadata.get("AutoUpdate") is not None
            or metadata.get("WorkflowID", 0) != 0
            or metadata.get("AdditionalFiles") not in (None, [])
        ):
            raise DeployError(409, "stack_assignment_mismatch")
        raw_env = metadata.get("Env")
        if not isinstance(raw_env, list) or any(
            not isinstance(pair, dict) or pair.keys() != {"name", "value"} for pair in raw_env
        ):
            raise DeployError(409, "stack_environment_mismatch")
        try:
            env = environment_pairs([(pair["name"], pair["value"]) for pair in raw_env])
        except ValueError:
            raise DeployError(409, "stack_environment_mismatch") from None
        if dict(env) != dict(self.profile.environment):
            raise DeployError(409, "stack_environment_mismatch")
        return env

    def _current_images(self, content):
        template = self.profile.template
        parts = re.split(r"(\$\{TW_(?:BACKEND|FRONTEND)_PIN\})", template)
        images = {
            marker: rf"(?P<{name}>{re.escape(repository)}@{DIGEST.pattern})"
            for (name, marker), repository in zip(MARKERS.items(), self.profile.repositories)
        }
        pattern = "".join(images[part] if part in images else re.escape(part) for part in parts)
        match = re.fullmatch(pattern, content) if is_text(content) else None
        if not match:
            raise DeployError(409, "stack_template_mismatch")
        return match.groupdict()


class PortainerProdWriter:
    """Local write entry point. The journal tracks intent and API acceptance only."""

    def __init__(self, profile, *, state_dir, ca_file, api_key, write_enabled=False):
        if type(write_enabled) is not bool:
            raise ValueError("invalid PROD write setting")
        self._state_dir = Path(state_dir)
        self._write_enabled = write_enabled
        self._target = canonical_json([
            profile.origin, profile.stage_id, profile.endpoint_id, profile.stack_id, profile.entry_point,
        ])
        self._transport = _PortainerWriteTransport(profile, ca_file=ca_file, api_key=api_key)
        self._preflight = PortainerAdapter(profile, self._transport)

    @contextmanager
    def _journal(self, *, read_only=False, existing=False):
        try:
            state = self._state_dir.stat()
            if not stat.S_ISDIR(state.st_mode) or state.st_uid != os.getuid() or state.st_mode & 0o077:
                raise DeployError(500, "prod_state_not_private")
            path = self._state_dir / "portainer-prod.sqlite3"
            if existing and not path.exists():
                raise DeployError(409, "prod_state_journal_mismatch")
            with locked_database(self._state_dir / "portainer-prod.lock", path, read_only=read_only) as db:
                if not read_only:
                    db.execute("PRAGMA synchronous = FULL")
                    if not existing:
                        db.execute(
                            "CREATE TABLE IF NOT EXISTS attempts (id TEXT PRIMARY KEY, "
                            "target TEXT NOT NULL, request TEXT NOT NULL, status TEXT NOT NULL, "
                            "release_binding TEXT, operator_evidence TEXT)"
                        )
                        columns = {row["name"] for row in db.execute("PRAGMA table_info(attempts)")}
                        for column in ("release_binding", "operator_evidence"):
                            if column not in columns:
                                db.execute(f"ALTER TABLE attempts ADD COLUMN {column} TEXT")
                yield db
        except (OSError, sqlite3.Error):
            raise DeployError(500, "prod_state_unavailable") from None

    def apply(
        self, deployment_id, images, *, expected_current, require_expected_current=False, record_assignment=None,
        previous_deployment_id=None, release_binding=None,
    ):
        if not self._write_enabled:
            raise DeployError(403, "prod_write_disabled")
        self._validate_id(deployment_id)
        self._preflight.profile.validate_images(images)
        self._preflight.profile.validate_images(expected_current)
        request = canonical_json({"images": images, "expected_current": expected_current})
        # Use the same values for the recorded intent, preflight and outbound plan.
        pins = json.loads(request)
        with self._journal() as db:
            prior = db.execute("SELECT * FROM attempts WHERE id = ?", (deployment_id,)).fetchone()
            latest = db.execute("SELECT * FROM attempts ORDER BY rowid DESC LIMIT 1").fetchone()
            latest_id = latest["id"] if latest is not None else None
            if record_assignment is not None and (prior is not None or latest_id != previous_deployment_id):
                raise DeployError(409, "prod_state_journal_mismatch")
            if prior is not None:
                if prior["target"] != self._target or prior["request"] != request:
                    raise DeployError(409, "deployment_conflict")
                return self._observe(prior)

            if latest is not None and latest["target"] != self._target:
                raise DeployError(409, "prod_state_target_mismatch")
            previous = db.execute(
                "SELECT * FROM attempts WHERE status != 'NO_CHANGE' ORDER BY rowid DESC LIMIT 1",
            ).fetchone()
            if previous is not None and previous["status"] not in ("ACCEPTED", "RECONCILED"):
                raise DeployError(409, "prod_attempt_unresolved")
            if previous is not None and previous["status"] == "RECONCILED":
                self._operator_evidence(previous)

            plan = self._preflight.preflight(
                pins["images"], expected_current=pins["expected_current"] if require_expected_current else None,
            )
            if previous is not None and plan.previous_images != json.loads(previous["request"])["images"]:
                raise DeployError(409, "prod_attempt_unresolved")

            def record_attempt(status):
                if record_assignment is not None:
                    record_assignment()
                self._record(db, deployment_id, request, status, release_binding)

            if plan.previous_images == plan.images:
                record_attempt("NO_CHANGE")
                return {"deployment_id": deployment_id, "status": "NO_CHANGE", "stack_observation": "TARGET_ACTIVE"}
            if plan.previous_images != pins["expected_current"]:
                raise DeployError(409, "stack_pins_changed")

            response = self._transport.submit(plan, record_attempt=lambda: record_attempt("PENDING"))
            try:
                self._preflight._check_metadata(response, allowed_statuses=(1, 3))
            except DeployError:
                raise DeployError(502, "prod_update_outcome_unknown") from None
            db.execute("UPDATE attempts SET status = 'ACCEPTED' WHERE id = ?", (deployment_id,))
            db.commit()
            return {"deployment_id": deployment_id, "status": "ACCEPTED"}

    def status(self, deployment_id, *, images=None, expected_current=None, release_binding=None):
        self._validate_id(deployment_id)
        with self._journal(read_only=True) as db:
            attempt = db.execute("SELECT * FROM attempts WHERE id = ?", (deployment_id,)).fetchone()
            if attempt is None:
                raise DeployError(404, "deployment_not_found")
            if attempt["target"] != self._target:
                raise DeployError(409, "prod_state_target_mismatch")
            if images is not None and attempt["request"] != canonical_json({
                "images": images, "expected_current": expected_current,
            }):
                raise DeployError(409, "deployment_conflict")
            if attempt["status"] == "RECONCILED":
                self._operator_evidence(attempt)
                if release_binding != attempt["release_binding"]:
                    raise DeployError(409, "prod_state_journal_mismatch")
            return self._observe(attempt)

    def reconcile(self, binding, *, reason, verify_runtime, pending):
        """Record a proven outcome for the latest bound intent using only external reads."""
        if reason != RECONCILIATION_REASON:
            raise DeployError(400, "operator_confirmation_required")
        deployment_id, images = binding["deployment_id"], binding["images"]
        expected_current = binding["expected_current"]
        request = canonical_json({"images": images, "expected_current": expected_current})
        with self._journal(existing=True) as db:
            latest = db.execute("SELECT * FROM attempts ORDER BY rowid DESC LIMIT 1").fetchone()
            if (
                latest is None or latest["id"] != deployment_id or latest["target"] != self._target
                or latest["request"] != request or not {"release_binding", "operator_evidence"} <= set(latest.keys())
                or latest["release_binding"] != canonical_json(binding) or images == expected_current
            ):
                raise DeployError(409, "prod_state_journal_mismatch")
            if latest["status"] == "RECONCILED":
                return self._operator_evidence(latest)
            if latest["status"] != "PENDING" or not pending or latest["operator_evidence"] is not None:
                raise DeployError(409, "prod_attempt_not_pending")
            if self._observe(latest)["stack_observation"] != "TARGET_ACTIVE":
                raise DeployError(409, "prod_target_not_verified")
            runtime = verify_runtime()
            if not self._valid_runtime(runtime, binding["config_digests"]):
                raise DeployError(409, "runtime_not_verified")
            if self._observe(latest)["stack_observation"] != "TARGET_ACTIVE":
                raise DeployError(409, "prod_target_not_verified")
            audit = {
                **binding, "reason": reason, "operator_uid": os.getuid(),
                "verified_at": datetime.now(timezone.utc).isoformat(),
                "platform": PLATFORM, "stack_before": "TARGET_ACTIVE", "stack_after": "TARGET_ACTIVE",
                "runtime": runtime,
            }
            # Keep the decision and proof in one commit. The release GET can refresh runtime after a restart.
            db.execute(
                "UPDATE attempts SET status = 'RECONCILED', operator_evidence = ? WHERE id = ?",
                (canonical_json(audit), deployment_id),
            )
            db.commit()
            return audit

    def _operator_evidence(self, attempt):
        try:
            binding = json.loads(attempt["release_binding"], object_pairs_hook=json_object)
            audit = json.loads(attempt["operator_evidence"], object_pairs_hook=json_object)
            if (
                audit.keys() != binding.keys() | {
                    "reason", "operator_uid", "verified_at", "platform", "stack_before", "stack_after", "runtime",
                }
                or any(audit[key] != value for key, value in binding.items())
                or binding["deployment_id"] != attempt["id"]
                or attempt["target"] != self._target
                or audit["platform"] != PLATFORM
                or audit["reason"] != RECONCILIATION_REASON
                or not self._valid_runtime(audit["runtime"], binding["config_digests"])
                or (audit["stack_before"], audit["stack_after"]) != ("TARGET_ACTIVE", "TARGET_ACTIVE")
                or attempt["request"] != canonical_json({
                    "images": binding["images"], "expected_current": binding["expected_current"],
                })
            ):
                raise ValueError
        except (AttributeError, IndexError, KeyError, TypeError, ValueError, RecursionError):
            raise DeployError(409, "prod_state_journal_mismatch") from None
        return audit

    @staticmethod
    def _valid_runtime(evidence, config_digests):
        if not isinstance(evidence, dict) or evidence.keys() != set(COMPONENTS):
            return False
        return all(
            isinstance(record, dict) and record.keys() == {"image_id", "container_id", "started_at"}
            and record["image_id"] == config_digests.get(name)
            and isinstance(record["image_id"], str) and DIGEST.fullmatch(record["image_id"])
            and isinstance(record["container_id"], str) and HEX_ID.fullmatch(record["container_id"])
            and isinstance(record["started_at"], str) and DOCKER_START_TIME.fullmatch(record["started_at"])
            for name, record in evidence.items()
        )

    @staticmethod
    def _validate_id(deployment_id):
        if not is_deployment_id(deployment_id):
            raise DeployError(400, "invalid_deployment_id")

    def _record(self, db, deployment_id, request, status, release_binding):
        db.execute(
            "INSERT INTO attempts (id, target, request, status, release_binding) VALUES (?, ?, ?, ?, ?)",
            (deployment_id, self._target, request, status, release_binding),
        )
        db.commit()

    def _observe(self, attempt):
        result = {"deployment_id": attempt["id"], "status": attempt["status"]}
        try:
            plan = self._preflight.preflight(json.loads(attempt["request"])["images"])
        except DeployError as error:
            return {**result, "stack_observation": "UNVERIFIED", "observation_error": str(error)}
        observation = "TARGET_ACTIVE" if plan.previous_images == plan.images else "OTHER_ACTIVE_PINS"
        return {**result, "stack_observation": observation}
