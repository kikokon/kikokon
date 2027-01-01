from apps.system_settings.fallback_user import fallback_display_name
import os
from uuid import UUID
from datetime import datetime
from typing import List, Optional
from django.shortcuts import get_object_or_404
from django.conf import settings
from ninja import File, Form, Router, UploadedFile
from ninja.errors import HttpError
from config.actor import actor_name
from config.auth import ROLE_ADMIN, ROLES_SEC_OPS_ARCH_ADMIN, ROLES_SEC_PO_ARCH_ADMIN, allow_roles, role_exempt

from apps.projects.models import Project, ProjectThread
from apps.projects.review_gate import reviewed_by_same_person
from apps.tasks.models import Task
from .catalog_import import (
    MAX_CATALOG_BYTES,
    CatalogImportError,
    apply_check_catalog,
    fetch_catalog_from_repo,
    parse_check_catalog,
)
from .models import CheckCatalog, DataProcessingRecord, SecurityAlert
from .schemas import (
    CheckCatalogImportIn,
    CheckCatalogImportOut,
    CheckCatalogOut,
    DataProcessingRecordIn,
    DataProcessingRecordOut,
    SecurityAlertIn,
    SecurityAlertOut,
    SecurityAlertResolveIn,
    SecurityAlertResolveOut,
    SecurityAlertUpdateIn,
    AcceptanceProtocolOut,
)

router = Router(tags=["compliance"])

EXCEPTION_MARKER = "[Ausnahme]:"


# ==============================================================================
# F-14: DSGVO / GDPR Verarbeitungsverzeichnis (Art. 30 DSGVO)
# ==============================================================================

@router.get("/gdpr-records", response=List[DataProcessingRecordOut])
def list_gdpr_records(request, project_id: Optional[UUID] = None):
    """Alle Einträge des DSGVO-Verarbeitungsverzeichnisses abrufen."""
    qs = DataProcessingRecord.objects.select_related('project').all()
    if project_id:
        qs = qs.filter(project_id=project_id)
    
    results = []
    for r in qs:
        results.append(DataProcessingRecordOut(
            id=r.id,
            project_id=r.project_id,
            project_name=r.project.name if r.project else "Global / Übergreifend",
            activity_name=r.activity_name,
            description=r.description,
            data_categories=r.data_categories or [],
            affected_groups=r.affected_groups,
            data_origin=r.data_origin,
            recipients=r.recipients or [],
            processing_systems=r.processing_systems or [],
            retention_period=r.retention_period,
            legal_basis=r.legal_basis,
            is_third_country_transfer=r.is_third_country_transfer,
            technical_measures=r.technical_measures,
            created_at=r.created_at,
            updated_at=r.updated_at,
        ))
    return results


@router.post("/gdpr-records", response={201: DataProcessingRecordOut})
@allow_roles(ROLES_SEC_PO_ARCH_ADMIN)
def create_gdpr_record(request, payload: DataProcessingRecordIn):
    """Neuen Eintrag im DSGVO-Verarbeitungsverzeichnis anlegen."""
    project = None
    if payload.project_id:
        project = get_object_or_404(Project, id=payload.project_id)

    record = DataProcessingRecord.objects.create(
        project=project,
        activity_name=payload.activity_name,
        description=payload.description,
        data_categories=payload.data_categories,
        affected_groups=payload.affected_groups,
        data_origin=payload.data_origin,
        recipients=payload.recipients,
        processing_systems=payload.processing_systems,
        retention_period=payload.retention_period,
        legal_basis=payload.legal_basis,
        is_third_country_transfer=payload.is_third_country_transfer,
        technical_measures=payload.technical_measures,
    )
    return 201, DataProcessingRecordOut(
        id=record.id,
        project_id=record.project_id,
        project_name=project.name if project else "Global / Übergreifend",
        activity_name=record.activity_name,
        description=record.description,
        data_categories=record.data_categories or [],
        affected_groups=record.affected_groups,
        data_origin=record.data_origin,
        recipients=record.recipients or [],
        processing_systems=record.processing_systems or [],
        retention_period=record.retention_period,
        legal_basis=record.legal_basis,
        is_third_country_transfer=record.is_third_country_transfer,
        technical_measures=record.technical_measures,
        created_at=record.created_at,
        updated_at=record.updated_at,
    )


# ==============================================================================
# F-15: Automatisches Vulnerability-Management (CVEs & Dependabot-Ingest)
# ==============================================================================

def _serialize_security_alert(alert: SecurityAlert) -> SecurityAlertOut:
    return SecurityAlertOut(
        id=alert.id,
        project_id=alert.project_id,
        project_name=alert.project.name if alert.project else None,
        cve_id=alert.cve_id,
        package_name=alert.package_name,
        vulnerable_version=alert.vulnerable_version,
        patched_version=alert.patched_version,
        severity=alert.severity,
        status=alert.status,
        source=alert.source,
        summary=alert.summary,
        created_task_id=alert.created_task_id,
        created_at=alert.created_at,
        updated_at=alert.updated_at,
    )


@router.get("/security-alerts", response=List[SecurityAlertOut])
@allow_roles(ROLE_ADMIN)
def list_security_alerts(request, project_id: Optional[UUID] = None, status: Optional[str] = None):
    """Sicherheitswarnungen und CVEs abrufen."""
    qs = SecurityAlert.objects.select_related('project').all()
    if project_id:
        qs = qs.filter(project_id=project_id)
    if status:
        qs = qs.filter(status=status)
    return [_serialize_security_alert(alert) for alert in qs]


def _alert_key(cve_id: str, package_name: str, vulnerable_version: str) -> tuple[str, str, str]:
    """Deduplizierungsschlüssel wie im Ingest: Paket + CVE, ohne CVE Paket + Version."""
    cve = (cve_id or "").strip().lower()
    pkg = (package_name or "").strip().lower()
    return (pkg, cve, "") if cve else (pkg, "", (vulnerable_version or "").strip())


def _resolve_alert_project(project_id: Optional[UUID]) -> Optional[Project]:
    if project_id:
        return get_object_or_404(Project, id=project_id)
    return Project.objects.filter(is_self=True).first()


def _close_created_task_as_wont_do(alert: SecurityAlert) -> None:
    task = alert.created_task
    if task and task.status not in ('DONE', 'WONT_DO'):
        task.status = 'WONT_DO'
        task.save(update_fields=['status', 'updated_at'])


def _create_cve_task(project, clean_pkg: str, clean_cve: str, clean_vuln: str, payload: SecurityAlertIn) -> Task:
    task_title = f"🛡️ CVE-Behebung: {clean_pkg} ({clean_cve or payload.severity})"
    task_desc = (
        f"Automatischer Sicherheits-Patch für Abhängigkeit '{clean_pkg}'.\n\n"
        f"- Verwundbare Version: {clean_vuln or 'Unbekannt'}\n"
        f"- Gepatchte Zielversion: {payload.patched_version or 'Aktuellste'}\n"
        f"- Severity: {payload.severity}\n"
        f"- Details: {payload.summary}\n\n"
        f"Vorgehen:\n"
        f"1. Test-Driven Development (TDD): Tests ausführen\n"
        f"2. Paket aktualisieren\n"
        f"3. Regressionstest & Audit durchführen"
    )
    return Task.objects.create(
        task_kind=payload.task_kind,
        title=task_title,
        description=task_desc,
        priority='CRITICAL' if payload.severity in ('CRITICAL', 'HIGH') else 'HIGH',
        category='GENERAL',
        required_skill='refactoring-clean-code',
        project=project,
        tags=['security', 'cve', 'dependabot', clean_pkg],
    )


def _dismissed_by_ci_exception(alert: SecurityAlert) -> bool:
    """TW-504: Vom CI-Audit per Ausnahme ignoriert (nicht manuell durch den PO)."""
    return (
        alert.source == 'CI_AUDIT'
        and EXCEPTION_MARKER in alert.summary
        and "[Ignoriert]:" not in alert.summary
    )


@router.post("/security-alerts", response={200: SecurityAlertOut, 201: SecurityAlertOut})
@allow_roles(ROLES_SEC_OPS_ARCH_ADMIN | {"PRODUCT_OWNER"})
def ingest_security_alert(request, payload: SecurityAlertIn):
    """
    Idempotenter Ingest für Sicherheitswarnungen (CI-Audit / Dependabot).
    Verhindert Duplikate bei wiederholten Builds und respektiert 'DISMISSED' (Ignoriert).
    """
    return _ingest_alert(payload)


@router.post("/security-alerts/ci-audit", auth=None, response={200: SecurityAlertOut, 201: SecurityAlertOut})
@role_exempt("CI-Audit meldet CVE-Funde; geschützt durch verify_webhook_secret (X-Webhook-Secret).")
def ingest_ci_audit_alert(request, payload: SecurityAlertIn):
    """Ingest für das CI-Audit: Die CI hat kein Benutzerkonto und weist sich mit dem Webhook-Secret aus."""
    from config.auth import verify_webhook_secret

    verify_webhook_secret(request)
    if (payload.source or "").strip().upper() != 'CI_AUDIT':
        raise HttpError(400, "Dieser Endpunkt ist nur für die Quelle CI_AUDIT erlaubt.")
    return _ingest_alert(payload)


def _ingest_alert(payload: SecurityAlertIn) -> tuple[int, SecurityAlertOut]:
    """
    TW-504: Das CI-Audit meldet alle Stufen; per Ausnahme unterdrückte Funde kommen mit
    status=DISMISSED und Begründung, erneut gemeldete behobene Funde werden wieder geöffnet.
    """
    incoming_status = (payload.status or "OPEN").strip().upper()
    if incoming_status not in ('OPEN', 'DISMISSED'):
        raise HttpError(400, "Ungültiger Status für den Ingest. Erlaubt: OPEN, DISMISSED")
    source = (payload.source or "MANUAL").strip().upper()
    if source not in dict(SecurityAlert.SOURCE_CHOICES):
        raise HttpError(400, "Ungültige Quelle. Erlaubt: MANUAL, CI_AUDIT")
    dismiss_reason = (payload.dismiss_reason or "").strip()
    reason_line = f"{EXCEPTION_MARKER} {dismiss_reason}" if dismiss_reason else ""

    project = _resolve_alert_project(payload.project_id)

    clean_cve = (payload.cve_id or "").strip()
    clean_pkg = (payload.package_name or "").strip()
    clean_vuln = (payload.vulnerable_version or "").strip()

    existing_qs = SecurityAlert.objects.select_related('project', 'created_task').filter(
        project=project,
        package_name__iexact=clean_pkg,
    )
    if clean_cve:
        existing = existing_qs.filter(cve_id__iexact=clean_cve).first()
    else:
        existing = existing_qs.filter(cve_id="", vulnerable_version=clean_vuln).first()

    if existing:
        reopen_expired_exception = (
            existing.status == 'DISMISSED'
            and source == 'CI_AUDIT'
            and incoming_status == 'OPEN'
            and _dismissed_by_ci_exception(existing)
        )
        if existing.status == 'DISMISSED' and not reopen_expired_exception:
            return 200, _serialize_security_alert(existing)
        update_fields = set()
        if payload.patched_version != existing.patched_version and (
            payload.patched_version or source == 'CI_AUDIT'
        ):
            # CI-Audit ist maßgeblich: ein zurückgezogener Fix wird wieder als „kein Fix“ gezeigt.
            existing.patched_version = payload.patched_version
            update_fields.add('patched_version')
        if source == 'CI_AUDIT' and payload.severity and payload.severity != existing.severity:
            # Neu bewertete Stufe übernehmen, damit CVE-Ansicht und SBOM-Kennzahlen übereinstimmen.
            existing.severity = payload.severity
            update_fields.add('severity')
        if payload.summary and not existing.summary.startswith(payload.summary):
            existing.summary = payload.summary
            update_fields.add('summary')
        if incoming_status == 'DISMISSED':
            existing.status = 'DISMISSED'
            update_fields.add('status')
            if reason_line and reason_line not in existing.summary:
                existing.summary = f"{existing.summary.rstrip()}\n\n{reason_line}"
                update_fields.add('summary')
            _close_created_task_as_wont_do(existing)
        elif reopen_expired_exception:
            # Ausnahme abgelaufen/entfernt -> Fund wieder offen; blockierende erhalten einen Task.
            existing.status = 'OPEN'
            existing.summary = "\n".join(
                line for line in existing.summary.splitlines() if not line.startswith(EXCEPTION_MARKER)
            ).rstrip()
            update_fields.update({'status', 'summary'})
            task = existing.created_task
            if payload.auto_create_task and (task is None or task.status in ('DONE', 'WONT_DO')):
                existing.created_task = _create_cve_task(project, clean_pkg, clean_cve, clean_vuln, payload)
                update_fields.add('created_task')
        elif existing.status == 'RESOLVED' and source == 'CI_AUDIT':
            # Fund tritt erneut auf (z. B. Downgrade) -> wieder offen, ohne neuen Task.
            existing.status = 'OPEN'
            update_fields.add('status')
        if update_fields:
            existing.save(update_fields=[*sorted(update_fields), 'updated_at'])
        return 200, _serialize_security_alert(existing)

    created_task = None
    if payload.auto_create_task and incoming_status == 'OPEN':
        created_task = _create_cve_task(project, clean_pkg, clean_cve, clean_vuln, payload)

    summary = payload.summary
    if incoming_status == 'DISMISSED' and reason_line:
        summary = f"{summary.rstrip()}\n\n{reason_line}"

    alert = SecurityAlert.objects.create(
        project=project,
        cve_id=clean_cve,
        package_name=clean_pkg,
        vulnerable_version=clean_vuln,
        patched_version=payload.patched_version,
        severity=payload.severity,
        status=incoming_status,
        source=source,
        summary=summary,
        created_task=created_task,
    )

    return 201, _serialize_security_alert(alert)


@router.post("/security-alerts/resolve-missing", auth=None, response=SecurityAlertResolveOut)
@role_exempt("CI-Audit löst nicht mehr auftretende CVE-Einträge auf; geschützt durch verify_webhook_secret.")
def resolve_missing_security_alerts(request, payload: SecurityAlertResolveIn):
    """
    TW-504: Setzt offene, vom CI-Audit gemeldete Einträge auf RESOLVED, die im aktuellen
    Audit-Lauf (Liste ``active``) nicht mehr auftreten. Manuell angelegte Einträge und
    ignorierte (DISMISSED) bleiben unberührt; verknüpfte Tasks ändert nur der PO.
    """
    from config.auth import verify_webhook_secret

    verify_webhook_secret(request)
    source = (payload.source or "").strip().upper()
    if source != 'CI_AUDIT':
        raise HttpError(400, "Automatisches Auflösen ist nur für die Quelle CI_AUDIT erlaubt.")
    project = _resolve_alert_project(payload.project_id)
    active_keys = {_alert_key(k.cve_id, k.package_name, k.vulnerable_version) for k in payload.active}

    resolved_ids = []
    candidates = SecurityAlert.objects.filter(
        project=project, source='CI_AUDIT', status__in=('OPEN', 'IN_PROGRESS')
    )
    for alert in candidates:
        if _alert_key(alert.cve_id, alert.package_name, alert.vulnerable_version) in active_keys:
            continue
        alert.status = 'RESOLVED'
        alert.save(update_fields=['status', 'updated_at'])
        resolved_ids.append(alert.id)
    return SecurityAlertResolveOut(resolved=len(resolved_ids), resolved_ids=resolved_ids)


@router.put("/security-alerts/{alert_id}", response=SecurityAlertOut)
@allow_roles(ROLES_SEC_PO_ARCH_ADMIN)
def update_security_alert_status(request, alert_id: UUID, payload: SecurityAlertUpdateIn):
    """Aktualisiert den Status einer CVE (z. B. DISMISSED / Ignorieren, RESOLVED, OPEN)."""
    from ninja.errors import HttpError
    from django.utils import timezone

    valid = ('OPEN', 'IN_PROGRESS', 'RESOLVED', 'DISMISSED')
    if payload.status not in valid:
        raise HttpError(400, f"Ungültiger Status '{payload.status}'. Erlaubt: {', '.join(valid)}")

    alert = get_object_or_404(SecurityAlert.objects.select_related('project', 'created_task'), id=alert_id)
    alert.status = payload.status
    if payload.status == 'DISMISSED' and payload.ignore_reason and payload.ignore_reason.strip():
        reason_line = f"[Ignoriert]: {payload.ignore_reason.strip()}"
        if reason_line not in alert.summary:
            alert.summary = f"{alert.summary.rstrip()}\n\n{reason_line}"
    alert.save()

    if alert.created_task:
        if payload.status == 'DISMISSED' and alert.created_task.status not in ('DONE', 'WONT_DO'):
            alert.created_task.status = 'WONT_DO'
            alert.created_task.save(update_fields=['status', 'updated_at'])
        elif payload.status == 'RESOLVED' and alert.created_task.status != 'DONE':
            alert.created_task.status = 'DONE'
            alert.created_task.completed_at = timezone.now()
            alert.created_task.save(update_fields=['status', 'completed_at', 'updated_at'])

    return _serialize_security_alert(alert)


# ==============================================================================
# F-12: Geführte Abnahmebegleitung mit Abnahmeprotokoll (Sign-Off)
# ==============================================================================

@router.post("/threads/{thread_id}/acceptance-protocol", response=AcceptanceProtocolOut)
@allow_roles(ROLES_SEC_PO_ARCH_ADMIN)
def generate_acceptance_protocol(request, thread_id: UUID, tester_name: str = ""):
    """
    Erstellt ein formelles Abnahmeprotokoll (Sign-Off) für einen Feature-Thread.
    Status 'APPROVED' wird ausschließlich vergeben, wenn:
    1. Mindestens 1 Task vorhanden ist und alle Tasks den Status 'DONE' haben,
    2. Sowohl die Architektur-Freigabe (arch_approved_by) als auch das Vier-Augen-Peer-Review (peer_reviewed_by) vorliegen,
    3. Keine offenen kritischen Sicherheitswarnungen (CRITICAL) im Projekt vorliegen.
    """
    import secrets
    from pathlib import Path
    from django.utils import timezone

    thread = get_object_or_404(ProjectThread.objects.select_related('project'), id=thread_id)
    tasks = list(thread.tasks.all())
    total_tasks = len(tasks)
    done_tasks = sum(1 for t in tasks if t.status == 'DONE')

    all_tasks_done = (total_tasks > 0 and total_tasks == done_tasks)
    has_arch_gate = bool(thread.arch_approved_by and thread.arch_approved_at)
    has_code_gate = bool(thread.peer_reviewed_by and thread.peer_reviewed_at)
    # Einzelbetrieb (TW-796): Das Protokoll darf dann kein Vier-Augen-Prinzip behaupten.
    same_person = reviewed_by_same_person(thread)
    review_label = "Code-Review" if same_person else "Code-Review / Vier-Augen-Prinzip"
    review_note = ", dieselbe Person wie bei der Architektur, ohne Vier-Augen-Prinzip" if same_person else ""
    gates_label = (
        "Architektur + Code-Review durch dieselbe Person, ohne Vier-Augen-Prinzip" if same_person else "Architektur + Vier-Augen-Review"
    )
    open_critical_alerts = SecurityAlert.objects.filter(
        project=thread.project,
        status='OPEN',
        severity='CRITICAL',
    ).count()

    passed = all_tasks_done and has_arch_gate and has_code_gate and (open_critical_alerts == 0)

    actor = actor_name(request) or tester_name or fallback_display_name()
    now = timezone.localtime(timezone.now())
    unique_suffix = secrets.token_hex(3).upper()
    protocol_id = f"AP-{now.strftime('%Y%m%d-%H%M%S')}-{str(thread.id)[:4].upper()}-{unique_suffix}"

    missing_reasons = []
    if not all_tasks_done:
        missing_reasons.append(f"Offene Tasks ({done_tasks}/{total_tasks} erledigt)")
    if not has_arch_gate:
        missing_reasons.append("Architektur-Freigabe (Stufe 3) fehlt")
    if not has_code_gate:
        missing_reasons.append("Peer-Review / Code-Freigabe (Stufe 4) fehlt")
    if open_critical_alerts > 0:
        missing_reasons.append(f"{open_critical_alerts} offene kritische CVE-Sicherheitswarnung(en)")

    status_label = (
        "✅ ERFOLGREICH ABGENOMMEN (PRODUCTION READY)"
        if passed
        else f"❌ ABNAHME VERWEIGERT ({', '.join(missing_reasons)})"
    )
    verdict_text = (
        f"Das Feature erfüllt alle definierten Akzeptanzkriterien sowie sämtliche Pflicht-Governance-Gates ({gates_label}) und wird hiermit für den Produktionseinsatz freigegeben."
        if passed
        else f"Die Produktionsfreigabe wird verweigert. Offene Pflichtkriterien: {'; '.join(missing_reasons)}."
    )

    markdown = f"""# 📋 Formelles Abnahmeprotokoll (Sign-Off)
**Protokoll-ID:** `{protocol_id}`  
**Projekt:** {thread.project.name}  
**Feature-Thread / Stream:** {thread.title}  
**Abnahmeverantwortlicher:** {actor}  
**Datum (Zeitzone Europe/Vienna):** {now.strftime('%d.%m.%Y %H:%M:%S %Z')}  
**Status:** {status_label}

---

## 1. Zielsetzung & Umfang (Scope)
{thread.objective or 'Kein konkretes Ziel hinterlegt.'}

## 2. Durchgeführte Governance-Prüfungen & Kriterien
- **Gesamtzahl Tasks:** {total_tasks}
- **Erfolgreich abgeschlossene Tasks:** {done_tasks}
- **Architekturfreigabe (Stufe 3):** {f"✅ Ja (von {thread.arch_approved_by} am {timezone.localtime(thread.arch_approved_at).strftime('%d.%m.%Y %H:%M')})" if has_arch_gate else "❌ Nein (Pflicht-Gate offen)"}
- **{review_label} (Stufe 4):** {f"✅ Ja (von {thread.peer_reviewed_by} am {timezone.localtime(thread.peer_reviewed_at).strftime('%d.%m.%Y %H:%M')}{review_note})" if has_code_gate else "❌ Nein (Pflicht-Gate offen)"}
- **Offene kritische CVE-Alerts:** {open_critical_alerts}

## 3. Detail-Status der Anforderungen
"""
    for t in tasks:
        icon = "✅" if t.status == "DONE" else "⏳"
        markdown += f"- {icon} **[{t.status}]** {t.title} ({t.story_points} SP) - {t.category}\n"

    markdown += f"""
---

## 4. Abnahmeurteil & Freigabevermerk
{verdict_text}

**Unterzeichnet von:** {actor}  
**Zeitstempel (ISO-8601):** {now.isoformat()}
"""

    # Speichere Protokoll im persistenten DATA_DIR statt im Quellbaum (W9 / O11)
    try:
        protocols_dir = Path(settings.DATA_DIR) / "acceptance-protocols"
        protocols_dir.mkdir(parents=True, exist_ok=True)
        (protocols_dir / f"{protocol_id}.md").write_text(markdown, encoding="utf-8")
    except Exception:
        pass

    return AcceptanceProtocolOut(
        protocol_id=protocol_id,
        project_name=thread.project.name,
        thread_title=thread.title,
        tested_by=actor,
        test_date=now,
        test_scope=thread.objective or thread.title,
        test_cases_count=total_tasks,
        test_cases_passed=done_tasks,
        status="APPROVED" if passed else "REJECTED",
        markdown_content=markdown,
    )


# ==============================================================================
# TW-429: Prüfkataloge (Import aus Datei oder Repository-URL)
# ==============================================================================


def _serialize_check_catalog(catalog: CheckCatalog, *, include_content: bool = True) -> CheckCatalogOut:
    sections = catalog.sections if isinstance(catalog.sections, list) else []
    rules = catalog.mandatory_rules if isinstance(catalog.mandatory_rules, list) else []
    item_count = sum(len(s.get("items") or []) for s in sections if isinstance(s, dict))
    return CheckCatalogOut(
        id=catalog.id,
        slug=catalog.slug,
        name=catalog.name,
        version=catalog.version or "",
        description=catalog.description or "",
        source_type=catalog.source_type,
        source_url=catalog.source_url or "",
        source_path=catalog.source_path or "",
        source_ref=catalog.source_ref or "",
        section_count=len(sections),
        item_count=item_count,
        mandatory_rule_count=len(rules),
        sections=sections if include_content else [],
        mandatory_rules=rules if include_content else [],
        markdown_content=(catalog.markdown_content or "") if include_content else "",
        is_active=catalog.is_active,
        created_at=catalog.created_at,
        updated_at=catalog.updated_at,
    )


@router.get("/check-catalogs", response=List[CheckCatalogOut])
def list_check_catalogs(request):
    """Alle importierten Prüfkataloge abrufen."""
    return [_serialize_check_catalog(c, include_content=False) for c in CheckCatalog.objects.all()]


@router.post("/check-catalogs/import", response=CheckCatalogImportOut)
@allow_roles(ROLES_SEC_PO_ARCH_ADMIN)
def import_check_catalog_endpoint(request, payload: CheckCatalogImportIn):
    """Importiert einen Prüfkatalog aus Markdown/YAML/JSON-Text oder einer Forgejo-Repository-URL."""
    has_content = bool((payload.content or "").strip())
    has_repo = bool((payload.git_url or "").strip())
    if not has_content and not has_repo:
        raise HttpError(400, "Bitte entweder 'content' oder 'git_url' + 'file_path' angeben.")

    if has_repo:
        source_type = "REPO"
        source_url = payload.git_url.strip()
        source_path = payload.file_path.strip()
        source_ref = payload.ref.strip()
        try:
            raw_text = fetch_catalog_from_repo(source_url, source_path, ref=source_ref)
        except CatalogImportError as exc:
            raise HttpError(400, str(exc)) from exc
        filename = source_path or payload.filename
    else:
        source_type = "FILE"
        source_url = ""
        source_path = (payload.filename or payload.file_path or "").strip()
        source_ref = ""
        raw_text = payload.content
        filename = source_path

    try:
        parsed = parse_check_catalog(
            raw_text,
            filename=filename,
            slug=payload.slug,
            name=payload.name,
            version=payload.version,
        )
        result = apply_check_catalog(
            parsed,
            source_type=source_type,
            source_url=source_url,
            source_path=source_path,
            source_ref=source_ref,
            dry_run=payload.dry_run,
        )
    except CatalogImportError as exc:
        raise HttpError(400, str(exc)) from exc

    return CheckCatalogImportOut(**result)


@router.post("/check-catalogs/import-file", response=CheckCatalogImportOut)
@allow_roles(ROLES_SEC_PO_ARCH_ADMIN)
def import_check_catalog_file(
    request,
    file: UploadedFile = File(...),
    slug: str = Form(""),
    name: str = Form(""),
    version: str = Form(""),
    dry_run: bool = Form(False),
):
    """Importiert einen Prüfkatalog aus einer hochgeladenen Datei (.md, .yaml, .yml, .json)."""
    raw = file.read()
    if not raw:
        raise HttpError(400, "Die hochgeladene Prüfkatalog-Datei ist leer.")
    if len(raw) > MAX_CATALOG_BYTES:
        raise HttpError(400, "Die Prüfkatalog-Datei ist größer als 5 MB.")
    try:
        raw_text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise HttpError(400, f"Datei ist kein gültiges UTF-8: {exc}") from exc

    clean_filename = (file.name or "pruefkatalog.md").rsplit("/", 1)[-1].rsplit("\\", 1)[-1][:255]
    try:
        parsed = parse_check_catalog(
            raw_text,
            filename=clean_filename,
            slug=slug,
            name=name,
            version=version,
        )
        result = apply_check_catalog(
            parsed,
            source_type="FILE",
            source_path=clean_filename,
            dry_run=dry_run,
        )
    except CatalogImportError as exc:
        raise HttpError(400, str(exc)) from exc

    return CheckCatalogImportOut(**result)


@router.get("/check-catalogs/{catalog_id}", response=CheckCatalogOut)
def get_check_catalog(request, catalog_id: UUID):
    """Einzelnen Prüfkatalog inkl. Kapitel, Prüfpunkte und MUSS-Regeln abrufen."""
    catalog = get_object_or_404(CheckCatalog, id=catalog_id)
    return _serialize_check_catalog(catalog, include_content=True)


@router.delete("/check-catalogs/{catalog_id}")
@allow_roles(ROLES_SEC_PO_ARCH_ADMIN)
def delete_check_catalog(request, catalog_id: UUID):
    """Importierten Prüfkatalog löschen."""
    catalog = get_object_or_404(CheckCatalog, id=catalog_id)
    catalog.delete()
    return {"deleted": True, "id": str(catalog_id)}
