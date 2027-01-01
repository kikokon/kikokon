import uuid

from django.db import models
from django.utils import timezone


class PreviewWorker(models.Model):
    """Ziel einer laufenden Vorschau, auch für den Stopp nach dem Merge."""

    slug = models.CharField(max_length=128, primary_key=True)
    worker = models.ForeignKey("ai_assistant.Worker", on_delete=models.CASCADE)
    repo_path = models.CharField(max_length=500)


class PreviewSlot(models.Model):
    """Persistenter Worker-Auftrag für die statische Vorschau eines Forgejo-PRs."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    task = models.ForeignKey("tasks.Task", null=True, on_delete=models.SET_NULL)
    repo = models.CharField(max_length=400)
    repo_path = models.CharField(max_length=500)
    pr_number = models.PositiveIntegerField()
    commit_sha = models.CharField(max_length=64, blank=True)
    status = models.CharField(max_length=12, default="queued")
    message = models.CharField(max_length=500, blank=True)
    cleanup_requested = models.BooleanField(default=False)
    next_check_at = models.DateTimeField(default=timezone.now, db_index=True)

    @property
    def slug(self):
        return f"pr-{self.pk.hex}"

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["repo", "pr_number"], name="preview_slot_repo_pr"),
        ]


class PreviewShare(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    application = models.ForeignKey("projects.Application", null=True, on_delete=models.CASCADE)
    stage = models.ForeignKey("projects.ProjectStage", null=True, on_delete=models.SET_NULL)
    pr_slot = models.ForeignKey(PreviewSlot, null=True, on_delete=models.SET_NULL)
    apex_preview = models.ForeignKey("projects.ApexPreview", null=True, on_delete=models.SET_NULL)
    apex_commit_sha = models.CharField(max_length=40, blank=True)
    pr_task = models.ForeignKey("tasks.Task", null=True, on_delete=models.SET_NULL)
    pr_number = models.PositiveIntegerField(null=True)
    customer_label = models.CharField(max_length=150)
    token_hash = models.CharField(max_length=64, unique=True, editable=False)
    expires_at = models.DateTimeField()
    revoked_at = models.DateTimeField(null=True)
    created_at = models.DateTimeField(auto_now_add=True)
    feedback_window_started_at = models.DateTimeField(null=True)
    feedback_window_count = models.PositiveSmallIntegerField(default=0)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(stage__isnull=True) | models.Q(pr_number__isnull=True),
                name="preview_share_single_target",
            ),
            models.CheckConstraint(
                condition=models.Q(pr_slot__isnull=True) | models.Q(pr_number__isnull=False),
                name="preview_share_slot_has_pr",
            ),
            models.CheckConstraint(
                condition=models.Q(apex_preview__isnull=True) | (
                    models.Q(stage__isnull=True, pr_slot__isnull=True, pr_number__isnull=False)
                    & ~models.Q(apex_commit_sha="")
                ),
                name="preview_share_apex_target",
            ),
            models.CheckConstraint(
                condition=models.Q(application__isnull=False) | ~models.Q(apex_commit_sha=""),
                name="preview_share_application_or_apex",
            ),
        ]
        ordering = ["-created_at"]

    @property
    def scope(self):
        if self.stage_id:
            return f"stage-{self.stage_id.hex}"
        if self.pr_slot_id:
            return f"pr-{self.pr_slot_id.hex}"
        if self.apex_preview_id:
            return f"twpr-{self.apex_preview_id.hex}-{self.apex_commit_sha.lower()}"
        return ""


class PreviewFeedback(models.Model):
    class Kind(models.TextChoices):
        NOTE = "note", "Rückmeldung"
        RECOMMENDATION = "recommendation", "Passt so"

    class Status(models.TextChoices):
        PENDING = "pending", "Offen"
        ASSIGNED = "assigned", "Zugeordnet"
        AMBIGUOUS = "ambiguous", "Mehrdeutig"
        TASK_CREATED = "task_created", "Task angelegt"
        DISMISSED = "dismissed", "Verworfen"

    class AiSuggestionStatus(models.TextChoices):
        NONE = "", "Kein Vorschlag"
        RUNNING = "running", "KI-Vorschlag läuft"
        DONE = "done", "KI-Vorschlag bereit"
        FAILED = "failed", "KI-Vorschlag fehlgeschlagen"

    share = models.ForeignKey(PreviewShare, on_delete=models.CASCADE, related_name="feedback")
    message = models.TextField()
    kind = models.CharField(max_length=14, choices=Kind.choices, default=Kind.NOTE)
    context = models.JSONField(default=dict, blank=True)
    screenshot = models.BinaryField(null=True)
    status = models.CharField(
        max_length=12, choices=Status.choices, default=Status.PENDING, db_default=Status.PENDING, db_index=True,
    )
    assigned_task = models.ForeignKey(
        "tasks.Task", null=True, blank=True, on_delete=models.SET_NULL, related_name="preview_feedback",
    )
    assigned_tasks = models.ManyToManyField(
        "tasks.Task", blank=True, related_name="multi_preview_feedback",
    )
    assigned_comment = models.ForeignKey(
        "collaboration.Comment", null=True, blank=True, on_delete=models.SET_NULL, related_name="preview_feedback",
    )
    assigned_attachment = models.ForeignKey(
        "tasks.TaskAttachment", null=True, blank=True, on_delete=models.SET_NULL, related_name="preview_feedback",
    )
    ai_suggested_task = models.ForeignKey(
        "tasks.Task", null=True, blank=True, on_delete=models.SET_NULL, related_name="suggested_preview_feedback",
    )
    ai_suggestion_reason = models.TextField(blank=True, default="", db_default="")
    ai_suggestion_status = models.CharField(
        max_length=12,
        choices=AiSuggestionStatus.choices,
        default=AiSuggestionStatus.NONE,
        db_default=AiSuggestionStatus.NONE,
    )
    ai_run = models.ForeignKey(
        "ai_assistant.AgentExecutionRun", null=True, blank=True, on_delete=models.SET_NULL, related_name="preview_feedback",
    )
    needs_po_triage = models.BooleanField(default=False, db_default=False)
    resolved_by = models.CharField(max_length=150, blank=True, default="", db_default="")
    resolved_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
