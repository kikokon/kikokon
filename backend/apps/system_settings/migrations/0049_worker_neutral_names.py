"""TW-493: Worker neutral benennen (Standard-Profil-IDs und Feldnamen).

- Standard-Profil-IDs ``imac-claude``/``imac-agy``/``imac-gemini``/``imac-codex`` -> ``worker-*``,
  ebenso die Routen, die darauf zeigen. Ausführungsziel „iMac“ der Standardprofile -> „Worker“.
  Eigene Profile mit anderen IDs bleiben unverändert. Gibt es die neue ID schon, bleibt das alte
  Profil unverändert (keine doppelten IDs).
- Freigegebene Zugangsdaten-Ziele (``approved_credential_targets``) stehen unter dem neuen
  Feldnamen ``worker_host``.
- Felder ``imac_worker_host``/``imac_idle_threshold_minutes`` heißen im Code ``worker_host``/
  ``worker_idle_threshold_minutes``. Die Datenbankspalten behalten ihren Namen (``db_column``),
  damit ein Rückweg auf ein älteres Image ohne Schemaänderung möglich ist.

Rückweg: ``migrate system_settings 0048`` stellt IDs, Routen, Ziel und Freigabeschlüssel zurück.
Ältere Stände lesen dann wieder ``imac-*``; der neue Code akzeptiert beide (config.legacy_names).
"""
from django.db import migrations, models

PROFILE_IDS = {
    "imac-claude": "worker-claude",
    "imac-agy": "worker-agy",
    "imac-gemini": "worker-gemini",
    "imac-codex": "worker-codex",
}
TARGETS = {"iMac": "Worker"}
APPROVAL_KEYS = {"imac_worker_host": "worker_host"}


def _convert(row, ids, targets, approval_keys):
    updates = {}
    profiles = row.ai_worker_profiles
    if isinstance(profiles, list):
        existing = {str(p.get("id") or "") for p in profiles if isinstance(p, dict)}
        renamed = {}
        changed = False
        for profile in profiles:
            if not isinstance(profile, dict):
                continue
            old_id = str(profile.get("id") or "")
            new_id = ids.get(old_id)
            if new_id and new_id not in existing:
                profile["id"] = new_id
                existing.add(new_id)
                renamed[old_id] = new_id
                changed = True
            if (profile.get("id") in ids.values() or profile.get("id") in ids) and profile.get("target") in targets:
                profile["target"] = targets[profile["target"]]
                changed = True
        if changed:
            updates["ai_worker_profiles"] = profiles
        routes = row.ai_worker_routes
        if isinstance(routes, dict) and renamed:
            new_routes = {purpose: renamed.get(pid, pid) for purpose, pid in routes.items()}
            if new_routes != routes:
                updates["ai_worker_routes"] = new_routes
    approvals = row.approved_credential_targets
    if isinstance(approvals, dict):
        new_approvals = dict(approvals)
        for old_key, new_key in approval_keys.items():
            if old_key in new_approvals and new_key not in new_approvals:
                new_approvals[new_key] = new_approvals.pop(old_key)
        if new_approvals != approvals:
            updates["approved_credential_targets"] = new_approvals
    return updates


def _run(apps, schema_editor, ids, targets, approval_keys):
    settings = apps.get_model("system_settings", "SystemSettings").objects.using(schema_editor.connection.alias)
    for row in settings.all():
        updates = _convert(row, ids, targets, approval_keys)
        if updates:
            settings.filter(pk=row.pk).update(**updates)


def forwards(apps, schema_editor):
    _run(apps, schema_editor, PROFILE_IDS, TARGETS, APPROVAL_KEYS)


def backwards(apps, schema_editor):
    _run(
        apps,
        schema_editor,
        {new: old for old, new in PROFILE_IDS.items()},
        {new: old for old, new in TARGETS.items()},
        {new: old for old, new in APPROVAL_KEYS.items()},
    )


class Migration(migrations.Migration):
    dependencies = [("system_settings", "0048_google_antigravity_cli_label")]
    operations = [
        # Nur der Name im Code ändert sich; die Spalten bleiben (kein Schemaeingriff in der Datenbank).
        migrations.SeparateDatabaseAndState(
            state_operations=[
                migrations.RenameField("systemsettings", "imac_worker_host", "worker_host"),
                migrations.AlterField(
                    model_name="systemsettings",
                    name="worker_host",
                    field=models.CharField(blank=True, db_column="imac_worker_host", default="", max_length=255),
                ),
                migrations.RenameField(
                    "systemsettings", "imac_idle_threshold_minutes", "worker_idle_threshold_minutes"
                ),
                migrations.AlterField(
                    model_name="systemsettings",
                    name="worker_idle_threshold_minutes",
                    field=models.PositiveIntegerField(db_column="imac_idle_threshold_minutes", default=15),
                ),
            ],
            database_operations=[],
        ),
        migrations.RunPython(forwards, backwards),
    ]
