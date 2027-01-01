"""Ordnet den Stand von :staging zu den Versionen ein (nach welchem Release, wie viele Änderungen, welche Tasks).

Auf der Teststage läuft meist ein Stand zwischen zwei Releases. Angezeigt wird nur, was sich aus Prod-Commits und dem
Vergleich in Forgejo belegen lässt; fehlt etwas davon, bleibt das jeweilige Feld leer.
"""
from __future__ import annotations

import logging
import re
from datetime import timedelta
from typing import Any, Dict, Optional

import requests
from django.conf import settings
from django.core.cache import cache
from django.db.models import Count, F, Q
from django.utils import timezone

from apps.cicd.models import CiFailureReport
from apps.cicd.services import fetch_main_branch_head
from apps.tasks.services_forgejo import (
    COMMIT_SHA,
    ForgejoSyncError,
    _fetch_actions_runs,
    _job_short_name,
    _latest_statuses_per_job,
    _normalize_forgejo_url,
    _parse_iso_dt,
    _pr_json,
    _run_workflow,
    _status_bucket,
    _status_entries,
    _status_timestamp,
    forgejo_request,
    jobs_waiting_for_runner,
    parse_forgejo_repo,
    restarted_runs_waiting,
    runner_wait_note,
)

logger = logging.getLogger(__name__)

TIMEOUT_SECONDS = 5
COMPARE_CACHE_SECONDS = 24 * 3600  # Der Vergleich zweier fester Commits ändert sich nicht
SHORT_CACHE_SECONDS = 20
ERROR_CACHE_SECONDS = 60
MAX_BASE_CANDIDATES = 3
TASKS_PER_PAGE = 50
MAX_TASK_PAGES = 5
MAX_OPEN_RELEASES = 5
# Ein Status, der so lange „läuft“, gehört zu einem hängen gebliebenen Lauf
BUILD_STALE_AFTER = timedelta(hours=2)
# „Merge pull request '…' (#12) from x into main“ (Forgejo) oder „Titel (#12)“ (Squash)
_PR_RE = re.compile(r"\(#(\d+)\)(?: from \S+(?: into (\S+))?)?\s*$")


def _cached(key: str, seconds: int, load):
    """Zwischenspeicher auch für Fehler, damit ein nicht erreichbares Forgejo nicht jeden Aufruf ausbremst."""
    hit = cache.get(key)
    if hit is None:
        try:
            hit = {"value": load()}
            cache.set(key, hit, seconds)
        except ForgejoSyncError as exc:
            hit = {"error": str(exc)}
            cache.set(key, hit, ERROR_CACHE_SECONDS)
    if "error" in hit:
        raise ForgejoSyncError(hit["error"])
    return hit["value"]


class _Repo:
    def __init__(self, git_url: str):
        token = (getattr(settings, "FORGEJO_API_TOKEN", "") or "").strip()
        if not git_url or not token:
            raise ForgejoSyncError("Kein Forgejo-Repository oder kein Token hinterlegt.")
        base_url, owner, repo = parse_forgejo_repo(git_url)
        self.base_url, self.git_url = base_url, git_url
        self.slug = f"{owner}/{repo}".lower()
        self.api = f"{base_url}/api/v1/repos/{owner}/{repo}"
        self.headers = {"Authorization": f"token {token}"}

    def _get(self, path: str, **params) -> Dict[str, Any]:
        resp = forgejo_request(
            requests.get, f"{self.api}/{path}", headers=self.headers, params=params, timeout=TIMEOUT_SECONDS,
        )
        if resp.status_code != 200:
            raise ForgejoSyncError(f"Forgejo HTTP {resp.status_code}")
        return _pr_json(resp, dict)

    def compare(self, older: str, newer: str) -> Dict[str, Any]:
        """Commits, die nur im zweiten Stand stecken: Anzahl und Nummern der nach main gemergten Pull-Requests."""
        def load():
            data = self._get(f"compare/{older}...{newer}", verification="false", files="false", stat="false")
            total, commits = data.get("total_commits"), data.get("commits") or []
            if type(total) is not int or total < 0 or not isinstance(commits, list):
                raise ForgejoSyncError("Forgejo hat keinen gültigen Commit-Vergleich geliefert.")
            prs = set()
            for item in commits:
                title = (str(((item or {}).get("commit") or {}).get("message") or "").splitlines() or [""])[0]
                match = _PR_RE.search(title)
                if match and (match.group(2) or "main") == "main":
                    prs.add(int(match.group(1)))
            return {"total": total, "prs": sorted(prs), "complete": len(commits) == total}

        if older == newer:
            return {"total": 0, "prs": [], "complete": True}
        return _cached(f"stage-version:compare:{self.api}:{older}:{newer}", COMPARE_CACHE_SECONDS, load)

    def statuses(self, sha: str) -> list:
        """Neuester Status je Job des Commits."""
        def load():
            entries = _status_entries(self._get(f"commits/{sha}/status"))
            return _latest_statuses_per_job([s for s in entries if isinstance(s, dict)])

        return _cached(f"stage-version:status:{self.api}:{sha}", SHORT_CACHE_SECONDS, load)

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
                except ForgejoSyncError as exc:
                    logger.info("Rollout-Job eines Laufs nicht abrufbar: %s", exc)
            return max(filter(None, found), key=lambda r: r["at"], default=None)

        try:
            return _cached(f"stage-version:rollouts:{self.api}:{sha}", ERROR_CACHE_SECONDS, load)
        except ForgejoSyncError:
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

    def build_running(self, sha: str) -> bool:
        fresh = timezone.now() - BUILD_STALE_AFTER
        return any(
            _status_bucket(entry) == "pending" and (_status_timestamp(entry) or timezone.now()) > fresh
            for entry in self.statuses(sha)
        )


def _main_head(git_url: str) -> str:
    def load():
        sha, error = fetch_main_branch_head(git_url)
        if not sha:
            raise ForgejoSyncError(error or "main-Stand unbekannt")
        return sha

    return _cached(f"stage-version:head:{git_url}", SHORT_CACHE_SECONDS, load)


def _base(repo: _Repo, releases, staging_sha: str) -> Dict[str, Any]:
    """Letztes auf Prod ausgerolltes Release, dessen Commit in :staging steckt."""
    deployed = list(
        releases.filter(status="DEPLOYED_PROD").order_by(F("deployed_prod_at").desc(nulls_last=True), "-updated_at")
        [:MAX_BASE_CANDIDATES]
    )
    for index, release in enumerate(deployed):
        commit = (release.prod_commit_sha or "").strip().lower()
        if not COMMIT_SHA.fullmatch(commit) or repo.compare(staging_sha, commit)["total"] != 0:
            continue  # z. B. ein Hotfix, der noch nicht nach main zurückgeführt ist
        changes = repo.compare(commit, staging_sha)
        by_pr = bool(changes["prs"]) and changes["complete"]
        return {
            "base_version": release.version,
            "base_on_prod": index == 0,
            "exact": changes["total"] == 0,
            "change_count": len(changes["prs"]) if by_pr else changes["total"],
            "change_unit": "PR" if by_pr else "COMMIT",
        }
    return {}


def _open_releases(repo: _Repo, releases, staging_sha: str, main_sha: str) -> list:
    """Offene Releases mit Tasks, die in :staging stecken. Nach main gemergt und nicht neuer als :staging = enthalten."""
    newer = repo.compare(staging_sha, main_sha)
    if not newer["complete"]:
        return []
    counted = ~Q(tasks__status="WONT_DO")
    merged = (
        counted & Q(tasks__forgejo_pr_merged=True, tasks__forgejo_pr_number__isnull=False)
        & ~Q(tasks__ui_phase="DUMMY") & ~Q(tasks__forgejo_pr_number__in=newer["prs"])
    )
    rows = (
        releases.exclude(status="DEPLOYED_PROD").filter(Q(target_branch="") | Q(target_branch="main"))
        .annotate(
            total_tasks=Count("tasks", filter=Q(tasks__isnull=False) & counted, distinct=True),
            contained_tasks=Count("tasks", filter=merged, distinct=True),
        )
        .filter(contained_tasks__gt=0)
        .order_by(F("order").asc(nulls_last=True), "created_at")
    )
    return [
        {"version": r.version, "title": r.title, "contained": r.contained_tasks, "total": r.total_tasks}
        for r in rows[:MAX_OPEN_RELEASES]
    ]


def _stage_update(repo: _Repo, staging_sha: str, main_sha: str) -> Dict[str, Any]:
    """Gescheitertes Aktualisieren der Teststage und Jobs, die zu lange auf einen Runner warten (TW-809).

    Ohne main-Stand (leer) und ohne CI-Status gilt Forgejo als nicht erreichbar, dann zählt nur der Fehlerbericht.
    """
    from apps.ai_assistant.release_automation import STAGE_JOB

    waiting, statuses, reachable = [], {}, bool(main_sha)
    for sha in filter(None, dict.fromkeys((main_sha, staging_sha))):
        try:
            statuses[sha] = repo.statuses(sha)
            pushed = [s for s in statuses[sha] if "(pull_request" not in str(s.get("context") or "")]
            waiting += jobs_waiting_for_runner(pushed)
            reachable = True
        except ForgejoSyncError as exc:  # Fehlerbericht und Rollout-Job zählen auch ohne CI-Status
            logger.info("CI-Status von %s nicht abrufbar: %s", sha[:12], exc)
        if reachable:
            waiting += repo.restarted_waiting(sha)
    out = {"runner_waiting": runner_wait_note(waiting)}
    if not staging_sha:
        return out
    stage = next((s for s in statuses.get(staging_sha, []) if _job_short_name(s.get("context") or "") == STAGE_JOB), None)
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


def stage_version(releases, *, git_url: str, staging_sha: str, failed_main_sha: str = "") -> Dict[str, Any]:
    """releases: Releases derselben Zielanwendung bzw. desselben Projekts. Fehler bei Forgejo lassen Felder leer."""
    out: Dict[str, Any] = {"staging_commit_sha": staging_sha, "releases": [], "build_state": ""}
    built = bool(COMMIT_SHA.fullmatch(staging_sha or ""))
    try:
        repo = _Repo(git_url)
        try:
            main_sha = _main_head(git_url)
        except ForgejoSyncError as exc:
            logger.info("main-Stand nicht abrufbar: %s", exc)
            main_sha = ""
        # Vor dem ersten fertigen Image zählt nur, ob der Bau auf einen Runner wartet
        out.update(_stage_update(repo, staging_sha if built else "", main_sha))
        if not built or not main_sha:
            return out
        if main_sha != staging_sha:
            out["build_state"] = (
                "FAILED" if main_sha == failed_main_sha else "RUNNING" if repo.build_running(main_sha) else "NONE"
            )
        out.update(_base(repo, releases, staging_sha))
        out["releases"] = _open_releases(repo, releases, staging_sha, main_sha)
    except ForgejoSyncError as exc:
        logger.info("Stand von :staging nicht einzuordnen: %s", exc)
    return out
