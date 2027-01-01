import logging
import re

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import validate_ipv4_address
from django.db import migrations
from django.utils import timezone

from apps.projects import secret_box
from apps.system_settings.credential_targets import valid_url, worker_url
from apps.system_settings.models import _setting_or_env
from config.legacy_names import worker_env
from config.profiles import has_capability

logger = logging.getLogger("kikokon.migrations")


def _import_wol(worker):
    mac = _setting_or_env("WORKER_MAC")
    if mac:
        if re.fullmatch(r"[0-9a-fA-F]{2}([:-])[0-9a-fA-F]{2}(?:\1[0-9a-fA-F]{2}){4}", mac):
            worker.wol_mac = mac
        else:
            logger.warning("WORKER_MAC übersprungen: ungültige MAC-Adresse.")

    broadcast = _setting_or_env("WORKER_BROADCAST")
    if broadcast:
        try:
            validate_ipv4_address(broadcast)
        except ValidationError:
            logger.warning("WORKER_BROADCAST übersprungen: ungültige IPv4-Adresse.")
        else:
            worker.wol_broadcast = broadcast


def import_legacy_worker(apps, schema_editor):
    alias = schema_editor.connection.alias
    Worker = apps.get_model("ai_assistant", "Worker")
    if Worker.objects.using(alias).exists():
        return

    system_settings = apps.get_model("system_settings", "SystemSettings").objects.using(alias)
    host = (system_settings.filter(pk=1).values_list("worker_host", flat=True).first() or "").strip()
    source = "worker_host" if host else "WORKER_HOST"
    host = host or _setting_or_env("WORKER_HOST")
    if not host:
        return

    address = worker_url(host)
    if not valid_url(address) or len(address) > Worker._meta.get_field("address").max_length:
        logger.warning("%s übersprungen: ungültige Worker-Adresse.", source)
        return

    worker = Worker(name="Worker", position=1, address=address)
    if has_capability("wol_enabled"):
        _import_wol(worker)

    token = str(getattr(settings, "WORKER_TOKEN", None) or "").strip() or worker_env("WORKER_TOKEN")
    if token:
        try:
            worker.token_enc = secret_box.encrypt_text(token)
        except secret_box.SecretsKeyMissing:
            logger.warning("WORKER_TOKEN übersprungen: Verschlüsselungsschlüssel fehlt oder ist ungeeignet.")
        else:
            worker.token_set_at = timezone.now()
    worker.save(using=alias)


class Migration(migrations.Migration):
    dependencies = [
        ("ai_assistant", "0031_worker_models"),
        ("system_settings", "0064_worker_disconnected"),
    ]

    operations = [migrations.RunPython(import_legacy_worker, migrations.RunPython.noop)]
