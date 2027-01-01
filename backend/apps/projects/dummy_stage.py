"""TW-307 (B4): Hilfsfunktionen für Vorschau-Stages je Anwendung (dummy_mode, Aktualisierung nach Dummy-Merge, Prod-Schutz)."""
from __future__ import annotations

import logging
import threading
from datetime import timedelta
from typing import Any, Dict, Iterable, List, Optional

from django.db import close_old_connections, transaction
from django.db.models import Q
from django.utils import timezone

from apps.ai_assistant.models_maintenance import PostponedPreview
from apps.projects.models import ProjectStage
from apps.projects.models_applications import ProjectApplication, task_application
from apps.tasks.models import Task
from config.legacy_names import is_self_image_reference

logger = logging.getLogger(__name__)

VALID_DUMMY_MODES = tuple(choice for choice, _ in ProjectStage.DummyMode.choices)
# So lange gehört das Nachholen einer Vorschau-Stage einem Thread. Länger als jeder Aufruf am Worker.
CATCH_UP_CLAIM = timedelta(minutes=15)
CATCH_UP_ATTEMPTS = 5


def effective_dummy_mode(stage: ProjectStage) -> str:
    """Liefert den wirksamen Klick-Dummy-Modus einer Stage; Prod-Stages sind immer 'off'."""
    if getattr(stage, "role", "") == "PROD" or getattr(stage, "stage_type", "") == "production":
        return ProjectStage.DummyMode.OFF
    raw = (getattr(stage, "dummy_mode", "") or ProjectStage.DummyMode.OFF).strip().lower()
    return raw if raw in VALID_DUMMY_MODES else ProjectStage.DummyMode.OFF


def effective_dummy_flags(stage: ProjectStage) -> str:
    """Übersetzt dummy_mode + dummy_task_numbers in TW_DUMMY_FLAGS ('', '*', 'TW-300,TW-301')."""
    mode = effective_dummy_mode(stage)
    if mode == ProjectStage.DummyMode.ALL:
        return "*"
    if mode == ProjectStage.DummyMode.LIST:
        seen: set[int] = set()
        tokens: List[str] = []
        for raw in getattr(stage, "dummy_task_numbers", None) or []:
            if isinstance(raw, bool):
                continue
            try:
                num = int(raw)
            except (TypeError, ValueError):
                continue
            if num > 0 and num not in seen:
                seen.add(num)
                tokens.append(f"TW-{num}")
        return ",".join(tokens)
    return ""


def stage_dummy_env(stage: ProjectStage) -> Dict[str, str]:
    """Laufzeit-Umgebungsvariablen für den Klick-Dummy-Schalter einer Stage."""
    return {
        "TW_DUMMY_MODE": effective_dummy_mode(stage),
        "TW_DUMMY_FLAGS": effective_dummy_flags(stage),
    }


def is_preview_stage(stage: ProjectStage) -> bool:
    """True, wenn die Stage eine aktive Vorschau-Stage (dummy_mode='all', Rolle TEST) ist."""
    return bool(
        getattr(stage, "is_active", True)
        and getattr(stage, "role", "") == "TEST"
        and getattr(stage, "stage_type", "") != "production"
        and effective_dummy_mode(stage) == ProjectStage.DummyMode.ALL
    )


def extract_active_dummy_switches(data: Any) -> List[str]:
    """Normalisiert gemeldete aktive Klick-Dummy-Schalter aus Smoke-Ergebnissen oder Diagnosen."""
    if not isinstance(data, dict):
        return []
    raw = data.get("active_dummy_switches")
    if isinstance(raw, str):
        items: Iterable[Any] = [part.strip() for part in raw.split(",") if part.strip()]
    elif isinstance(raw, (list, tuple, set)):
        items = raw
    else:
        return []
    seen: set[str] = set()
    cleaned: List[str] = []
    for item in items:
        text = str(item or "").strip()
        if text and text not in seen:
            seen.add(text)
            cleaned.append(text)
    return cleaned


def prod_dummy_block_reason(
    stage: ProjectStage,
    *,
    test_stage: Optional[ProjectStage] = None,
    active_dummy_switches: Optional[List[str]] = None,
) -> str:
    """Liefert den Sperrgrund für Prod-Promote ('' = kein Dummy-Einwand)."""
    raw_prod_mode = (getattr(stage, "dummy_mode", "") or ProjectStage.DummyMode.OFF).strip().lower()
    if raw_prod_mode != ProjectStage.DummyMode.OFF:
        return (
            f"Prod-Promote abgebrochen: Prod-Stage '{stage.name}' hat dummy_mode='{raw_prod_mode}' "
            "(erlaubt ist ausschließlich 'off')."
        )
    if test_stage is not None:
        test_mode = effective_dummy_mode(test_stage)
        if test_mode != ProjectStage.DummyMode.OFF:
            return (
                f"Prod-Promote abgebrochen: Test-Stage '{test_stage.name}' hat dummy_mode='{test_mode}' "
                "(für Prod ist dummy_mode='off' erforderlich)."
            )
    switches = [str(s).strip() for s in (active_dummy_switches or []) if str(s).strip()]
    if switches:
        return (
            "Prod-Promote abgebrochen: Smoke-Test meldet aktive Klick-Dummy-Schalter "
            f"({', '.join(switches)})."
        )
    return ""


def active_switches_for_release(release) -> List[str]:
    """Prüft für ein Release, ob ein relevanter Smoke-Lauf (auf dummy_mode='off'-Teststage) Schalter meldete."""
    from apps.projects.models_apex import ApexJob
    from apps.projects.models_container import ContainerJob

    latest_container = (
        ContainerJob.objects.filter(
            release=release,
            kind__in=("DEPLOY", "ROLLBACK"),
            stage__role="TEST",
            stage__dummy_mode=ProjectStage.DummyMode.OFF,
        )
        .exclude(status="RUNNING")
        .order_by("-created_at")
        .first()
    )
    if latest_container is not None:
        switches = extract_active_dummy_switches(latest_container.diagnosis)
        if switches:
            return switches

    latest_apex = (
        ApexJob.objects.filter(
            release=release,
            kind="SMOKE",
            stage__role="TEST",
            stage__dummy_mode=ProjectStage.DummyMode.OFF,
        )
        .exclude(status="RUNNING")
        .order_by("-created_at")
        .first()
    )
    if latest_apex is not None:
        switches = extract_active_dummy_switches(latest_apex.result)
        if switches:
            return switches

    for dep in release.stage_deployments.filter(
        stage_role="TEST",
        stage__role="TEST",
        stage__dummy_mode=ProjectStage.DummyMode.OFF,
    ):
        switches = extract_active_dummy_switches(dep.image_refs)
        if switches:
            return switches
    return []


def deployment_has_active_switches(release, dep_id, image_refs: Any = None) -> bool:
    """True, wenn dieses ReleaseStageDeployment (oder sein Container-Job) aktive Dummy-Schalter meldete."""
    if extract_active_dummy_switches(image_refs):
        return True
    for diag in release.container_jobs.filter(deployment_id=dep_id).values_list("diagnosis", flat=True):
        if extract_active_dummy_switches(diag):
            return True
    return False


def application_preview_stages(task: Task) -> List[ProjectStage]:
    """Ermittelt alle aktiven Vorschau-Stages (dummy_mode='all') zur Anwendung bzw. zum Projekt eines Tasks."""
    app = task_application(task)
    q = Q(pk__in=[])
    if app is not None:
        primary_project_ids = list(
            ProjectApplication.objects.filter(application=app, is_primary=True).values_list("project_id", flat=True)
        )
        q = Q(application=app)
        if primary_project_ids:
            q |= Q(project_id__in=primary_project_ids, application__isnull=True)
    elif getattr(task, "project_id", None):
        q = Q(project_id=task.project_id)
    else:
        return []

    return list(
        ProjectStage.objects.filter(q, is_active=True, role="TEST", dummy_mode=ProjectStage.DummyMode.ALL)
        .exclude(stage_type="production")
        .select_related("project", "application")
        .distinct()
        .order_by("order", "name")
    )


def execute_stage_deploy(stage: ProjectStage):
    """Dünner Wrapper für gezieltes Patchen in Tests und zyklusfreien Import."""
    from apps.projects.services_release_deploy import execute_stage_deploy as _execute

    return _execute(stage)


def refresh_preview_stages_for_stages(stages: List[ProjectStage]) -> List[Dict[str, Any]]:
    """Stößt das Deployment für gegebene Vorschau-Stages (dummy_mode='all') fehlertolerant an.

    Das geschieht ohne einen Menschen und ruht deshalb in der Wartung. Dann wird es vermerkt, und
    catch_up_previews holt es danach nach.
    """
    from apps.ai_assistant import maintenance

    try:
        with maintenance.work("Vorschau-Stage aktualisieren"):
            return _refresh_preview_stages(stages)
    except maintenance.MaintenanceActive:
        for stage in stages:
            # Ohne claimed_until: Ein gerade laufendes Nachholen kennt diesen neuen Stand noch nicht.
            PostponedPreview.objects.update_or_create(stage_id=stage.pk, defaults={"claimed_until": None, "attempts": 0})
        logger.info("Vorschau-Stages werden nach dem Ende der Wartung aktualisiert.")
        return []


def _postponed_previews():
    return PostponedPreview.objects.filter(Q(claimed_until__isnull=True) | Q(claimed_until__lte=timezone.now()))


def catch_up_previews() -> None:
    """Aktualisiert nach der Wartung jede Vorschau-Stage, die in ihr zurückgestellt wurde, einmal."""
    if _postponed_previews().exists():
        run_in_background(_catch_up_previews)


def _catch_up_previews() -> None:
    for postponed in list(_postponed_previews()):
        claim = timezone.now() + CATCH_UP_CLAIM
        if not _postponed_previews().filter(pk=postponed.pk).update(claimed_until=claim):
            continue
        stage = ProjectStage.objects.filter(pk=postponed.stage_id).select_related("project", "application").first()
        results = refresh_preview_stages_for_stages([stage]) if stage is not None else []
        own = PostponedPreview.objects.filter(pk=postponed.pk, claimed_until=claim)
        if any(not result["success"] for result in results):
            # Der Auftrag bleibt. Nach Ablauf der Frist versucht es der nächste Takt erneut, aber nicht endlos.
            attempts = postponed.attempts + 1
            if attempts < CATCH_UP_ATTEMPTS:
                own.update(attempts=attempts)
                continue
            logger.warning("Vorschau-Stage '%s' nach %s Versuchen nicht aktualisiert.", stage.name, attempts)
        # Erst jetzt erledigt. Nach einem Abbruch läuft die Frist ab, und der nächste Takt holt die Stage nach.
        own.delete()


def _refresh_preview_stages(stages: List[ProjectStage]) -> List[Dict[str, Any]]:
    results: List[Dict[str, Any]] = []
    for stage in stages:
        if not is_preview_stage(stage):
            continue
        try:
            out = execute_stage_deploy(stage)
            results.append({
                "stage_id": str(stage.pk),
                "stage_name": stage.name,
                "success": bool(out.success),
                "message": str(out.message or ""),
            })
        except Exception as exc:
            logger.exception("Aktualisierung der Vorschau-Stage '%s' fehlgeschlagen", stage.name)
            results.append({
                "stage_id": str(stage.pk),
                "stage_name": stage.name,
                "success": False,
                "message": str(exc),
            })
    return results


def refresh_preview_stages_after_dummy_merge(task_id) -> List[Dict[str, Any]]:
    """Aktualisiert nach dem Merge eines Dummy-PRs die Vorschau-Stages (dummy_mode='all') der Anwendung."""
    task = Task.objects.select_related("project", "application").filter(pk=task_id).first()
    if task is None or task.ui_phase != Task.UiPhase.DUMMY:
        return []
    stages = application_preview_stages(task)
    if not stages:
        return []
    return refresh_preview_stages_for_stages(stages)


def run_in_background(fn, *args) -> None:
    """Startet fn nach dem Commit in einem Daemon-Thread mit eigener DB-Verbindung (in Tests patchbar)."""

    def _wrapped():
        try:
            fn(*args)
        finally:
            close_old_connections()

    transaction.on_commit(lambda: threading.Thread(target=_wrapped, daemon=True).start())


def schedule_preview_stage_refresh(task: Task) -> bool:
    """Plant die Aktualisierung der Anwendungs-Vorschau-Stage nach dem DB-Commit (nur für ui_phase='DUMMY')."""
    if task is None or task.ui_phase != Task.UiPhase.DUMMY:
        return False
    stages = application_preview_stages(task)
    if not stages:
        return False
    run_in_background(refresh_preview_stages_after_dummy_merge, task.pk)
    return True


def _repo_matches_image_tag(image_repository: str, image_tag: str) -> bool:
    repo = (image_repository or "").strip().lower()
    tag = (image_tag or "").strip().lower()
    if not repo or not tag:
        return False
    tag_without_ref = tag.rsplit("@", 1)[0].rsplit(":", 1)[0]
    return tag_without_ref == repo or tag_without_ref.endswith("/" + repo)


def _build_stage_scope(build_run) -> Optional[Q]:
    """Stage-Filter für das Build-Ziel (TW-373); None = Altbuild ohne Zielbezug (keine Einschränkung)."""
    application_id = getattr(build_run, "application_id", None)
    project_id = getattr(build_run, "project_id", None)
    if application_id:
        primary_project_ids = ProjectApplication.objects.filter(
            application_id=application_id, is_primary=True,
        ).values("project_id")
        return Q(application_id=application_id) | Q(application__isnull=True, project_id__in=primary_project_ids)
    if project_id:
        return Q(application__isnull=True, project_id=project_id)
    return None


def _stage_dummy_task_scope(stage: ProjectStage) -> Q:
    """Task-Filter für die Dummy-Merge-Prüfung einer Vorschau-Stage (TW-385).

    Stages mit Anwendung berücksichtigen wie cicd._task_target_scope und application_preview_stages
    auch ältere Tasks der Hauptprojekte ohne explizite Anwendung (application=NULL).
    """
    if stage.application_id:
        from apps.cicd.services import _task_target_scope

        return _task_target_scope(None, stage.application)
    return Q(project_id=stage.project_id)


def _stages_for_build(build_run) -> List[ProjectStage]:
    """Findet aktive Vorschau-Stages (dummy_mode='all') für einen grünen main-Build nach Dummy-Merge.

    TW-378: Hat der Build ein Ziel (Anwendung bzw. Projekt), kommen nur Stages dieses Ziels in Frage –
    weder Task-Verknüpfungen noch Image-Namen dürfen Vorschau-Stages fremder Anwendungen neu deployen.
    """
    if getattr(build_run, "status", "") != "SUCCESS" or (getattr(build_run, "branch", "") or "") != "main":
        return []
    scoped = ProjectStage.objects.filter(is_active=True, role="TEST", dummy_mode=ProjectStage.DummyMode.ALL)
    scope = _build_stage_scope(build_run)
    if scope is not None:
        scoped = scoped.filter(scope)
    candidates = list(
        scoped.exclude(stage_type="production")
        .select_related("project", "application", "container_config")
        .order_by("order", "name")
    )
    if not candidates:
        return []

    allowed = {st.pk for st in candidates}
    seen: set = set()
    matched: List[ProjectStage] = []
    for task in build_run.tasks.select_related("project", "application").filter(ui_phase=Task.UiPhase.DUMMY):
        for st in application_preview_stages(task):
            if st.pk not in allowed:
                continue
            if st.pk not in seen:
                seen.add(st.pk)
                matched.append(st)

    image_tag = (getattr(build_run, "image_tag", "") or "").strip()
    if image_tag:
        for st in candidates:
            if st.pk in seen:
                continue
            cfg = getattr(st, "container_config", None)
            repo_match = bool(cfg and _repo_matches_image_tag(cfg.image_repository, image_tag))
            self_match = bool(
                st.deploy_kind == "docker"
                and is_self_image_reference(image_tag)
                and st.project_id
                and st.project.is_self
            )
            if not (repo_match or self_match):
                continue
            has_merged_dummy = Task.objects.filter(
                ui_phase=Task.UiPhase.DUMMY,
                forgejo_pr_merged=True,
            ).filter(_stage_dummy_task_scope(st)).exists()
            if has_merged_dummy:
                seen.add(st.pk)
                matched.append(st)
    return matched


def refresh_preview_stages_after_build(build_id) -> List[Dict[str, Any]]:
    from apps.cicd.models import BuildRun

    build_run = BuildRun.objects.filter(pk=build_id).first()
    if build_run is None:
        return []
    stages = _stages_for_build(build_run)
    if not stages:
        return []
    return refresh_preview_stages_for_stages(stages)


def schedule_preview_stage_refresh_for_build(build_run) -> bool:
    stages = _stages_for_build(build_run)
    if not stages:
        return False
    run_in_background(refresh_preview_stages_after_build, build_run.pk)
    return True
