from datetime import timedelta

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.db import IntegrityError, models, router, transaction
from django.db.models.signals import pre_delete
from django.dispatch import receiver
from django.utils import timezone

from apps.projects import secret_box
from apps.system_settings.credential_targets import allowed_target, default_target, valid_url
from config.profiles import organisation_hint

from . import worker_access


class WorkerAddressNotAllowed(ValidationError):
    """Die Betriebskonfiguration gibt die Worker-Adresse nicht (mehr) frei."""


def validate_worker_address(value):
    if not valid_url(value):
        raise ValidationError("Bitte eine gültige HTTP- oder HTTPS-Adresse eingeben.")


def require_allowed_worker_address(value):
    if not isinstance(value, str) or not allowed_target("worker_host", value):
        raise WorkerAddressNotAllowed({
            "address": "Die Worker-Adresse ist nicht freigegeben." + organisation_hint("WORKER_ALLOWED_URLS"),
        })


class WorkerQuerySet(models.QuerySet):
    def update(self, **kwargs):
        if "address" in kwargs:
            address = kwargs["address"]
            require_allowed_worker_address(address)
            for field, empty in (("token_enc", ""), ("token_set_at", None)):
                kwargs[field] = models.Case(
                    models.When(address=address, then=models.F(field)),
                    default=models.Value(empty),
                    output_field=self.model._meta.get_field(field),
                )
        return super().update(**kwargs)


class Worker(models.Model):
    class OperatingState(models.TextChoices):
        ACTIVE = "ACTIVE", "Normalbetrieb"
        DRAINING = "DRAINING", "Wird geleert"
        OFF = "OFF", "Absichtlich aus"

    objects = WorkerQuerySet.as_manager()

    name = models.CharField(max_length=150, unique=True)
    address = models.CharField(max_length=500, validators=[validate_worker_address])
    token_enc = models.TextField(blank=True, default="", db_default="", editable=False)
    token_set_at = models.DateTimeField(null=True, blank=True)
    max_parallel = models.PositiveIntegerField(default=1, db_default=1, validators=[MinValueValidator(1)])
    position = models.PositiveIntegerField(default=0, db_default=0)
    repo_root = models.CharField(max_length=500, blank=True, default="", db_default="")
    auto_ensure_repo = models.BooleanField(default=False, db_default=False)
    # Läuft dauerhaft (z. B. im Cluster): nie schlafen legen oder wecken, jeder Ausfall ist ein Fehler.
    always_on = models.BooleanField(default=False, db_default=False)
    # Absicht des Betriebs. Nur worker_queue.set_operating_state (von Hand) und worker_scaling (automatisch) ändern
    # sie, beide unter der Sperre der Platzvergabe.
    operating_state = models.CharField(
        max_length=10, choices=OperatingState.choices, default=OperatingState.ACTIVE, db_default=OperatingState.ACTIVE,
    )
    # Vom automatischen Skalieren gesetzt (TW-768). Nur solche Zustände ändert die Automatik wieder.
    state_automatic = models.BooleanField(default=False, db_default=False)
    state_changed_at = models.DateTimeField(null=True, blank=True)
    # Zuletzt eingeschaltet. Ab da läuft die Zeit zum Starten, auch wenn der Worker zwischendurch geleert wird (TW-857).
    started_at = models.DateTimeField(null=True, blank=True, editable=False)
    # Bis dahin will ein Aufruf ohne Warteschlange diesen Worker nutzen.
    wanted_until = models.DateTimeField(null=True, blank=True)
    wol_mac = models.CharField(max_length=17, blank=True, default="", db_default="")
    wol_broadcast = models.GenericIPAddressField(protocol="IPv4", null=True, blank=True)
    projects = models.ManyToManyField("projects.Project", related_name="workers", blank=True)
    capabilities = models.JSONField(default=list, blank=True)
    cached_models = models.JSONField(default=dict, blank=True)
    # Zuletzt gemeldetes Kontingent je CLI, geprüft in worker_quota.py
    quota = models.JSONField(default=dict, db_default={}, blank=True)
    # Zeitpunkt der letzten erfolgreichen Statusantwort, auch bei leerer Fähigkeitsliste.
    status_checked_at = models.DateTimeField(null=True, blank=True)
    reachable = models.BooleanField(null=True, blank=True)
    # Der Worker antwortet, erkennt das gespeicherte Token aber nicht an (TW-857). `reachable` ist dann False.
    token_rejected = models.BooleanField(default=False, db_default=False, editable=False)
    # Zugangsart laut letzter Statusantwort (TW-820), Bedeutung in worker_access.
    access_state = models.CharField(max_length=12, blank=True, default="", db_default="", editable=False)
    busy_until_next_status = models.BooleanField(default=False, db_default=False)

    class Meta:
        ordering = ["position", "name"]
        constraints = [
            models.CheckConstraint(condition=models.Q(max_parallel__gte=1), name="worker_max_parallel_gte_one")
        ]

    def __str__(self):
        return self.name

    @property
    def is_off(self) -> bool:
        return self.operating_state == self.OperatingState.OFF

    @property
    def closed_by_hand(self) -> bool:
        return self.operating_state != self.OperatingState.ACTIVE and not self.state_automatic

    @property
    def access_refusal(self) -> str:
        return worker_access.refusal(self.access_state)

    def accepts_run(self, *, bound: bool = False) -> bool:
        """`bound`: Die Arbeit gehört schon zu diesem Worker und wird beim Leeren noch zu Ende geführt."""
        return self.operating_state == self.OperatingState.ACTIVE or (
            bound and self.operating_state == self.OperatingState.DRAINING
        )

    def closed_note(self) -> str:
        if self.state_automatic:
            action = "ausgeschaltet" if self.is_off else "geleert"
            return f"{self.name} ist vom automatischen Skalieren {action} und startet bei Bedarf"
        return f"{self.name} ist absichtlich ausgeschaltet" if self.is_off else f"{self.name} wird geleert"

    def _normalize_wol_broadcast(self):
        if isinstance(self.wol_broadcast, str):
            self.wol_broadcast = self.wol_broadcast.strip() or None

    def _validate_address(self):
        # Ohne konfigurierte Ziele können Datensätze vorbereitet werden.
        # Der Client verlangt auch dann vor jedem Zugriff eine Freigabe.
        validate_worker_address(self.address)
        if settings.WORKER_ALLOWED_URLS or default_target("worker_host"):
            require_allowed_worker_address(self.address)

    def clean(self):
        self._normalize_wol_broadcast()
        super().clean()
        self._validate_address()

    def save(self, *args, **kwargs):
        self._normalize_wol_broadcast()
        fields = kwargs.get("update_fields")
        if fields is not None and not {"address", "token_enc", "token_set_at"}.intersection(fields):
            super().save(*args, **kwargs)
            return
        clearing_token = (
            fields is not None
            and set(fields) == {"token_enc", "token_set_at"}
            and self.token_enc == ""
            and self.token_set_at is None
            and not self._state.adding
        )
        if not clearing_token:
            self._validate_address()
        if self._state.adding:
            super().save(*args, **kwargs)
            return
        using = kwargs.get("using") or router.db_for_write(type(self), instance=self)
        with transaction.atomic(using=using):
            previous = type(self).objects.using(using).select_for_update().only("address", "token_enc").get(pk=self.pk)
            if previous.address != self.address:
                if fields is not None and "address" not in fields:
                    raise ValidationError("Die Worker-Konfiguration wurde geändert.")
                require_allowed_worker_address(self.address)
                self.set_token("")
                if fields is not None:
                    kwargs["update_fields"] = {*fields, "token_enc", "token_set_at"}
            elif self.token_enc and self.token_enc != previous.token_enc and (fields is None or "token_enc" in fields):
                require_allowed_worker_address(self.address)
            super().save(*args, **kwargs)

    def set_token(self, token: str) -> None:
        self.token_enc = secret_box.encrypt_text(token) if token else ""
        self.token_set_at = timezone.now() if token else None

    def get_token(self) -> str:
        return secret_box.decrypt_text(self.token_enc) if self.token_enc else ""


class WorkerRepoSetup(models.Model):
    TIMEOUT = timedelta(minutes=3)

    worker = models.ForeignKey(Worker, on_delete=models.CASCADE)
    project = models.ForeignKey("projects.Project", on_delete=models.CASCADE)
    started_at = models.DateTimeField()
    status = models.CharField(max_length=10)
    message = models.TextField(blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["worker", "project"], name="worker_repo_setup_unique"),
        ]


class WorkerCounters(models.Model):
    worker = models.OneToOneField(Worker, on_delete=models.CASCADE, primary_key=True, related_name="counters")
    wake_attempts = models.PositiveBigIntegerField(default=0)
    http_409 = models.PositiveBigIntegerField(default=0)
    repairs = models.PositiveBigIntegerField(default=0)

    @classmethod
    def increment(cls, worker_id, event):
        rows = cls.objects.filter(worker_id=worker_id)
        increment = {event: models.F(event) + 1}
        if rows.update(**increment):
            return
        try:
            with transaction.atomic():
                cls.objects.create(worker_id=worker_id, **{event: 1})
        except IntegrityError:
            # Ein anderer Prozess kann die Zeile zwischen UPDATE und INSERT angelegt haben.
            if not rows.update(**increment):
                raise


class WorkerDirectRun(models.Model):
    """Laufender KI-Aufruf ohne Eintrag in der Warteschlange, damit ihn das Ausschalten nicht übersieht."""

    worker = models.ForeignKey(Worker, on_delete=models.CASCADE, related_name="direct_runs")
    started_at = models.DateTimeField(auto_now_add=True)
    # Nach einem Absturz des Backends endet der Eintrag mit dem Zeitlimit des Aufrufs.
    expires_at = models.DateTimeField()


class TaskWorkerBinding(models.Model):
    class Unpublished(models.TextChoices):
        UNKNOWN = "UNKNOWN", "Unbekannt"
        YES = "YES", "Ja"
        NO = "NO", "Nein"

    task = models.OneToOneField("tasks.Task", on_delete=models.CASCADE, related_name="worker_binding")
    worker = models.ForeignKey(Worker, on_delete=models.PROTECT)
    source_run = models.ForeignKey(
        "ai_assistant.AgentExecutionRun", null=True, on_delete=models.SET_NULL, related_name="+",
    )
    # Letzter Prüfstand der Worktrees. Nur worker_bindings schreibt und bewertet ihn.
    unpublished = models.CharField(
        max_length=10, choices=Unpublished.choices, default=Unpublished.UNKNOWN, db_default=Unpublished.UNKNOWN,
    )
    checked_at = models.DateTimeField(null=True, blank=True)
    # Kennung der laufenden Prüfung. Jeder Schreibzugriff leert sie, damit eine ältere Antwort nicht mehr zählt.
    attempted_at = models.DateTimeField(null=True, blank=True)
    next_check_at = models.DateTimeField(null=True, blank=True)
    # Bis dahin wird aufgeräumt, Läufe des Tasks warten. Die Frist gilt auch nach einem Absturz des Backends.
    cleanup_until = models.DateTimeField(null=True, blank=True)
    # Grund, warum ein fehlender Worktree allein nicht als aufgeräumt gilt.
    hold_note = models.CharField(max_length=300, blank=True, default="", db_default="")


class RetiredWorktree(models.Model):
    # Ohne Task: Der Task wurde gelöscht, bevor der Worker das Aufräumen bestätigt hat.
    task = models.ForeignKey("tasks.Task", null=True, blank=True, on_delete=models.SET_NULL)
    worker = models.ForeignKey(Worker, on_delete=models.PROTECT)
    address = models.CharField(max_length=500)
    repo_path = models.CharField(max_length=500)
    branch = models.CharField(max_length=128)
    next_check_at = models.DateTimeField(null=True, blank=True)
    # Bis dahin wird verworfen. Tasks mit derselben Nummer starten so lange nicht.
    cleanup_until = models.DateTimeField(null=True, blank=True)


@receiver(pre_delete, sender="tasks.Task", dispatch_uid="keep_cleanup_order")
def _keep_cleanup_order(sender, instance, **kwargs):
    from .worker_bindings import keep_cleanup_order

    keep_cleanup_order(instance)


class WorkerQueueEntry(models.Model):
    class State(models.TextChoices):
        WAITING = "WAITING", "Wartet"
        ASSIGNED = "ASSIGNED", "Zugeordnet"

    arrived_at = models.DateTimeField(auto_now_add=True)
    project = models.ForeignKey("projects.Project", null=True, blank=True, on_delete=models.CASCADE)
    required_capability = models.CharField(max_length=100, blank=True, default="", db_default="")
    run = models.OneToOneField("ai_assistant.AgentExecutionRun", on_delete=models.CASCADE, related_name="queue_entry")
    start_parameters_enc = models.TextField(null=True, editable=False)
    worker_bound = models.BooleanField(default=False, db_default=False)
    # Zuletzt nur wegen geleerter oder ausgeschalteter Worker gewartet. Die Höchstwartezeit zählt erst ab hier.
    held_at = models.DateTimeField(null=True, blank=True)
    restart_head = models.CharField(max_length=64, blank=True, default="", db_default="")
    worker = models.ForeignKey("ai_assistant.Worker", null=True, blank=True, on_delete=models.SET_NULL)
    state = models.CharField(max_length=20, choices=State.choices, default=State.WAITING, db_default=State.WAITING)

    class Meta:
        ordering = ["arrived_at", "pk"]
