"""Konten zur Anmeldung über den Proxy (TW-797): Kennung, Name und E-Mail.

Die Kennung (z. B. ``sub``) bleibt gleich, auch wenn sich der Name ändert. Sie allein ordnet ein verknüpftes Konto zu.
Name und E-Mail werden nur angezeigt. ``config.auth`` ruft dieses Modul erst auf, wenn Adresse und Geheimnis des Proxys
stimmen.
"""
import logging
import re
import threading
from typing import Optional

from django.conf import settings
from django.contrib.auth.models import User
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.db.models import F

from apps.collaboration.models import UserProfile

logger = logging.getLogger(__name__)

SUBJECT_HEADER = "X-Forwarded-Subject"
NAME_HEADER = "X-Forwarded-Name"
EMAIL_HEADER = "X-Forwarded-Email"
MAX_NAME_LENGTH = 150
MAX_EMAIL_LENGTH = 254
# Sichtbares ASCII ohne Komma: Ein Komma entsteht durch einen doppelt gesendeten Header.
_SUBJECT = re.compile(r"[!-+\--~]{1,255}")
_EMAIL = re.compile(r"[^\s@,;<>\"]+@[^\s@,;<>\"]+")


class SubjectConflictError(ValueError):
    """Die Kennung gehört schon zu einem anderen Konto."""


def is_valid_subject(subject: str) -> bool:
    return _SUBJECT.fullmatch(subject) is not None


def clean_email(email: str) -> str:
    return email if len(email) <= MAX_EMAIL_LENGTH and _EMAIL.fullmatch(email) else ""


def subject_of(user: Optional[User]) -> str:
    return getattr(getattr(user, "profile", None), "proxy_subject", None) or ""


def find_by_subject(subject: str) -> Optional[User]:
    """Genauer Vergleich, auch bei Groß- und Kleinschreibung."""
    return User.objects.select_related("profile").filter(profile__proxy_subject=subject).first()


def may_link_on_visit(role: str, group_role: str) -> bool:
    """Einzige Ausnahme von „Verknüpfen nur durch ADMIN“, damit die Umstellung keinen Administrator aussperrt.

    Belegt der Proxy die Rolle ADMIN über eine Gruppe, dürfte die Person das Konto ohnehin selbst verknüpfen. Die Rolle aus
    dem Konto genügt nie: Sonst übernähme es, wer im Anmeldedienst seinen Namen ändert.
    """
    return role == "ADMIN" and group_role == "ADMIN"


def _admin_needs_link() -> bool:
    """Nur mit Schalter und ohne Admin-Gruppe hängt der Zugang der Administratoren an der Verknüpfung."""
    return bool(getattr(settings, "KIKOKON_PROXY_IDENTITY_HEADERS", False)) and "ADMIN" not in (
        getattr(settings, "KIKOKON_PROXY_GROUP_ROLES", None) or {}
    ).values()


def warn_if_no_admin_linked() -> bool:
    if not _admin_needs_link() or UserProfile.objects.filter(
        role="ADMIN", proxy_subject__isnull=False, user__is_active=True
    ).exists():
        return False
    logger.warning(
        "KIKOKON_PROXY_IDENTITY_HEADERS ist an, aber kein aktives Admin-Konto ist mit einer Kennung verknüpft und keine Gruppe "
        "vergibt die Rolle ADMIN. Über den Proxy kommt kein Administrator hinein. Im Backend-Container verknüpfen: "
        "python manage.py proxy_accounts --link <benutzername> <kennung> (docs/installation/organisation.md, Abschnitt 7). "
        "Mit KIKOKON_PROXY_ROLE_SOURCE=group und eigener Gruppenzuordnung stattdessen eine Gruppe der Rolle ADMIN zuordnen."
    )
    return True


def start_admin_check() -> None:
    """Prüft im Hintergrund des Serverprozesses: Eine langsame oder fehlende Datenbank hält den Start nicht auf."""
    if not _admin_needs_link():
        return

    def check() -> None:
        try:
            warn_if_no_admin_linked()
        except Exception as exc:
            logger.warning("Verknüpfung der Admin-Konten nicht geprüft: %s", type(exc).__name__)
        finally:
            connection.close()

    threading.Thread(target=check, name="proxy-admin-check", daemon=True).start()


def _serialise() -> None:
    """Erste Besuche nacheinander abarbeiten.

    Eine Änderung ohne Wirkung sperrt in PostgreSQL die Zeile und in SQLite das Schreiben bis zum Ende der Transaktion.
    Fehlt die Zeile noch, schützen weiter die eindeutigen Spalten.
    """
    from apps.system_settings.models import SystemSettings

    SystemSettings.objects.filter(pk=1).update(write_protection_enabled=F("write_protection_enabled"))


def _store_subject(user: User, subject: str) -> bool:
    """Trägt die Kennung nur ein, solange das Konto noch keine hat."""
    # Ein leeres Profil verdeckte sonst, dass ein Superuser ohne Profil als ADMIN zählt (write_protection).
    UserProfile.objects.get_or_create(user=user, defaults={"role": "ADMIN" if user.is_superuser else ""})
    return bool(UserProfile.objects.filter(user=user, proxy_subject__isnull=True).update(proxy_subject=subject))


def link_on_visit(user: User, subject: str, role: str, group_role: str) -> Optional[User]:
    """Verknüpft das gleichnamige Konto eines Administrators beim ersten Besuch, sonst None."""
    try:
        with transaction.atomic():
            _serialise()
            if may_link_on_visit(role, group_role) and _store_subject(user, subject):
                logger.warning("Proxy-Anmeldung: Admin-Konto %s beim ersten Besuch mit seiner Kennung verknüpft.", user.username)
    except IntegrityError:
        pass  # Die Kennung wurde gleichzeitig vergeben
    linked = find_by_subject(subject)
    return linked if linked is not None and linked.pk == user.pk else None


def create(username: str, subject: str, name: str, email: str) -> Optional[User]:
    """Legt beim ersten Besuch ein Konto ohne Passwort und ohne eigene Rolle an.

    None, wenn der Name inzwischen vergeben ist. Bei gleichzeitigen Anfragen derselben Person entsteht ein Konto.
    """
    from config.auth import KIKokonAuth

    try:
        with transaction.atomic():
            _serialise()
            existing = find_by_subject(subject)
            if existing is not None:
                return existing
            key = KIKokonAuth._lock_key(username)
            names = User.objects.values_list("username", flat=True)
            if any(KIKokonAuth._same_account(other, username) for other in names.iterator() if KIKokonAuth._lock_key(other) == key):
                return None
            user = User(username=username, email=email)
            user.set_unusable_password()
            user.save(force_insert=True)
            # Ohne Rolle: Zugang gibt weiter nur die Gruppe, bis ein ADMIN eine Rolle einträgt.
            UserProfile.objects.create(user=user, display_name=name, role="", proxy_subject=subject)
    except IntegrityError:
        return find_by_subject(subject)
    logger.info("Proxy-Anmeldung: Konto %s beim ersten Besuch angelegt.", username)
    return find_by_subject(subject)


def remember(user: User, name: str, email: str) -> None:
    """Speichert geänderte Anzeigewerte eines verknüpften Kontos. Scheitert das, bleibt der Zugang bestehen."""
    try:
        with transaction.atomic():
            if name and user.profile.display_name != name:
                UserProfile.objects.filter(user=user).update(display_name=name)
            if email and user.email != email:
                User.objects.filter(pk=user.pk).update(email=email)
    except DatabaseError as exc:
        logger.warning("Name oder E-Mail aus der Proxy-Anmeldung nicht gespeichert: %s", type(exc).__name__)


def set_subject(user: User, subject: str) -> None:
    """Verknüpft ein Konto mit einer Kennung, leer löst die Verknüpfung. Nur für ADMIN und die Kommandozeile."""
    subject = (subject or "").strip()
    if not subject:
        UserProfile.objects.filter(user=user).update(proxy_subject=None)
        return
    if not is_valid_subject(subject):
        raise ValueError("Die Kennung darf höchstens 255 Zeichen haben, ohne Leerzeichen, Komma und Umlaute.")
    taken = "Diese Kennung gehört schon zu einem anderen Konto."
    try:
        with transaction.atomic():
            other = find_by_subject(subject)
            if other is not None and other.pk != user.pk:
                raise SubjectConflictError(taken)
            UserProfile.objects.filter(user=user).update(proxy_subject=None)
            _store_subject(user, subject)
    except IntegrityError:
        raise SubjectConflictError(taken) from None
