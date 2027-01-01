"""Von der CI gemeldete Job-Fehler: speichern und für genau einen Commit nachschlagen.

Forgejo liefert Job-Logs je nach Version nicht über die API. Deshalb schickt der gescheiterte Job das Ende seines
Logs selbst (scripts/ci_report_failure.py). Gespeichert wird nur der maskierte Auszug, nie das Log.
"""
from __future__ import annotations

from datetime import timedelta
from typing import Any, Dict, Iterable, Optional

from django.utils import timezone

from apps.cicd.ci_log import extract_ci_log_excerpt, redact
from apps.cicd.models import CiFailureReport

KEEP_DAYS = 30
MAX_REPORTS_PER_COMMIT = 20


def _job_key(name: str) -> str:
    from apps.tasks.services_forgejo import _job_short_name

    return _job_short_name(name).casefold()


def store_failure_report(
    *, repository: str, commit_sha: str, job: str, log: str, pr_number: Optional[int] = None, run_url: str = "",
) -> CiFailureReport:
    repository, commit_sha = repository.lower(), commit_sha.lower()
    CiFailureReport.objects.filter(reported_at__lt=timezone.now() - timedelta(days=KEEP_DAYS)).delete()
    report, _ = CiFailureReport.objects.update_or_create(
        repository=repository, commit_sha=commit_sha, job=redact(job.strip())[:200],
        defaults={
            "pr_number": pr_number,
            "run_url": redact(run_url.strip())[:500] if run_url.strip().startswith(("http://", "https://")) else "",
            "excerpt": extract_ci_log_excerpt(log, job=job.strip()),
        },
    )
    same_commit = CiFailureReport.objects.filter(repository=repository, commit_sha=commit_sha)
    surplus = list(same_commit.order_by("-reported_at", "-pk").values_list("pk", flat=True)[MAX_REPORTS_PER_COMMIT:])
    if surplus:
        CiFailureReport.objects.filter(pk__in=surplus).delete()
    return report


def reported_excerpt(repository: str, commit_sha: str, jobs: Iterable[str]) -> Optional[Dict[str, Any]]:
    """Auszug des ersten gescheiterten Jobs, der für genau diesen Commit gemeldet wurde."""
    if not repository or not commit_sha:
        return None
    reports = {
        _job_key(report.job): report
        for report in CiFailureReport.objects.filter(repository=repository.lower(), commit_sha=commit_sha.lower())
    }
    for job in jobs:
        report = reports.get(_job_key(job))
        if report is not None and isinstance(report.excerpt, dict):
            return {**report.excerpt, "job": redact(job)[:200]}
    return None
