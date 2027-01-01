from django.core.management.base import BaseCommand

from apps.tasks.models import Task


class Command(BaseCommand):
    help = "Listet offene Umsetzungen mit dem Titelpräfix „Prüfung:“ zur manuellen Sichtung."

    def add_arguments(self, parser):
        parser.add_argument("--recipient", default="Product Owner", help="Empfänger der Liste")

    def handle(self, *args, **options):
        suspects = (
            Task.objects.filter(task_kind="UMSETZUNG", title__istartswith="Prüfung:")
            .exclude(status__in=("DONE", "CLOSED", "WONT_DO"))
            .select_related("project", "application")
            .order_by("task_number")
        )
        self.stdout.write(f"Verdachtsfälle zur Sichtung durch {options['recipient']}")
        self.stdout.write("Task\tProjekt\tAnwendung\tStatus\tTitel")
        for task in suspects:
            project = task.project.name if task.project else ""
            application = task.application.name if task.application else ""
            title = " ".join(task.title.split())
            self.stdout.write(f"{task.task_key or task.id}\t{project}\t{application}\t{task.status}\t{title}")
