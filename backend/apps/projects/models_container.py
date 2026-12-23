"""TW-205: Container-Stages – Anwendungen per Image-Digest unter Docker oder Rootless Podman ausrollen.

`ContainerStageConfig` hält je Stage Host, Laufzeit, Port, Health-URL, Umgebung und (nur verschlüsselt)
Secrets. `ContainerJob` protokolliert jeden Lauf mit getrennten Schritten (DB-Vorprüfung, Flyway,
Containerstart, Health-Check, Smoke-Test ohne und mit Anmeldung) – immer im Hintergrund, nie im HTTP-Request.
Zugangsdaten stehen nie im Klartext in diesen Tabellen.
"""
import uuid

from django.db import models


class ContainerStageConfig(models.Model):
    RUNTIME_CHOICES = [("docker", "Docker"), ("podman", "Podman (rootless)")]

    stage = models.OneToOneField("projects.ProjectStage", related_name="container_config", on_delete=models.CASCADE)
    runtime = models.CharField(max_length=10, choices=RUNTIME_CHOICES, default="docker")
    # SSH-Verbindungsweg: Host muss in DEPLOY_ALLOWED_HOSTS stehen, Hostschlüssel wird fest geprüft.
    ssh_host = models.CharField(max_length=255, blank=True, default="")
    ssh_port = models.PositiveIntegerField(default=22)
    ssh_user = models.CharField(max_length=64, blank=True, default="")
    ssh_host_key = models.TextField(blank=True, default="", help_text="known_hosts-Zeile(n) des Ziels, z. B. aus ssh-keyscan")
    ssh_credentials_target = models.JSONField(default=list, blank=True, editable=False)
    ssh_private_key_enc = models.TextField(blank=True, default="", editable=False)
    # Image: <Registry>/<image_repository>:<commit>, ausgerollt wird immer @sha256:…
    # TW-269: Registry-Basis je Stage (leer = global REGISTRY_BASE_URL), z. B. ein OCIR-Mirror; Host per Allowlist
    registry_base_url = models.CharField(max_length=255, blank=True, default="", help_text="leer = REGISTRY_BASE_URL, z. B. https://fra.ocir.io")
    registry_username = models.CharField(max_length=255, blank=True, default="")
    registry_token_target = models.CharField(max_length=255, blank=True, default="", editable=False)
    registry_token_enc = models.TextField(blank=True, default="", editable=False)
    image_repository = models.CharField(max_length=255, blank=True, default="", help_text="z. B. org/beispiel-app")
    platform = models.CharField(max_length=40, blank=True, default="linux/amd64")
    container_name = models.CharField(max_length=64, blank=True, default="")
    network = models.CharField(max_length=64, blank=True, default="", help_text="Internes Testnetz, z. B. tw-test")
    host_port = models.PositiveIntegerField(default=8080)
    # TW-269: Port nur auf 127.0.0.1 veröffentlichen (Reverse-Proxy wie Caddy davor)
    publish_localhost_only = models.BooleanField(default=False)
    container_port = models.PositiveIntegerField(default=8080)
    health_path = models.CharField(max_length=255, blank=True, default="/api/health")
    db_health_path = models.CharField(max_length=255, blank=True, default="/api/health/db")
    env_vars = models.JSONField(blank=True, default=dict)
    secret_env_enc = models.TextField(blank=True, default="", editable=False)
    secret_env_keys = models.JSONField(blank=True, default=list)
    # Datenbank (nur über die Stage-Konfiguration): lokale Oracle Free oder ATP per Wallet
    db_jdbc_url = models.CharField(max_length=500, blank=True, default="")
    db_user = models.CharField(max_length=128, blank=True, default="")
    db_password_enc = models.TextField(blank=True, default="", editable=False)
    db_wallet_enc = models.TextField(blank=True, default="", editable=False)
    db_wallet_filename = models.CharField(max_length=255, blank=True, default="")
    migrate_command = models.CharField(max_length=500, blank=True, default="", help_text="Flyway-Aufruf im Image (leer = übersprungen)")
    # TW-207: Flyway mit eigenem Migrationsbenutzer; Sollwerte für die verbindliche DB-Vorprüfung
    db_migration_user = models.CharField(max_length=128, blank=True, default="", help_text="Flyway-Benutzer (≠ Laufzeitbenutzer)")
    db_migration_password_enc = models.TextField(blank=True, default="", editable=False)
    db_expected_service = models.CharField(max_length=128, blank=True, default="", help_text="Sollwert Service/PDB, z. B. FREEPDB1")
    db_schema = models.CharField(max_length=128, blank=True, default="", help_text="Sollwert Ziel-Schema der Migration")
    db_required_privileges = models.JSONField(blank=True, default=list, help_text="leer = Standardrechte für Flyway")
    db_tool_image = models.CharField(max_length=400, blank=True, default="", help_text="SQLcl-Image für Vorprüfung/Versionsabfrage")
    db_schema_version = models.CharField(max_length=50, blank=True, default="", help_text="zuletzt erreichte Flyway-Version")
    smoke_routes = models.JSONField(blank=True, default=list)
    # TW-278: Testbenutzer für den angemeldeten Smoke-Test (e2e/smoke.sh aus dem Repo der Anwendung)
    smoke_user = models.CharField(max_length=128, blank=True, default="")
    smoke_password_target = models.TextField(blank=True, default="", editable=False)
    smoke_password_enc = models.TextField(blank=True, default="", editable=False)
    health_timeout_seconds = models.PositiveIntegerField(default=180)
    # TW-275: TEST-Stage nach rotem/nicht gelaufenem Smoke-Test auf den vorherigen Container zurückrollen
    smoke_rollback = models.BooleanField(default=True, db_default=True)
    # Stand auf der Stage (laut letztem Lauf)
    current_image_ref = models.CharField(max_length=400, blank=True, default="")
    previous_image_ref = models.CharField(max_length=400, blank=True, default="")
    health_status = models.CharField(max_length=10, blank=True, default="")
    health_checked_at = models.DateTimeField(null=True, blank=True)
    secrets_updated_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Container-Stage"
        verbose_name_plural = "Container-Stages"

    def __str__(self):
        return f"{self.stage_id} ({self.runtime})"


class ContainerJob(models.Model):
    KIND_CHOICES = [("CHECK", "Verbindung prüfen"), ("DEPLOY", "Ausrollen"), ("ROLLBACK", "Vorherigen Stand wiederherstellen")]
    STATUS_CHOICES = [("RUNNING", "Läuft"), ("DONE", "Fertig"), ("FAILED", "Fehlgeschlagen")]
    SMOKE_CHOICES = [("", "–"), ("PENDING", "Ausstehend"), ("PASSED", "Grün"), ("FAILED", "Fehlgeschlagen"), ("SKIPPED", "Nicht gelaufen")]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    stage = models.ForeignKey("projects.ProjectStage", related_name="container_jobs", on_delete=models.CASCADE)
    kind = models.CharField(max_length=10, choices=KIND_CHOICES)
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default="RUNNING", db_index=True)
    commit_sha = models.CharField(max_length=64, blank=True, default="")
    image_ref = models.CharField(max_length=400, blank=True, default="", help_text="<repo>@sha256:… (Soll)")
    running_digest = models.CharField(max_length=80, blank=True, default="", help_text="laut Laufzeit tatsächlich laufend")
    health_status = models.CharField(max_length=10, blank=True, default="")
    smoke_status = models.CharField(max_length=10, choices=SMOKE_CHOICES, blank=True, default="")
    failed_step = models.CharField(max_length=20, blank=True, default="")
    steps = models.JSONField(blank=True, default=list)
    diagnosis = models.JSONField(blank=True, default=dict)
    message = models.TextField(blank=True, default="")
    restored_previous = models.BooleanField(default=False)
    # TW-207: Ergebnis von DB-Vorprüfung und Flyway (bereinigt, ohne Zugangsdaten)
    migration_status = models.CharField(max_length=10, blank=True, default="", help_text="DONE/FAILED/SKIPPED/BLOCKED")
    schema_version = models.CharField(max_length=50, blank=True, default="")
    db_check = models.JSONField(blank=True, default=dict)
    triggered_by = models.CharField(max_length=150, blank=True, default="")
    release = models.ForeignKey("projects.ProjectRelease", null=True, blank=True, related_name="container_jobs", on_delete=models.SET_NULL)
    deployment = models.ForeignKey("projects.ReleaseStageDeployment", null=True, blank=True, related_name="container_jobs", on_delete=models.SET_NULL)
    created_at = models.DateTimeField(auto_now_add=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "Container-Auftrag"
        verbose_name_plural = "Container-Aufträge"

    def __str__(self):
        return f"{self.kind} {self.stage_id} {self.status}"


class MigrationLock(models.Model):
    """TW-207: höchstens eine Migration je DB-Ziel (host:port/service/schema) gleichzeitig – auch über Stages hinweg."""

    target = models.CharField(max_length=400, unique=True)
    job_id = models.UUIDField()
    stage_name = models.CharField(max_length=100, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Migrationssperre"
        verbose_name_plural = "Migrationssperren"

    def __str__(self):
        return self.target
