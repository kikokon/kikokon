"""Startgrenze für die interaktive Weitergabe über kikokon doctor."""

import os
import sys
import time

from django.core.management.base import BaseCommand


class DoctorCommand(BaseCommand):
    def execute(self, *args, **options):
        deadline = os.environ.get("KIKOKON_DOCTOR_START_DEADLINE_NS")
        if deadline is not None:
            # Docker kann den Prozess nach einem Verbindungsabbruch noch starten.
            if time.time_ns() >= int(deadline):
                raise SystemExit(124)
            print("KIKOKON_DOCTOR_READY", file=sys.stderr, flush=True)
        return super().execute(*args, **options)
