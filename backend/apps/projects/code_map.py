"""
Floorplan-Code-Karte: Kombiniert einen am Projekt gecachten Repo-Dateibaum
(Worker `/repo/file-tree` mit automatischem Forgejo-API-Fallback) mit den
Live-Baustellen aus der KIKokon-Datenbank (laufende Tasks, aktive KI-Läufe,
geplante Berührungsflächen und Überschneidungs-Hotspots).
"""
from datetime import timedelta
import logging
from typing import Any, Dict, List, Optional, Tuple

from django.conf import settings as dj_settings
from django.db.models import Q
from django.utils import timezone

from config.outbound_http import credentialed_request

from apps.projects.models import Project
from apps.system_settings.models import SystemSettings
from apps.tasks.models import Task
from apps.tasks.overlap import task_surface_files

logger = logging.getLogger(__name__)

ACTIVE_TASK_STATUSES = ("IN_PROGRESS", "REVIEW", "APPROVED")
PLANNED_TASK_STATUSES = ("TODO", "REFINEMENT", "BLOCKED")
MERGED_TASK_STATUSES = ("CLOSED", "DONE")

WING_ORDER = {
    "backend": 1,
    "frontend": 2,
    "infra": 3,
    "docs": 4,
    "other": 8,
    "root": 9,
}

WING_LABELS = {
    "backend": "Backend & Fachlogik",
    "frontend": "Frontend & Oberfläche",
    "infra": "Infrastruktur, CI/CD & Worker",
    "docs": "Dokumentation & Konzepte",
    "root": "Projekt-Stamm",
}

FRONTEND_SUBROOM_LABELS = {
    "pages": "Seiten (Pages)",
    "components": "UI-Komponenten",
    "api": "API-Client",
    "context": "State & Context",
    "utils": "Hilfsfunktionen (Utils)",
    "types": "TypeScript-Typen",
    "assets": "Assets & Icons",
    "styles": "Styles & Theme",
}

INFRA_TOP_LABELS = {
    "scripts": "Worker- & Betriebsskripte",
    "docker": "Docker & Compose",
    "openshift": "OpenShift & Kubernetes",
    ".forgejo": "Forgejo CI-Workflows",
    ".github": "GitHub Actions",
    ".agents": "Agent-Regeln & Skills",
}


def _norm_path(raw: str) -> str:
    return (raw or "").strip().replace("\\", "/").lstrip("./")


def classify_file_to_room(file_path: str) -> Tuple[str, str, str, str]:
    """
    Ordnet einen relativen Dateipfad einem (wing_key, wing_label, room_key, room_label) zu.
    Funktioniert maßgeschneidert für Fullstack-Repos (backend/frontend/docker/scripts/docs)
    sowie generisch für beliebige andere Projektstrukturen (z. B. ESPHome, Microservices).
    """
    clean = _norm_path(file_path)
    parts = [p for p in clean.split("/") if p]
    if len(parts) <= 1:
        return ("root", WING_LABELS["root"], "root", "Stammverzeichnis")

    top = parts[0]

    if top == "backend":
        if len(parts) >= 3 and parts[1] == "apps":
            app_name = parts[2]
            return ("backend", WING_LABELS["backend"], f"backend/apps/{app_name}", f"App: {app_name}")
        if len(parts) >= 2 and parts[1] == "config":
            return ("backend", WING_LABELS["backend"], "backend/config", "Django-Konfiguration")
        return ("backend", WING_LABELS["backend"], "backend/core", "Backend-Kern & Skripte")

    if top == "frontend":
        if len(parts) >= 3 and parts[1] == "src":
            sub = parts[2]
            if "." in sub and len(parts) == 3:
                return ("frontend", WING_LABELS["frontend"], "frontend/src", "App-Einstieg (src)")
            label = FRONTEND_SUBROOM_LABELS.get(sub, f"Frontend: {sub}")
            return ("frontend", WING_LABELS["frontend"], f"frontend/src/{sub}", label)
        if len(parts) >= 2 and parts[1] == "public":
            return ("frontend", WING_LABELS["frontend"], "frontend/public", "Statische Dateien (public)")
        return ("frontend", WING_LABELS["frontend"], "frontend/config", "Frontend-Build & Setup")

    if top in INFRA_TOP_LABELS:
        return ("infra", WING_LABELS["infra"], top, INFRA_TOP_LABELS[top])

    if top == "docs":
        if len(parts) >= 3:
            sub = parts[1]
            return ("docs", WING_LABELS["docs"], f"docs/{sub}", f"Doku: {sub}")
        return ("docs", WING_LABELS["docs"], "docs", "Handbücher & Richtlinien")

    # Generischer Fallback für beliebige andere Repositories
    wing_key = f"dir:{top}"
    wing_label = f"Bereich: {top}"
    if len(parts) >= 3:
        sub = parts[1]
        return (wing_key, wing_label, f"{top}/{sub}", f"{top} / {sub}")
    return (wing_key, wing_label, top, top)


def _scan_via_worker(repo_path: str, max_files: int, auto_wake: bool = False, project=None) -> Dict[str, Any]:
    """Versucht den Dateibaum über die Git-Route `/repo/file-tree` des Workers zu laden."""
    import requests
    from apps.ai_assistant.worker_queue import worker_for_new_run
    from apps.ai_assistant.worker_selection import WorkerClosed
    from apps.ai_assistant.worker_service import WorkerRepoError, WorkerService, worker_repo_path

    try:
        replacement = worker_for_new_run(project, start=auto_wake)
        if replacement is not None:
            repo_path = worker_repo_path(replacement, project=project, fallback=repo_path)
    except (WorkerClosed, WorkerRepoError) as exc:
        return {"success": False, "worker_sleeping": False, "message": str(exc)}
    worker = WorkerService(replacement)
    status = worker.get_status(timeout=1.0)
    if not status.get("is_awake"):
        if status.get("always_on"):
            return {"success": False, "worker_sleeping": False, "message": "Worker nicht erreichbar."}
        if not auto_wake:
            return {
                "success": False,
                "worker_sleeping": True,
                "message": "Worker schläft.",
            }
        wake_res = worker.ensure_awake(max_wait_sec=35)
        if not wake_res.get("is_awake"):
            return {
                "success": False,
                "worker_sleeping": True,
                "message": str(wake_res.get("message") or "Worker konnte nicht aufgeweckt werden."),
            }

    try:
        resp = credentialed_request(
            requests.post,
            f"{worker.base_url}/repo/file-tree",
            json={"repo_path": repo_path, "max_files": max_files},
            headers=worker.auth_headers(),
            base_url=worker.base_url,
            timeout=25,
        )
        if resp.status_code != 200:
            return {
                "success": False,
                "worker_sleeping": False,
                "route_missing": resp.status_code == 404,
                "message": f"Worker-Route /repo/file-tree antwortete mit HTTP {resp.status_code}.",
            }
        data = resp.json()
        if not data.get("success"):
            return {
                "success": False,
                "worker_sleeping": False,
                "message": str(data.get("message") or "Worker konnte Dateibaum nicht lesen."),
            }
        return {
            "success": True,
            "source": "worker",
            "base_branch": str(data.get("base_branch") or "main"),
            "commit_sha": str(data.get("commit_sha") or ""),
            "total_tracked_files": int(data.get("total_tracked_files") or len(data.get("files") or [])),
            "truncated": bool(data.get("truncated")),
            "files": [
                {"path": _norm_path(f.get("path", "")), "size": int(f.get("size") or 0)}
                for f in (data.get("files") or [])
                if isinstance(f, dict) and _norm_path(f.get("path", ""))
            ],
            "message": str(data.get("message") or "Grundriss vom Worker geladen."),
        }
    except Exception as exc:
        return {
            "success": False,
            "worker_sleeping": False,
            "message": f"Worker nicht erreichbar ({exc}).",
        }


def _scan_via_forgejo(git_url: str, max_files: int) -> Dict[str, Any]:
    """
    Fallback-Scan direkt über die Forgejo Git-Trees-API (funktioniert auch bei schlafendem Worker
    und ohne lokale Shell-Schritte).
    """
    import requests
    from apps.tasks.services_forgejo import ForgejoSyncError, parse_forgejo_repo

    try:
        base_url, owner, repo = parse_forgejo_repo(git_url)
    except ForgejoSyncError as exc:
        return {"success": False, "message": str(exc)}

    headers: Dict[str, str] = {"Accept": "application/json"}
    token = getattr(dj_settings, "FORGEJO_API_TOKEN", "").strip()
    if token:
        headers["Authorization"] = f"token {token}"

    try:
        repo_resp = credentialed_request(requests.get, f"{base_url}/api/v1/repos/{owner}/{repo}", headers=headers, timeout=10)
        default_branch = "main"
        if repo_resp.status_code == 200:
            default_branch = str(repo_resp.json().get("default_branch") or "main")

        tree_resp = credentialed_request(
            requests.get,
            f"{base_url}/api/v1/repos/{owner}/{repo}/git/trees/{default_branch}",
            params={"recursive": "1", "per_page": str(max(max_files, 10000))},
            headers=headers,
            timeout=20,
        )
        if tree_resp.status_code != 200:
            return {
                "success": False,
                "message": f"Forgejo Git-Tree nicht abrufbar (HTTP {tree_resp.status_code}).",
            }
        payload = tree_resp.json()
        entries = payload.get("tree") or []
        blobs = [
            {"path": _norm_path(e.get("path", "")), "size": int(e.get("size") or 0)}
            for e in entries
            if isinstance(e, dict) and e.get("type") == "blob" and _norm_path(e.get("path", ""))
        ]
        blobs.sort(key=lambda item: item["path"])
        total = len(blobs)
        truncated = bool(payload.get("truncated")) or total > max_files
        commit_sha = str(payload.get("sha") or "")
        return {
            "success": True,
            "source": "forgejo",
            "base_branch": default_branch,
            "commit_sha": commit_sha,
            "total_tracked_files": total,
            "truncated": truncated,
            "files": blobs[:max_files],
            "message": f"Grundriss über Forgejo aktualisiert ({min(total, max_files)} Datei(en) aus {default_branch}).",
        }
    except Exception as exc:
        return {"success": False, "message": f"Forgejo-Abfrage fehlgeschlagen ({exc})."}


def scan_project_code_map(project: Project, auto_wake: bool = False) -> Dict[str, Any]:
    """
    Aktualisiert `project.code_map_cache` über den Worker (`/repo/file-tree`) bzw. bei
    schlafendem Worker / fehlender Route automatisch über Forgejo, und gibt die komplette
    Code-Karte zurück.
    """
    cfg = SystemSettings.get_solo()
    max_files = max(100, min(int(getattr(cfg, "code_map_max_files", 5000) or 5000), 50000))

    from .models_applications import resolve_repo

    git_url, repo_path = resolve_repo(project=project)

    if not repo_path and not git_url:
        return build_project_code_map(
            project,
            scan_result={
                "success": False,
                "worker_sleeping": False,
                "source": "none",
                "message": "Am Projekt ist weder ein Repo-Pfad (Worker) noch eine Forgejo-Git-URL hinterlegt.",
            },
        )

    worker_res: Optional[Dict[str, Any]] = None
    if repo_path:
        worker_res = _scan_via_worker(repo_path, max_files=max_files, auto_wake=auto_wake, project=project)
        if worker_res.get("success"):
            project.code_map_cache = {
                "scanned_at": timezone.now().isoformat(),
                "source": "worker",
                "base_branch": worker_res["base_branch"],
                "commit_sha": worker_res["commit_sha"],
                "total_tracked_files": worker_res["total_tracked_files"],
                "truncated": worker_res["truncated"],
                "files": worker_res["files"],
            }
            project.save(update_fields=["code_map_cache", "updated_at"])
            return build_project_code_map(
                project,
                scan_result={
                    "success": True,
                    "worker_sleeping": False,
                    "source": "worker",
                    "message": worker_res["message"],
                },
            )

    if git_url:
        fj_res = _scan_via_forgejo(git_url, max_files=max_files)
        if fj_res.get("success"):
            project.code_map_cache = {
                "scanned_at": timezone.now().isoformat(),
                "source": "forgejo",
                "base_branch": fj_res["base_branch"],
                "commit_sha": fj_res["commit_sha"],
                "total_tracked_files": fj_res["total_tracked_files"],
                "truncated": fj_res["truncated"],
                "files": fj_res["files"],
            }
            project.save(update_fields=["code_map_cache", "updated_at"])
            return build_project_code_map(
                project,
                scan_result={
                    "success": True,
                    "worker_sleeping": bool(worker_res and worker_res.get("worker_sleeping")),
                    "source": "forgejo",
                    "message": fj_res["message"],
                },
            )

    fail_msg = (
        worker_res.get("message")
        if worker_res
        else "Grundriss konnte weder über den Worker noch über Forgejo geladen werden."
    )
    return build_project_code_map(
        project,
        scan_result={
            "success": False,
            "worker_sleeping": bool(worker_res and worker_res.get("worker_sleeping")),
            "source": "none",
            "message": str(fail_msg),
        },
    )


def build_project_code_map(project: Project, scan_result: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """
    Baut die Floorplan-Code-Karte aus `project.code_map_cache` + Live-Tasks und aktiven KI-Läufen
    aus der Datenbank auf (ohne Netzwerkaufrufe – funktioniert sofort auch bei schlafendem Worker).
    """
    from apps.ai_assistant.models import AgentExecutionRun

    cache = dict(project.code_map_cache or {})
    cached_files_raw = cache.get("files") or []
    file_sizes: Dict[str, int] = {}
    for entry in cached_files_raw:
        if isinstance(entry, dict):
            p = _norm_path(entry.get("path", ""))
            if p:
                file_sizes[p] = int(entry.get("size") or 0)
        elif isinstance(entry, str):
            p = _norm_path(entry)
            if p:
                file_sizes[p] = 0

    has_scan = bool(cache.get("scanned_at") and file_sizes)

    # Aktive KI-Läufe im Projekt (orientiert am Zeitlimit + Reserve)
    from apps.ai_assistant.router import active_pending_run_q

    running_task_ids = set(
        str(tid)
        for tid in AgentExecutionRun.objects.filter(
            task__project_id=project.id,
            status="PENDING",
        )
        .filter(active_pending_run_q())
        .values_list("task_id", flat=True)
        if tid
    )

    project_tasks = list(
        Task.objects.filter(project_id=project.id)
        .exclude(status="WONT_DO")
        .select_related("release", "thread")
        .order_by("-updated_at")
    )

    # Datei -> verknüpfte Tasks nach Kategorie
    file_active_tasks: Dict[str, List[Dict[str, Any]]] = {}
    file_planned_tasks: Dict[str, List[Dict[str, Any]]] = {}
    file_merged_tasks: Dict[str, List[Dict[str, Any]]] = {}

    active_task_ids_seen: set[str] = set()
    planned_task_ids_seen: set[str] = set()
    merged_seen_count = 0

    for t in project_tasks:
        is_active = t.status in ACTIVE_TASK_STATUSES
        is_planned = t.status in PLANNED_TASK_STATUSES
        is_merged = t.status in MERGED_TASK_STATUSES or t.forgejo_pr_merged

        if is_merged:
            if merged_seen_count >= 15:
                continue
            merged_seen_count += 1

        files = [_norm_path(f) for f in task_surface_files(t, with_worktrees=False) if _norm_path(f)]
        if not files:
            continue

        t_info = {
            "id": str(t.id),
            "task_key": t.task_key,
            "title": t.title,
            "status": t.status,
            "priority": t.priority,
            "has_running_ai": str(t.id) in running_task_ids,
            "release_version": t.release.version if t.release_id and t.release else None,
            "thread_key": t.thread.thread_key if t.thread_id and t.thread else None,
            "files": files,
        }

        for fp in files:
            if fp not in file_sizes:
                file_sizes[fp] = 0
            if is_active:
                active_task_ids_seen.add(str(t.id))
                file_active_tasks.setdefault(fp, []).append(t_info)
            elif is_planned:
                planned_task_ids_seen.add(str(t.id))
                file_planned_tasks.setdefault(fp, []).append(t_info)
            elif is_merged:
                file_merged_tasks.setdefault(fp, []).append(t_info)

    # Räume & Flügel aggregieren
    wings_map: Dict[str, Dict[str, Any]] = {}
    rooms_map: Dict[str, Dict[str, Any]] = {}

    for fp, size_bytes in file_sizes.items():
        wing_key, wing_label, room_key, room_label = classify_file_to_room(fp)
        if wing_key not in wings_map:
            wings_map[wing_key] = {"key": wing_key, "label": wing_label, "room_keys": []}
        if room_key not in rooms_map:
            rooms_map[room_key] = {
                "key": room_key,
                "label": room_label,
                "wing_key": wing_key,
                "wing_label": wing_label,
                "file_count": 0,
                "total_bytes": 0,
                "active_tasks_by_id": {},
                "planned_tasks_by_id": {},
                "merged_tasks_by_id": {},
                "hotspot_files": [],
                "files": [],
            }
            wings_map[wing_key]["room_keys"].append(room_key)

        room = rooms_map[room_key]
        room["file_count"] += 1
        room["total_bytes"] += size_bytes

        act_list = file_active_tasks.get(fp, [])
        pln_list = file_planned_tasks.get(fp, [])
        mrg_list = file_merged_tasks.get(fp, [])

        for ti in act_list:
            entry = room["active_tasks_by_id"].setdefault(
                ti["id"],
                {**{k: v for k, v in ti.items() if k != "files"}, "touched_files_in_room": []},
            )
            entry["touched_files_in_room"].append(fp)
        for ti in pln_list:
            entry = room["planned_tasks_by_id"].setdefault(
                ti["id"],
                {**{k: v for k, v in ti.items() if k != "files"}, "touched_files_in_room": []},
            )
            entry["touched_files_in_room"].append(fp)
        for ti in mrg_list:
            entry = room["merged_tasks_by_id"].setdefault(
                ti["id"],
                {**{k: v for k, v in ti.items() if k != "files"}, "touched_files_in_room": []},
            )
            entry["touched_files_in_room"].append(fp)

        # Datei-Hotspot: >= 2 aktive Tasks ODER >= 1 aktiver + >= 1 geplanter Task an derselben Datei
        combined_open = len(act_list) + len(pln_list)
        is_file_hotspot = len(act_list) >= 2 or (len(act_list) >= 1 and combined_open >= 2)
        if is_file_hotspot:
            all_keys = [
                t["task_key"] or t["title"]
                for t in [*act_list, *pln_list]
            ]
            room["hotspot_files"].append({"path": fp, "task_keys": all_keys})

        room["files"].append(
            {
                "path": fp,
                "size": size_bytes,
                "active_task_keys": [t["task_key"] or t["title"] for t in act_list],
                "planned_task_keys": [t["task_key"] or t["title"] for t in pln_list],
                "merged_task_keys": [t["task_key"] or t["title"] for t in mrg_list],
                "has_running_ai": any(t["has_running_ai"] for t in act_list),
                "is_hotspot": is_file_hotspot,
            }
        )

    hotspot_rooms_count = 0
    hotspot_files_count = 0

    def _heat_rank(heat: str) -> int:
        return {"HOTSPOT": 0, "ACTIVE_AI": 1, "ACTIVE": 2, "PLANNED": 3, "QUIET": 4}.get(heat, 5)

    wings_out: List[Dict[str, Any]] = []
    sorted_wing_keys = sorted(
        wings_map.keys(),
        key=lambda wk: (WING_ORDER.get(wk, WING_ORDER["other"]), wings_map[wk]["label"]),
    )

    for wk in sorted_wing_keys:
        w = wings_map[wk]
        rooms_out: List[Dict[str, Any]] = []
        for rk in w["room_keys"]:
            r = rooms_map[rk]
            active_tasks = list(r["active_tasks_by_id"].values())
            planned_tasks = list(r["planned_tasks_by_id"].values())
            recent_merged_tasks = list(r["merged_tasks_by_id"].values())

            has_running_ai = any(t["has_running_ai"] for t in active_tasks)
            is_room_hotspot = len(r["hotspot_files"]) > 0 or len(active_tasks) >= 2
            if is_room_hotspot:
                heat = "HOTSPOT"
                hotspot_rooms_count += 1
            elif has_running_ai:
                heat = "ACTIVE_AI"
            elif active_tasks:
                heat = "ACTIVE"
            elif planned_tasks:
                heat = "PLANNED"
            else:
                heat = "QUIET"

            hotspot_files_count += len(r["hotspot_files"])
            r["files"].sort(
                key=lambda f: (
                    not f["is_hotspot"],
                    not f["has_running_ai"],
                    len(f["active_task_keys"]) == 0,
                    len(f["planned_task_keys"]) == 0,
                    f["path"],
                )
            )
            rooms_out.append(
                {
                    "key": r["key"],
                    "label": r["label"],
                    "wing_key": r["wing_key"],
                    "wing_label": r["wing_label"],
                    "file_count": r["file_count"],
                    "total_bytes": r["total_bytes"],
                    "heat": heat,
                    "active_tasks": active_tasks,
                    "planned_tasks": planned_tasks,
                    "recent_merged_tasks": recent_merged_tasks,
                    "hotspot_files": r["hotspot_files"],
                    "files": r["files"],
                }
            )

        rooms_out.sort(key=lambda rm: (_heat_rank(rm["heat"]), -rm["file_count"], rm["label"]))
        wings_out.append(
            {
                "key": wk,
                "label": w["label"],
                "rooms_count": len(rooms_out),
                "files_count": sum(rm["file_count"] for rm in rooms_out),
                "rooms": rooms_out,
            }
        )

    return {
        "project_id": str(project.id),
        "project_name": project.name,
        "has_repo_path": bool((project.repo_path or "").strip()),
        "has_git_url": bool((project.git_url or "").strip()),
        "repo_path": project.repo_path or "",
        "cache": {
            "has_scan": has_scan,
            "scanned_at": cache.get("scanned_at"),
            "source": cache.get("source") or ("tasks_fallback" if file_sizes else "empty"),
            "base_branch": cache.get("base_branch") or "main",
            "commit_sha": cache.get("commit_sha") or "",
            "total_tracked_files": int(cache.get("total_tracked_files") or len(file_sizes)),
            "truncated": bool(cache.get("truncated")),
        },
        "scan_result": scan_result,
        "summary": {
            "wings_count": len(wings_out),
            "rooms_count": len(rooms_map),
            "total_files": len(file_sizes),
            "active_tasks_count": len(active_task_ids_seen),
            "running_ai_count": len(running_task_ids),
            "planned_tasks_count": len(planned_task_ids_seen),
            "hotspot_rooms_count": hotspot_rooms_count,
            "hotspot_files_count": hotspot_files_count,
        },
        "wings": wings_out,
    }
