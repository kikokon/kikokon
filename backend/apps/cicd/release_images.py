import hashlib
import re
from urllib.parse import urlsplit

import requests
from django.conf import settings

from apps.projects.container_fields import normalize_registry_url, registry_origin
from config.outbound_http import CredentialedRequestError, credentialed_request

from .services import DeployConfigurationError


DIGEST = re.compile(r"sha256:[a-f0-9]{64}")
SOURCE = re.compile(
    r"(?P<repo>[a-z0-9][a-z0-9._/-]*)(?::(?P<tag>[\w][\w.-]{0,127})|@(?P<digest>sha256:[a-f0-9]{64}))",
    re.ASCII,
)
INDEX_TYPES = {
    "application/vnd.oci.image.index.v1+json",
    "application/vnd.docker.distribution.manifest.list.v2+json",
}
IMAGE_TYPES = {
    "application/vnd.oci.image.manifest.v1+json",
    "application/vnd.docker.distribution.manifest.v2+json",
}


MANIFEST_ACCEPT_HEADERS = (
    "application/vnd.oci.image.index.v1+json, "
    "application/vnd.docker.distribution.manifest.list.v2+json, "
    "application/vnd.oci.image.manifest.v1+json, "
    "application/vnd.docker.distribution.manifest.v2+json"
)


def _obtain_registry_bearer_token(
    registry_base: str, repo_name: str, username: str, token: str
) -> str | None:
    """Tauscht Basic-Credentials gegen ein Docker-Registry-V2-Bearer-Token (Forgejo / Distribution)."""
    resp = credentialed_request(
        requests.get,
        f"{registry_base}/v2/token",
        params={"service": "container_registry", "scope": f"repository:{repo_name}:pull"},
        auth=(username, token),
        timeout=10,
        base_url=registry_base,
    )
    if resp.status_code != 200:
        return None
    body = resp.json()
    bearer = body.get("token") if isinstance(body, dict) else None
    return bearer if isinstance(bearer, str) else None


def _get_manifest(base, repo, reference, headers, auth):
    response = credentialed_request(
        requests.get,
        f"{base}/v2/{repo}/manifests/{reference}",
        headers=headers,
        auth=auth,
        timeout=(5, 10),
        base_url=base,
    )
    if response.status_code != 200:
        raise DeployConfigurationError(f"Registry-Manifest für {repo} fehlt (HTTP {response.status_code}).")
    digest = f"sha256:{hashlib.sha256(response.content).hexdigest()}"
    if response.headers.get("Docker-Content-Digest", digest) != digest or (
        DIGEST.fullmatch(reference) and reference != digest
    ):
        raise DeployConfigurationError(f"Registry-Manifest für {repo} hat einen abweichenden Digest.")
    media_type = response.headers.get("Content-Type", "").split(";", 1)[0].strip()
    manifest = response.json()
    if not isinstance(manifest, dict) or manifest.get("schemaVersion") != 2:
        raise DeployConfigurationError(f"Ungültiges Registry-Manifest für {repo}.")
    return digest, media_type, manifest


def _platform_manifest(manifest, platform):
    if not platform:
        raise DeployConfigurationError("Für einen Multi-Arch-Index muss die Stage eine Plattform konfigurieren.")
    descriptors = manifest.get("manifests")
    if not isinstance(descriptors, list):
        raise DeployConfigurationError("Ungültiger Multi-Arch-Index.")
    matches = []
    for descriptor in descriptors:
        if not isinstance(descriptor, dict) or descriptor.get("mediaType") not in IMAGE_TYPES:
            continue
        target = descriptor.get("platform")
        if not isinstance(target, dict):
            continue
        parts = [target.get("os"), target.get("architecture")]
        if target.get("variant"):
            parts.append(target["variant"])
        if all(isinstance(part, str) for part in parts) and "/".join(parts) == platform:
            matches.append(descriptor.get("digest"))
    if len(matches) != 1 or not isinstance(matches[0], str) or not DIGEST.fullmatch(matches[0]):
        raise DeployConfigurationError(f"Kein eindeutiges Registry-Manifest für Plattform {platform}.")
    return matches[0]


def resolve_release_images(sources, platform, registry_base=None, credentials=None):
    """Liefert verifizierte Quell- und Plattform-Referenzen je Komponente.

    TW-269: `registry_base` (z. B. Registry einer Container-Stage) ersetzt REGISTRY_BASE_URL; `credentials`
    ist dann (Benutzer, Token) dieser Registry – die globalen Zugangsdaten gehen nur an die globale Registry.
    """
    base = normalize_registry_url(registry_base or settings.REGISTRY_BASE_URL)
    origin = registry_origin(base)
    if origin is None:
        raise DeployConfigurationError("Ungültige REGISTRY_BASE_URL.")
    parts = urlsplit(base)
    if credentials is None and origin != registry_origin(settings.REGISTRY_BASE_URL):
        credentials = ("", "")
    parsed_sources = {}
    for component, source in sources.items():
        match = SOURCE.fullmatch(source) if isinstance(source, str) else None
        if not component or not match or any(part in ("", ".", "..") for part in match["repo"].split("/")):
            raise DeployConfigurationError("Ungültige Image-Quelle in RELEASE_DEPLOY_TARGETS.")
        parsed_sources[component] = (match["repo"], match["tag"] or match["digest"])

    source_refs = {}
    image_refs = {}
    try:
        for component, (repo, reference) in parsed_sources.items():
            if credentials is None:
                token = settings.REGISTRY_TOKEN or settings.FORGEJO_API_TOKEN
                username = settings.REGISTRY_USERNAME
            else:
                username, token = credentials
            bearer = _obtain_registry_bearer_token(base, repo, username, token) if token else None
            headers = {"Accept": MANIFEST_ACCEPT_HEADERS}
            if bearer:
                headers["Authorization"] = f"Bearer {bearer}"
            auth = (username, token) if token and not bearer else None

            digest, media_type, manifest = _get_manifest(base, repo, reference, headers, auth)
            repository = f"{parts.netloc}/{repo}"
            source_refs[component] = f"{repository}@{digest}"
            if media_type in INDEX_TYPES:
                selected_digest = _platform_manifest(manifest, platform)
                digest, media_type, _ = _get_manifest(base, repo, selected_digest, headers, auth)
            if media_type not in IMAGE_TYPES:
                raise DeployConfigurationError(f"Registry-Manifest für {repo} ist kein einzelnes Container-Image.")
            image_refs[component] = f"{repository}@{digest}"
    except DeployConfigurationError:
        raise
    except CredentialedRequestError as exc:
        raise DeployConfigurationError(str(exc)) from exc
    except (requests.RequestException, ValueError) as exc:
        raise DeployConfigurationError("Die Registry lieferte keinen verifizierbaren Image-Stand.") from exc
    return source_refs, image_refs
