import uuid
from django.db import models


class DataProcessingRecord(models.Model):
    """
    DSGVO / GDPR Verarbeitungsverzeichnis (Art. 30 DSGVO).
    Erfasst automatisch und manuell alle verarbeiteten Datenkategorien,
    Herkunft, Empfänger, verarbeitende Systeme und Löschfristen.
    """
    LEGAL_BASIS_CHOICES = [
        ('CONSENT', 'Einwilligung (Art. 6 Abs. 1 lit. a DSGVO)'),
        ('CONTRACT', 'Vertragserfüllung (Art. 6 Abs. 1 lit. b DSGVO)'),
        ('LEGAL_OBLIGATION', 'Rechtliche Verpflichtung (Art. 6 Abs. 1 lit. c DSGVO)'),
        ('LEGITIMATE_INTEREST', 'Berechtigtes Interesse (Art. 6 Abs. 1 lit. f DSGVO)'),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey(
        'projects.Project',
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name='compliance_records',
        verbose_name="Zugehöriges Projekt"
    )
    activity_name = models.CharField(max_length=255, verbose_name="Verarbeitungstätigkeit / Zweck")
    description = models.TextField(blank=True, default="", verbose_name="Beschreibung des Vorgangs")
    data_categories = models.JSONField(
        default=list,
        blank=True,
        verbose_name="Kategorien personenbezogener Daten",
        help_text="z. B. ['E-Mail', 'Benutzername', 'IP-Adresse', 'Sensordaten']"
    )
    affected_groups = models.CharField(
        max_length=255,
        default="Mitarbeiter, Systemnutzer",
        verbose_name="Kategorien betroffener Personen"
    )
    data_origin = models.CharField(
        max_length=255,
        default="Direkterhebung beim Nutzer",
        verbose_name="Datenherkunft / Quelle"
    )
    recipients = models.JSONField(
        default=list,
        blank=True,
        verbose_name="Empfänger / Dritte",
        help_text="z. B. ['Interne Entwicklung', 'Lokales LLM (Ollama)', 'GitHub']"
    )
    processing_systems = models.JSONField(
        default=list,
        blank=True,
        verbose_name="Verarbeitende Systeme / Stages",
        help_text="z. B. ['PostgreSQL', 'Portainer Worker', 'Home Assistant']"
    )
    retention_period = models.CharField(
        max_length=150,
        default="Bis zur Zweckfortfall oder Projektarchivierung",
        verbose_name="Löschfristen & Aufbewahrung"
    )
    legal_basis = models.CharField(
        max_length=30,
        choices=LEGAL_BASIS_CHOICES,
        default='LEGITIMATE_INTEREST',
        verbose_name="Rechtsgrundlage"
    )
    is_third_country_transfer = models.BooleanField(
        default=False,
        verbose_name="Drittlandübermittlung (außerhalb EU)"
    )
    technical_measures = models.TextField(
        blank=True,
        default="TLS-Verschlüsselung, Rollenberechtigungen, Pseudonymisierung im Audit-Trail",
        verbose_name="Technische & organisatorische Maßnahmen (TOMs)"
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['activity_name']
        verbose_name = "Verarbeitungsverzeichnis-Eintrag"
        verbose_name_plural = "Verarbeitungsverzeichnis (DSGVO)"

    def __str__(self):
        return f"{self.activity_name} ({self.project.name if self.project else 'Global'})"


class SecurityAlert(models.Model):
    """
    Automatisches Vulnerability-Management (CVEs).
    Wird z. B. durch GitHub Dependabot-Webhooks oder manuelle Audits befüllt.
    """
    SEVERITY_CHOICES = [
        ('LOW', 'Niedrig'),
        ('MEDIUM', 'Mittel'),
        ('HIGH', 'Hoch'),
        ('CRITICAL', 'Kritisch'),
    ]

    STATUS_CHOICES = [
        ('OPEN', 'Offen'),
        ('IN_PROGRESS', 'In Behebung (KI / Entwickler)'),
        ('RESOLVED', 'Behoben'),
        ('DISMISSED', 'Ignoriert / Fehlalarm'),
    ]

    SOURCE_CHOICES = [
        ('MANUAL', 'Manuell / Webhook'),
        ('CI_AUDIT', 'CI-Audit (npm & pip-audit)'),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey(
        'projects.Project',
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name='security_alerts',
        verbose_name="Projekt"
    )
    cve_id = models.CharField(max_length=50, blank=True, default="", verbose_name="CVE Kennung", help_text="z. B. CVE-2026-2144")
    package_name = models.CharField(max_length=150, verbose_name="Betroffenes Paket")
    vulnerable_version = models.CharField(max_length=100, blank=True, default="", verbose_name="Verwundbare Version")
    patched_version = models.CharField(max_length=100, blank=True, default="", verbose_name="Gepatchte Version")
    severity = models.CharField(max_length=20, choices=SEVERITY_CHOICES, default='HIGH', db_index=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='OPEN', db_index=True)
    # TW-504: Nur vom CI-Audit gemeldete Einträge werden bei späteren Läufen automatisch aufgelöst.
    source = models.CharField(
        max_length=20, choices=SOURCE_CHOICES, default='MANUAL', db_index=True, verbose_name="Quelle"
    )
    summary = models.TextField(verbose_name="Schwachstellen-Beschreibung")
    created_task = models.ForeignKey(
        'tasks.Task',
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='security_alerts',
        verbose_name="Automatisch erstellter Task"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-severity', '-created_at']
        verbose_name = "Sicherheitswarnung / CVE"
        verbose_name_plural = "Sicherheitswarnungen (CVEs)"

    def __str__(self):
        return f"[{self.severity}] {self.package_name} ({self.cve_id or 'Advisory'})"


class CheckCatalog(models.Model):
    """
    Importierter Governance-, Sicherheits- oder Digitalisierungs-Prüfkatalog (TW-429).
    Wird aus einer lokalen Datei (Markdown/YAML/JSON) oder per Repo-URL (Forgejo) geladen.
    """

    SOURCE_TYPE_CHOICES = [
        ("FILE", "Datei-Import"),
        ("REPO", "Repository-URL"),
        ("MANUAL", "Manuell"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    slug = models.SlugField(max_length=120, unique=True, verbose_name="Kennung (Slug)")
    name = models.CharField(max_length=200, verbose_name="Name")
    version = models.CharField(max_length=64, blank=True, default="", verbose_name="Version")
    description = models.TextField(blank=True, default="", verbose_name="Beschreibung")
    source_type = models.CharField(
        max_length=16,
        choices=SOURCE_TYPE_CHOICES,
        default="FILE",
        db_index=True,
        verbose_name="Quelle",
    )
    source_url = models.CharField(max_length=500, blank=True, default="", verbose_name="Quell-Repository (Git-URL)")
    source_path = models.CharField(max_length=500, blank=True, default="", verbose_name="Quellpfad / Dateiname")
    source_ref = models.CharField(max_length=120, blank=True, default="", verbose_name="Git-Ref / Commit")
    markdown_content = models.TextField(blank=True, default="", verbose_name="Originalinhalt")
    sections = models.JSONField(default=list, blank=True, verbose_name="Kapitel & Prüfpunkte")
    mandatory_rules = models.JSONField(default=list, blank=True, verbose_name="Verpflichtende MUSS-Regeln")
    is_active = models.BooleanField(default=True, db_index=True, verbose_name="Aktiv")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name"]
        verbose_name = "Prüfkatalog"
        verbose_name_plural = "Prüfkataloge"

    def __str__(self):
        ver = f" v{self.version}" if self.version else ""
        return f"{self.name}{ver} ({self.slug})"
