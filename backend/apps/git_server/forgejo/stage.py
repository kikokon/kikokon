"""Forgejo-Status und Rollout der Teststage."""
import logging
from typing import Any, Dict, Optional

from django.utils import timezone

from apps.cicd.models import CiFailureReport
from apps.cicd.services_stage_version import COMPARE_CACHE_SECONDS, ERROR_CACHE_SECONDS, _cached
from apps.git_server import GitServerError
from apps.git_server.shared import job_short_name, runner_wait_note

from .pulls import (
    ForgejoSyncError,
    _fetch_actions_runs,
    _normalize_forgejo_url,
    _parse_iso_dt,
    _pr_json,
    _repo_request,
    _run_workflow,
    _status_bucket,
    _status_timestamp,
    build_statuses,
    jobs_waiting_for_runner,
    parse_forgejo_repo,
    require_forgejo_token,
    restarted_runs_waiting,
)

logger = logging.getLogger(__name__)
TASKS_PER_PAGE = 50
MAX_TASK_PAGES = 5


class _Repo:
    def __init__(self, git_url: str):
        token = require_forgejo_token()
        base_url, owner, repo = parse_forgejo_repo(git_url)
        self.base_url, self.git_url = base_url, git_url
        self.slug = f"{owner}/{repo}".lower()
        self.api = f"{base_url}/api/v1/repos/{owner}/{repo}"
        self.headers = {"Authorization": f"token {token}"}

    def _get(self, path: str, **params) -> Dict[str, Any]:
        resp = _repo_request(self.git_url, "get", path, params=params, timeout=5)
        if resp.status_code != 200:
            raise ForgejoSyncError(f"Forgejo HTTP {resp.status_code}")
        return _pr_json(resp, dict)

    def restarted_waiting(self, sha: str) -> list:
        return _cached(
            f"stage-version:restarted:{self.api}:{sha}", ERROR_CACHE_SECONDS, lambda: restarted_runs_waiting(self.git_url, sha),
        )

    def last_rollout(self, sha: str, job_name: str) -> Optional[Dict[str, Any]]:
        """Zuletzt beendeter Rollout dieses Commits, auch aus einem Neustart. None: nicht belegt."""
        def load():
            runs = _fetch_actions_runs(self.api, self.headers, sha)
            if runs is None:
                raise ForgejoSyncError("Forgejo hat keine gültige Laufliste geliefert.")
            found = []
            for run in runs:
                if _run_workflow(run) != "ci-cd.yml" or run.get("event") not in ("push", "workflow_dispatch"):
                    continue
                done = run.get("status") not in ("waiting", "running", "blocked")
                key = f"stage-version:rollout:{self.api}:{run.get('id')}:{run.get('updated_at')}"
                try:
                    found.append(_cached(
                        key, COMPARE_CACHE_SECONDS if done else ERROR_CACHE_SECONDS, lambda: self._rollout_of_run(run, job_name),
                    ))
                except GitServerError as exc:
                    logger.info("Rollout-Job eines Laufs nicht abrufbar: %s", exc)
            return max(filter(None, found), key=lambda r: r["at"], default=None)

        try:
            return _cached(f"stage-version:rollouts:{self.api}:{sha}", ERROR_CACHE_SECONDS, load)
        except GitServerError:
            return None

    def _rollout_of_run(self, run: Dict[str, Any], job_name: str) -> Optional[Dict[str, Any]]:
        """Sucht den Job in der Jobliste des Repositorys, neueste zuerst. Einen Filter nach Lauf kennt Forgejo nicht.

        Alte Läufe liegen weit hinten. Die Seite, auf der ein Lauf endet, wird deshalb über die Zeit eingegrenzt.
        """
        pages: Dict[int, list] = {}

        def page(number: int) -> list:
            if number not in pages:
                entries = self._get("actions/tasks", limit=TASKS_PER_PAGE, page=number).get("workflow_runs")
                if not isinstance(entries, list) or not all(
                    isinstance(e, dict) and _parse_iso_dt(e.get("created_at") or "") for e in entries
                ):
                    raise ForgejoSyncError("Forgejo hat keine gültige Jobliste geliefert.")
                pages[number] = entries
            return pages[number]

        def oldest(number: int):
            return _parse_iso_dt(page(number)[-1]["created_at"])

        number, begin = run.get("index_in_repo"), _parse_iso_dt(run.get("created_at") or "")
        if type(number) is not int or begin is None:
            raise ForgejoSyncError("Forgejo hat keinen gültigen Lauf geliefert.")
        end = _parse_iso_dt(run.get("stopped") or "")
        first = last = 1
        if end is not None and end >= begin:  # sonst läuft er noch, seine Jobs stehen vorn
            while page(last) and oldest(last) > end:
                first, last = last + 1, last * 2
            while first < last:
                middle = (first + last) // 2
                if page(middle) and oldest(middle) > end:
                    first = middle + 1
                else:
                    last = middle
        for current in range(first, first + MAX_TASK_PAGES):
            for entry in page(current):
                if entry.get("run_number") != number or entry.get("name") != job_name:
                    continue
                state = str(entry.get("status") or "").lower()
                begun, at = (_parse_iso_dt(entry.get(f) or "") for f in ("run_started_at", "updated_at"))
                if state in ("success", "failure", "cancelled"):
                    if begun is None or at is None:
                        raise ForgejoSyncError("Forgejo nennt keinen Zeitraum des Jobs.")
                    if end is not None and end >= begun:
                        at = min(at, end)  # spätere Änderungen am Job, z. B. gelöschte Logs, zählen nicht
                    url = _normalize_forgejo_url(run.get("html_url") or "", self.base_url)
                    return {"ok": state == "success", "at": at, "url": url}
            if len(page(current)) < TASKS_PER_PAGE or oldest(current) < begin:
                return None
        raise ForgejoSyncError("Der Rollout-Job liegt außerhalb der durchsuchten Jobs.")


def stage_update(git_url: str, staging_sha: str, main_sha: str) -> Dict[str, Any]:
    """Gescheitertes Aktualisieren der Teststage und Jobs, die zu lange auf einen Runner warten (TW-809).

    Ohne main-Stand (leer) und ohne CI-Status gilt Forgejo als nicht erreichbar, dann zählt nur der Fehlerbericht.
    """
    from apps.ai_assistant.release_automation import STAGE_JOB

    repo = _Repo(git_url)
    waiting, statuses, reachable = [], {}, bool(main_sha)
    for sha in filter(None, dict.fromkeys((main_sha, staging_sha))):
        try:
            statuses[sha] = build_statuses(git_url, sha)
            pushed = [s for s in statuses[sha] if "(pull_request" not in str(s.get("context") or "")]
            waiting += jobs_waiting_for_runner(pushed)
            reachable = True
        except GitServerError as exc:  # Fehlerbericht und Rollout-Job zählen auch ohne CI-Status
            logger.info("CI-Status von %s nicht abrufbar: %s", sha[:12], exc)
        if reachable:
            waiting += repo.restarted_waiting(sha)
    out = {"runner_waiting": runner_wait_note(waiting)}
    if not staging_sha:
        return out
    stage = next((s for s in statuses.get(staging_sha, []) if job_short_name(s.get("context") or "") == STAGE_JOB), None)
    status_at = _status_timestamp(stage) if stage else None
    # Der jüngste Beleg zählt, bei Gleichstand der rote. Läufe per „CI neu starten“ haben keinen Commit-Status,
    # dort zählen die Meldung des Jobs und der Job selbst.
    evidence = []  # (Zeitpunkt, gescheitert, Link)
    if stage and _status_bucket(stage) in ("failure", "success"):
        red = _status_bucket(stage) == "failure"
        # Ohne Zeitpunkt lässt sich Rot nicht ablösen und Grün nichts ablösen
        at = status_at or (timezone.now() if red else None)
        if at:
            evidence.append((at, red, _normalize_forgejo_url(stage.get("target_url") or "", repo.base_url)))
    report = CiFailureReport.objects.filter(repository=repo.slug, commit_sha=staging_sha, job=STAGE_JOB).first()
    if report:
        evidence.append((report.reported_at, True, report.run_url))
    rollout = repo.last_rollout(staging_sha, STAGE_JOB) if reachable else None
    if rollout:
        evidence.append((rollout["at"], not rollout["ok"], rollout["url"]))
    _, failed, url = max(evidence, key=lambda e: e[:2], default=(None, False, ""))
    return {**out, "stage_update_failed": failed, "stage_update_url": url if failed else ""}
