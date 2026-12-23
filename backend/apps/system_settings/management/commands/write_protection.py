"""Notausgang für den Schreibschutz der API: Stand zeigen oder abschalten (z. B. bei verlorenem Passwort)."""
from django.core.management.base import BaseCommand

from apps.system_settings.models import SystemSettings


class Command(BaseCommand):
    help = "Zeigt den Schreibschutz der API oder schaltet ihn ab (--off). Das Passwort und die Tokens bleiben erhalten."

    def add_arguments(self, parser):
        parser.add_argument("--off", action="store_true", help="Schreibschutz abschalten")

    def handle(self, *args, **options):
        cfg = SystemSettings.get_solo()
        if options["off"]:
            cfg.write_protection_enabled = False
            cfg.save(update_fields=["write_protection_enabled", "updated_at"])
            self.stdout.write("Schreibschutz abgeschaltet.")
            return
        state = "an" if cfg.write_protection_enabled and cfg.write_password_hash else "aus"
        self.stdout.write(f"Schreibschutz: {state}, Passwort gesetzt: {'ja' if cfg.write_password_hash else 'nein'}, Tokens: {len(cfg.api_tokens or [])}")
