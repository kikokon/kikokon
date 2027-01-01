"""Ordnet den Stand von :staging zu den Versionen ein (nach welchem Release, wie viele Änderungen, welche Tasks).

Auf der Teststage läuft meist ein Stand zwischen zwei Releases. Angezeigt wird nur, was sich aus Prod-Commits und dem
Vergleich beim Git-Server belegen lässt; fehlt etwas davon, bleibt das jeweilige Feld leer.
"""
from __future__ import annotations

import logging
import re
from typing import Any, Dict, Optional

from django.core.cache import cache
from django.db.models import Count, F, Q

from apps.cicd.services import fetch_main_branch_head
from apps.git_server import GitServerError, GitServerUnsupported, git_server
from apps.git_server.shared import COMMIT_SHA

logger = logging.getLogger(__name__)

COMPARE_CACHE_SECONDS = 24 * 3600  # Der Vergleich zweier fester Commits ändert sich nicht
SHORT_CACHE_SECONDS = 20
ERROR_CACHE_SECONDS = 60
MAX_BASE_CANDIDATES = 3
MAX_OPEN_RELEASES = 5
# „Merge pull request '…' (#12) from x into main“ (Forgejo), „Merge pull request #12 from x“ (GitHub, ohne Ziel) oder
# „Titel (#12)“ (Squash)
_PR_RE = re.compile(r"\(#(\d+)\)(?: from \S+(?: into (\S+))?)?\s*$")
_GITHUB_MERGE_RE = re.compile(r"^Merge pull request #(\d+) from \S+$")


def _merged_pr(title: str) -> Optional[int]:
    match = _GITHUB_MERGE_RE.search(title)
    if match:
        return int(match.group(1))
    match = _PR_RE.search(title)
    return int(match.group(1)) if match and (match.group(2) or "main") == "main" else None


def _cached(key: str, seconds: int, load):
    """Zwischenspeicher auch für Fehler, damit ein nicht erreichbarer Git-Server nicht jeden Aufruf ausbremst."""
    hit = cache.get(key)
    if hit is None:
        try:
            hit = {"value": load()}
            cache.set(key, hit, seconds)
        except GitServerError as exc:
            hit = {"error": str(exc)}
            cache.set(key, hit, ERROR_CACHE_SECONDS)
    if "error" in hit:
        raise GitServerError(hit["error"])
    return hit["value"]


class _Repo:
    def __init__(self, git_url: str):
        if not git_url:
            raise GitServerError("Kein Repository hinterlegt.")
        self.git_url = git_url
        self.key = "/".join(git_server().parse_repo(git_url))

    def compare(self, older: str, newer: str) -> Dict[str, Any]:
        """Commits, die nur im zweiten Stand stecken: Anzahl und Nummern der nach main gemergten Pull-Requests."""
        def load():
            data = git_server().compare(self.git_url, older, newer)
            titles = [(message.splitlines() or [""])[0] for message in data["messages"]]
            prs = {number for number in map(_merged_pr, titles) if number}
            return {"total": data["total"], "prs": sorted(prs), "complete": data["complete"]}

        if older == newer:
            return {"total": 0, "prs": [], "complete": True}
        return _cached(f"stage-version:compare:{self.key}:{older}:{newer}", COMPARE_CACHE_SECONDS, load)

    def build_state(self, sha: str) -> str:
        """RUNNING oder NONE. Leer, wenn der Git-Server darüber keine Auskunft gibt."""
        try:
            return "RUNNING" if git_server().is_build_running(self.git_url, sha) else "NONE"
        except GitServerUnsupported:
            return ""


def _main_head(git_url: str) -> str:
    def load():
        sha, error = fetch_main_branch_head(git_url)
        if not sha:
            raise GitServerError(error or "main-Stand unbekannt")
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


def stage_version(releases, *, git_url: str, staging_sha: str, failed_main_sha: str = "") -> Dict[str, Any]:
    """releases: Releases derselben Zielanwendung bzw. desselben Projekts. Fehler beim Git-Server lassen Felder leer."""
    out: Dict[str, Any] = {"staging_commit_sha": staging_sha, "releases": [], "build_state": ""}
    built = bool(COMMIT_SHA.fullmatch(staging_sha or ""))
    try:
        repo = _Repo(git_url)
        try:
            main_sha = _main_head(git_url)
        except GitServerError as exc:
            logger.info("main-Stand nicht abrufbar: %s", exc)
            main_sha = ""
        # Vor dem ersten fertigen Image zählt nur, ob der Bau auf einen Runner wartet
        try:
            out.update(git_server().stage_update(git_url, staging_sha if built else "", main_sha))
        except GitServerUnsupported:
            pass
        if not built or not main_sha:
            return out
        if main_sha != staging_sha:
            out["build_state"] = (
                "FAILED" if main_sha == failed_main_sha else repo.build_state(main_sha)
            )
        out.update(_base(repo, releases, staging_sha))
        out["releases"] = _open_releases(repo, releases, staging_sha, main_sha)
    except GitServerError as exc:
        logger.info("Stand von :staging nicht einzuordnen: %s", exc)
    return out
