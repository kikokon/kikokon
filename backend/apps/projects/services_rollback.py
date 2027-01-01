"""TW-176: Zurück auf ein früheres Release (Notfall-Rückweg aus dem Releaseplan).

Ein Release, das schon auf Prod war, kommt wieder dorthin, indem sein Image (main-Build unter
:<commit>, Hotfix unter :hotfix-…) über den Worker auf :latest und :prod gehängt wird.
Die Datenbank bleibt, wie sie ist. Die Vorprüfung listet deshalb die Migrationen zwischen dem
Ziel und dem laufenden Stand und sagt, ob der alte Code mit dem neueren Schema zurechtkommt.
"""
import re
import time
from typing import Any, Dict, List, Optional, Tuple

import requests
from django.conf import settings
from django.db import transaction
from django.utils import timezone

from config.outbound_http import CredentialedRequestError, credentialed_request

from apps.cicd import services as cicd
from apps.git_server import GitServerError, GitServerUnavailable, git_server

from .models import ProjectRelease, ProjectStage, ReleaseStageDeployment
from .models_applications import is_self_application
from .services_hotfix import HotfixError, base_release, repo_url, running_prod_commit
from config.legacy_names import self_image_names
from .services_release_deploy import INACTIVE_STAGE_REASON, _deployment_target, is_hotfix, target_stage_ids

SHA_RE = re.compile(r"^[0-9a-f]{40}$")
OP_RE = re.compile(r"migrations\.(\w+)\(")

# Operationen, die nur etwas hinzufügen: Der alte Code kennt die neuen Teile nicht und braucht sie nicht
ADDITIVE_OPS = {"CreateModel", "AddIndex", "AddConstraint", "AlterModelOptions", "AlterModelManagers"}
def self_images() -> tuple[str, str]:
    """Eigene Images (TW-491: Name über KIKOKON_IMAGE_NAME_PREFIX, Standard bis zur Stack-Umstellung alt)."""
    return self_image_names()


LEVEL_NOTES = {
    "NONE": "Zwischen dem Ziel und dem laufenden Stand gibt es keine Migration. Der Rückweg ist unbedenklich.",
    "ADDITIVE": (
        "Dazwischen liegen nur Migrationen, die etwas hinzufügen (neue Tabellen, Indizes, Felder, die leer bleiben "
        "dürfen). Der alte Code ignoriert sie."
    ),
    "WARN": (
        "Dazwischen liegen Migrationen, mit denen der alte Code nicht sicher zurechtkommt. Die Datenbank wird nicht "
        "zurückgesetzt. Bitte jede markierte Migration prüfen; im Zweifel zuerst einen Hotfix erwägen."
    ),
}


class RollbackError(Exception):
    def __init__(self, message: str, status: int = 409):
        super().__init__(message)
        self.status = status


def _call_args(source: str, start: int) -> str:
    """Text der Klammer, die bei `start` (dem Zeichen nach '(') beginnt."""
    depth, i = 1, start
    while i < len(source) and depth:
        if source[i] == "(":
            depth += 1
        elif source[i] == ")":
            depth -= 1
        i += 1
    return source[start:i - 1]


def classify_migration(path: str, source: str) -> Dict[str, Any]:
    """Was eine Migration tut und ob alter Code damit zurechtkommt.

    AddField ist nur dann unbedenklich, wenn das Feld leer bleiben darf (null=True) oder einen Default in der
    Datenbank hat (db_default). Sonst legt Django die Spalte als Pflichtfeld ohne Datenbank-Default an, und alter
    Code kann in dieser Tabelle keine neuen Zeilen mehr anlegen.
    """
    ops, notes, level = [], [], "ADDITIVE"
    for match in OP_RE.finditer(source):
        op = match.group(1)
        ops.append(op)
        if op in ADDITIVE_OPS:
            continue
        if op == "AddField":
            args = _call_args(source, match.end())
            name = re.search(r"(?<![A-Za-z_])name\s*=\s*['\"]([^'\"]+)['\"]", args)
            model = re.search(r"model_name\s*=\s*['\"]([^'\"]+)['\"]", args)
            if "null=True" in args.replace(" ", "") or "db_default=" in args:
                continue
            level = "WARN"
            notes.append(
                f"Pflichtfeld {model.group(1) if model else '?'}.{name.group(1) if name else '?'} ohne Datenbank-Default: "
                "Der alte Code kann in dieser Tabelle keine neuen Zeilen anlegen (bestehende lesen und ändern geht)."
            )
            continue
        level = "WARN"
        notes.append(f"{op}: ändert oder entfernt Bestehendes; der alte Code erwartet den früheren Aufbau.")
    if not ops:
        level, notes = "WARN", ["Keine Operation erkannt – bitte von Hand prüfen."]
    return {"path": path, "ops": sorted(set(ops)), "level": level, "notes": notes}


MAX_MIGRATION_BYTES = 1024 * 1024
# Danach beginnt keine weitere Datei mehr: Der Request endet nach 120 Sekunden.
READ_BUDGET_SECONDS = 60


def _migrations_between(project, older: str, newer: str) -> List[Dict[str, Any]]:
    """Migrationen, die im neueren Stand dazugekommen sind (über den Vergleich des Git-Servers)."""
    end = time.monotonic() + READ_BUDGET_SECONDS
    git_url = repo_url(project, base_release(project) or ProjectRelease(project=project))
    try:
        changed = git_server().changed_files(git_url, older, newer)
    except GitServerError as exc:
        raise RollbackError(f"Die Stände ließen sich nicht vergleichen: {exc}", 502) from exc
    paths = sorted({
        item["path"] for item in changed
        if "/migrations/" in item["path"] and item["path"].endswith(".py")
        and not item["path"].endswith("__init__.py") and item["status"] in ("added", "modified")
    })
    result = []
    for path in paths:
        if time.monotonic() > end:
            raise RollbackError("Das Lesen der Migrationen dauert zu lange. Bitte später erneut versuchen.", 502)
        try:
            text = git_server().read_file(git_url, path, newer, max_bytes=MAX_MIGRATION_BYTES, timeout=20)
        except GitServerUnavailable as exc:
            raise RollbackError(f"Die Migrationen ließen sich nicht lesen: {exc}", 502) from exc
        except GitServerError:
            result.append({"path": path, "ops": [], "level": "WARN", "notes": ["Datei nicht lesbar – bitte von Hand prüfen."]})
            continue
        result.append(classify_migration(path, text))
    return result


def image_tag(rel: ProjectRelease) -> str:
    """Tag, unter dem das Image dieses Release in der Registry liegt."""
    commit = (rel.prod_commit_sha or "").lower()
    if is_hotfix(rel):
        from apps.cicd.services import builds_for_target

        build = (
            builds_for_target(rel.project, rel.application).filter(
                branch=rel.target_branch, commit_sha=commit, status="SUCCESS",
            ).exclude(image_tag="").first()
        )
        return build.image_tag.rsplit(":", 1)[-1] if build else ""
    return commit  # main-Builds legt die CI zusätzlich unter ihrem Commit ab


def image_exists(tag: str) -> Optional[bool]:
    """Liegen Backend- und Frontend-Image unter diesem Tag in der Registry? None = Registry nicht erreichbar."""
    from apps.cicd.release_images import MANIFEST_ACCEPT_HEADERS, _obtain_registry_bearer_token

    base = (getattr(settings, "REGISTRY_BASE_URL", "") or "").strip().rstrip("/")
    namespace = (getattr(settings, "REGISTRY_NAMESPACE", "") or "").strip().strip("/")
    if not base or not namespace:
        return None
    token = getattr(settings, "REGISTRY_TOKEN", "") or getattr(settings, "FORGEJO_API_TOKEN", "")
    username = getattr(settings, "REGISTRY_USERNAME", "") or namespace
    try:
        for image in self_images():
            repo = f"{namespace}/{image}"
            headers = {"Accept": MANIFEST_ACCEPT_HEADERS}
            bearer = _obtain_registry_bearer_token(base, repo, username, token) if token else None
            if bearer:
                headers["Authorization"] = f"Bearer {bearer}"
            resp = credentialed_request(
                requests.head,
                f"{base}/v2/{repo}/manifests/{tag}", headers=headers, timeout=(5, 10), base_url=base,
                auth=(username, token) if token and not bearer else None,
            )
            if resp.status_code == 404:
                return False
            if resp.status_code != 200:
                return None
    except (requests.RequestException, ValueError):
        return None
    return True


def prod_stage(rel: ProjectRelease) -> Optional[ProjectStage]:
    """Prod-Stage der effektiven Zielanwendung des Release (TW-381, gleiche Regel wie TW-380).

    Prod-Stages anderer Anwendungen desselben Projekts kommen nicht in Frage; Stages ohne Anwendung
    zählen über die Hauptanwendung ihres Projekts (Altdaten).
    """
    stages = ProjectStage.objects.filter(role="PROD", stage_type="production")
    return stages.filter(pk__in=target_stage_ids(rel, stages)).select_related("project", "application").first()


def preview(rel: ProjectRelease) -> Dict[str, Any]:
    """Ob und wie ein Rücksprung auf dieses Release ginge. Legt nichts an, ändert nichts."""
    project = rel.project
    target = (rel.prod_commit_sha or "").lower()
    out: Dict[str, Any] = {
        "possible": False, "reason": "", "target_version": rel.version, "target_commit": target, "running_commit": "",
        "tag": "", "image_exists": None, "migrations": [], "level": "", "level_note": "", "needs_ack": False,
    }
    if project is None or rel.status != "DEPLOYED_PROD" or not SHA_RE.match(target):
        out["reason"] = "Zurück geht nur auf ein Release, das schon auf Prod war und dessen Commit vermerkt ist."
        return out
    stage = prod_stage(rel)
    if stage is not None and not stage.is_active:
        out["reason"] = INACTIVE_STAGE_REASON
        return out
    if (
        stage is None or not is_self_application(stage.project, stage.application)
        or not is_self_application(project, rel.application) or _deployment_target(stage) is not None
    ):
        out["reason"] = "Der Rückweg gibt es nur für die eigene Prod-Stage von KIKokon ohne Deploy-Ziel."
        return out
    current = base_release(project)
    running = running_prod_commit(project, rel.application) or ((current.prod_commit_sha or "").lower() if current else "")
    out["running_commit"] = running
    if not running:
        out["reason"] = "Unbekannt, welcher Stand gerade auf Prod läuft."
        return out
    if running == target:
        out["reason"] = f"Release {rel.version} läuft bereits auf Prod."
        return out
    tag = image_tag(rel)
    out["tag"] = tag
    if not tag:
        out["reason"] = "Für dieses Release ist kein Image-Tag bekannt."
        return out
    exists = image_exists(tag)
    out["image_exists"] = exists
    if exists is None:
        out["reason"] = "Die Registry ist nicht erreichbar; ob das Image noch da ist, lässt sich nicht prüfen."
        return out
    if not exists:
        out["reason"] = f"Das Image :{tag} liegt nicht mehr in der Registry."
        return out
    try:
        migrations = _migrations_between(project, target, running)
    except (RollbackError, HotfixError, CredentialedRequestError) as exc:
        out["reason"] = str(exc)
        return out
    except Exception as exc:  # noqa: BLE001 – Forgejo nicht erreichbar oder nicht eingerichtet
        out["reason"] = f"Die Migrationen dazwischen ließen sich nicht ermitteln ({exc.__class__.__name__})."
        return out
    level = "NONE" if not migrations else ("WARN" if any(m["level"] == "WARN" for m in migrations) else "ADDITIVE")
    out.update(possible=True, migrations=migrations, level=level, level_note=LEVEL_NOTES[level], needs_ack=level == "WARN")
    return out


def perform(rel: ProjectRelease, actor: str = "", acknowledge: bool = False) -> Tuple[Dict[str, Any], str]:
    """Hängt das Image des Release auf :latest und :prod und vermerkt den Rücksprung. Die Datenbank bleibt."""
    check = preview(rel)
    if not check["possible"]:
        raise RollbackError(check["reason"])
    if check["needs_ack"] and not acknowledge:
        raise RollbackError("Bitte die Warnung zu den Migrationen ausdrücklich bestätigen.", 400)
    stage = prod_stage(rel)
    if stage is None:
        raise RollbackError("Die Prod-Stage ist nicht mehr vorhanden.")
    if not stage.is_active:
        raise RollbackError(INACTIVE_STAGE_REASON)
    outcome = cicd.promote_staging_on_worker(source_tag=check["tag"])
    if not outcome.get("success"):
        raise RollbackError(outcome.get("message") or "Promotion fehlgeschlagen.", 502)
    now = timezone.now()
    from .services_release_deploy import merged_task_ids_for_release
    from .services_worker_release import initial_worker_update

    worker_update = initial_worker_update(rel, check["target_commit"], keep_reason=" (Rollback)")

    previous = rel.stage_deployments.filter(stage_role="PROD").exclude(covered_task_ids=None).first()
    covered = list(previous.covered_task_ids) if previous is not None else merged_task_ids_for_release(rel)
    with transaction.atomic():
        ReleaseStageDeployment.objects.create(
            release=rel, stage=stage, stage_role="PROD", status=ReleaseStageDeployment.Status.UNVERIFIED,
            deployed_image=check["tag"][:255], deployed_at=now,
            covered_task_ids=covered, worker_update=worker_update,
        )
        ProjectStage.objects.filter(pk=stage.pk).update(current_release_version=rel.version, deployed_image=check["tag"][:255])
        # Das Datum macht das Release wieder zur Basis für Hotfixes (zuletzt ausgerollt)
        ProjectRelease.objects.filter(pk=rel.pk).update(
            deployed_prod_at=now, updated_at=now,
            rollback={"at": now.isoformat(), "from_commit": check["running_commit"], "by": actor[:150],
                      "tag": check["tag"], "level": check["level"]},
        )
    from apps.ai_assistant import maintenance

    maintenance.note_promote(maintenance.Maintenance.Promote.NONE)  # Nach einem Rückweg prüft erst ein Mensch.
    rel.refresh_from_db()
    return check, (
        f"Prod geht zurück auf Release {rel.version} (Commit {check['target_commit'][:7]}). {outcome.get('message', '')} "
        "Watchtower zieht die Images von selbst; die Seite ist dabei kurz nicht erreichbar. Die Datenbank bleibt unverändert. "
        f"{worker_update.get('message', '')}"
    ).strip()


def main_ahead_note(project, commit: str) -> str:
    """Hinweis beim nächsten Promote, wenn Prod zuletzt auf ein früheres Release zurückgesetzt wurde."""
    current = base_release(project)
    if current is None or not (current.rollback or {}).get("at"):
        return ""
    if (current.prod_commit_sha or "").lower() == (commit or "").lower():
        return ""
    return (
        f"Hinweis: Prod wurde auf Release {current.version} zurückgesetzt. Dieser Promote bringt den neueren Stand "
        f"({(commit or '')[:7]}) wieder nach Prod – ist der Grund für den Rücksprung behoben?"
    )
