"""Benachrichtigungen bei Halts (TW-412): Kanäle, Ereignisse (Ausgang) und Zustellungen."""
import uuid

from django.core.exceptions import ValidationError
from django.db import models

GROUPS = ("entscheidung", "fehler", "kontingent", "info")
DEFAULT_CHANNEL_GROUPS = ["entscheidung", "fehler"]  # kontingent und info ab Werk aus


def default_channel_groups():
    return list(DEFAULT_CHANNEL_GROUPS)


TEST_STATUS_CHOICES = [
    ('RUNNING', 'Läuft'),
    ('SENT', 'Gesendet'),
    ('FAILED', 'Fehlgeschlagen'),
]


class NotificationChannel(models.Model):
    TYPE_CHOICES = [
        ('MQTT', 'MQTT'),
        ('EMAIL', 'E-Mail'),
        ('WEBHOOK', 'Webhook'),
        ('WEBPUSH', 'Web-Push'),
    ]
    QUIET_MODE_CHOICES = [
        ('verwerfen', 'Verwerfen'),
        ('morgens_sammeln', 'Morgens gesammelt senden'),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    typ = models.CharField(max_length=16, choices=TYPE_CHOICES)
    name = models.CharField(max_length=120)
    aktiv = models.BooleanField(default=True)
    # Kanalspezifische Einstellungen ohne Geheimnisse (Host, Topic, Empfänger …)
    einstellungen = models.JSONField(default=dict, blank=True)
    # Geheimnis (Passwort, Token, Schlüssel) nur verschlüsselt über apps.projects.secret_box
    geheimnis = models.TextField(blank=True, default='')
    gruppen = models.JSONField(default=default_channel_groups, blank=True)
    # Ruhezeit in TIME_ZONE der Installation; beide leer = keine Ruhezeit
    ruhezeit_von = models.TimeField(null=True, blank=True)
    ruhezeit_bis = models.TimeField(null=True, blank=True)
    ruhezeit_modus = models.CharField(max_length=20, choices=QUIET_MODE_CHOICES, default='verwerfen')
    # Letzte Testnachricht (TW-416): läuft im Hintergrund, die Oberfläche fragt per Polling nach
    test_status = models.CharField(max_length=8, choices=TEST_STATUS_CHOICES, blank=True, default='')
    test_fehler = models.CharField(max_length=500, blank=True, default='')
    test_gestartet_at = models.DateTimeField(null=True, blank=True)
    test_beendet_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['name']
        verbose_name = 'Benachrichtigungskanal'
        verbose_name_plural = 'Benachrichtigungskanäle'

    def __str__(self):
        return f"{self.name} ({self.typ})"

    # -- Geheimnis -----------------------------------------------------------
    def set_geheimnis(self, plain: str) -> None:
        """Verschlüsselt und merkt das Geheimnis. Ohne Schlüssel: ValidationError, nichts im Klartext."""
        from apps.projects import secret_box

        plain = (plain or "").strip()
        if not plain:
            self.geheimnis = ''
            return
        try:
            self.geheimnis = secret_box.encrypt_text(plain)
        except secret_box.SecretsKeyMissing as exc:
            raise ValidationError(str(exc) or secret_box.MISSING_KEY_MESSAGE) from exc

    def get_geheimnis(self) -> str:
        from apps.projects import secret_box

        return secret_box.decrypt_text(self.geheimnis) if self.geheimnis else ''

    @property
    def has_geheimnis(self) -> bool:
        return bool(self.geheimnis)

    def clean(self):
        from apps.projects import secret_box

        groups = self.gruppen if isinstance(self.gruppen, list) else None
        if groups is None or any(g not in GROUPS for g in groups):
            raise ValidationError({'gruppen': f"Erlaubte Gruppen: {', '.join(GROUPS)}."})
        if (self.ruhezeit_von is None) != (self.ruhezeit_bis is None):
            raise ValidationError({'ruhezeit_bis': "Ruhezeit braucht Beginn und Ende."})
        if not isinstance(self.einstellungen, dict):
            raise ValidationError({'einstellungen': "Einstellungen müssen ein Objekt sein."})
        if self.geheimnis and not self.geheimnis.startswith(secret_box.PREFIX):
            raise ValidationError({'geheimnis': "Das Geheimnis wird nur verschlüsselt gespeichert."})

    def save(self, *args, **kwargs):
        from apps.projects import secret_box

        # Schutz gegen Klartext: ein Geheimnis wird nur über set_geheimnis() (verschlüsselt) gesetzt
        if self.geheimnis and not self.geheimnis.startswith(secret_box.PREFIX):
            raise ValidationError("Das Geheimnis wird nur verschlüsselt gespeichert (set_geheimnis).")
        super().save(*args, **kwargs)


class NotificationEvent(models.Model):
    ART_CHOICES = [
        ('halt', 'Halt'),
        ('halt_ende', 'Halt beendet'),
        ('frage', 'Rückfrage'),
        ('fertig', 'Fertig'),
    ]
    GROUP_CHOICES = [(g, g) for g in GROUPS]
    LAUF_CHOICES = [('task', 'Task'), ('release', 'Release'), ('konzept', 'Konzept'), ('wartung', 'Wartung')]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    art = models.CharField(max_length=12, choices=ART_CHOICES)
    gruppe = models.CharField(max_length=16, choices=GROUP_CHOICES)
    code = models.CharField(max_length=40, blank=True, default='')
    lauf_typ = models.CharField(max_length=10, choices=LAUF_CHOICES)
    lauf_id = models.UUIDField()
    payload = models.JSONField(default=dict)
    dedupe_key = models.CharField(max_length=200, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [models.Index(fields=['lauf_typ', 'lauf_id', 'created_at'], name='notif_event_lauf_idx')]
        verbose_name = 'Benachrichtigungsereignis'
        verbose_name_plural = 'Benachrichtigungsereignisse'


class NotificationDelivery(models.Model):
    STATUS_CHOICES = [
        ('PENDING', 'Ausstehend'),
        ('SENT', 'Gesendet'),
        ('FAILED', 'Fehlgeschlagen'),
        ('SKIPPED', 'Übersprungen'),
    ]

    id = models.BigAutoField(primary_key=True)
    event = models.ForeignKey(NotificationEvent, related_name='deliveries', on_delete=models.CASCADE)
    channel = models.ForeignKey(NotificationChannel, related_name='deliveries', on_delete=models.CASCADE)
    status = models.CharField(max_length=8, choices=STATUS_CHOICES, default='PENDING', db_index=True)
    versuche = models.PositiveIntegerField(default=0)
    letzter_fehler = models.CharField(max_length=500, blank=True, default='')
    next_try_at = models.DateTimeField(null=True, blank=True, db_index=True)
    sent_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']
        constraints = [models.UniqueConstraint(fields=['event', 'channel'], name='notif_delivery_event_channel_uniq')]
        verbose_name = 'Benachrichtigungszustellung'
        verbose_name_plural = 'Benachrichtigungszustellungen'


class WebPushSubscription(models.Model):
    """Ein Gerät (Browser), das Web-Push-Meldungen erhält (TW-417).

    Gehört dem angemeldeten Benutzer (Benutzername). Gruppen und Ruhezeit gelten zusätzlich zu den
    Einstellungen des Web-Push-Kanals; in der Ruhezeit des Geräts wird die Meldung für dieses Gerät verworfen.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    endpoint = models.CharField(max_length=1000, unique=True)
    p256dh = models.CharField(max_length=200)
    auth = models.CharField(max_length=100)
    geraetename = models.CharField(max_length=80, blank=True, default='')
    benutzer = models.CharField(max_length=150, db_index=True)
    gruppen = models.JSONField(default=default_channel_groups, blank=True)
    ruhezeit_von = models.TimeField(null=True, blank=True)
    ruhezeit_bis = models.TimeField(null=True, blank=True)
    angelegt = models.DateTimeField(auto_now_add=True)
    # Letzte erfolgreiche Zustellung an dieses Gerät
    zuletzt = models.DateTimeField(null=True, blank=True)
    letzter_fehler = models.CharField(max_length=500, blank=True, default='')
    # Testnachricht an dieses Gerät (läuft im Hintergrund, die Oberfläche fragt per Polling nach)
    test_status = models.CharField(max_length=8, choices=TEST_STATUS_CHOICES, blank=True, default='')
    test_gestartet_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-angelegt']
        verbose_name = 'Web-Push-Gerät'
        verbose_name_plural = 'Web-Push-Geräte'

    def __str__(self):
        return f"{self.geraetename or 'Gerät'} ({self.benutzer})"
