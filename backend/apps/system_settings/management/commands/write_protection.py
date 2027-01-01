"""Notausgang und Ersteinrichtung für den Schreibschutz der API (Stand, Abschalten, Entsperren, Einrichtungscode)."""
from django.core.management.base import BaseCommand, CommandError

from apps.system_settings.models import SystemSettings
from config import write_protection


class Command(BaseCommand):
    help = (
        "Zeigt den Schreibschutz der API, schaltet ihn ab (--off), entsperrt ein Konto (--unlock BENUTZERNAME) "
        "oder erzeugt bei offener Ersteinrichtung einen einmaligen Einrichtungscode (--setup-code / --ensure-setup-code)."
    )

    def add_arguments(self, parser):
        parser.add_argument("--off", action="store_true", help="Schreibschutz abschalten")
        parser.add_argument(
            "--unlock",
            metavar="USERNAME",
            help="Entsperrt ein gesperrtes Benutzerkonto anhand seines Benutzernamens",
        )
        parser.add_argument(
            "--ensure-setup-code",
            action="store_true",
            help="Erzeugt beim Container-Start einen einmaligen Einrichtungscode, falls noch kein Admin-Konto besteht",
        )
        parser.add_argument(
            "--setup-code",
            action="store_true",
            help="Erzeugt einen neuen einmaligen Einrichtungscode (nur solange die Ersteinrichtung noch offen ist)",
        )

    def handle(self, *args, **options):
        if options["ensure_setup_code"] or options["setup_code"]:
            if not write_protection.is_setup_required():
                if options["setup_code"]:
                    self.stdout.write("Ersteinrichtung ist bereits abgeschlossen (kein Einrichtungscode nötig).")
                return
            write_protection.ensure_setup_code(rotate=True, stream=self.stdout)
            return

        if options.get("unlock"):
            try:
                account = write_protection.unlock_account(options["unlock"])
            except (LookupError, ValueError) as exc:
                raise CommandError(str(exc)) from exc
            self.stdout.write(f"Benutzerkonto „{account['username']}“ (Rolle {account['role']}) wurde entsperrt.")
            return

        cfg = SystemSettings.get_solo()
        if options["off"]:
            cfg.write_protection_enabled = False
            cfg.save(update_fields=["write_protection_enabled", "updated_at"])
            self.stdout.write("Schreibschutz abgeschaltet.")
            return
        has_admin = write_protection.has_admin_account()
        state = "an" if cfg.write_protection_enabled and has_admin else "aus"
        setup_state = "ja" if has_admin else "nein"
        self.stdout.write(
            f"Schreibschutz: {state}, Admin-Konto eingerichtet: {setup_state}, "
            f"Passwort gesetzt: {setup_state}, Tokens: {len(cfg.api_tokens or [])}"
        )
