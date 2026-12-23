from django.apps import AppConfig


class SystemSettingsConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'apps.system_settings'
    verbose_name = 'Systemeinstellungen'

    def ready(self):
        from config.auth import warn_if_webhook_secret_missing

        warn_if_webhook_secret_missing()
