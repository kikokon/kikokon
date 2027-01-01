import uuid
from django.db import models


class CiFailureReport(models.Model):
    """Von der CI gemeldeter Fehler eines Jobs, gültig nur für genau diesen Commit. Reine Anzeige, löst nichts aus."""

    repository = models.CharField(max_length=200, verbose_name="Repository (Besitzer/Name)")
    commit_sha = models.CharField(max_length=64, verbose_name="Git Commit SHA")
    job = models.CharField(max_length=200, verbose_name="Job")
    pr_number = models.PositiveIntegerField(null=True, blank=True, verbose_name="Pull-Request")
    run_url = models.CharField(max_length=500, blank=True, default="", verbose_name="Link zum CI-Lauf")
    excerpt = models.JSONField(default=dict, verbose_name="Auszug (maskiert)")
    reported_at = models.DateTimeField(auto_now=True, db_index=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['repository', 'commit_sha', 'job'], name='unique_ci_failure_report'),
        ]
        verbose_name = "Gemeldeter CI-Fehler"
        verbose_name_plural = "Gemeldete CI-Fehler"

    def __str__(self):
        return f"{self.job} ({self.repository}@{self.commit_sha[:7]})"


class BuildRun(models.Model):
    STATUS_CHOICES = [
        ('PENDING', 'Ausstehend'),
        ('IN_PROGRESS', 'Wird ausgeführt'),
        ('SUCCESS', 'Erfolgreich'),
        ('FAILURE', 'Fehlgeschlagen'),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    application = models.ForeignKey(
        'projects.Application', null=True, blank=True, on_delete=models.SET_NULL, related_name='build_runs',
    )
    project = models.ForeignKey(
        'projects.Project', null=True, blank=True, on_delete=models.SET_NULL, related_name='build_runs',
    )
    commit_sha = models.CharField(max_length=40, db_index=True, verbose_name="Git Commit SHA")
    commit_message = models.TextField(blank=True, default="", verbose_name="Commit Nachricht")
    branch = models.CharField(max_length=100, default='main', verbose_name="Git Branch")
    workflow_name = models.CharField(max_length=100, default='CI/CD Pipeline')
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='PENDING', db_index=True)
    deployed_to_pi = models.BooleanField(default=False, verbose_name="Auf Pi ausgerollt")
    image_tag = models.CharField(max_length=255, blank=True, default="", verbose_name="Container Image Tag")
    failed_job = models.CharField(
        max_length=255, blank=True, default="", db_default="", verbose_name="Fehlgeschlagener Job",
    )
    run_url = models.CharField(
        max_length=500, blank=True, default="", db_default="", verbose_name="Link zum CI-Lauf",
    )
    duration_seconds = models.IntegerField(default=0, verbose_name="Dauer (Sekunden)")
    tasks = models.ManyToManyField('tasks.Task', related_name='build_runs', blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']
        constraints = [
            models.UniqueConstraint(
                fields=['application', 'branch', 'commit_sha'],
                name='unique_application_build', condition=models.Q(application__isnull=False),
            ),
            models.UniqueConstraint(
                fields=['project', 'branch', 'commit_sha'],
                name='unique_project_build', condition=models.Q(project__isnull=False),
            ),
            models.CheckConstraint(
                condition=models.Q(application__isnull=True) | models.Q(project__isnull=True),
                name='build_single_target',
            ),
        ]
        verbose_name = "Build Run"
        verbose_name_plural = "Build Runs"

    def __str__(self):
        return f"[{self.status}] {self.workflow_name} ({self.commit_sha[:7]} auf {self.branch})"
