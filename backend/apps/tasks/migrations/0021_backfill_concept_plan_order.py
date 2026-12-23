"""Einmalige Nachpflege: Tasks aus bereits übernommenen Konzept-Plänen bekommen Konzept-Tag, Plan-Schlüssel und Schritt.

Idempotent, legt nichts an und löscht nichts; Rückwärts ist ein No-op.
"""

from django.db import migrations


def _order(draft):
    threads = draft.get("threads") or []
    tasks_of = {t.get("key"): [x.get("key") for x in t.get("tasks") or []] for t in threads}
    thread_of = {x.get("key"): t.get("key") for t in threads for x in t.get("tasks") or []}
    thread_deps = {t.get("key"): t.get("depends_on") or [] for t in threads}
    task_deps = {x.get("key"): x.get("depends_on") or [] for t in threads for x in t.get("tasks") or []}
    order, visiting = {}, set()

    def visit(key):
        if key in order or key in visiting or key not in thread_of:
            return
        visiting.add(key)
        for dep_thread in thread_deps.get(thread_of[key], []):
            for dep in tasks_of.get(dep_thread, []):
                visit(dep)
        for dep in task_deps.get(key, []):
            visit(dep)
        visiting.discard(key)
        order[key] = len(order) + 1

    for t in threads:
        for x in t.get("tasks") or []:
            visit(x.get("key"))
    return order


def backfill(apps, schema_editor):
    ProjectThread = apps.get_model("projects", "ProjectThread")
    Task = apps.get_model("tasks", "Task")
    for concept in ProjectThread.objects.exclude(plan_draft={}).exclude(plan_draft__isnull=True):
        pd = concept.plan_draft or {}
        draft = pd.get("draft") or {}
        created = pd.get("created_thread_ids") or []
        if not pd.get("applied") or not created or not draft.get("threads"):
            continue
        tag = f"konzept-th{concept.thread_number}" if concept.thread_number else "aus-konzept"
        steps = _order(draft)
        for plan_thread, thread_id in zip(draft["threads"], created):
            th = ProjectThread.objects.filter(id=thread_id).first()
            if th is None:
                continue
            if tag not in (th.tags or []):
                th.tags = list(th.tags or []) + [tag]
                th.save(update_fields=["tags"])
            open_tasks = list(Task.objects.filter(thread_id=thread_id).order_by("position", "created_at"))
            for plan_task in plan_thread.get("tasks") or []:
                match = next((t for t in open_tasks if t.title == plan_task.get("title")), None)
                if match is None:
                    continue
                open_tasks.remove(match)
                match.plan_key = match.plan_key or str(plan_task.get("key") or "")[:30]
                match.plan_step = match.plan_step or steps.get(plan_task.get("key"))
                if tag not in (match.tags or []):
                    match.tags = list(match.tags or []) + [tag]
                match.save(update_fields=["plan_key", "plan_step", "tags"])


class Migration(migrations.Migration):

    dependencies = [
        ("tasks", "0020_task_plan_order"),
        ("projects", "0023_adopt_projects_as_applications"),
    ]

    operations = [migrations.RunPython(backfill, migrations.RunPython.noop)]
