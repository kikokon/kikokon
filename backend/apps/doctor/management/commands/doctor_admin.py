import getpass
import json
import warnings

from django.contrib.auth.models import User
from django.core.management.base import CommandError
from django.db import Error, transaction

from apps.doctor import audit, protocol
from apps.doctor.command import DoctorCommand
from config import write_protection


def locked_admins():
    users = User.objects.filter(is_active=False).select_related("profile")
    return [user for user in users if write_protection._account_role(user) == "ADMIN"]


def read_password():
    with warnings.catch_warnings():
        # getpass würde bei fehlender Terminalsteuerung sonst offen von stdin lesen.
        warnings.simplefilter("error", getpass.GetPassWarning)
        try:
            password = getpass.getpass("Neues Passwort: ")
            repeat = getpass.getpass("Passwort wiederholen: ")
        except (getpass.GetPassWarning, OSError) as exc:
            raise CommandError("Keine verdeckte Eingabe möglich.") from exc
    if password != repeat:
        raise CommandError("Die Passwörter stimmen nicht überein.")
    if len(password) < write_protection.MIN_PASSWORD_LENGTH:
        raise CommandError(f"Das Passwort braucht mindestens {write_protection.MIN_PASSWORD_LENGTH} Zeichen.")
    return password


class Command(DoctorCommand):
    help = "Gesperrte Admin-Konten zählen oder ein Konto nach Rückfrage entsperren."

    def add_arguments(self, parser):
        parser.allow_abbrev = False
        parser.add_argument("--unlock", metavar="BENUTZERNAME", help="Ein gesperrtes Admin-Konto entsperren")
        parser.add_argument("--set-password", action="store_true", help="Neues Passwort verdeckt eingeben")
        parser.add_argument("--dry-run", action="store_true", help="Entsperrung nur prüfen")

    def handle(self, *args, **options):
        username = options["unlock"]
        if username is None and options["set_password"]:
            raise CommandError("--set-password erfordert --unlock.")
        try:
            admins = locked_admins()
            if username is None:
                self.stdout.write(json.dumps({"locked_admins": len(admins)}))
                return
            matches = [user for user in admins if user.username.casefold() == username.strip().casefold()]
            if len(matches) != 1:
                raise CommandError("Kein eindeutiges gesperrtes Admin-Konto gefunden.")
            account = matches[0]
            if options["dry_run"]:
                self.stdout.write(json.dumps({"dry_run": True, "message": "Entsperrung geplant"}))
                return
            self.unlock(account, options["set_password"])
        except (Error, LookupError, ValueError) as exc:
            raise CommandError("Admin-Konto konnte nicht entsperrt werden.") from exc

        audit.record_admin_unlock()
        protocol.append("doctor_admin", dry_run=False, result="ok", exit_code=0, message="Konto entsperrt")
        self.stdout.write(json.dumps({"dry_run": False, "message": "Konto entsperrt"}))

    def unlock(self, account, set_password):
        self.stderr.write("Admin-Konto entsperren? (ja) ")
        try:
            if input() != "ja":
                raise SystemExit(4)
            password = read_password() if set_password else None
        except (EOFError, KeyboardInterrupt):
            raise SystemExit(4) from None

        with transaction.atomic():
            current = User.objects.select_for_update().filter(pk=account.pk, is_active=False).first()
            if current is None or write_protection._account_role(current) != "ADMIN":
                raise CommandError("Kein gesperrtes Admin-Konto mehr vorhanden.")
            write_protection.update_account(current.pk, is_active=True, password=password)
