"""Loopback-only digest deployment for one configured TEST stage."""

import argparse
from contextlib import closing, contextmanager
from dataclasses import dataclass
import errno
import fcntl
import hashlib
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import time
from uuid import UUID


# TW-491: dauerhafte Ausnahme (docs/TW-491_TECHNISCHE_BEZEICHNER.md, Abschnitt 3): Labels laufender
# Digest-Container; Änderung nur zusammen mit neuer Stack-Anlage.
STAGE_LABEL = "io.threadweaver.digest-stage"
COMPONENT_LABEL = "io.threadweaver.digest-component"
LAUNCH_LABEL = "io.threadweaver.digest-launch"
ASSIGNMENT = ("deployment_id", "release_id", "stage_id", "role")
HEX_ID = re.compile(r"[0-9a-f]{64}")
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
NAME = re.compile(r"[a-z][a-z0-9-]{0,30}")
REPOSITORY = re.compile(
    r"(?P<registry>[a-z0-9]+(?:[.-][a-z0-9]+)*(?::[0-9]{1,5})?)"
    r"(?:/[a-z0-9]+(?:(?:[._]|__|-+)[a-z0-9]+)*)+"
)
ENV_VAR = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
MAX_BODY_BYTES = 16_384
IMAGE_MANIFEST_TYPES = (
    "application/vnd.oci.image.manifest.v1+json",
    "application/vnd.docker.distribution.manifest.v2+json",
)


class DeployError(Exception):
    def __init__(self, status, code):
        super().__init__(code)
        self.status = status


def json_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON field")
        result[key] = value
    return result


def canonical_json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def is_uuid(value):
    try:
        return isinstance(value, str) and str(UUID(value)) == value
    except ValueError:
        return False


def is_deployment_id(value):
    return is_uuid(value) or (
        isinstance(value, str)
        and re.fullmatch(r"[1-9][0-9]{0,18}", value) is not None
        and int(value) <= 2**63 - 1
    )


def is_text(value):
    return isinstance(value, str) and "\x00" not in value and not any(
        0xD800 <= ord(character) <= 0xDFFF for character in value
    )


def is_argv(value):
    return isinstance(value, list) and all(is_text(arg) for arg in value)


@contextmanager
def locked_database(lock_path, db_path, *, read_only=False):
    if read_only and not db_path.exists():
        raise DeployError(404, "deployment_not_found")
    with lock_path.open("r" if read_only else "a") as lock:
        try:
            mode = fcntl.LOCK_SH if read_only else fcntl.LOCK_EX
            fcntl.flock(lock, mode | fcntl.LOCK_NB)
        except OSError as error:
            if error.errno in (errno.EACCES, errno.EAGAIN):
                raise DeployError(409, "deployment_busy") from None
            raise
        uri = db_path.resolve().as_uri() + ("?mode=ro" if read_only else "?mode=rwc")
        with closing(sqlite3.connect(uri, uri=True)) as db:
            db.row_factory = sqlite3.Row
            yield db


@dataclass(frozen=True)
class Component:
    repository: str
    args: tuple
    env: tuple
    ports: tuple
    probe: tuple
    probe_attempts: int


@dataclass(frozen=True)
class Config:
    stage_id: str
    namespace: str
    platform: str
    docker_binary: str
    docker_socket: str
    components: dict
    insecure_registry: str | None = None

    @classmethod
    def from_dict(cls, data):
        required = {
            "stage_id", "role", "namespace", "platform", "docker_binary", "docker_socket", "components",
        }
        if not isinstance(data, dict) or not required <= data.keys() <= required | {"insecure_registry"}:
            raise ValueError("invalid top-level configuration")
        if not is_uuid(data["stage_id"]) or data["role"] != "TEST":
            raise ValueError("configuration requires a canonical stage UUID and role TEST")
        if not is_text(data["namespace"]) or not NAME.fullmatch(data["namespace"]):
            raise ValueError("invalid Docker namespace")
        if data["platform"] not in ("linux/amd64", "linux/arm64"):
            raise ValueError("unsupported platform")
        for key in ("docker_binary", "docker_socket"):
            if not is_text(data[key]) or not Path(data[key]).is_absolute():
                raise ValueError(f"{key} must be an absolute local path")

        components = data["components"]
        if not isinstance(components, dict) or not components:
            raise ValueError("configuration requires components")
        parsed = {}
        host_ports = set()
        registries = set()
        for name, spec in sorted(components.items()):
            if not NAME.fullmatch(name) or not isinstance(spec, dict) or not (
                {"repository", "probe"} <= spec.keys()
                <= {"repository", "probe", "args", "env", "ports", "probe_attempts"}
            ):
                raise ValueError("invalid component configuration")
            repository = spec["repository"]
            match = REPOSITORY.fullmatch(repository) if is_text(repository) else None
            if not match:
                raise ValueError("expected an explicit registry repository without tag or digest")
            registry = match["registry"]
            if registry != "localhost" and "." not in registry and ":" not in registry:
                raise ValueError("registry must be explicit")
            if ":" in registry and not 1 <= int(registry.rpartition(":")[2]) <= 65535:
                raise ValueError("invalid registry port")
            registries.add(registry)

            args, probe = spec.get("args", []), spec["probe"]
            if not is_argv(args) or not is_argv(probe) or not probe or not probe[0] or probe[0].startswith("-"):
                raise ValueError("invalid command arguments or probe")
            attempts = spec.get("probe_attempts", 1)
            if type(attempts) is not int or not 1 <= attempts <= 30:
                raise ValueError("invalid probe attempts")
            env = spec.get("env", {})
            if not isinstance(env, dict) or not all(ENV_VAR.fullmatch(k) and is_text(v) for k, v in env.items()):
                raise ValueError("invalid container environment")
            ports = spec.get("ports", {})
            if not isinstance(ports, dict):
                raise ValueError("invalid port mappings")
            for container_port, host_port in ports.items():
                if (
                    not re.fullmatch(r"[1-9][0-9]{0,4}", container_port)
                    or int(container_port) > 65535
                    or type(host_port) is not int or not 1 <= host_port <= 65535
                    or host_port in host_ports
                ):
                    raise ValueError("invalid or duplicate host port")
                host_ports.add(host_port)
            parsed[name] = Component(
                repository, tuple(args), tuple(sorted(env.items())), tuple(sorted(ports.items())),
                tuple(probe), attempts,
            )
        insecure_registry = data.get("insecure_registry")
        if "insecure_registry" in data and (
            not isinstance(insecure_registry, str) or insecure_registry not in registries
        ):
            raise ValueError("insecure_registry must match a configured repository host and port")
        return cls(
            data["stage_id"], data["namespace"], data["platform"],
            data["docker_binary"], data["docker_socket"], parsed, insecure_registry,
        )


class Docker:
    def __init__(self, config):
        self.command = [config.docker_binary, "--host", "unix://" + config.docker_socket]
        self.env = {
            key: value for key, value in os.environ.items()
            if not key.startswith("DOCKER_") or key == "DOCKER_CONFIG"
        }

    def __call__(self, *args):
        timeout = 120 if args[:2] == ("image", "pull") else 10
        try:
            return subprocess.run(
                [*self.command, *args], env=self.env, check=True, text=True,
                stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout,
            ).stdout
        except (OSError, UnicodeError, subprocess.SubprocessError):
            raise DeployError(502, "docker_command_failed") from None


def docker_inspect(docker, kind, ref):
    try:
        records = json.loads(docker(kind, "inspect", ref))
    except (ValueError, RecursionError):
        raise DeployError(502, "invalid_docker_response") from None
    if not isinstance(records, list) or len(records) != 1 or not isinstance(records[0], dict):
        raise DeployError(502, "invalid_docker_response")
    return records[0]


def verified_image_id(image, ref, config_digest, platform, status):
    image_id = image.get("Id", "")
    repo_digests = image.get("RepoDigests")
    descriptor = image.get("Descriptor")
    os_name, architecture = platform.split("/")
    if (
        not isinstance(repo_digests, list) or ref not in repo_digests
        or image.get("Os") != os_name or image.get("Architecture") != architecture
        or image_id != config_digest
        or (descriptor is not None and (
            not isinstance(descriptor, dict)
            or descriptor.get("mediaType") not in IMAGE_MANIFEST_TYPES
            or descriptor.get("digest") != ref.split("@")[1]
        ))
    ):
        raise DeployError(status, "image_not_verified")
    return image_id


def runtime_evidence(image_ids, verified):
    return {
        name: {"image_id": image_ids[name], "container_id": container_id, "started_at": started_at}
        for name, (container_id, started_at) in verified.items()
    }


class Service:
    def __init__(self, config, state_dir, docker):
        self.config = config
        self.state_dir = state_dir
        self.docker = docker

    def validate_request(self, body):
        if (
            not isinstance(body, dict) or body.keys() != {*ASSIGNMENT, "images"}
            or not is_deployment_id(body["deployment_id"])
            or not is_uuid(body["release_id"]) or not is_uuid(body["stage_id"])
            or body["stage_id"] != self.config.stage_id or body["role"] != "TEST"
            or not isinstance(body["images"], dict) or body["images"].keys() != self.config.components.keys()
        ):
            raise DeployError(400, "invalid_request")
        for name, component in self.config.components.items():
            ref = body["images"][name]
            if not isinstance(ref, str):
                raise DeployError(400, "invalid_request")
            repository, separator, digest = ref.partition("@")
            if repository != component.repository or not separator or not DIGEST.fullmatch(digest):
                raise DeployError(400, "invalid_request")

    @contextmanager
    def locked_state(self, *, read_only=False):
        lock_path = self.state_dir / "deploy.lock"
        db_path = self.state_dir / "deployments.sqlite3"
        with locked_database(lock_path, db_path, read_only=read_only) as db:
            if not read_only:
                db.execute(
                    "CREATE TABLE IF NOT EXISTS deployments (id TEXT PRIMARY KEY, payload TEXT NOT NULL, "
                    "succeeded INTEGER NOT NULL DEFAULT 0, runtime TEXT)"
                )
                if "runtime" not in {column["name"] for column in db.execute("PRAGMA table_info(deployments)")}:
                    db.execute("ALTER TABLE deployments ADD COLUMN runtime TEXT")
            yield db

    def deploy(self, body):
        self.validate_request(body)
        deployment_id = body["deployment_id"]
        payload = canonical_json(body)
        with self.locked_state() as db:
            prior = db.execute(
                "SELECT rowid, payload, succeeded FROM deployments WHERE id = ?", (deployment_id,),
            ).fetchone()
            if prior and prior[1] != payload:
                raise DeployError(409, "deployment_conflict")
            if prior and not prior[2] and prior[0] != db.execute("SELECT max(rowid) FROM deployments").fetchone()[0]:
                raise DeployError(409, "deployment_superseded")
            if prior is None:
                db.execute("INSERT INTO deployments (id, payload) VALUES (?, ?)", (deployment_id, payload))
                db.commit()

            replay = prior is not None and bool(prior[2])
            runtime = self.rollout(body["images"], replay)
            if not replay:
                db.execute(
                    "UPDATE deployments SET succeeded = 1, runtime = ? WHERE id = ?",
                    (canonical_json(runtime), deployment_id),
                )
                db.commit()
            return self.success_result(body)

    def success_result(self, body):
        return {
            **{key: body[key] for key in ASSIGNMENT},
            "status": "SUCCEEDED",
            "deployed_images": body["images"],
        }

    def status(self, deployment_id):
        with self.locked_state(read_only=True) as db:
            row = db.execute("SELECT rowid, * FROM deployments WHERE id = ?", (deployment_id,)).fetchone()
            if row is None:
                raise DeployError(404, "deployment_not_found")
            if row["rowid"] != db.execute("SELECT max(rowid) FROM deployments").fetchone()[0]:
                raise DeployError(409, "deployment_superseded")
            body = json.loads(row["payload"], object_pairs_hook=json_object)
            self.validate_request(body)
            if body["deployment_id"] != deployment_id:
                raise DeployError(409, "deployment_conflict")
            if not row["succeeded"]:
                return {**body, "status": "PENDING"}
            if "runtime" not in row.keys() or row["runtime"] is None:
                raise DeployError(409, "runtime_not_verified")

            runtime = json.loads(row["runtime"])
            network_id = self.network_id()
            config_digests = {name: record["image_id"] for name, record in runtime.items()}
            expected = self.expected_runtime(body["images"], config_digests, network_id, 409)
            verified = self.verify_runtime(expected, network_id, 409)
            if self.runtime_evidence(expected, verified) != runtime:
                raise DeployError(409, "runtime_not_verified")
            return self.success_result(body)

    def inspect(self, kind, ref):
        return docker_inspect(self.docker, kind, ref)

    def network_id(self):
        name = f"{self.config.namespace}-net"
        network = self.inspect("network", name)
        network_id = network.get("Id", "")
        if (
            network.get("Name") != name or network.get("Driver") != "bridge"
            or network.get("Internal") is not True
            or (network.get("Labels") or {}).get(STAGE_LABEL) != self.config.stage_id
            or not HEX_ID.fullmatch(network_id)
        ):
            raise DeployError(409, "network_conflict")
        return network_id

    def manifest_config_digest(self, ref, status):
        options = ("--insecure",) if ref.split("/", 1)[0] == self.config.insecure_registry else ()
        try:
            manifest = json.loads(self.docker("manifest", "inspect", *options, ref), object_pairs_hook=json_object)
        except (ValueError, RecursionError):
            raise DeployError(status, "image_not_verified") from None
        if (
            not isinstance(manifest, dict) or manifest.get("mediaType") not in IMAGE_MANIFEST_TYPES
            or "manifests" in manifest
        ):
            raise DeployError(status, "image_not_verified")
        config = manifest.get("config")
        digest = config.get("digest") if isinstance(config, dict) else None
        if not isinstance(digest, str) or not DIGEST.fullmatch(digest):
            raise DeployError(status, "image_not_verified")
        return digest

    def image_id(self, ref, config_digest, status):
        return verified_image_id(self.inspect("image", ref), ref, config_digest, self.config.platform, status)

    def container_name(self, name):
        return f"{self.config.namespace}-{name}"

    def ownership_labels(self, name):
        return {STAGE_LABEL: self.config.stage_id, COMPONENT_LABEL: name}

    def owned_container(self, name, container_id=None):
        expected_name = self.container_name(name)
        if container_id is None:
            result = self.docker(
                "container", "ls", "--all", "--no-trunc", "--filter",
                f"name=^/{expected_name}$", "--format", "{{.ID}}",
            ).strip()
            if not result:
                return None
            container_id = result
        if not HEX_ID.fullmatch(container_id):
            raise DeployError(409, "container_conflict")
        container = self.inspect("container", container_id)
        labels = (container.get("Config") or {}).get("Labels") or {}
        if (
            container.get("Id") != container_id or container.get("Name") != "/" + expected_name
            or any(labels.get(key) != value for key, value in self.ownership_labels(name).items())
        ):
            raise DeployError(409, "container_conflict")
        return container

    def launch_label(self, component, network_id):
        spec = canonical_json([network_id, component.args, component.env, component.ports])
        return hashlib.sha256(spec.encode()).hexdigest()

    def matches_runtime(self, container, image_id, launch_label, network_id):
        if container is None:
            return False
        state = container.get("State") or {}
        network_name = f"{self.config.namespace}-net"
        networks = (container.get("NetworkSettings") or {}).get("Networks") or {}
        return (
            state.get("Running") is True and not state.get("Paused") and not state.get("Restarting")
            and bool(state.get("StartedAt"))
            and container.get("Image") == image_id
            and container["Config"]["Labels"].get(LAUNCH_LABEL) == launch_label
            and networks.keys() == {network_name} and networks[network_name].get("NetworkID") == network_id
        )

    def replace(self, name, container, image_id, launch_label, network_id):
        if container is not None:
            self.docker("container", "rm", "--force", container["Id"])
        component = self.config.components[name]
        flags = [
            "--name", self.container_name(name), "--network", network_id,
            "--platform", self.config.platform, "--pull=never",
        ]
        labels = {**self.ownership_labels(name), LAUNCH_LABEL: launch_label}
        for key, value in labels.items():
            flags.extend(("--label", f"{key}={value}"))
        for key, value in component.env:
            flags.extend(("--env", f"{key}={value}"))
        for port, host_port in component.ports:
            flags.extend(("--publish", f"127.0.0.1:{host_port}:{port}/tcp"))
        container_id = self.docker("container", "create", *flags, image_id, *component.args).strip()
        if self.owned_container(name, container_id).get("Image") != image_id:
            raise DeployError(502, "runtime_not_verified")
        self.docker("container", "start", container_id)

    def verify_runtime(self, expected, network_id, status):
        verified = {}
        for name, (image_id, launch_label) in expected.items():
            container = self.owned_container(name)
            if not self.matches_runtime(container, image_id, launch_label, network_id):
                raise DeployError(status, "runtime_not_verified")
            verified[name] = (container["Id"], container["State"]["StartedAt"])
        return verified

    def probe(self, component, container_id, status):
        for attempt in range(component.probe_attempts):
            if attempt:
                time.sleep(1)
            try:
                self.docker("container", "exec", container_id, *component.probe)
                return
            except DeployError:
                continue
        raise DeployError(status, "probe_failed")

    def expected_runtime(self, images, config_digests, network_id, status):
        return {
            name: (self.image_id(images[name], config_digests[name], status), self.launch_label(component, network_id))
            for name, component in self.config.components.items()
        }

    def runtime_evidence(self, expected, verified):
        return runtime_evidence({name: expected[name][0] for name in verified}, verified)

    def rollout(self, images, replay):
        network_id = self.network_id()
        status = 409 if replay else 502
        if not replay:
            # Check every name before the first change, even when a later component conflicts.
            for name in self.config.components:
                self.owned_container(name)
        config_digests = {
            name: self.manifest_config_digest(images[name], status)
            for name in self.config.components
        }
        if not replay:
            for name in self.config.components:
                self.docker("image", "pull", "--platform", self.config.platform, images[name])
        expected = self.expected_runtime(images, config_digests, network_id, status)
        if not replay:
            for name, (image_id, launch_label) in expected.items():
                container = self.owned_container(name)
                if not self.matches_runtime(container, image_id, launch_label, network_id):
                    self.replace(name, container, image_id, launch_label, network_id)

        verified = self.verify_runtime(expected, network_id, status)
        for name, (container_id, _) in verified.items():
            self.probe(self.config.components[name], container_id, status)
        if self.verify_runtime(expected, network_id, status) != verified:
            raise DeployError(status, "runtime_not_verified")
        return self.runtime_evidence(expected, verified)


def make_server(service, token, port):
    expected_auth = ("Bearer " + token).encode("ascii")

    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            self.request.settimeout(10)
            super().setup()

        def log_message(self, format, *args):
            pass

        def authorized(self):
            auth = self.headers.get_all("Authorization", [])
            supplied = auth[0].encode("latin-1") if len(auth) == 1 else b""
            if not hmac.compare_digest(supplied, expected_auth):
                self.respond(401, {"error": "unauthorized"})
                return False
            return True

        def do_GET(self):
            if not self.authorized():
                return
            prefix, _, deployment_id = self.path.rpartition("/")
            if prefix != "/deploy" or not is_deployment_id(deployment_id):
                self.respond(404, {"error": "not_found"})
                return
            self.respond_with(lambda: service.status(deployment_id))

        def do_POST(self):
            if not self.authorized():
                return
            if self.path != "/deploy":
                self.respond(404, {"error": "not_found"})
                return
            self.respond_with(lambda: service.deploy(self.read_request()))

        def respond_with(self, get_result):
            try:
                result = get_result()
            except DeployError as error:
                self.respond(error.status, {"error": str(error)})
            except (OSError, sqlite3.Error, ValueError, TypeError, KeyError, AttributeError):
                self.respond(500, {"error": "internal_error"})
            else:
                self.respond(200, result)

        def read_request(self):
            lengths = self.headers.get_all("Content-Length", [])
            if (
                len(lengths) != 1 or not re.fullmatch(r"[0-9]{1,10}", lengths[0])
                or "Transfer-Encoding" in self.headers
                or self.headers.get_content_type() != "application/json"
            ):
                raise DeployError(400, "invalid_request")
            length = int(lengths[0])
            if length > MAX_BODY_BYTES:
                raise DeployError(413, "request_too_large")
            try:
                data = self.rfile.read(length)
                if len(data) != length:
                    raise ValueError("incomplete body")
                return json.loads(data.decode("utf-8"), object_pairs_hook=json_object)
            except (TimeoutError, ValueError, RecursionError):
                raise DeployError(400, "invalid_request") from None

        def respond(self, status, data):
            body = json.dumps(data).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    class Server(ThreadingHTTPServer):
        # Wait for admitted deploys when shutting down normally.
        daemon_threads = False

        def handle_error(self, request, client_address):
            # Request headers, commands and subprocess output stay out of server logs.
            pass

    return Server(("127.0.0.1", port), Handler)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--state-dir", type=Path, required=True)
    parser.add_argument("--token-file", type=Path, required=True)
    parser.add_argument("--port", type=int, default=8765)
    options = parser.parse_args()
    os.umask(0o077)
    try:
        config = Config.from_dict(json.loads(
            options.config.read_text(encoding="utf-8"), object_pairs_hook=json_object,
        ))
        token_stat = options.token_file.stat()
        if token_stat.st_uid != os.getuid() or token_stat.st_mode & 0o077:
            raise ValueError("token file must be private and owned by the service user")
        token = options.token_file.read_text(encoding="ascii").rstrip("\r\n")
        if not re.fullmatch(r"[A-Za-z0-9._~+/-]{32,}={0,2}", token):
            raise ValueError("token file must contain one bearer token of at least 32 characters")
        options.state_dir.mkdir(mode=0o700, exist_ok=True)
        state_stat = options.state_dir.stat()
        if state_stat.st_uid != os.getuid() or state_stat.st_mode & 0o077:
            raise ValueError("state directory must be private and owned by the service user")
        server = make_server(Service(config, options.state_dir, Docker(config)), token, options.port)
    except (OSError, ValueError) as error:
        # Only internally authored validation messages are safe to echo.
        if type(error) is ValueError:
            parser.error(str(error))
        parser.error("could not load configuration, token or state, or bind loopback port")
    with server:
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
