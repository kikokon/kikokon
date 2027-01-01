"""TW-566: Gemeinsames Schreib-Passwort in ein aktives Admin-Konto überführen und entfernen."""
from django.conf import settings
from django.db import migrations


def migrate_write_password_to_admin_account(apps, schema_editor):
    from django.contrib.auth.hashers import is_password_usable

    SystemSettings = apps.get_model("system_settings", "SystemSettings")
    User = apps.get_model("auth", "User")
    UserProfile = apps.get_model("collaboration", "UserProfile")

    cfg = SystemSettings.objects.filter(pk=1).first()
    if cfg is None:
        return
    legacy_hash = (cfg.write_password_hash or "").strip()
    if not legacy_hash:
        return

    # Falls bereits ein aktives Admin-Konto mit eigenem Passwort besteht (z. B. nach TW-565),
    # wird dieses beibehalten und nur das veraltete gemeinsame Schreib-Passwort geleert.
    admin_profiles = UserProfile.objects.select_related("user").filter(role="ADMIN", user__is_active=True)
    existing_admin = None
    for profile in admin_profiles:
        if is_password_usable(profile.user.password):
            existing_admin = profile.user
            break

    if existing_admin is not None:
        if not (cfg.admin_username or "").strip():
            cfg.admin_username = existing_admin.username
        cfg.write_password_hash = ""
        cfg.save(update_fields=["admin_username", "write_password_hash"])
        return

    # Bestehende Instanz (z. B. 0.2.0) mit gemeinsamem Schreib-Passwort:
    # Passwort-Hash direkt in das Admin-Konto übernehmen, damit niemand ausgesperrt wird.
    target_username = (cfg.admin_username or "").strip() or "admin"
    user = User.objects.filter(username__iexact=target_username).first()
    if user is None:
        user = User.objects.create(
            username=target_username,
            password=legacy_hash,
            is_active=True,
            is_staff=True,
            is_superuser=True,
        )
    else:
        user.password = legacy_hash
        user.is_active = True
        user.is_staff = True
        user.is_superuser = True
        user.save(update_fields=["password", "is_active", "is_staff", "is_superuser"])

    profile = UserProfile.objects.filter(user=user).first()
    if profile is None:
        UserProfile.objects.create(
            user=user,
            display_name="Administrator" if user.username.lower() == "admin" else user.username,
            role="ADMIN",
            avatar_color="#4b5563",
        )
    else:
        changed = []
        if profile.role != "ADMIN":
            profile.role = "ADMIN"
            changed.append("role")
        if not (profile.display_name or "").strip():
            profile.display_name = "Administrator" if user.username.lower() == "admin" else user.username
            changed.append("display_name")
        if changed:
            profile.save(update_fields=changed)

    cfg.admin_username = user.username
    cfg.write_password_hash = ""
    cfg.save(update_fields=["admin_username", "write_password_hash"])


class Migration(migrations.Migration):
    dependencies = [
        ("system_settings", "0059_initial_admin_setup"),
        ("collaboration", "0003_alter_userprofile_role"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.RunPython(migrate_write_password_to_admin_account, migrations.RunPython.noop),
    ]
