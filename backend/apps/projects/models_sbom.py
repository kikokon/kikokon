import uuid

from django.db import models
from django.db.models import Q


class SbomSnapshot(models.Model):
    """TW-470: Letzter SBOM-Stand (Komponentenliste + optional Originaldatei) je Projekt oder Anwendung."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.OneToOneField(
        "projects.Project", null=True, blank=True, on_delete=models.CASCADE, related_name="sbom_snapshot",
    )
    application = models.OneToOneField(
        "projects.Application", null=True, blank=True, on_delete=models.CASCADE, related_name="sbom_snapshot",
    )
    commit_sha = models.CharField(max_length=64, blank=True, default="")
    scanner = models.CharField(max_length=40, blank=True, default="")
    sbom_format = models.CharField(max_length=40, blank=True, default="")
    # Normalisierte Komponenten: name, version, type, license, purl, license_issue, vulnerabilities[{id, severity}]
    components = models.JSONField(default=list, blank=True)
    # Hochgeladene Originaldatei (CycloneDX-JSON); leer, wenn nur die Liste gemeldet wurde
    document = models.TextField(blank=True, default="")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "SBOM-Stand"
        verbose_name_plural = "SBOM-Stände"
        constraints = [
            models.CheckConstraint(
                condition=(
                    (Q(project__isnull=False) & Q(application__isnull=True))
                    | (Q(project__isnull=True) & Q(application__isnull=False))
                ),
                name="sbom_snapshot_exactly_one_owner",
            ),
        ]

    def __str__(self) -> str:
        owner = self.project or self.application
        return f"SBOM {owner} ({len(self.components or [])} Komponenten)"
