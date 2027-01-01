"""Read-only runtime verification for the local Pi Compose deployment."""

from contextlib import closing
from dataclasses import dataclass
import http.client
import json
import os
import re

from digest_service import (
    DIGEST, HEX_ID, DeployError, Docker, docker_inspect, json_object, runtime_evidence, verified_image_id,
)
from portainer_prod import COMPONENTS, PLATFORM, STACK_NAME


STACK_NETWORK = f"{STACK_NAME}_default"
COMPOSE_LABEL = "com.docker.compose."
WATCHTOWER_LABEL = "com.centurylinklabs.watchtower.enable"
BACKEND_PORT = 8008
FRONTEND_PORT = 3080
PROBE_TIMEOUT = 3
MAX_HEALTH_BYTES = 4096


@dataclass(frozen=True)
class _LocalDocker:
    docker_binary: str = "/usr/bin/docker"
    docker_socket: str = "/var/run/docker.sock"


def object_field(record, key):
    value = record.get(key)
    return value if isinstance(value, dict) else {}


def has_id(value):
    return isinstance(value, str) and HEX_ID.fullmatch(value) is not None


class ProdRuntimeVerifier:
    """Confirm both running instances against server-configured PROD expectations."""

    def __init__(self, profile, *, hostname):
        if not isinstance(hostname, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.-]{0,252}", hostname):
            raise ValueError("expected the local Pi hostname")
        self._profile = profile
        self._hostname = hostname
        self._docker = Docker(_LocalDocker())

    def verify(self, images, config_digests):
        """Return the existing runtime evidence shape after a fresh double inspection."""
        self._profile.validate_images(images)
        if (
            not isinstance(config_digests, dict) or config_digests.keys() != images.keys()
            or any(not isinstance(digest, str) or not DIGEST.fullmatch(digest) for digest in config_digests.values())
        ):
            raise DeployError(400, "invalid_prod_config_digests")
        host = os.uname()
        if host.nodename != self._hostname or host.sysname != "Linux" or host.machine not in ("aarch64", "arm64"):
            raise DeployError(409, "prod_host_mismatch")
        expected_images, expected_configs = dict(images), dict(config_digests)
        network_id, evidence = self._snapshot(expected_images, expected_configs)
        self._probe("backend", BACKEND_PORT, "/api/v1/health")
        self._probe("frontend", FRONTEND_PORT, "/")
        if self._snapshot(expected_images, expected_configs) != (network_id, evidence):
            raise DeployError(409, "runtime_not_verified")
        return evidence

    def _snapshot(self, images, config_digests):
        network = docker_inspect(self._docker, "network", STACK_NETWORK)
        labels = object_field(network, "Labels")
        network_id = network.get("Id")
        if (
            not has_id(network_id) or network.get("Name") != STACK_NETWORK
            or network.get("Driver") != "bridge" or network.get("Scope") != "local"
            or labels.get(COMPOSE_LABEL + "project") != STACK_NAME
            or labels.get(COMPOSE_LABEL + "network") != "default"
        ):
            raise DeployError(409, "runtime_not_verified")
        image_ids, verified = {}, {}
        for name in COMPONENTS:
            container_name, container = self._inspect_component(name)
            container_id, started_at = self._verify_container(
                name, container_name, container, images[name], config_digests[name], network_id,
            )
            image = docker_inspect(self._docker, "image", config_digests[name])
            image_ids[name] = verified_image_id(image, images[name], config_digests[name], PLATFORM, 409)
            verified[name] = (container_id, started_at)
        return network_id, runtime_evidence(image_ids, verified)

    def _inspect_component(self, name):
        """Container einer Komponente: neuer Name kikokon-*, TW-491-Übergang (entfernen ab 2027-03-31) alter Name."""
        last_error = None
        for container_name in (f"kikokon-{name}", f"threadweaver-{name}"):
            try:
                return container_name, docker_inspect(self._docker, "container", container_name)
            except DeployError as exc:
                last_error = exc
        raise last_error

    @staticmethod
    def _verify_container(name, container_name, container, ref, image_id, network_id):
        config = object_field(container, "Config")
        labels = object_field(config, "Labels")
        state = object_field(container, "State")
        container_id, started_at = container.get("Id"), state.get("StartedAt")
        if (
            not has_id(container_id) or container.get("Name") != "/" + container_name
            or labels.get(COMPOSE_LABEL + "project") != STACK_NAME
            or labels.get(COMPOSE_LABEL + "service") != name
            or labels.get(WATCHTOWER_LABEL) != "false"
            or state.get("Status") != "running" or state.get("Running") is not True
            or any(state.get(flag) is not False for flag in ("Paused", "Restarting", "Dead"))
            or not isinstance(started_at, str) or not started_at or started_at.startswith("0001-")
            or ("Health" in state and object_field(state, "Health").get("Status") != "healthy")
            or config.get("Image") != ref or container.get("Image") != image_id
        ):
            raise DeployError(409, "runtime_not_verified")
        network_mode = object_field(container, "HostConfig").get("NetworkMode")
        settings = object_field(container, "NetworkSettings")
        networks = object_field(settings, "Networks")
        if name == "backend":
            env = config.get("Env")
            valid_network = (
                network_mode == "host" and networks.keys() == {"host"}
                and isinstance(env, list)
                and [item for item in env if isinstance(item, str) and item.startswith("PORT=")] == [f"PORT={BACKEND_PORT}"]
            )
        else:
            bindings = object_field(settings, "Ports").get("80/tcp")
            valid_network = (
                network_mode == STACK_NETWORK and networks.keys() == {STACK_NETWORK}
                and object_field(networks, STACK_NETWORK).get("NetworkID") == network_id
                and isinstance(bindings, list)
                and any(
                    isinstance(binding, dict) and binding.get("HostIp") in ("0.0.0.0", "127.0.0.1")
                    and binding.get("HostPort") == str(FRONTEND_PORT)
                    for binding in bindings
                )
            )
        if not valid_network:
            raise DeployError(409, "runtime_not_verified")
        return container_id, started_at

    @staticmethod
    def _probe(name, port, path):
        try:
            with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=PROBE_TIMEOUT)) as connection:
                # HTTPConnection issues one direct request, with no proxy or redirect handling.
                connection.request("GET", path)
                with closing(connection.getresponse()) as response:
                    if response.status == 200 and ProdRuntimeVerifier._healthy(name, response):
                        return
        except (OSError, http.client.HTTPException, ValueError, RecursionError):
            raise DeployError(502, "probe_failed") from None
        raise DeployError(502, "probe_failed")

    @staticmethod
    def _healthy(name, response):
        content_type = response.getheader("Content-Type", "").partition(";")[0].strip().lower()
        if name == "frontend":
            return content_type == "text/html" and bool(response.read(1))
        if content_type != "application/json":
            return False
        data = response.read(MAX_HEALTH_BYTES + 1)
        if len(data) > MAX_HEALTH_BYTES:
            return False
        health = json.loads(data, object_pairs_hook=json_object)
        return (
            isinstance(health, dict)
            and health.get("status") == "ok"
            and health.get("service") in ("KIKokon Backend", "ThreadWeaver Backend")
            and health.get("instance_mode") == "raspberry-pi"
        )
