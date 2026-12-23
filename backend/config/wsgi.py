import os
from django.core.wsgi import get_wsgi_application

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings')
application = get_wsgi_application()

# Automatikläufe setzen nach einem Neustart von selbst fort. Nur im Serverprozess, nie in
# manage.py-Befehlen; ein Fehler hier darf den Start nie verhindern.
try:
    from apps.ai_assistant.automation import start_watchdog

    start_watchdog()
except Exception:  # pragma: no cover
    import logging

    logging.getLogger(__name__).exception("Automatiklauf-Wiederaufnahme nicht gestartet")
