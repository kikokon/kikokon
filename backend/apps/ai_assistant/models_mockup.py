import uuid

from django.db import models


class DesignMockup(models.Model):
    """Entwurfsbild (HTML aus Design-Guide-Tokens + gerendertes PNG) für das Profil IMAGES (TW-313 / D1)."""

    class TargetKind(models.TextChoices):
        EPAPER = "epaper", "E-Paper (Graustufen)"
        DISPLAY = "display", "Geräte-Display (ESP32 / TFT)"
        NATIVE_APP = "native_app", "Native App (ohne Web)"
        PDF = "pdf", "PDF-Dokument"
        EMAIL = "email", "E-Mail-Vorlage"

    class RenderStatus(models.TextChoices):
        DRAFT = "draft", "Entwurf"
        GENERATING = "generating", "Wird erzeugt"
        READY = "ready", "Gerendert"
        FAILED = "failed", "Fehler"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    task = models.ForeignKey(
        "tasks.Task",
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="design_mockups",
    )
    application = models.ForeignKey(
        "projects.Application",
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="design_mockups",
    )
    design_guide = models.ForeignKey(
        "projects.DesignGuide",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="design_mockups",
    )
    title = models.CharField(max_length=200)
    target_kind = models.CharField(
        max_length=20,
        choices=TargetKind.choices,
        default=TargetKind.DISPLAY,
        db_default=TargetKind.DISPLAY,
    )
    width = models.PositiveIntegerField(default=800)
    height = models.PositiveIntegerField(default=480)
    grayscale = models.BooleanField(default=False, db_default=False)
    tokens_version = models.CharField(max_length=64, blank=True, default="")
    html_source = models.TextField(blank=True, default="")
    png_bytes = models.BinaryField(null=True, blank=True)
    render_status = models.CharField(
        max_length=16,
        choices=RenderStatus.choices,
        default=RenderStatus.DRAFT,
        db_default=RenderStatus.DRAFT,
        db_index=True,
    )
    render_error = models.TextField(blank=True, default="")
    ai_run = models.ForeignKey(
        "ai_assistant.AgentExecutionRun",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="design_mockups",
    )
    round = models.PositiveSmallIntegerField(default=1, db_default=1)
    created_by = models.CharField(max_length=150, blank=True, default="")
    rendered_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-updated_at", "-created_at"]
        verbose_name = "Entwurfsbild"
        verbose_name_plural = "Entwurfsbilder"

    def __str__(self) -> str:
        return f"{self.title} ({self.width}x{self.height})"


class DesignMockupPin(models.Model):
    """Positionsgenauer Feedback-Pin am Entwurfsbild in der KIKokon-Galerie."""

    class Kind(models.TextChoices):
        NOTE = "note", "Rückmeldung"
        APPROVAL = "approval", "Passt so"

    class Status(models.TextChoices):
        OPEN = "open", "Offen"
        RESOLVED = "resolved", "Erledigt"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    mockup = models.ForeignKey(DesignMockup, on_delete=models.CASCADE, related_name="pins")
    pin_number = models.PositiveSmallIntegerField(default=1)
    x_pct = models.FloatField()
    y_pct = models.FloatField()
    message = models.TextField()
    kind = models.CharField(
        max_length=16,
        choices=Kind.choices,
        default=Kind.NOTE,
        db_default=Kind.NOTE,
    )
    status = models.CharField(
        max_length=16,
        choices=Status.choices,
        default=Status.OPEN,
        db_default=Status.OPEN,
        db_index=True,
    )
    author_name = models.CharField(max_length=150, default="PO")
    comment = models.ForeignKey(
        "collaboration.Comment",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="mockup_pins",
    )
    resolved_by = models.CharField(max_length=150, blank=True, default="")
    resolved_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["pin_number", "created_at"]
        verbose_name = "Entwurfsbild-Pin"
        verbose_name_plural = "Entwurfsbild-Pins"
