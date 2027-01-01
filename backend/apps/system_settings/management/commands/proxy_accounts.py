"""Verknüpfung zwischen Benutzerkonten und den Kennungen der Proxy-Anmeldung (TW-797)."""
from django.contrib.auth.models import User
from django.core.management.base import BaseCommand, CommandError

from config import proxy_accounts


class Command(BaseCommand):
    help = "Zeigt Konten mit ihrer Kennung aus der Proxy-Anmeldung, verknüpft sie (--link) oder löst die Verknüpfung (--unlink)."

    def add_arguments(self, parser):
        group = parser.add_mutually_exclusive_group()
        group.add_argument("--link", nargs=2, metavar=("BENUTZERNAME", "KENNUNG"), help="Konto mit einer Kennung verknüpfen")
        group.add_argument("--unlink", metavar="BENUTZERNAME", help="Verknüpfung eines Kontos lösen")

    def handle(self, *args, **options):
        if options["link"]:
            username, subject = options["link"]
            if not subject.strip():
                raise CommandError("Die Kennung fehlt.")
            self._store(username, subject)
            self.stdout.write(f"Konto „{username}“ ist verknüpft.")
        elif options["unlink"]:
            self._store(options["unlink"], "")
            self.stdout.write(f"Konto „{options['unlink']}“ ist nicht mehr verknüpft.")
        else:
            for user in User.objects.select_related("profile").order_by("username"):
                self.stdout.write(f"{user.username}\t{proxy_accounts.subject_of(user) or '(ohne Kennung)'}")

    @staticmethod
    def _store(username: str, subject: str) -> None:
        user = User.objects.filter(username=username).first()
        if user is None:
            raise CommandError(f"Benutzerkonto „{username}“ wurde nicht gefunden (Groß- und Kleinschreibung beachten).")
        try:
            proxy_accounts.set_subject(user, subject)
        except ValueError as exc:
            raise CommandError(str(exc)) from exc
