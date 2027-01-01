"""Django-Einstellungen für die UI-Prüfung (TW-512).

Übernimmt die normalen Einstellungen und legt nur die Datenbank in ein temporäres Verzeichnis
(UI_AUDIT_DB), damit die Prüfung ausschließlich mit Demo-Daten aus `seed_demo` läuft und keine
vorhandene Datenbank berührt.
"""
import os

from config.settings import *  # noqa: F401,F403
from config.settings import DATABASES

DATABASES["default"] = {
    "ENGINE": "django.db.backends.sqlite3",
    "NAME": os.environ["UI_AUDIT_DB"],
}
