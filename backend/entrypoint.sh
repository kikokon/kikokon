#!/bin/sh
set -e

DATA_DIR="/app/data"
BACKUP_DIR="/app/data/backups"
DB_FILE="$DATA_DIR/db.sqlite3"

# 0a. root abgeben (TW-871). Unter Docker und Podman startet der Container als root, damit er die Rechte vorhandener
#     Daten-Volumes anpassen kann. Alles Weitere läuft als eigener Benutzer mit Gruppe 0, wie auf OpenShift.
#     Klappt das nicht, läuft KIKokon mit Warnung wie früher als root: Ein Update darf niemanden aussperren.
APP_UID=10001
PRIVATE_DIR=/run/kikokon

as_app() {
    setpriv --reuid "$APP_UID" --regid 0 --clear-groups --no-new-privs "$@"
}

# Alles, was der Start braucht, muss für den neuen Benutzer lesbar und beschreibbar sein.
can_write() {
    as_app sh -c '
        [ -d "$1" ] && [ -d "$1/backups" ] || exit 1
        for path in "$1" "$1/backups" "$1/logs" "$1"/db.sqlite3* "$1/.django_secret_key"; do
            [ -e "$path" ] || continue
            [ -r "$path" ] && [ -w "$path" ] || exit 1
            [ ! -d "$path" ] || [ -x "$path" ] || exit 1
        done' sh "$DATA_DIR"
}

# Dateien, die nur root lesen darf (etwa Compose-Secrets mit Modus 600), als private Kopie weitergeben.
share_file() {
    eval "path=\${$1:-}"
    [ -n "$path" ] && [ -f "$path" ] || return 0
    ! as_app test -r "$path" || return 0
    if mkdir -p "$PRIVATE_DIR" && install -m 0400 -o "$APP_UID" -g 0 "$path" "$PRIVATE_DIR/$1"; then
        export "$1=$PRIVATE_DIR/$1"
    else
        echo "[KIKokon Guard] Achtung: $1 ist für den Benutzer $APP_UID nicht lesbar und ließ sich nicht kopieren."
        return 1
    fi
}

if [ "$(id -u)" = 0 ]; then
    mkdir -p "$BACKUP_DIR"
    if as_app true 2>/dev/null; then
        # Nur was noch nicht passt, ohne Verknüpfungen zu folgen. Root darf danach weiter alles lesen und schreiben,
        # deshalb läuft auch ein älteres Image nach einem Rücksprung mit diesem Volume.
        find "$DATA_DIR" \( ! -user "$APP_UID" -o ! -group 0 \) -exec chown -h "$APP_UID:0" {} + || true
        find "$DATA_DIR" -type d ! -perm -u=rwx -exec chmod u+rwx {} + || true
        find "$DATA_DIR" -type f ! -perm -u=rw -exec chmod u+rw {} + || true
        if can_write && share_file KIKOKON_CONFIG_FILE && share_file KIKOKON_PROXY_SECRET_FILE && share_file KIKOKON_SECRETS_KEY_FILE; then
            export HOME=/tmp
            exec setpriv --reuid "$APP_UID" --regid 0 --clear-groups --no-new-privs "$0" "$@"
        fi
    fi
    echo "[KIKokon Guard] Achtung: Der Wechsel zum Benutzer $APP_UID ist nicht möglich, KIKokon läuft weiter als root."
    echo "[KIKokon Guard] Ursache ist meist ein Datenordner, dessen Rechte sich nicht ändern lassen (docs/installation.md, Abschnitt 3.13)."
fi

mkdir -p "$BACKUP_DIR"

# 0. Datenbank-Art aus den Django-Einstellungen (DATABASE_URL aus Umgebung oder config.yaml, TW-497).
#    Ohne lesbare Einstellungen bricht der Start hier ab (TW-763): Sonst entstünde bei jedem Neustart eine
#    SQLite-Sicherung, und die Rotation verdrängte die älteren.
read_db_engine() {
    python -c "import os; os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings'); from django.conf import settings; print(settings.DATABASES['default']['ENGINE'])"
}
DB_ENGINE=$(read_db_engine 2>/dev/null | tail -n 1) || DB_ENGINE=""
if [ -z "$DB_ENGINE" ]; then
    echo "[KIKokon Guard] Einstellungen nicht lesbar, Start abgebrochen (keine Sicherung, keine Migration):"
    read_db_engine || true
    exit 1
fi

# 1. Pre-Migration SQLite Backup (Schutz vor fehlerhaften Schema-Updates)
BACKUP_TARGET=""
if [ "$DB_ENGINE" = "django.db.backends.postgresql" ]; then
    # PostgreSQL: kein Datei-Backup im Container. Jede Migration läuft dort in einer eigenen Transaktion
    # (transaktionales DDL); scheitert sie, bleibt das Schema auf dem Stand der letzten erfolgreichen Migration.
    # Sicherung vor Updates per pg_dump (docs/installation.md, Abschnitt „Datenbank sichern“).
    echo "[KIKokon Guard] PostgreSQL aktiv: kein Datei-Backup, vor Updates pg_dump verwenden (docs/installation.md)."
elif [ -f "$DB_FILE" ]; then
    TIMESTAMP=$(date +%Y%m%d_%H%M%S)
    BACKUP_TARGET="$BACKUP_DIR/db_${TIMESTAMP}.sqlite3"
    echo "[KIKokon Guard] Erstelle Pre-Migration-Backup der Datenbank: $BACKUP_TARGET"
    cp "$DB_FILE" "$BACKUP_TARGET"

    # Behalte nur die letzten 7 Backups, um Plattenplatz auf dem Pi zu schonen
    echo "[KIKokon Guard] Rotiere alte Backups (behalte die 7 neuesten)..."
    ls -t "$BACKUP_DIR"/db_*.sqlite3 2>/dev/null | tail -n +8 | xargs -r rm -f
fi

# 2. Datenbank-Migration mit automatischem Rollback bei Fehlern
echo "[KIKokon Guard] Führe Django-Migrationen aus..."
if ! python manage.py migrate --noinput; then
    echo "=========================================================="
    echo " [KRITISCHER FEHLER] Django-Migration fehlgeschlagen!"
    echo "=========================================================="
    if [ -n "$BACKUP_TARGET" ] && [ -f "$BACKUP_TARGET" ]; then
        echo "[KIKokon Guard] Stelle letztes stabiles Backup wieder her..."
        cp -f "$BACKUP_TARGET" "$DB_FILE"
        echo "[KIKokon Guard] Backup wiederhergestellt."
    elif [ "$DB_ENGINE" = "django.db.backends.postgresql" ]; then
        echo "[KIKokon Guard] PostgreSQL: fehlgeschlagene Migration wurde zurückgerollt, frühere Migrationen dieses Laufs bleiben."
        echo "[KIKokon Guard] Bei Bedarf die letzte pg_dump-Sicherung einspielen (docs/installation.md)."
    fi
    exit 1
fi

echo "[KIKokon Guard] Migrationen erfolgreich abgeschlossen."

# 2b. Einmaligen Einrichtungscode im Container-Log ausgeben, falls noch kein Admin-Konto eingerichtet ist (TW-565)
python manage.py write_protection --ensure-setup-code

# 3. Static Files sammeln (falls erforderlich)
python manage.py collectstatic --noinput 2>/dev/null || true

# 3b. Ohne Watchtower gibt es keine automatischen Updates. Wer ein Token gesetzt hat, erwartet sie (TW-871).
if [ -n "${WATCHTOWER_API_TOKEN:-}" ] && [ -n "${WATCHTOWER_API_URL:-}" ]; then
    (
        sleep 60
        curl -s -o /dev/null --max-time 10 "$WATCHTOWER_API_URL" ||
            echo "[KIKokon Guard] Achtung: Watchtower antwortet nicht, Updates kommen nicht von selbst. Einschalten: COMPOSE_PROFILES=updates (docs/installation.md, Abschnitt 3.13)."
        exit 0
    ) &
fi

# 4. Gunicorn starten
#    Hinter einem Anmelde-Proxy können Rollen und Cookie sehr lang sein, deshalb dort 128 KiB je Kopfzeile, genauso viel wie
#    nginx (docker/nginx-login-proxy.sh). Sonst gilt der Standard von Gunicorn (TW-854).
HEADER_LIMIT=$(python -c "import os; os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings'); from django.conf import settings; print(131072 if settings.KIKOKON_TRUSTED_PROXIES else 8190)" 2>/dev/null | tail -n 1) || HEADER_LIMIT=""
BIND_PORT="${PORT:-8000}"
echo "[KIKokon Guard] Starte Gunicorn Application Server auf Port ${BIND_PORT}..."
exec gunicorn config.wsgi:application \
    --bind "0.0.0.0:${BIND_PORT}" \
    --workers 2 \
    --timeout 120 \
    --limit-request-field_size "${HEADER_LIMIT:-8190}" \
    --access-logfile - \
    --error-logfile -
