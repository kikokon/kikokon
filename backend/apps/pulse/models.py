import uuid
from django.db import models


class TeamPulseFeedback(models.Model):
    ROLE_CHOICES = [
        ('DEVELOPER', 'Developer / Automator'),
        ('ARCHITECT', 'System Architect'),
        ('OPERATOR', 'DevOps / Pi Operator'),
        ('PRODUCT_OWNER', 'Product Owner / Lead'),
    ]

    CATEGORY_CHOICES = [
        ('AI_PROMPT_DRIFT', 'KI-Halluzination / Prompt Drift'),
        ('YAML_SYNTAX', 'YAML / Config Reibung'),
        ('HARDWARE_FLAKY', 'Hardware / Flash / USB'),
        ('DOCKER_ARM64', 'Docker ARM64 / Portainer'),
        ('DOCUMENTATION', 'Dokumentation & Wissenslücken'),
    ]

    SENTIMENT_CHOICES = [
        ('POSITIVE', 'Positiv'),
        ('NEUTRAL', 'Neutral'),
        ('CRITICAL', 'Kritisch'),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    submitter_role = models.CharField(max_length=30, choices=ROLE_CHOICES, default='DEVELOPER')
    friction_score = models.IntegerField(
        default=2,
        help_text="Reibungsgrad von 1 (reibungslos) bis 5 (starke Reibung)"
    )
    category = models.CharField(max_length=40, choices=CATEGORY_CHOICES, default='AI_PROMPT_DRIFT')
    feedback_notes = models.TextField(verbose_name="Erfahrungsbericht / Reibungspunkt")
    ai_sentiment = models.CharField(max_length=20, choices=SENTIMENT_CHOICES, default='NEUTRAL')
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ['-created_at']
        verbose_name = "Team Pulse Feedback"
        verbose_name_plural = "Team Pulse Feedbacks"

    def __str__(self):
        return f"[{self.get_submitter_role_display()}] Reibung {self.friction_score}/5 - {self.category}"
