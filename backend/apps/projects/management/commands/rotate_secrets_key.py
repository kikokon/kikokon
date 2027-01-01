"""Management-Befehl zur Schlüsselrotation für gespeicherte Stage- und Worker-Zugangsdaten.

Unterstützt unterbrechungsfreie Rotation über eine mehrzeilige Schlüsseldatei
(``KIKOKON_SECRETS_KEY_FILE``):
- Zeile 1: neuer (aktiver) Primärschlüssel
- Zeile 2..N: bisheriger Schlüssel (nur zum Entschlüsseln während der Umstellung)

Aufruf:
    python manage.py rotate_secrets_key --dry-run
    python manage.py rotate_secrets_key
    python manage.py rotate_secrets_key --verify
"""
from __future__ import annotations

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from apps.ai_assistant.models_workers import Worker
from apps.projects import secret_box
from apps.projects.models import ContainerStageConfig, ProjectStage

APEX_ENCRYPTED_FIELDS: tuple[str, ...] = (
    "apex_password_enc",
    "apex_wallet_enc",
    "apex_wallet_password_enc",
    "apex_test_password_enc",
)

CONTAINER_ENCRYPTED_FIELDS: tuple[str, ...] = (
    "ssh_private_key_enc",
    "secret_env_enc",
    "db_password_enc",
    "db_migration_password_enc",
    "db_wallet_enc",
    "registry_token_enc",
    "smoke_password_enc",
)


class Command(BaseCommand):
    help = "Verschlüsselt Stage- und Worker-Zugangsdaten atomar mit dem Primärschlüssel (Zeile 1) neu."

    def add_arguments(self, parser):
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Prüft alle verschlüsselten Felder und zählt nötige Umverschlüsselungen ohne Datenbankänderung.",
        )
        parser.add_argument(
            "--verify",
            action="store_true",
            help="Prüft, ob alle verschlüsselten Felder bereits mit dem Primärschlüssel entschlüsselbar sind.",
        )

    def handle(self, *args, **options):
        dry_run = bool(options.get("dry_run"))
        verify = bool(options.get("verify"))

        try:
            keys = secret_box._load_keys()
        except secret_box.SecretsKeyMissing as exc:
            raise CommandError(str(exc)) from exc

        total_fields = 0
        to_rotate = 0
        rotated_records = 0

        targets = [
            (ProjectStage, APEX_ENCRYPTED_FIELDS, "ProjectStage"),
            (ContainerStageConfig, CONTAINER_ENCRYPTED_FIELDS, "ContainerStageConfig"),
            (Worker, ("token_enc",), "Worker"),
        ]

        try:
            with transaction.atomic():
                for model_cls, fields, label in targets:
                    for obj in model_cls.objects.select_for_update().iterator():
                        changed_fields: list[str] = []
                        for field in fields:
                            token = getattr(obj, field, "") or ""
                            if not token:
                                continue
                            total_fields += 1
                            if verify:
                                if secret_box.needs_reencrypt(token):
                                    to_rotate += 1
                            elif dry_run:
                                if secret_box.needs_reencrypt(token):
                                    to_rotate += 1
                            else:
                                new_token, changed = secret_box.reencrypt_token(token)
                                if changed:
                                    setattr(obj, field, new_token)
                                    changed_fields.append(field)
                                    to_rotate += 1
                        if changed_fields and not dry_run and not verify:
                            if model_cls is Worker:
                                # Nur den Geheimtext der gesperrten Zeile ersetzen, auch nach Entzug der Freigabe.
                                Worker.objects.filter(pk=obj.pk).update(token_enc=obj.token_enc)
                            else:
                                obj.save(update_fields=changed_fields)
                            rotated_records += 1
        except secret_box.SecretDecryptError as exc:
            raise CommandError(
                f"Schlüsselrotation abgebrochen – mindestens ein Feld konnte mit den hinterlegten "
                f"{len(keys)} Schlüssel(n) nicht entschlüsselt werden: {exc}"
            ) from exc

        if verify:
            if to_rotate > 0:
                raise CommandError(
                    f"Verifikation fehlgeschlagen: {to_rotate} von {total_fields} Feldern nutzen noch einen Altschlüssel. "
                    "Bitte zuerst 'python manage.py rotate_secrets_key' ausführen."
                )
            self.stdout.write(
                self.style.SUCCESS(
                    f"OK: Alle {total_fields} verschlüsselten Felder sind mit dem aktiven Primärschlüssel lesbar."
                )
            )
            return

        if dry_run:
            self.stdout.write(
                f"Dry-Run: {to_rotate} von {total_fields} verschlüsselten Feldern würden mit dem Primärschlüssel neu verschlüsselt."
            )
            return

        self.stdout.write(
            self.style.SUCCESS(
                f"Schlüsselrotation abgeschlossen: {to_rotate} von {total_fields} Feldern "
                f"in {rotated_records} Datensätzen neu verschlüsselt."
            )
        )
