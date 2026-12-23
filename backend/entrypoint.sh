#!/bin/sh
set -e

DATA_DIR="/app/data"
BACKUP_DIR="/app/data/backups"
DB_FILE="$DATA_DIR/db.sqlite3"

mkdir -p "$BACKUP_DIR"

# 0. Datenbank-Art aus den Django-Einstellungen (DATABASE_URL aus Umgebung oder config.yaml, TW-497).
#    Schlägt das fehl, gilt wie bisher SQLite; migrate meldet den eigentlichen Fehler.
DB_ENGINE=$(python -c "import os; os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings'); from django.conf import settings; print(settings.DATABASES['default']['ENGINE'])" 2>/dev/null | tail -n 1) || DB_ENGINE=""

# 1. Pre-Migration SQLite Backup (Schutz vor fehlerhaften Schema-Updates)
BACKUP_TARGET=""
if [ "$DB_ENGINE" = "django.db.backends.postgresql" ]; then
    # PostgreSQL: kein Datei-Backup im Container. Jede Migration läuft dort in einer eigenen Transaktion
    # (transaktionales DDL); scheitert sie, bleibt das Schema auf dem Stand der letzten erfolgreichen Migration.
    # Sicherung vor Updates per pg_dump (docs/INSTALLATION.md, Abschnitt „Datenbank sichern“).
    echo "[KIKokon Guard] PostgreSQL aktiv: kein Datei-Backup, vor Updates pg_dump verwenden (docs/INSTALLATION.md)."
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
        echo "[KIKokon Guard] Bei Bedarf die letzte pg_dump-Sicherung einspielen (docs/INSTALLATION.md)."
    fi
    exit 1
fi

echo "[KIKokon Guard] Migrationen erfolgreich abgeschlossen."

# 3. Static Files sammeln (falls erforderlich)
python manage.py collectstatic --noinput 2>/dev/null || true

# 4. Gunicorn starten
BIND_PORT="${PORT:-8000}"
echo "[KIKokon Guard] Starte Gunicorn Application Server auf Port ${BIND_PORT}..."
exec gunicorn config.wsgi:application \
    --bind "0.0.0.0:${BIND_PORT}" \
    --workers 2 \
    --timeout 120 \
    --access-logfile - \
    --error-logfile -
