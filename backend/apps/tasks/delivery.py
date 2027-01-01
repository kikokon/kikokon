"""Auslieferung eines Tasks in drei getrennten Zuständen (Phase 6.4): gemergt, auf Test bestätigt, auf Prod bestätigt.

Die Zustände kommen aus Nachweisen, nicht aus dem Task-Status: der Merge aus dem erfassten
Pull-Request, Test und Prod aus den Deployment-Nachweisen des Release (TW-119/TW-155). Ein
geschlossener Task ist deshalb kein Nachweis für Prod – und auch keiner für den Merge.
"""
from typing import Any, Dict, Optional

from .models import Task

FINISHED_STATUSES = ("CLOSED", "DONE")


def _covers_task(deployment, task_id: str) -> bool:
    """Altdaten ohne covered_task_ids (None) werten wir wie bisher als enthalten."""
    covered = deployment.covered_task_ids
    if covered is None:
        return True
    return task_id in covered


def _stage_state(task: Task, release, role: str) -> Dict[str, Any]:
    """Bester Nachweis für die Rolle (TEST/PROD), bezogen auf diesen Task (TW-409)."""
    label = "Prod" if role == "PROD" else "Test"
    if release is None:
        return {"state": "NONE", "label": f"{label}: kein Release", "detail": "Dem Task ist kein Release zugeordnet.", "at": None, "stage": ""}
    attempts = list(release.stage_deployments.filter(stage_role=role).select_related("stage").order_by("-deployed_at", "-pk"))
    if not attempts:
        detail = f"Für Release {release.version} gibt es keinen Deployment-Nachweis auf einer {label}-Stage."
        if role == "PROD" and release.status == "DEPLOYED_PROD":
            detail = f"Release {release.version} ist als „Auf Prod deployed“ markiert, aber ohne Deployment-Nachweis."
        return {"state": "NONE", "label": f"nicht auf {label}", "detail": detail, "at": None, "stage": ""}

    latest = attempts[0]
    if not task.forgejo_pr_merged:
        return {
            "state": "NONE",
            "label": f"{label}: nicht dabei (noch nicht gemergt)",
            "detail": (
                f"Release {release.version} wurde auf „{latest.stage.name}“ ausgerollt, "
                "aber dieser Task ist noch nicht gemergt."
            ),
            "at": None,
            "stage": "",
        }

    task_id = str(task.pk)
    if latest.covered_task_ids is not None and task_id not in latest.covered_task_ids:
        return {
            "state": "STALE",
            "label": f"{label}: nach dem letzten Deploy gemergt – erneut ausrollen",
            "detail": (
                f"Release {release.version} wurde zuletzt auf „{latest.stage.name}“ ausgerollt, "
                "aber dieser Task war im ausgerollten Stand noch nicht enthalten. Bitte erneut ausrollen."
            ),
            "at": latest.deployed_at,
            "stage": latest.stage.name,
        }

    covering = [a for a in attempts if _covers_task(a, task_id)]
    confirmed = next((a for a in covering if a.status == "CONFIRMED"), None)
    if confirmed is not None:
        return {
            "state": "CONFIRMED", "label": f"auf {label} bestätigt",
            "detail": f"Release {release.version} auf Stage „{confirmed.stage.name}“ ausgerollt, Image-Stand bestätigt.",
            "at": confirmed.deployed_at, "stage": confirmed.stage.name,
        }
    pending = next((a for a in covering if a.status == "PENDING"), None)
    if pending is not None:
        return {
            "state": "PENDING", "label": f"{label}: Nachweis steht aus",
            "detail": f"Deploy von Release {release.version} auf „{pending.stage.name}“ wartet auf den Digest-Nachweis.",
            "at": pending.deployed_at, "stage": pending.stage.name,
        }
    unverified = next((a for a in covering if a.deployed_image), None) or covering[0]
    return {
        "state": "UNVERIFIED", "label": f"auf {label} ausgerollt, nicht bestätigt",
        "detail": f"Release {release.version} wurde auf „{unverified.stage.name}“ ausgerollt, aber ohne Digest-Nachweis.",
        "at": unverified.deployed_at, "stage": unverified.stage.name,
    }


def delivery_state(task: Task) -> Dict[str, Any]:
    release = task.release if task.release_id else None
    if task.forgejo_pr_merged:
        number = f"PR #{task.forgejo_pr_number} " if task.forgejo_pr_number else "Der Pull-Request "
        merged = {"state": "CONFIRMED", "label": "gemergt", "detail": f"{number}ist gemergt."}
    elif task.forgejo_pr_number:
        merged = {"state": "PENDING", "label": "PR offen", "detail": f"PR #{task.forgejo_pr_number} ist noch nicht gemergt."}
    elif task.status in FINISHED_STATUSES:
        merged = {
            "state": "UNVERIFIED", "label": "geschlossen, Merge nicht erfasst",
            "detail": "Der Task ist abgeschlossen, aber KIKokon hat dazu keinen gemergten Pull-Request erfasst.",
        }
    else:
        merged = {"state": "NONE", "label": "nicht gemergt", "detail": "Es gibt noch keinen Pull-Request."}
    test = _stage_state(task, release, "TEST")
    prod = _stage_state(task, release, "PROD")
    note = ""
    if task.status in FINISHED_STATUSES and prod["state"] != "CONFIRMED":
        note = "Der Task ist abgeschlossen. Das ist kein Nachweis, dass er auf Prod läuft."
    return {
        "task_id": str(task.id),
        "release_version": release.version if release else "",
        "merged": merged,
        "test": test,
        "prod": prod,
        "note": note,
    }
