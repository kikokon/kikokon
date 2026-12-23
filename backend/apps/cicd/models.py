import uuid
from django.db import models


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
