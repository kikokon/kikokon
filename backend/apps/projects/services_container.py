"""TW-205: Container-Stages – Release-Image per Digest über SSH ausrollen (Docker oder Rootless Podman).

Ablauf eines Deploys (immer im Hintergrund, nie im HTTP-Request), jeder Schritt einzeln protokolliert:
  pull      Image per unveränderlichem Digest holen und den Digest auf dem Ziel bestätigen
  db_check  DB-Vorprüfung – mit Flyway (TW-207) verbindlich per JDBC im internen Testnetz: Ziel-DB/Service,
            Migrationsbenutzer, effektives Schema, Rechte und Quota gegen die Sollwerte der Stage; ohne Flyway nur TCP
  flyway    Migration mit eigenem Migrationsbenutzer (Sperre je DB-Ziel), erreichte Schema-Version am Auftrag/Release
  start     Container starten (alter Stand bleibt als <name>-prev bis zum grünen Health-Check)
  health    Health-URL (und DB-Health) bis zur Frist abfragen, laufenden Digest nachweisen
  smoke     Pflicht-Smoke-Test (Playwright auf dem Worker) für genau den laufenden Digest – TEST-Stages
  smoke_login  mit Smoke-Zugang an der Stage (TW-278): e2e/smoke.sh des ausgerollten Commits mit Anmeldung
Scheitert start oder health, wird der vorherige Container wiederhergestellt. Fehler gehen als Diagnose
an Auftrag, Release und – als Kommentar – an die Tasks, deren PR den Commit geliefert hat (Vorbild TW-201).
"""
import logging
import re
import shlex
import time
from datetime import timedelta
from typing import Any, Callable, Dict, List, Optional

import requests
from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone

from . import container, container_fields, db_precheck, secret_box
from .container_runtime import ContainerRuntime, RemoteError, SshTarget, ssh_runner
from .dummy_stage import effective_dummy_mode, extract_active_dummy_switches, prod_dummy_block_reason
from .models import ProjectStage
from .models_container import ContainerJob, ContainerStageConfig, MigrationLock
from .services_release_deploy import INACTIVE_STAGE_REASON, target_stage_ids

logger = logging.getLogger(__name__)

STALE_MINUTES = 60
LOG_TAIL_CHARS = 4000
SCREENSHOT_MAX_CHARS = 600_000
SMOKE_TIMEOUT = 900
HEALTH_INTERVAL = 5
DB_TOOL_TIMEOUT = 600
FLYWAY_TIMEOUT = 900
DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
STEP_LABELS = {
    "pull": "Image holen", "db_check": "DB-Vorprüfung", "flyway": "Flyway-Migration", "start": "Containerstart",
    "health": "Health-Check", "smoke": "Smoke-Test", "smoke_login": "Smoke-Test mit Anmeldung", "connect": "Verbindung",
}
FEEDBACK_AUTHOR = "Container-Worker"

# In Tests ersetzbar: liefert den Runner für ein Ziel und den Schlafzeitgeber
make_runner: Callable = ssh_runner
sleep: Callable[[float], None] = time.sleep
monotonic: Callable[[], float] = time.monotonic


class ContainerJobError(Exception):
    def __init__(self, message: str, status: int = 409):
        super().__init__(message)
        self.status = status


class StepFailed(Exception):
    pass


# --------------------------------------------------------------------------- Hilfen

def run_in_background(fn: Callable, *args) -> None:
    from .services_apex import run_in_background as _bg

    _bg(fn, *args)


def stale_jobs(now):
    return ContainerJob.objects.filter(status="RUNNING", created_at__lt=now - timedelta(minutes=STALE_MINUTES))


def expire_stale() -> int:
    return stale_jobs(timezone.now()).update(
        status="FAILED", finished_at=timezone.now(),
        message="Abgebrochen: keine Rückmeldung (Backend neu gestartet oder Ziel nicht erreichbar).",
    )


def serialize(job: Optional[ContainerJob], with_screenshot: bool = False) -> Optional[Dict[str, Any]]:
    if job is None:
        return None
    diagnosis = dict(job.diagnosis or {})
    if not with_screenshot and diagnosis.get("screenshot_b64"):
        diagnosis["screenshot_b64"] = ""
        diagnosis["has_screenshot"] = True
    return {
        "id": job.id, "stage_id": job.stage_id, "kind": job.kind, "status": job.status, "commit_sha": job.commit_sha,
        "image_ref": job.image_ref, "running_digest": job.running_digest, "health_status": job.health_status,
        "smoke_status": job.smoke_status, "failed_step": job.failed_step, "steps": job.steps or [],
        "migration_status": job.migration_status, "schema_version": job.schema_version, "db_check": job.db_check or {},
        "diagnosis": diagnosis, "message": job.message, "restored_previous": job.restored_previous,
        "release_id": job.release_id, "triggered_by": job.triggered_by,
        "created_at": job.created_at, "finished_at": job.finished_at,
    }


def latest_jobs(stage: ProjectStage, limit: int = 5) -> List[Dict[str, Any]]:
    expire_stale()
    return [serialize(j) for j in stage.container_jobs.all()[:limit]]


def digest_of(image_ref: str) -> str:
    return image_ref.rpartition("@")[2] if "@" in image_ref else ""


def _redactor(secrets: List[str]) -> Callable[[str], str]:
    pattern = re.compile(r"(?i)(password|passwd|pwd|token|secret)(\s*[=:]\s*)\S+")

    def redact(text: str) -> str:
        text = text or ""
        for value in sorted(set(secrets), key=len, reverse=True):
            text = text.replace(value, "***")
        return pattern.sub(r"\1\2***", text)

    return redact


def _tls_verify(config: Optional[ContainerStageConfig] = None) -> bool:
    base = container.registry_base(config) if config is not None else settings.REGISTRY_BASE_URL
    return not base.lower().startswith("http://")


def _worker():
    from apps.ai_assistant.worker_service import WorkerService

    return WorkerService()


def _ensure_awake(host: str, worker=None) -> None:
    """Liegt die Stage auf dem Worker, ihn vor SSH wecken (WoL); danach gilt wieder die Idle-Regel."""
    from urllib.parse import urlsplit

    worker = worker or _worker()
    if (urlsplit(worker.base_url).hostname or "").lower() != host.lower():
        return
    if not worker.get_status(timeout=1.5).get("is_awake"):
        woke = worker.wake(wait_for_online=True, max_wait_sec=25)
        if not woke.get("is_awake"):
            raise RemoteError(woke.get("message") or "Worker schläft und ist nicht aufgewacht.")


def _runtime(config: ContainerStageConfig) -> ContainerRuntime:
    target = SshTarget(host=config.ssh_host, port=config.ssh_port, user=config.ssh_user,
                       host_key=config.ssh_host_key, private_key=container.private_key(config))
    return ContainerRuntime(config.runtime, make_runner(target))


def _env_file_content(env: Dict[str, str]) -> str:
    return "".join(f"{k}={v}\n" for k, v in env.items())


# --------------------------------------------------------------------------- Start

def _preflight(stage: ProjectStage, config: ContainerStageConfig, *, require_active: bool = False) -> None:
    if stage.deploy_kind != "container":
        raise ContainerJobError(f"Stage „{stage.name}“ ist keine Container-Stage.", 400)
    if require_active and not stage.is_active:
        raise ContainerJobError(INACTIVE_STAGE_REASON)
    if not secret_box.key_configured():
        raise ContainerJobError(secret_box.MISSING_KEY_MESSAGE)
    missing = container.missing_settings(stage, config)
    if missing:
        raise ContainerJobError("An der Container-Stage fehlt noch: " + ", ".join(missing) + ".", 400)
    expire_stale()
    if stage.container_jobs.filter(status="RUNNING").exists():
        raise ContainerJobError("Für diese Stage läuft schon ein Container-Auftrag. Bitte warten.")


def start(stage: ProjectStage, kind: str, *, image_ref: str = "", commit: str = "", actor: str = "",
          release=None, deployment=None) -> ContainerJob:
    if kind not in dict(ContainerJob.KIND_CHOICES):
        raise ContainerJobError("Unbekannter Container-Auftrag.", 400)
    require_active = kind in ("DEPLOY", "ROLLBACK")
    if require_active and not stage.is_active:
        raise ContainerJobError(INACTIVE_STAGE_REASON)
    config = container.get_config(stage)
    _preflight(stage, config, require_active=require_active)
    if kind == "ROLLBACK":
        image_ref = config.previous_image_ref
        if not image_ref:
            raise ContainerJobError("Kein vorheriger Stand an dieser Stage vermerkt.")
    if kind in ("DEPLOY", "ROLLBACK") and not DIGEST_RE.match(digest_of(image_ref)):
        raise ContainerJobError("Ausgerollt wird nur per unveränderlichem Digest (…@sha256:…).", 400)
    job = ContainerJob.objects.create(
        stage=stage, kind=kind, commit_sha=(commit or "").lower(), image_ref=image_ref, triggered_by=(actor or "")[:150],
        release=release, deployment=deployment, smoke_status="PENDING" if kind != "CHECK" and stage.role == "TEST" else "",
    )
    run_in_background(run_job, job.id)
    return job


def resolve_image(config: ContainerStageConfig, commit: str) -> Dict[str, str]:
    """Digest des Images <repo>:<commit> aus der Registry der Stage (verifiziert, Plattform der Stage)."""
    from apps.cicd.release_images import resolve_release_images
    from apps.cicd.services import DeployConfigurationError

    try:
        if config.registry_base_url and not container.allowed_registry(config.registry_base_url):
            raise DeployConfigurationError("Registry-Origin der Stage ist nicht freigegeben.")
        source_refs, image_refs = resolve_release_images(
            {"app": f"{config.image_repository}:{commit}"}, config.platform,
            registry_base=container.registry_base(config), credentials=container.registry_credentials(config))
    except DeployConfigurationError as exc:
        raise ContainerJobError(f"Image für Commit {commit[:12]} nicht gefunden: {exc}")
    return {"source": source_refs["app"], "image": image_refs["app"]}


def stage_image_ref(config: ContainerStageConfig, image_ref: str) -> str:
    """TW-269: Getesteten Stand in der Registry der Stage referenzieren, wenn diese eine andere ist (Mirror, z. B. OCIR):
    <stage-registry>/<image_repository der Stage>@<derselbe Digest>. Ein Digest ist inhaltsadressiert – gleicher Digest,
    gleiches Image; das Holen bestätigt ihn auf dem Ziel wie immer. Gleiche Registry: Referenz unverändert."""
    netloc = container_fields.registry_netloc(container.registry_base(config))
    name, _, digest = image_ref.rpartition("@")
    if not netloc or not name or name.split("/", 1)[0].lower() == netloc or not config.image_repository:
        return image_ref
    return f"{netloc}/{config.image_repository}@{digest}"


def green_commit(stage: ProjectStage) -> str:
    from .services_apex import ApexJobError, green_main_commit

    try:
        return green_main_commit(stage, label="Anwendung")
    except ApexJobError as exc:
        raise ContainerJobError(str(exc), exc.status)


def start_test_deploy(stage: ProjectStage, actor: str = "") -> Dict[str, Any]:
    """Deploy-Knopf einer TEST-Stage: Image des grünen main-Stands per Digest ausrollen (asynchron)."""
    try:
        if not stage.is_active:
            raise ContainerJobError(INACTIVE_STAGE_REASON)
        if stage.role == "PROD":
            raise ContainerJobError("Prod-Stages bekommen einen Stand nur über ein Release (Releaseplan).")
        config = container.get_config(stage)
        _preflight(stage, config, require_active=True)
        commit = green_commit(stage)
        image = resolve_image(config, commit)
        job = start(stage, "DEPLOY", image_ref=image["image"], commit=commit, actor=actor)
    except ContainerJobError as exc:
        return {"success": False, "message": str(exc)}
    return {"success": True, "job_id": str(job.id),
            "message": f"Ausrollen von {commit[:12]} ({digest_of(image['image'])[:19]}…) gestartet – Schritte erscheinen an der Stage."}


# --------------------------------------------------------------------------- Ablauf

class _Run:
    def __init__(self, job: ContainerJob, redact: Callable[[str], str]):
        self.job = job
        self.redact = redact
        self.steps: List[Dict[str, Any]] = []

    def begin(self, step: str) -> Dict[str, Any]:
        entry = {"step": step, "label": STEP_LABELS.get(step, step), "status": "RUNNING", "message": "", "log": "",
                 "started_at": timezone.now().isoformat(), "finished_at": None}
        self.steps.append(entry)
        self._save()
        return entry

    def end(self, entry: Dict[str, Any], status: str, message: str = "", log: str = "") -> None:
        entry.update(status=status, message=self.redact(message)[:1000], log=self.redact(log)[-LOG_TAIL_CHARS:],
                     finished_at=timezone.now().isoformat())
        self._save()

    def skip(self, step: str, message: str) -> None:
        self.end(self.begin(step), "SKIPPED", message)

    def _save(self) -> None:
        ContainerJob.objects.filter(pk=self.job.pk).update(steps=self.steps)


def run_job(job_id, worker=None) -> ContainerJob:
    job = ContainerJob.objects.select_related("stage", "stage__project", "stage__application", "release", "deployment").get(id=job_id)
    stage = job.stage
    if job.kind in ("DEPLOY", "ROLLBACK") and not stage.is_active:
        if job.smoke_status == "PENDING":
            _set_smoke(job, "SKIPPED")
        return _finish(job, [], "FAILED", INACTIVE_STAGE_REASON, failed_step="connect")
    config = container.get_config(stage)
    missing = container.credential_targets_missing(stage, config)
    if not container.allowed_host(config.ssh_host):
        missing.append("SSH-Host in DEPLOY_ALLOWED_HOSTS")
    if missing:
        return _finish(job, [], "FAILED", ", ".join(missing), failed_step="connect")
    try:
        redact = _redactor(container.secret_values(config))
    except (secret_box.SecretDecryptError, secret_box.SecretsKeyMissing, ValueError) as exc:
        return _finish(job, [], "FAILED", str(exc), failed_step="connect")
    run = _Run(job, redact)
    try:
        _ensure_awake(config.ssh_host, worker)
        rt = _runtime(config)
        if job.kind == "CHECK":
            entry = run.begin("connect")
            info = rt.info()
            run.end(entry, "DONE", f"{info['runtime']} {info.get('version', '')} erreichbar"
                    + (" (rootless)" if info.get("rootless") == "true" else ""))
            message = run.steps[-1]["message"]
            if config.migrate_command:  # TW-207: Vorprüfung des Flyway-Ziels ohne Migration (nur lesend)
                entry = run.begin("db_check")
                expected = _expected_or_block(job, run, entry, config)
                # eigenes Wallet-Verzeichnis: das des laufenden Containers bleibt unberührt
                _db_precheck(job, config, rt, run, entry, expected, _wallet_volumes(config, rt, f"{config.container_name}-dbcheck"))
                message += "; " + run.steps[-1]["message"]
            return _finish(job, run.steps, "DONE", message)
        return _deploy(job, config, rt, run, worker)
    except StepFailed as exc:
        return _failed(job, config, run, str(exc))
    except (RemoteError, secret_box.SecretDecryptError, secret_box.SecretsKeyMissing, ValueError) as exc:
        if run.steps and run.steps[-1]["status"] == "RUNNING":
            run.end(run.steps[-1], "FAILED", str(exc))
        elif not run.steps:
            run.end(run.begin("connect"), "FAILED", str(exc))
        return _failed(job, config, run, str(exc))
    except Exception as exc:  # Netzwerk, Timeout …
        logger.warning("Container-Auftrag %s fehlgeschlagen: %s", job.id, type(exc).__name__)
        if run.steps and run.steps[-1]["status"] == "RUNNING":
            run.end(run.steps[-1], "FAILED", type(exc).__name__)
        return _failed(job, config, run, f"Unerwarteter Fehler: {type(exc).__name__}")


def _deploy(job: ContainerJob, config: ContainerStageConfig, rt: ContainerRuntime, run: _Run, worker) -> ContainerJob:
    stage = job.stage
    image_ref = job.image_ref
    digest = digest_of(image_ref)
    name = config.container_name
    prev_name = f"{name}-prev"
    rt.info()

    # 1. Image per Digest holen und bestätigen
    entry = run.begin("pull")
    res = rt.pull(image_ref, tls_verify=_tls_verify(config))
    if not res.ok:
        run.end(entry, "FAILED", "Image ließ sich nicht holen.", res.text)
        raise StepFailed(f"Image {image_ref} ließ sich nicht holen.")
    if not any(ref.endswith("@" + digest) for ref in rt.repo_digests(image_ref)):
        run.end(entry, "FAILED", "Digest auf dem Ziel nicht bestätigt.", res.text)
        raise StepFailed("Das geholte Image trägt nicht den erwarteten Digest.")
    run.end(entry, "DONE", f"{digest[:19]}… bestätigt")
    if config.network:
        net = rt.ensure_network(config.network)
        if not net.ok:
            raise StepFailed(f"Testnetz {config.network} ließ sich nicht anlegen: {run.redact(net.text)[-200:]}")

    env = container.runtime_env(config)
    volumes = _wallet_volumes(config, rt)

    # 2. DB-Vorprüfung, 3. Flyway – nicht bei einem Rücksprung (Migrationen laufen nur vorwärts;
    #    Schema-Reparatur ist ein eigener Schritt und kein Image-Rollback)
    if job.kind == "ROLLBACK":
        run.skip("db_check", "Rücksprung: keine DB-Vorprüfung.")
        run.skip("flyway", "Rücksprung: Migrationen laufen nur vorwärts.")
        _set_migration(job, "SKIPPED")
    elif config.migrate_command:
        _migrate(job, config, rt, run, image_ref, volumes)
    else:
        _db_check(config, rt, run, image_ref)
        run.skip("flyway", "Kein Flyway-Aufruf konfiguriert (Migration beim Start der Anwendung).")
        _set_migration(job, "SKIPPED")

    # 4. Containerstart (vorheriger Stand bleibt als <name>-prev)
    entry = run.begin("start")
    had_previous = rt.exists(name)
    rt.remove(prev_name)
    if had_previous:
        rt.stop(name)
        rename = rt.rename(name, prev_name)
        if not rename.ok:
            rt.start_existing(name)
            run.end(entry, "FAILED", "Laufender Container ließ sich nicht beiseitestellen.", rename.text)
            raise StepFailed("Der laufende Container ließ sich nicht beiseitestellen – nichts geändert.")
    try:
        running = _start_and_check(job, config, rt, run, entry, env, volumes, had_previous)
    except StepFailed:
        raise
    except Exception:
        # Abbruch mitten im Wechsel (SSH weg, Zeitüberschreitung): den vorherigen Stand nicht verwaist lassen
        try:
            _restore(job, rt, name, prev_name, had_previous, run)
        except Exception:
            logger.exception("Wiederherstellen nach Abbruch fehlgeschlagen (Auftrag %s)", job.id)
        raise
    # TW-275: auf TEST-Stages bleibt <name>-prev bis zum grünen Smoke-Test stehen (Rücksprungziel)
    keep_prev = had_previous and stage.role == "TEST" and job.kind == "DEPLOY" and config.smoke_rollback
    if not keep_prev:
        rt.remove(prev_name)
    now = timezone.now()
    before = {"current_image_ref": config.current_image_ref, "previous_image_ref": config.previous_image_ref,
              "deployed_image": stage.deployed_image}
    previous = config.current_image_ref if config.current_image_ref != image_ref else config.previous_image_ref
    ContainerStageConfig.objects.filter(pk=config.pk).update(
        current_image_ref=image_ref, previous_image_ref=previous, health_status="UP", health_checked_at=now)
    ProjectStage.objects.filter(pk=stage.pk).update(deployed_image=image_ref[:255], updated_at=now)
    job.running_digest, job.health_status = running, "UP"
    ContainerJob.objects.filter(pk=job.pk).update(running_digest=running, health_status="UP")

    # 6. Pflicht-Smoke-Test auf TEST-Stages – für genau diesen laufenden Digest
    if stage.role == "TEST":
        try:
            _smoke(job, config, rt, run, worker)
        except Exception as exc:
            if keep_prev:
                _restore_after_smoke(job, config, rt, run, before, exc)
            raise
        if keep_prev:
            rt.remove(prev_name)
    return _finish(job, run.steps, "DONE", f"{digest[:19]}… läuft auf „{stage.name}“, Health grün"
                   + (", Smoke-Test grün." if stage.role == "TEST" else "."))


def _start_and_check(job, config, rt, run, entry, env, volumes, had_previous) -> str:
    """Startet den neuen Container und wartet auf Health; liefert den tatsächlich laufenden Digest."""
    stage = job.stage
    image_ref = job.image_ref
    digest = digest_of(image_ref)
    name = config.container_name
    prev_name = f"{name}-prev"
    env_path = rt.write_env_file(name, _env_file_content(env))
    try:
        res = rt.start(name, image_ref, host_port=config.host_port, container_port=config.container_port,
                       bind_localhost=config.publish_localhost_only, network=config.network, env_file=env_path, volumes=volumes,
                       labels={"kikokon.stage": str(stage.id), "kikokon.digest": digest,
                               "kikokon.commit": job.commit_sha or ""})
    finally:
        rt.remove_file(env_path)
    if not res.ok:
        run.end(entry, "FAILED", "Container startet nicht.", res.text)
        _restore(job, rt, name, prev_name, had_previous, run)
        raise StepFailed("Der Container ließ sich nicht starten.")
    run.end(entry, "DONE", f"{config.runtime}: {name} gestartet")

    # 5. Health-Check + tatsächlich laufender Digest
    entry = run.begin("health")
    ok, detail = _wait_healthy(config, rt, name)
    running = rt.running_digest(name) if ok else ""
    if ok and running != digest:
        ok, detail = False, f"Laufender Digest {running or '–'} ≠ erwartet {digest}"
    if not ok:
        logs = rt.logs(name)
        run.end(entry, "FAILED", detail, logs)
        _restore(job, rt, name, prev_name, had_previous, run)
        ContainerJob.objects.filter(pk=job.pk).update(health_status="DOWN")
        job.health_status = "DOWN"
        raise StepFailed(f"Health-Check fehlgeschlagen: {detail}")
    run.end(entry, "DONE", detail)
    return running


def _db_check(config, rt, run, image_ref) -> None:
    if not config.db_jdbc_url:
        run.skip("db_check", "Keine Datenbank an der Stage konfiguriert.")
        return
    host, port = container_fields.parse_jdbc(config.db_jdbc_url)
    if not host:
        run.skip("db_check", "TNS-Alias mit Wallet: die Verbindung prüft der DB-Health-Check nach dem Start.")
        return
    entry = run.begin("db_check")
    image_ref = container.validate_db_image(image_ref)
    res = rt.run_once(image_ref, network=config.network, entrypoint="/bin/bash",
                      env={"TW_DB_HOST": host, "TW_DB_PORT": str(port)},
                      args=["-c", 'timeout 5 bash -c "exec 3<>/dev/tcp/$TW_DB_HOST/$TW_DB_PORT"'], timeout=120)
    where = f"{host}:{port}" + (f" im Netz {config.network}" if config.network else "")
    if not res.ok:
        run.end(entry, "FAILED", f"DB-Service {where} nicht erreichbar.", res.text)
        raise StepFailed(f"DB-Vorprüfung: {where} nicht erreichbar.")
    run.end(entry, "DONE", f"DB-Service {where} erreichbar")


def _wallet_volumes(config, rt, name: str = "") -> List[str]:
    """Wallet (falls hinterlegt) auf dem Ziel entpacken und als read-only-Volume für /opt/tw-wallet liefern."""
    if not config.db_wallet_enc:
        return []
    wallet_dir = rt.write_wallet(name or config.container_name, container.wallet_b64(config))
    return [f"{wallet_dir}:{container.WALLET_MOUNT}:ro"]


def _db_tool(config, rt, script: str, volumes: List[str]):
    """SQLcl-Einmal-Container; bei TNS-Alias mit eingebundenem Wallet (TNS_ADMIN=/opt/tw-wallet, read-only)."""
    image_ref = container.validate_db_image(config.db_tool_image)
    wallet = bool(volumes) and bool(container_fields.jdbc_tns_alias(config.db_jdbc_url))
    return rt.run_once(image_ref, network=config.network, args=["-S", "/nolog"], stdin=script,
                       env={"TNS_ADMIN": container.WALLET_MOUNT} if wallet else None,
                       volumes=volumes if wallet else None, timeout=DB_TOOL_TIMEOUT)


def _set_migration(job, status: str, version: Optional[str] = None) -> None:
    job.migration_status = status
    fields = {"migration_status": status}
    if version is not None:
        job.schema_version = fields["schema_version"] = version[:50]
    ContainerJob.objects.filter(pk=job.pk).update(**fields)


def _checks_text(result: Dict[str, Any]) -> str:
    return "\n".join(f"{'✓' if c['ok'] else '✗'} {c['label']}: {c['detail']}" for c in result.get("checks") or [])


def _block(job, run, entry, check: str, detail: str) -> None:
    """Vorprüfung nicht bestanden: Prüfpunkt festhalten und vor Flyway/Containerwechsel abbrechen."""
    label = db_precheck.CHECK_LABELS.get(check, check)
    result = {"ok": False, "failed": check, "checks": [{"check": check, "label": label, "ok": False, "detail": run.redact(detail)[:300]}],
              "facts": {}}
    job.db_check = result
    ContainerJob.objects.filter(pk=job.pk).update(db_check=result)
    if job.kind != "CHECK":
        _set_migration(job, "BLOCKED")
    message = f"DB-Vorprüfung – {label}: {detail}"
    run.end(entry, "FAILED", message, _checks_text(result))
    raise StepFailed(message)


def _expected_or_block(job, run, entry, config) -> Dict[str, Any]:
    try:
        return db_precheck.expected_values(config)
    except db_precheck.SettingsMissing as exc:
        _block(job, run, entry, "settings", str(exc))
        raise  # unerreichbar – _block wirft StepFailed


def orphaned_locks(now):
    running = ContainerJob.objects.filter(status="RUNNING").values("id")
    cutoff = now - timedelta(minutes=STALE_MINUTES)
    return MigrationLock.objects.filter(Q(created_at__lt=cutoff) | ~Q(job_id__in=running))


def _acquire_lock(target: str, job) -> str:
    """Sperre je DB-Ziel; liefert "" bei Erfolg, sonst den Halter. Verwaiste Sperren (Lauf beendet/zu alt) fallen weg."""
    orphaned_locks(timezone.now()).filter(target=target).delete()
    try:
        with transaction.atomic():
            MigrationLock.objects.create(target=target, job_id=job.id, stage_name=job.stage.name[:100])
    except IntegrityError:
        lock = MigrationLock.objects.filter(target=target).first()
        return f"Stage „{lock.stage_name}“" if lock else "ein anderer Lauf"
    return ""


def _migrate(job, config, rt, run, image_ref, volumes) -> None:
    """TW-207: Sollwerte → Sperre je Ziel → verbindliche Vorprüfung → Flyway. Jeder Fehler stoppt vor dem Containerwechsel."""
    entry = run.begin("db_check")
    expected = _expected_or_block(job, run, entry, config)
    try:
        image_ref = container.validate_db_image(image_ref)
    except ValueError as exc:
        _block(job, run, entry, "settings", str(exc))
    target = db_precheck.lock_target(expected)
    holder = _acquire_lock(target, job)
    if holder:
        _block(job, run, entry, "lock", f"Auf {target} migriert gerade {holder} – parallele Migrationen sind gesperrt.")
    try:
        _db_precheck(job, config, rt, run, entry, expected, volumes)
        _flyway(job, config, rt, run, image_ref, volumes, expected)
    finally:
        MigrationLock.objects.filter(target=target, job_id=job.id).delete()


def _db_precheck(job, config, rt, run, entry, expected, volumes=None) -> None:
    """Nur lesend: Anmeldung als Migrationsbenutzer über die JDBC-URL (Thin oder TNS-Alias mit Wallet) im Testnetz,
    Vergleich mit den Sollwerten."""
    script = db_precheck.precheck_script(expected, container.migration_password(config))
    res = _db_tool(config, rt, script, volumes or [])
    result = _redact_obj(db_precheck.evaluate(res.stdout + "\n" + res.stderr, res.code, expected), run.redact)
    job.db_check = result
    ContainerJob.objects.filter(pk=job.pk).update(db_check=result)
    if not result["ok"]:
        failed = next(c for c in result["checks"] if not c["ok"])
        if job.kind != "CHECK":
            _set_migration(job, "BLOCKED")
        message = f"DB-Vorprüfung – {failed['label']}: {failed['detail']}"
        run.end(entry, "FAILED", message, _checks_text(result))
        raise StepFailed(message)
    run.end(entry, "DONE", f"Ziel {expected['service']}/{expected['schema']} als {expected['user']} über {db_precheck.connect_label(expected)} geprüft "
                           f"(Rechte und Quota vorhanden)", _checks_text(result))


def _read_version(config, rt, expected, volumes=None) -> Dict[str, str]:
    """Erreichte Version aus der Flyway-Historie der Zieldatenbank (leer, wenn nicht lesbar)."""
    try:
        script = db_precheck.version_script(expected, container.migration_password(config))
        res = _db_tool(config, rt, script, volumes or [])
    except Exception as exc:  # Versionsabfrage darf das Ergebnis nicht verfälschen
        logger.warning("Schema-Version nicht lesbar: %s", type(exc).__name__)
        return {}
    facts = db_precheck.parse(res.stdout)
    return {"version": str(facts.get("schema_version") or "")[:50], "failed": str(facts.get("failed_version") or "")[:200]}


def _flyway(job, config, rt, run, image_ref, volumes, expected) -> None:
    entry = run.begin("flyway")
    parts = shlex.split(config.migrate_command)
    env_path = rt.write_env_file(f"{config.container_name}-migrate", _env_file_content(container.migration_env(config)))
    try:
        res = rt.run_once(image_ref, network=config.network, env_file=env_path, entrypoint=parts[0], args=parts[1:],
                          volumes=volumes, timeout=FLYWAY_TIMEOUT)
    finally:
        rt.remove_file(env_path)
    history = _read_version(config, rt, expected, volumes)
    version = history.get("version") or db_precheck.version_from_flyway_output(res.text)
    if not res.ok:
        _set_migration(job, "FAILED", version)
        failed = history.get("failed", "")
        message = (f"Flyway-Migration fehlgeschlagen – Containerwechsel angehalten, der laufende Container blieb unverändert. "
                   f"Letzte erfolgreiche Schema-Version: {version or '–'}"
                   + (f"; fehlgeschlagen: {failed.replace('|', ' – ')}" if failed else "")
                   + ". Oracle-DDL kann bereits wirksam sein: Schema getrennt vom Image-Rollback reparieren "
                     "(Migration rückwärtskompatibel korrigieren, ggf. flyway repair).")
        run.end(entry, "FAILED", message, res.text)
        raise StepFailed(message)
    _set_migration(job, "DONE", version)
    if version:
        ContainerStageConfig.objects.filter(pk=config.pk).update(db_schema_version=version)
    run.end(entry, "DONE", f"Migration erfolgreich – Schema {expected['schema']} auf Version {version or '?'}", res.text[-1500:])


def _wait_healthy(config, rt, name):
    base = f"http://127.0.0.1:{config.host_port}"
    deadline = monotonic() + config.health_timeout_seconds
    status = 0
    while True:
        if not rt.is_running(name):
            return False, "Container läuft nicht mehr (abgestürzt?)."
        status = rt.http_status(base + config.health_path)
        if status == 200:
            break
        if monotonic() >= deadline:
            return False, f"{config.health_path} antwortet nach {config.health_timeout_seconds} s mit HTTP {status or '–'}."
        sleep(HEALTH_INTERVAL)
    if config.db_jdbc_url and config.db_health_path:
        db_status = 0
        for _ in range(6):
            db_status = rt.http_status(base + config.db_health_path)
            if db_status == 200:
                break
            sleep(HEALTH_INTERVAL)
        if db_status != 200:
            return False, f"Anwendung läuft, aber {config.db_health_path} meldet HTTP {db_status or '–'} (Datenbank nicht erreichbar)."
        return True, f"{config.health_path} und {config.db_health_path}: HTTP 200"
    return True, f"{config.health_path}: HTTP 200"


def _restore(job, rt, name, prev_name, had_previous, run) -> None:
    rt.remove(name)
    if not had_previous:
        return
    if rt.rename(prev_name, name).ok and rt.start_existing(name).ok:
        job.restored_previous = True
        ContainerJob.objects.filter(pk=job.pk).update(restored_previous=True)
        run.steps[-1]["message"] = (run.steps[-1].get("message", "") + " Vorheriger Stand wiederhergestellt.").strip()
    else:
        run.steps[-1]["message"] = (run.steps[-1].get("message", "") + " Vorheriger Stand ließ sich NICHT wiederherstellen.").strip()
    run._save()


def _restore_after_smoke(job, config, rt, run, before: Dict[str, str], exc: Exception) -> None:
    """TW-275: roter oder nicht gelaufener Smoke-Test → <name>-prev zurück; die Diagnose des Digests bleibt am Auftrag."""
    name = config.container_name
    if run.steps and run.steps[-1]["status"] == "RUNNING":  # Abbruch mitten im Smoke-Test
        run.end(run.steps[-1], "FAILED", f"Smoke-Test abgebrochen: {type(exc).__name__}")
    try:
        _restore(job, rt, name, f"{name}-prev", True, run)
    except Exception:
        logger.exception("Wiederherstellen nach Smoke-Test fehlgeschlagen (Auftrag %s)", job.id)
    now = timezone.now()
    if job.restored_previous:
        # Laufender Stand = vorheriger Stand: Stage-Zeiger wie vor dem Deploy
        ContainerStageConfig.objects.filter(pk=config.pk).update(
            current_image_ref=before["current_image_ref"], previous_image_ref=before["previous_image_ref"],
            health_checked_at=now)
        ProjectStage.objects.filter(pk=job.stage.pk).update(deployed_image=before["deployed_image"], updated_at=now)
    else:
        ContainerStageConfig.objects.filter(pk=config.pk).update(health_status="DOWN", health_checked_at=now)


def _smoke(job, config, rt, run, worker) -> None:
    from apps.cicd.services import validate_deploy_url

    stage = job.stage
    payload = {
        "base_url": stage.target_url,
        "routes": list(config.smoke_routes or []) or ["/"],
        "expected_digest": digest_of(job.image_ref),
        "forbid_dummy": effective_dummy_mode(stage) == ProjectStage.DummyMode.OFF,
    }
    entry = run.begin("smoke")
    try:
        validate_deploy_url(stage.target_url)
    except Exception as exc:
        run.end(entry, "FAILED", f"Ziel-URL nicht erlaubt: {exc}")
        _set_smoke(job, "FAILED")
        raise StepFailed("Smoke-Test nicht gestartet: Ziel-URL nicht erlaubt.")
    _smoke_result(job, config, rt, run, entry, _worker_post("/container/smoke", payload, SMOKE_TIMEOUT, worker))
    if config.smoke_user and config.smoke_password_enc:
        entry = run.begin("smoke_login")
        _smoke_result(job, config, rt, run, entry, _login_smoke(job, config, worker))
    _set_smoke(job, "PASSED")


def _login_smoke(job, config, worker) -> Dict[str, Any]:
    """TW-278: angemeldeter Smoke-Test aus dem Repo der Anwendung, im Stand des ausgerollten Commits."""
    from .services_apex import repo_of

    from apps.cicd.services import validate_deploy_url

    try:
        validate_deploy_url(job.stage.target_url)
    except Exception as exc:
        return {"success": False, "not_run": True, "message": str(exc)}
    if config.smoke_password_target != job.stage.target_url:
        return {"success": False, "not_run": True, "message": "ADMIN-Bestätigung der Smoke-Ziel-URL fehlt."}
    _, repo_path = repo_of(job.stage)
    if not repo_path:
        return {"success": False, "not_run": True, "message": "Für die Anwendung/das Projekt ist kein Repo-Pfad auf dem Worker hinterlegt."}
    commit = job.commit_sha or _commit_of_image(job)
    if not SHA_RE.match(commit):
        return {"success": False, "not_run": True, "message": "Der Commit des laufenden Images ist nicht bekannt."}
    return _worker_post("/container/e2e", {
        "base_url": job.stage.target_url, "username": config.smoke_user, "password": container.smoke_password(config),
        "repo_path": repo_path, "commit": commit, "expected_digest": digest_of(job.image_ref),
    }, SMOKE_TIMEOUT, worker)


def _commit_of_image(job) -> str:
    """Ein Rollback kennt nur den Digest – der Commit steht am früheren Deploy desselben Images."""
    return (ContainerJob.objects.filter(stage=job.stage, image_ref=job.image_ref).exclude(commit_sha="")
            .order_by("-created_at").values_list("commit_sha", flat=True).first() or "")


def _smoke_result(job, config, rt, run, entry, result: Dict[str, Any]) -> None:
    """Ergebnis eines Smoke-Schritts festhalten; alles außer Grün stoppt den Lauf und sperrt die Promotion."""
    digest = digest_of(job.image_ref)
    # Der Test zählt nur für den Digest, der danach immer noch läuft
    still = rt.running_digest(config.container_name)
    if result.get("success") and still != digest:
        result = {**result, "success": False, "message": f"Während des Smoke-Tests lief ein anderer Digest ({still or '–'})."}
    switches = extract_active_dummy_switches(result)
    if switches:
        job.diagnosis = {**(job.diagnosis or {}), "active_dummy_switches": switches}
        ContainerJob.objects.filter(pk=job.pk).update(diagnosis=job.diagnosis)
        if effective_dummy_mode(job.stage) == ProjectStage.DummyMode.OFF and result.get("success"):
            result = {
                **result,
                "success": False,
                "message": f"Smoke-Test meldet aktive Klick-Dummy-Schalter ({', '.join(switches)}).",
            }
    diagnosis = {k: result.get(k) for k in ("findings", "console_errors", "network_errors", "route", "screenshot_route") if result.get(k)}
    shot = str(result.get("screenshot_b64") or "")
    if shot and len(shot) <= SCREENSHOT_MAX_CHARS:
        diagnosis["screenshot_b64"] = shot
    if result.get("success"):
        run.end(entry, "DONE", str(result.get("message") or "Smoke-Test grün"))
        return
    status = "SKIPPED" if result.get("not_run") else "FAILED"
    run.end(entry, "FAILED", str(result.get("message") or "Smoke-Test fehlgeschlagen."), _findings_text(diagnosis))
    _set_smoke(job, status)
    job.diagnosis = {**(job.diagnosis or {}), **_redact_obj(diagnosis, run.redact)}
    ContainerJob.objects.filter(pk=job.pk).update(diagnosis=job.diagnosis)
    raise StepFailed("Smoke-Test nicht grün: " + str(result.get("message") or "fehlgeschlagen")[:300])


def _set_smoke(job, status: str) -> None:
    job.smoke_status = status
    ContainerJob.objects.filter(pk=job.pk).update(smoke_status=status)


def _redact_obj(value, redact):
    if isinstance(value, str):
        return redact(value) if len(value) < 10000 else value
    if isinstance(value, list):
        return [_redact_obj(v, redact) for v in value]
    if isinstance(value, dict):
        return {k: _redact_obj(v, redact) for k, v in value.items()}
    return value


def _findings_text(diagnosis: Dict[str, Any]) -> str:
    lines = []
    for f in (diagnosis.get("findings") or [])[:15]:
        lines.append(f"{f.get('route', '?')}: [{f.get('kind', '')}] {f.get('detail', '')}")
    for e in (diagnosis.get("console_errors") or [])[:10]:
        lines.append(f"Konsole: {e}")
    for e in (diagnosis.get("network_errors") or [])[:10]:
        lines.append(f"Netzwerk: {e}")
    return "\n".join(lines)


def _worker_post(route: str, payload: Dict[str, Any], timeout: int, worker=None) -> Dict[str, Any]:
    from apps.ai_assistant.worker_selection import SpecialWorkerError, special_worker
    from apps.ai_assistant.worker_service import worker_auth_headers, worker_target_is_approved
    from apps.cicd.services import validate_deploy_url

    try:
        worker, _ = special_worker("container_tests", client=worker, validate=validate_deploy_url)
        if payload.get("password") and not worker_target_is_approved(worker.base_url):
            return {"success": False, "not_run": True, "message": "Worker-Zieladresse für Zugangsdaten nicht bestätigt."}
        auth_headers = worker.auth_headers() if hasattr(worker, "auth_headers") else worker_auth_headers(base_url=worker.base_url)
        resp = requests.post(
            f"{worker.base_url}{route}",
            json=payload,
            headers=auth_headers,
            timeout=timeout,
            allow_redirects=False,
        )
    except SpecialWorkerError as exc:
        return {"success": False, "not_run": True, "message": str(exc)}
    except Exception as exc:
        return {"success": False, "not_run": True, "message": f"Smoke-Test abgebrochen: {type(exc).__name__}"}
    if resp.status_code == 404:
        return {"success": False, "not_run": True, "message": f"Der Worker kennt {route} noch nicht (Self-Update abwarten)."}
    try:
        data = resp.json()
    except ValueError:
        return {"success": False, "not_run": True, "message": f"Worker antwortete mit HTTP {resp.status_code}."}
    return data if isinstance(data, dict) else {"success": False, "not_run": True, "message": "Unerwartete Antwort vom Worker."}


# --------------------------------------------------------------------------- Abschluss

def _failed(job, config, run, message: str) -> ContainerJob:
    failed = next((s["step"] for s in reversed(run.steps) if s["status"] == "FAILED"), "")
    if job.kind != "CHECK" and job.smoke_status == "PENDING":
        _set_smoke(job, "SKIPPED")
    return _finish(job, run.steps, "FAILED", run.redact(message), failed_step=failed)


def _finish(job: ContainerJob, steps, status: str, message: str, failed_step: str = "") -> ContainerJob:
    job.refresh_from_db()
    job.status = status
    job.steps = steps
    job.message = message[:2000]
    job.failed_step = failed_step
    job.finished_at = timezone.now()
    if status == "FAILED" and job.kind != "CHECK":
        failed_entry = next((s for s in steps if s.get("step") == failed_step), {})
        job.diagnosis = {
            **(job.diagnosis or {}),
            "failed_step": failed_step, "failed_step_label": STEP_LABELS.get(failed_step, failed_step),
            "stage": job.stage.name, "commit": job.commit_sha, "image_ref": job.image_ref,
            "digest": digest_of(job.image_ref), "running_digest": job.running_digest,
            "log_excerpt": str(failed_entry.get("log") or "")[-LOG_TAIL_CHARS:],
            "restored_previous": job.restored_previous,
            "migration_status": job.migration_status, "schema_version": job.schema_version,
            "db_check_failed": (job.db_check or {}).get("failed", ""),
        }
    job.save()
    if job.kind in ("DEPLOY", "ROLLBACK"):
        try:
            _record_release(job)
        except Exception:
            logger.exception("Release-Nachweis des Container-Auftrags %s fehlgeschlagen", job.id)
        if status == "FAILED":
            try:
                report_failure_to_tasks(job)
            except Exception:  # Rückmeldung darf den Auftrag nie kippen
                logger.exception("Rückmeldung des Container-Auftrags %s fehlgeschlagen", job.id)
    return job


# --------------------------------------------------------------------------- Releases

def _scope_stages(release, *, dummy_off_only: bool = False):
    stages = ProjectStage.objects.filter(deploy_kind="container", role="TEST", is_active=True)
    if dummy_off_only:
        stages = stages.filter(dummy_mode=ProjectStage.DummyMode.OFF)
    # TW-380: nur Teststages derselben Zielanwendung (Projekt-Fallback für Altdaten) zählen als Nachweis
    return stages.filter(pk__in=target_stage_ids(release, stages))


def tested_image(release, *, expire: bool = True) -> Dict[str, Any]:
    """Genau der Digest, der für dieses Release auf einer Container-Teststage zuletzt lief und grün getestet wurde.

    Rückgabe {"image_ref", "commit", "job"} oder {"reason"}. Ein grüner Lauf für einen älteren Digest genügt nicht:
    maßgeblich ist der jüngste abgeschlossene Lauf, und die Teststage muss diesen Digest noch immer fahren.
    Vorschau-Stages (dummy_mode != 'off') und Läufe mit aktiven Dummy-Schaltern qualifizieren Prod nicht.
    `expire=False` ändert nichts, für reine Anzeigen.
    """
    if expire:
        expire_stale()
    stages = _scope_stages(release, dummy_off_only=True)
    last = (ContainerJob.objects.filter(release=release, kind__in=("DEPLOY", "ROLLBACK"), stage__in=stages)
            .exclude(status="RUNNING").order_by("-created_at").first())
    if last is None:
        all_stages = _scope_stages(release, dummy_off_only=False)
        if ContainerJob.objects.filter(release=release, kind__in=("DEPLOY", "ROLLBACK"), stage__in=all_stages).exclude(status="RUNNING").exists():
            return {"reason": f"Release {release.version} lief bisher nur auf einer Vorschau-Stage (dummy_mode != 'off') – "
                              "für Prod ist ein grüner Lauf auf einer Teststage mit dummy_mode='off' nötig."}
        return {"reason": f"Release {release.version} lief noch auf keiner Container-Teststage – erst dort ausrollen."}
    if last.status != "DONE" or last.smoke_status != "PASSED":
        step = STEP_LABELS.get(last.failed_step, last.failed_step) or "Smoke-Test"
        return {"reason": f"Letzter Testdeploy von {release.version} ist nicht grün ({step}): {last.message[:200]} – Promotion gesperrt."}
    switches = extract_active_dummy_switches(last.diagnosis)
    if switches:
        return {"reason": f"Smoke-Test meldet aktive Klick-Dummy-Schalter ({', '.join(switches)}) – Promotion gesperrt."}
    if effective_dummy_mode(last.stage) != ProjectStage.DummyMode.OFF:
        return {"reason": f"Test-Stage '{last.stage.name}' hat keinen dummy_mode='off' – Promotion gesperrt."}
    digest = digest_of(last.image_ref)
    if last.running_digest != digest:
        return {"reason": "Der Smoke-Test bezieht sich nicht auf den laufenden Digest – Promotion gesperrt."}
    current = container.get_config(last.stage).current_image_ref
    if current != last.image_ref:
        return {"reason": f"Auf der Teststage läuft inzwischen ein anderer Stand ({digest_of(current)[:19] or '–'}…) – "
                          "erst das Release erneut testen."}
    return {"image_ref": last.image_ref, "commit": last.commit_sha, "job": last}


def release_deploy(
    rel,
    stage: ProjectStage,
    mark_tasks_done: bool = False,
    actor: str = "",
    close_tasks: bool = False,
) -> Dict[str, Any]:
    """Release auf eine Container-Stage (asynchron). TEST: Image des grünen main-Stands; PROD: exakt der getestete Digest."""
    from .models import ReleaseStageDeployment

    try:
        if not stage.is_active:
            raise ContainerJobError(INACTIVE_STAGE_REASON)
        if stage.role == "PROD":
            if dummy_blocked := prod_dummy_block_reason(stage):
                raise ContainerJobError(dummy_blocked)
        config = container.get_config(stage)
        _preflight(stage, config, require_active=True)
        from .services_release_deploy import merged_task_ids_for_release

        covered_task_ids = None
        if stage.role == "PROD":
            tested = tested_image(rel)
            if tested.get("reason"):
                raise ContainerJobError(tested["reason"])
            image_ref, commit = tested["image_ref"], tested["commit"]
            source = {"app": image_ref}
            mirrored = stage_image_ref(config, image_ref)
            if mirrored == image_ref and image_ref.rpartition("@")[0].split("/", 1)[-1] != config.image_repository:
                raise ContainerJobError("Prod-Stage nutzt ein anderes Image-Repository als die Teststage.")
            image_ref = mirrored
            tested_dep = tested["job"].deployment if tested.get("job") else None
            if tested_dep is not None and tested_dep.covered_task_ids is not None:
                covered_task_ids = list(tested_dep.covered_task_ids)
        else:
            commit = green_commit(stage)
            image = resolve_image(config, commit)
            image_ref, source = image["image"], {"app": image["source"]}
        if covered_task_ids is None:
            covered_task_ids = merged_task_ids_for_release(rel)
        deployment = ReleaseStageDeployment.objects.create(
            release=rel, stage=stage, stage_role=stage.role, status=ReleaseStageDeployment.Status.PENDING,
            deployed_image=image_ref[:255], mark_tasks_done=mark_tasks_done,
            close_tasks=bool(close_tasks) and stage.role == "PROD", source_image_refs=source,
            covered_task_ids=covered_task_ids,
        )
        try:
            start(stage, "DEPLOY", image_ref=image_ref, commit=commit, actor=actor, release=rel, deployment=deployment)
        except ContainerJobError:
            deployment.delete()
            raise
    except ContainerJobError as exc:
        return {"success": False, "message": str(exc), "outcome": "FAILED"}
    return {"success": True, "outcome": "UNVERIFIED",
            "message": f"Release {rel.version} wird auf „{stage.name}“ ausgerollt ({digest_of(image_ref)[:19]}…). "
                       "Health und Smoke-Test erscheinen am Release, sobald der Lauf fertig ist."}


def _record_release(job: ContainerJob) -> None:
    from .models import ProjectRelease, ReleaseStageDeployment

    rel, deployment, stage = job.release, job.deployment, job.stage
    if rel is None or deployment is None:
        return
    if job.status != "DONE":
        # Kein offener Versuch bleibt stehen; der Fehler steht am Auftrag (release_id) samt Diagnose.
        ReleaseStageDeployment.objects.filter(pk=deployment.pk, status=ReleaseStageDeployment.Status.PENDING).delete()
        return
    now = timezone.now()
    done_count = 0
    closed_note = ""
    with transaction.atomic():
        ReleaseStageDeployment.objects.filter(pk=deployment.pk).update(
            status=ReleaseStageDeployment.Status.CONFIRMED, deployed_at=now,
            image_refs={"app": job.image_ref, "running-digest": job.running_digest, "health": job.health_status,
                        "smoke": job.smoke_status or "-", "container-job": str(job.id),
                        "migration": job.migration_status or "-", "schema-version": job.schema_version or "-"},
        )
        ProjectStage.objects.filter(pk=stage.pk).update(current_release_version=rel.version)
        if stage.role == "PROD":
            ProjectRelease.objects.filter(pk=rel.pk).update(
                status="DEPLOYED_PROD", deployed_prod_at=now, updated_at=now,
                prod_commit_sha=(job.commit_sha or "").lower())
            if deployment.close_tasks:
                from .services_release_deploy import close_release_tasks, format_tasks_closed_note

                closed_count, skipped = close_release_tasks(rel, now)
                closed_note = format_tasks_closed_note(closed_count, skipped)
            else:
                from .services_release_deploy import mark_release_tasks_done

                mark_release_tasks_done(rel, now, is_prod=True)
        else:
            if rel.status in ("PLANNED", "READY"):
                ProjectRelease.objects.filter(pk=rel.pk).update(status="DEPLOYED_TEST", deployed_test_at=now, updated_at=now)
            if deployment.mark_tasks_done:
                from .services_release_deploy import mark_release_tasks_done

                done_count = mark_release_tasks_done(rel, now, is_prod=False)
    if stage.role == "PROD":
        from .release_artifacts import capture_on_promote

        capture_on_promote(rel.pk)  # TW-418
    task_note = closed_note
    if not task_note and done_count:
        from .services_release_deploy import format_tasks_done_note

        task_note = format_tasks_done_note(done_count)
    if task_note:
        job.message = f"{job.message} {task_note}"[:2000]
        job.save(update_fields=["message"])


def stage_gate(release, stage: ProjectStage) -> tuple:
    """(Sperrgrund, Hinweis) für den Releaseplan."""
    if not stage.is_active:
        return INACTIVE_STAGE_REASON, ""
    if not secret_box.key_configured():
        return secret_box.MISSING_KEY_MESSAGE, ""
    missing = container.missing_settings(stage, container.get_config(stage))
    if missing:
        return "An der Container-Stage fehlt noch: " + ", ".join(missing) + ".", ""
    if stage.role == "PROD":
        from .services_release_deploy import _prod_block_message

        if dummy_blocked := prod_dummy_block_reason(stage):
            return dummy_blocked, ""
        if blocked := _prod_block_message(release):
            return blocked, ""
        tested = tested_image(release)
        if tested.get("reason"):
            return tested["reason"], ""
        return "", f"Rollt exakt den getesteten Digest {digest_of(tested['image_ref'])[:19]}… aus (Health-Check, kein neuer Build)."
    return "", ("Rollt das Image des grünen main-Stands per Digest aus: DB-Vorprüfung, Flyway, Start, Health-Check und "
                "Pflicht-Smoke-Test; erst ein grüner Smoke-Test gibt den Digest für Prod frei.")


# --------------------------------------------------------------------------- Rückmeldung an Tasks (wie TW-201)

def _feedback_text(job: ContainerJob) -> str:
    d = job.diagnosis or {}
    label = d.get("failed_step_label") or "Deploy"
    lines = [
        f"⚠️ Container-Stage: {label} auf Stage „{job.stage.name}“ ist fehlgeschlagen.",
        "",
        f"- Schritt: {label}",
        f"- Stage: {job.stage.name} ({job.stage.role})",
        f"- Commit: {job.commit_sha[:12] or '–'}",
        f"- Image-Digest: {digest_of(job.image_ref) or '–'}",
        f"- Vorheriger Stand wiederhergestellt: {'ja' if job.restored_previous else 'nein'}",
    ]
    if job.migration_status:
        lines.append(f"- Migration: {job.migration_status}, Schema-Version: {job.schema_version or '–'}")
    lines += ["", job.message.strip()]
    checks = _checks_text(job.db_check or {})
    if checks and (job.db_check or {}).get("failed"):
        lines += ["", "DB-Vorprüfung:", "```", checks, "```"]
    findings = _findings_text(d)
    if findings:
        lines += ["", "Browser-Befunde (Route, Konsole, Netzwerk):", "```", findings, "```"]
    if d.get("has_screenshot") or d.get("screenshot_b64"):
        lines += [f"Screenshot der Route {d.get('screenshot_route') or '?'} liegt am Auftrag."]
    log = str(d.get("log_excerpt") or "").strip()
    if log:
        lines += ["", "Logauszug:", "```", *log.splitlines()[-25:], "```"]
    lines += ["", "Bitte im Repo korrigieren und erneut als Pull-Request einreichen. KIKokon rollt danach wieder "
              "auf die Teststage aus und prüft per Health-Check und Smoke-Test.", f"(Container-Auftrag {job.id})"]
    return "\n".join(lines)


def report_failure_to_tasks(job: ContainerJob) -> int:
    """Fehlerdiagnose als Kommentar an die Tasks, deren gemergter PR genau diesen Commit geliefert hat.

    Die Kommentare stehen in den nächsten KI-Läufen dieser Tasks im Prompt, wenn der PO beim Start Kommentare
    mitgibt (task_comments, TW-513). Je Auftrag und Task
    höchstens ein Kommentar. Secrets sind bereits beim Protokollieren geschwärzt.
    """
    from apps.collaboration.models import Comment

    from .services_apex import tasks_for_commit

    tasks = tasks_for_commit(job.stage, job.commit_sha) if SHA_RE.match(job.commit_sha or "") else []
    marker = f"(Container-Auftrag {job.id})"
    text = None
    count = 0
    for task in tasks:
        if Comment.objects.filter(task=task, content__contains=marker).exists():
            continue
        text = text or _feedback_text(job)
        Comment.objects.create(task=task, author_name=FEEDBACK_AUTHOR, is_ai_agent=True, agent_name="container", content=text)
        count += 1
    if tasks:
        diagnosis = {**(job.diagnosis or {}), "reported_to": [t.task_key for t in tasks]}
    else:
        # TW-275: PR ohne TW-Task-Verknüpfung – die Rückmeldung steht am Auftrag des Releases bzw. der Stage
        diagnosis = {**(job.diagnosis or {}), "reported_to": [], "feedback_target": "release" if job.release_id else "stage",
                     "feedback_note": _feedback_text(job)}
    ContainerJob.objects.filter(pk=job.pk).update(diagnosis=diagnosis)
    job.diagnosis = diagnosis
    return count
