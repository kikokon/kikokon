from django.apps import AppConfig


class NotificationsConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'apps.notifications'
    verbose_name = 'Benachrichtigungen'

    def ready(self):
        # Kanäle in der Registry anmelden (paho-mqtt und pywebpush werden erst beim Versand importiert)
        from . import mail, mqtt, webhook, webpush  # noqa: F401
