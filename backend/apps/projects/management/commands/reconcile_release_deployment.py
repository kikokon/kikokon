from django.core.management.base import BaseCommand, CommandError

from apps.cicd.services import DeployConfigurationError
from apps.projects.models import ReleaseStageDeployment
from apps.projects.services_release_deploy import reconcile_release_deployment


class Command(BaseCommand):
    help = "Ruft den Digest-Nachweis für einen gespeicherten Release-Deploy-Versuch ab."

    def add_arguments(self, parser):
        parser.add_argument("deployment_id", type=int)

    def handle(self, *args, **options):
        deployment_id = options["deployment_id"]
        if not 1 <= deployment_id <= 2**63 - 1:
            raise CommandError("Ungültige Deployment-ID.")
        try:
            deployment = ReleaseStageDeployment.objects.select_related("stage", "release").get(pk=deployment_id)
            status = reconcile_release_deployment(deployment)
        except ReleaseStageDeployment.DoesNotExist as exc:
            raise CommandError(f"Deploy-Versuch {deployment_id} wurde nicht gefunden.") from exc
        except DeployConfigurationError as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(f"{deployment_id}: {status}")
