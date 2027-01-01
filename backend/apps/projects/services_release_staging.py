import re
from urllib.parse import urlsplit

from django.db.models import Q
from django.utils.dateparse import parse_datetime

from apps.tasks.services_forgejo import COMMIT_SHA, ForgejoSyncError, commit_includes, get_pr


def _merges_on_main(release):
    """Liest alle Merges des Releases auf main sowie die zeitlich jüngsten, auch wenn der Webhook noch aussteht."""
    tasks = release.tasks.filter(
        Q(forgejo_pr_merged=True) | Q(forgejo_pr_number__isnull=False) | ~Q(forgejo_pr_url="")
    ).select_related("project", "application")
    merged = []
    latest = []
    latest_at = None
    for task in tasks:
        number = task.forgejo_pr_number
        if not number:
            # Ältere Webhooks haben nur die PR-URL am Task gespeichert.
            match = re.search(r"/pulls/([1-9][0-9]*)/?$", urlsplit(task.forgejo_pr_url).path)
            if not match:
                raise ForgejoSyncError(f"PR-Nummer für {task.task_key} fehlt.")
            number = int(match[1])
        pr = get_pr(task, number=number)
        if not task.forgejo_pr_merged and (not pr["merged"] or pr["base_ref"] != "main"):
            continue
        commit, merged_at = pr["merge_commit_sha"], pr["merged_at"]
        commit = commit.lower() if isinstance(commit, str) else ""
        merged_at = parse_datetime(merged_at) if isinstance(merged_at, str) else None
        if (
            not pr["merged"] or pr["base_ref"] != "main" or not COMMIT_SHA.fullmatch(commit)
            or merged_at is None or merged_at.utcoffset() is None
        ):
            raise ForgejoSyncError(f"Merge-Commit für {task.task_key} konnte nicht ermittelt werden.")
        merged.append((task, commit))
        if latest_at is None or merged_at > latest_at:
            latest, latest_at = [(task, commit)], merged_at
        elif merged_at == latest_at:
            # Forgejo meldet die Zeit sekundengenau. Mehrere Merges können gleichzeitig erscheinen.
            latest.append((task, commit))
    return merged, latest


def _latest_merges(release):
    """Liest die letzten Merges auf main, auch wenn der Webhook noch aussteht."""
    return _merges_on_main(release)[1]


def staging_build_check(release, revisions):
    """Prüft die laufenden :staging-Images und liefert (feedback, covered_task_ids)."""
    try:
        all_merged, merges = _merges_on_main(release)
        if not merges:
            return None, []
        revisions = revisions if isinstance(revisions, dict) else {}
        commits = [
            revision.lower() if isinstance(revision, str) else ""
            for revision in (revisions.get("backend"), revisions.get("frontend"))
        ]
        for image_commit in dict.fromkeys(commits):
            if not COMMIT_SHA.fullmatch(image_commit):
                continue
            for task, merge_commit in merges:
                if not commit_includes(task, image_commit, merge_commit):
                    return (
                        "WAITING_FOR_BUILD",
                        (
                            f"Build für Commit {merge_commit[:12]} noch nicht fertig. "
                            f"Auf :staging läuft noch Image-Commit {image_commit[:12]}. "
                            "Testdeploy nach dem Build erneut ausführen."
                        ),
                    ), []
        if not all(COMMIT_SHA.fullmatch(commit) for commit in commits):
            return (
                "FAILED",
                "Der Commit der laufenden :staging-Images konnte nicht vollständig ermittelt werden.",
            ), []
    except ForgejoSyncError as exc:
        return ("FAILED", f"Der Merge- oder Image-Commit konnte nicht geprüft werden. {exc}"), []
    except ValueError:
        return ("FAILED", "Der Merge- oder Image-Commit konnte nicht geprüft werden."), []
    return None, sorted(str(task.pk) for task, _ in all_merged)


def staging_build_status(release, revisions):
    """Liefert eine Rückmeldung, wenn die laufenden Images den Release-Stand nicht belegen."""
    return staging_build_check(release, revisions)[0]
