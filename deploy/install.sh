#!/bin/sh
# Neuinstallation von KIKokon mit docker/docker-compose.yml (docs/installation.md, Abschnitt 3.4).
# Braucht nur Docker mit Compose und openssl. Bestehende Installationen erkennt das Skript und lässt sie unverändert.
set -eu
umask 077
unset CDPATH

ordner=$(cd "$(dirname "$0")/.." && pwd)
compose_datei=$ordner/docker/docker-compose.yml
env_datei=$(dirname "$ordner")/kikokon.env
registry=ghcr.io/kikokon
tag=$(tr -d '\r\n' < "$ordner/backend/VERSION")
temp=
forgejo_mitliefern=
datenbank=sqlite
# Dienste, die dieser Aufruf vorab gestartet hat und die noch zu keiner gespeicherten Installation gehören.
eigene=
netz_neu=
sperre=

fehler() {
    echo "[KIKokon] $*" >&2
    exit 1
}

hilfe() {
    cat <<EOF
Aufruf: deploy/install.sh [Optionen]

  --env-file DATEI     Ablage der Einstellungen und Geheimnisse (Vorgabe: kikokon.env neben dem Klon)
  --registry ADRESSE   Quelle der Images (Vorgabe: $registry)
  --tag VERSION        Version der Images (Vorgabe: $tag)
  --help               Diese Hilfe
EOF
}

compose() {
    docker compose --env-file "$1" -f "$compose_datei" "$2" "$3" $4
}

compose_aelter_als() {
    [ "$haupt" -lt 2 ] || { [ "$haupt" -eq 2 ] && [ "$neben" -lt "$1" ]; }
}

pruefe_voraussetzungen() {
    for programm in docker openssl; do
        command -v "$programm" >/dev/null 2>&1 || fehler "$programm fehlt. Bitte installieren und das Skript erneut starten."
    done
    version=$(docker compose version --short 2>/dev/null) || fehler "Docker Compose fehlt. Nötig ist das Plugin ab Version 2.20."
    version=${version#v}
    haupt=${version%%.*}
    rest=${version#*.}
    neben=${rest%%.*}
    case "$haupt$neben" in
        *[!0-9]* | "") fehler "Die Version von Docker Compose ist nicht lesbar. Nötig ist Version 2.20 oder neuer." ;;
    esac
    if compose_aelter_als 20; then
        fehler "Docker Compose $haupt.$neben ist zu alt. Nötig ist Version 2.20 oder neuer."
    fi
}

ist_eigen() {
    case " $eigene " in *" $1 "*) ;; *) return 1 ;; esac
}

# Ändert nichts. Wird vor den Fragen und noch einmal direkt vor dem Speichern aufgerufen, falls inzwischen ein zweiter Aufruf
# fertig geworden ist.
pruefe_neuinstallation() {
    volumes=$(docker volume ls --format '{{.Name}}' 2>/dev/null) &&
        container=$(docker ps -a --format '{{.Names}} {{.Label "com.docker.compose.project"}}/{{.Label "com.docker.compose.service"}}' \
            2>/dev/null) ||
        fehler "Der Docker-Dienst ist nicht erreichbar. Läuft er, und darf dieser Benutzer ihn verwenden?"
    grund=
    if [ -e "$env_datei" ] || [ -L "$env_datei" ]; then grund="die Datei $env_datei"; fi
    for name in kikokon_data kikokon_pgdata kikokon_doctor kikokon_forgejo; do
        ! ist_eigen "$name" || continue
        if printf '%s\n' "$volumes" | grep -Fqx "$name"; then grund="das Volume $name"; fi
    done
    for name in kikokon-backend kikokon-frontend kikokon-postgres kikokon-forgejo kikokon-watchtower; do
        ! ist_eigen "$name" || continue
        if printf '%s\n' "$container" | grep -q "^$name "; then grund="der Container $name"; fi
    done
    # Compose nennt das Projekt nach dem Ordner „docker“ und würde gleichnamige Dienste ersetzen, auch wenn der Container anders heißt.
    # Ein fremder Dienst „forgejo“ stört nur, wenn wir selbst einen starten.
    for name in backend frontend postgres watchtower ${forgejo_mitliefern:+forgejo}; do
        ! ist_eigen "$name" || continue
        if printf '%s\n' "$container" | grep -q " docker/$name\$"; then grund="ein Container für docker/$name"; fi
    done
    [ -z "$grund" ] ||
        fehler "Es gibt schon eine bestehende Installation ($grund). Es wurde nichts geändert. Updates: docs/installation.md."
}

# Antwort in $antwort. Mit zweitem Argument verdeckt, damit ein Token nicht am Bildschirm steht.
frage() {
    printf '%s ' "$1"
    antwort=
    if [ -n "${2:-}" ] && [ -t 0 ]; then
        trap 'stty echo; exit 130' INT TERM HUP QUIT
        stty -echo
        read -r antwort || :
        stty echo
        trap 'exit 130' INT TERM HUP QUIT
        echo
    else
        read -r antwort || :
    fi
}

frage_git_server() {
    echo "KIKokon arbeitet mit einem Forgejo-Server."
    frage "Soll der Installer ein eigenes Forgejo mitinstallieren? Ohne Eingabe: nein. [j/N]"
    case "$antwort" in
        "" | [nN] | [nN]ein) frage_vorhandenes_forgejo ;;
        [jJ] | [jJ]a) forgejo_mitliefern=1; frage_neues_forgejo ;;
        *) fehler "Bitte mit j oder n antworten." ;;
    esac
}

frage_neues_forgejo() {
    # Ältere Versionen legen beim Start von Forgejo auch kikokon_data an. Nach einem Fehler bliebe es liegen.
    if compose_aelter_als 29; then
        fehler "Für das mitgelieferte Forgejo ist Docker Compose ab Version 2.29 nötig, installiert ist $haupt.$neben."
    fi
    echo "Browser, KIKokon und Worker müssen Forgejo unter derselben Adresse erreichen, deshalb nicht localhost."
    frage "Name oder IP-Adresse dieses Rechners im Netz:"
    pruefe_adresse "$antwort"
    adresse=$antwort
    frage "Port für Forgejo:"
    pruefe_port "$antwort"
    forgejo_port=$antwort
    [ "$forgejo_port" -ne 80 ] || fehler "Der Port ist ungültig. Port 80 braucht KIKokon."
    forgejo_url=http://$adresse:$forgejo_port
    frage "Name des Admin-Kontos in Forgejo:"
    pruefe_forgejo_name "$antwort"
    forgejo_admin=$antwort
    frage "Name der Organisation in Forgejo:"
    pruefe_forgejo_name "$antwort"
    forgejo_organisation=$antwort
    [ "$(echo "$forgejo_admin" | tr '[:upper:]' '[:lower:]')" != "$(echo "$forgejo_organisation" | tr '[:upper:]' '[:lower:]')" ] ||
        fehler "Der Name ist ungültig. Konto und Organisation brauchen verschiedene Namen."
}

pruefe_adresse() {
    case "$1" in
        "" | -* | .* | *[!A-Za-z0-9.-]* | [lL][oO][cC][aA][lL][hH][oO][sS][tT] | 127.* | 0.0.0.0)
            fehler "Die Adresse ist ungültig. Erlaubt ist ein Name oder eine IPv4-Adresse ohne http:// und Port, nicht localhost." ;;
    esac
}

pruefe_port() {
    case "$1" in
        "" | 0* | *[!0-9]* | ??????*) fehler "Der Port ist ungültig. Erlaubt ist 1 bis 65535." ;;
    esac
    [ "$1" -le 65535 ] || fehler "Der Port ist ungültig. Erlaubt ist 1 bis 65535."
}

frage_datenbank() {
    echo "Datenbank: 1 = SQLite (für die meisten richtig), 2 = PostgreSQL mitinstallieren, 3 = vorhandener PostgreSQL-Server"
    frage "Auswahl, ohne Eingabe 1:"
    case "$antwort" in
        "" | 1) return ;;
        2) datenbank=mitgeliefert; return ;;
        3) datenbank=extern ;;
        *) fehler "Bitte mit 1, 2 oder 3 antworten." ;;
    esac
    echo "Datenbank und Benutzer müssen dort schon angelegt sein, die Datenbank leer. Der Installer legt am Server nichts an."
    echo "Erlaubt sind in Namen Buchstaben, Ziffern, _ und -, im Passwort außerdem . ~ ! * + ="
    frage "Name oder IP-Adresse des Datenbankservers:"
    pruefe_adresse "$antwort"
    db_host=$antwort
    frage "Port des Datenbankservers:"
    pruefe_port "$antwort"
    db_port=$antwort
    frage_datenbankkonto KIKokon
    db_name=$konto_datenbank db_benutzer=$konto_benutzer db_passwort=$antwort
    [ -n "$forgejo_mitliefern" ] || return 0
    frage_datenbankkonto Forgejo
    forgejo_db_name=$konto_datenbank forgejo_db_benutzer=$konto_benutzer forgejo_db_passwort=$antwort
    [ "$forgejo_db_name" != "$db_name" ] || fehler "Der Name ist ungültig. KIKokon und Forgejo brauchen getrennte Datenbanken."
}

# Antworten in $konto_datenbank, $konto_benutzer und $antwort (Passwort).
frage_datenbankkonto() {
    frage "Name der Datenbank für $1:"
    pruefe_datenbankname "$antwort"
    konto_datenbank=$antwort
    frage "Benutzer für die Datenbank von $1:"
    pruefe_datenbankname "$antwort"
    konto_benutzer=$antwort
    frage "Passwort für diesen Benutzer (Eingabe bleibt unsichtbar):" verdeckt
    # Das Passwort steht unverändert in DATABASE_URL, deshalb keine Zeichen mit Sonderbedeutung.
    case "$antwort" in
        "" | *[!A-Za-z0-9._~!*+=-]*)
            fehler "Das Passwort ist ungültig. Erlaubt sind Buchstaben, Ziffern und . _ ~ ! * + = -" ;;
    esac
}

pruefe_datenbankname() {
    case "$1" in
        "" | [!A-Za-z0-9_]* | *[!A-Za-z0-9_-]*)
            fehler "Der Name ist ungültig. Erlaubt sind Buchstaben, Ziffern, Unterstrich und Bindestrich." ;;
    esac
}

pruefe_forgejo_name() {
    case "$1" in
        "" | [!A-Za-z0-9]* | *[!A-Za-z0-9._-]*)
            fehler "Der Name ist ungültig. Erlaubt sind Buchstaben, Ziffern, Punkt, Unterstrich und Bindestrich." ;;
    esac
}

frage_vorhandenes_forgejo() {
    echo "Beide Angaben lassen sich später in $env_datei ergänzen."
    frage "Adresse des Forgejo-Servers (leer = später):"
    forgejo_url=${antwort%/}
    forgejo_token=
    case "$forgejo_url" in
        "") return ;;
        *[!A-Za-z0-9._~:/%-]* ) fehler "Die Adresse ist ungültig. Erlaubt ist http(s)://Name[:Port][/Pfad] ohne Zugangsdaten." ;;
        http://?* | https://?*) ;;
        *) fehler "Die Adresse ist ungültig. Sie muss mit http:// oder https:// beginnen." ;;
    esac
    frage "Forgejo-Token (Eingabe bleibt unsichtbar, leer = später):" verdeckt
    forgejo_token=$antwort
    case "$forgejo_token" in
        *[!A-Za-z0-9._-]*) fehler "Das Token ist ungültig. Erlaubt sind Buchstaben, Ziffern, Punkt, Unterstrich und Bindestrich." ;;
    esac
}

geheimnis() {
    wert=$(openssl rand -hex 32) && [ "${#wert}" -eq 64 ] || fehler "openssl konnte kein Geheimnis erzeugen."
}

schreibe_env() {
    temp=$(mktemp "$env_datei.XXXXXX") || fehler "In $(dirname "$env_datei") kann nicht geschrieben werden."
    postgres_passwort=
    if [ "$datenbank" = mitgeliefert ]; then
        geheimnis
        postgres_passwort=$wert
        db_benutzer=kikokon db_passwort=$wert db_host=postgres db_port=5432 db_name=kikokon
        geheimnis
        forgejo_db_name=forgejo forgejo_db_benutzer=forgejo forgejo_db_passwort=$wert
    fi
    profile=${postgres_passwort:+postgres}
    if [ -n "$forgejo_mitliefern" ]; then profile=${profile:+$profile,}forgejo; fi
    {
        echo "# Erzeugt von deploy/install.sh. Enthält Geheimnisse: nicht weitergeben, nicht einchecken, gut sichern."
        echo "# Alle möglichen Werte: deploy/compose.env.example"
        echo "KIKOKON_IMAGE_REGISTRY=$registry"
        echo "KIKOKON_IMAGE_TAG=$tag"
        echo "KIKOKON_PROFILE=heimserver"
        echo "# Erst nach dem Anlegen des Admin-Kontos auf 0.0.0.0 stellen, damit andere Geräte KIKokon erreichen."
        echo "KIKOKON_BIND_HOST=127.0.0.1"
        echo "GIT_SERVER=forgejo"
        echo "FORGEJO_BASE_URL=$forgejo_url"
        if [ -n "$forgejo_mitliefern" ]; then
            echo "# Mitgeliefertes Forgejo. FORGEJO_SECRET_KEY nie ändern."
            echo "FORGEJO_IMAGE_TAG=15"
            echo "FORGEJO_HTTP_PORT=$forgejo_port"
            echo "FORGEJO_BIND_HOST=0.0.0.0"
            if [ "$datenbank" != sqlite ]; then
                echo "FORGEJO_DB_TYPE=postgres"
                echo "FORGEJO_DB_HOST=$db_host:$db_port"
                echo "FORGEJO_DB_NAME=$forgejo_db_name"
                echo "FORGEJO_DB_USER=$forgejo_db_benutzer"
                echo "FORGEJO_DB_PASSWORD=$forgejo_db_passwort"
            fi
        else
            echo "FORGEJO_API_TOKEN=$forgejo_token"
        fi
        [ -z "$profile" ] || echo "COMPOSE_PROFILES=$profile"
        [ -z "$postgres_passwort" ] || echo "POSTGRES_PASSWORD=$postgres_passwort"
        if [ "$datenbank" != sqlite ]; then
            echo "DATABASE_URL=postgresql://$db_benutzer:$db_passwort@$db_host:$db_port/$db_name"
        fi
    } > "$temp"
    for name in DJANGO_SECRET_KEY KIKOKON_SECRETS_KEY WEBHOOK_SECRET ${forgejo_mitliefern:+FORGEJO_SECRET_KEY}; do
        geheimnis
        echo "$name=$wert" >> "$temp"
    done
}

# Nur lesend, im Image von KIKokon: Es enthält den Datenbanktreiber. Die Prüfung läuft im Standardnetz von Docker, der Betrieb
# später im eigenen Netz der Installation. Ein Server auf demselben Rechner muss deshalb beide zulassen.
# Die Angaben gehen über die Standardeingabe. Gibt aus, ob die Verbindung verschlüsselt ist.
pruefe_datenbank() {
    printf '%s\n' "$db_host" "$db_port" "$2" "$3" "$4" |
        docker run --rm -i --entrypoint python "$registry/kikokon-backend:$tag" -c '
import sys, psycopg
host, port, name, user, password = sys.stdin.read().split("\n")[:5]
try:
    db = psycopg.connect(host=host, port=port, dbname=name, user=user, password=password, connect_timeout=10)
    db.read_only = True
    if db.info.server_version < 140000:
        sys.exit("PostgreSQL ist zu alt, nötig ist Version 14 oder neuer.")
    if db.info.parameter_status("server_encoding") != "UTF8":
        sys.exit("Die Datenbank braucht die Kodierung UTF8.")
    if not db.execute("SELECT has_schema_privilege(current_user, current_schema(), $$CREATE$$)").fetchone()[0]:
        sys.exit("Der Benutzer darf dort keine Tabellen anlegen. Er muss Eigentümer der Datenbank sein.")
    if db.execute("SELECT count(*) FROM pg_tables WHERE schemaname = current_schema()").fetchone()[0]:
        sys.exit("Die Datenbank ist nicht leer.")
except psycopg.Error as error:
    sys.exit("Keine Verbindung: " + (str(error).strip().splitlines() or ["ohne Meldung"])[0])
print("require" if db.pgconn.ssl_in_use else "disable")
' || fehler "Die Datenbank für $1 lässt sich so nicht verwenden (Grund siehe oben). Es wurde nichts eingerichtet."
}

merke_netz() {
    [ -n "$eigene" ] || docker network ls --format '{{.Name}}' 2>/dev/null | grep -Fqx docker_default || netz_neu=1
}

# Eigene Datenbank und eigener Benutzer für Forgejo im mitgelieferten PostgreSQL.
richte_forgejo_datenbank_ein() {
    echo "Die Datenbank für Forgejo wird eingerichtet."
    merke_netz
    eigene="kikokon-postgres kikokon_pgdata postgres"
    compose "$temp" up -d postgres || fehler "PostgreSQL ließ sich nicht starten. Es wurde nichts eingerichtet."
    versuch=0
    # Über TCP: Während der ersten Einrichtung antwortet der Dienst nur am lokalen Socket.
    until docker exec kikokon-postgres pg_isready -q -h 127.0.0.1 -U kikokon -d kikokon >/dev/null 2>&1; do
        versuch=$((versuch + 1))
        if [ "$versuch" -ge 60 ]; then
            docker logs --tail 20 kikokon-postgres >&2 || :
            fehler "PostgreSQL antwortet nicht (Meldungen siehe oben). Es wurde nichts eingerichtet."
        fi
        sleep 2
    done
    docker exec -i kikokon-postgres psql -q -v ON_ERROR_STOP=1 -U kikokon -d kikokon <<EOF ||
CREATE ROLE forgejo LOGIN PASSWORD '$forgejo_db_passwort';
CREATE DATABASE forgejo OWNER forgejo ENCODING 'UTF8' TEMPLATE template0;
REVOKE ALL ON DATABASE forgejo FROM PUBLIC;
REVOKE ALL ON DATABASE kikokon FROM PUBLIC;
EOF
        fehler "Die Datenbank für Forgejo ließ sich nicht anlegen. Es wurde nichts eingerichtet."
}

forgejo_antwortet() {
    docker exec kikokon-forgejo curl -fsS -m 5 -o /dev/null http://127.0.0.1:3000/api/healthz >/dev/null 2>&1
}

# Startet Forgejo mit den Werten aus $temp und ergänzt dort das Token. Scheitert etwas, räumt aufraeumen alles wieder weg.
richte_forgejo_ein() {
    echo "Forgejo wird eingerichtet."
    merke_netz
    eigene="$eigene kikokon-forgejo kikokon_forgejo forgejo"
    compose "$temp" up -d forgejo || fehler "Forgejo ließ sich nicht starten. Ist Port $forgejo_port belegt? Es wurde nichts eingerichtet."
    versuch=0
    until forgejo_antwortet; do
        versuch=$((versuch + 1))
        if [ "$versuch" -ge 60 ]; then
            docker logs --tail 20 kikokon-forgejo >&2 || :
            fehler "Forgejo antwortet nicht (Meldungen siehe oben). Es wurde nichts eingerichtet."
        fi
        sleep 2
    done
    # Aus einem Container heraus geprüft, so wie später KIKokon zugreift.
    docker exec kikokon-forgejo curl -fsS -m 10 -o /dev/null "$forgejo_url/api/healthz" ||
        fehler "Container erreichen $forgejo_url nicht. Bitte Namen, DNS und Firewall prüfen oder die IP-Adresse angeben. Es wurde nichts eingerichtet."
    # Die E-Mail-Adresse ist in Forgejo Pflicht. .invalid gibt es nie wirklich, sie lässt sich später im Profil ändern.
    ausgabe=$(docker exec kikokon-forgejo forgejo admin user create --admin --username "$forgejo_admin" \
        --email "$forgejo_admin@kikokon.invalid" --random-password 2>&1) ||
        fehler "Forgejo hat das Konto $forgejo_admin abgelehnt, es wurde nichts eingerichtet: $(printf '%s\n' "$ausgabe" | sed -n '$p')"
    forgejo_passwort=$(printf '%s\n' "$ausgabe" | sed -n "s/^generated random password is '\(.*\)'\$/\1/p")
    [ -n "$forgejo_passwort" ] || fehler "Forgejo hat kein Startpasswort geliefert. Es wurde nichts eingerichtet."
    forgejo_token=$(docker exec kikokon-forgejo forgejo admin user generate-access-token --username "$forgejo_admin" \
        --token-name kikokon --scopes write:repository,write:issue,write:organization --raw 2>/dev/null | sed -n '$p')
    case "$forgejo_token" in
        "" | *[!A-Za-z0-9]*) fehler "Forgejo hat kein Zugangstoken geliefert. Es wurde nichts eingerichtet." ;;
    esac
    # Das Token geht über die Standardeingabe, damit es nicht in der Prozessliste steht.
    printf 'header = "Authorization: token %s"\n' "$forgejo_token" |
        docker exec -i kikokon-forgejo curl -fsS -m 30 -o /dev/null -K - -H 'Content-Type: application/json' \
            -d "{\"username\":\"$forgejo_organisation\",\"visibility\":\"private\"}" http://127.0.0.1:3000/api/v1/orgs ||
        fehler "Forgejo hat die Organisation $forgejo_organisation abgelehnt. Es wurde nichts eingerichtet."
    echo "FORGEJO_API_TOKEN=$forgejo_token" >> "$temp"
}

aufraeumen() {
    # Ein zweites Strg+C darf das Aufräumen nicht abbrechen.
    trap '' INT TERM HUP QUIT
    [ -z "$temp" ] || rm -f "$temp"
    if [ -n "$eigene" ]; then
        if ist_eigen forgejo; then
            docker rm -f -v kikokon-forgejo >/dev/null 2>&1 || :
            docker volume rm kikokon_forgejo >/dev/null 2>&1 || :
            [ "$datenbank" != extern ] ||
                echo "[KIKokon] In der Datenbank $forgejo_db_name können jetzt Tabellen von Forgejo liegen. Bitte vor dem nächsten Versuch leeren." >&2
        fi
        if ist_eigen postgres; then
            docker rm -f -v kikokon-postgres >/dev/null 2>&1 || :
            docker volume rm kikokon_pgdata >/dev/null 2>&1 || :
        fi
        [ -z "$netz_neu" ] || docker network rm docker_default >/dev/null 2>&1 || :
    fi
    [ -z "$sperre" ] || rmdir "$sperre" || :
}

# Über das Frontend geprüft: Damit antworten Oberfläche und Backend.
antwortet() {
    docker exec kikokon-frontend wget -q -T 5 -O /dev/null http://127.0.0.1:8080/api/v1/health >/dev/null 2>&1
}

warte_auf_kikokon() {
    echo "KIKokon startet. Das kann beim ersten Mal einige Minuten dauern."
    versuch=0
    until antwortet; do
        versuch=$((versuch + 1))
        [ "$versuch" -lt 60 ] || return 1
        sleep 5
    done
}

while [ $# -gt 0 ]; do
    case "$1" in
        --help) hilfe; exit 0 ;;
        --env-file | --registry | --tag)
            [ -n "${2:-}" ] || fehler "Für $1 fehlt der Wert."
            case "$1" in
                --env-file) env_datei=$2 ;;
                --registry) registry=${2%/} ;;
                --tag) tag=$2 ;;
            esac
            shift 2 ;;
        *) fehler "Unbekannte Option: $1 (Hilfe: deploy/install.sh --help)" ;;
    esac
done
case "$registry$tag" in *[!A-Za-z0-9._:/-]*) fehler "Registry oder Tag ist ungültig." ;; esac
[ -f "$compose_datei" ] || fehler "docker/docker-compose.yml fehlt. Bitte das Skript aus dem Klon von KIKokon starten."
[ -d "$(dirname "$env_datei")" ] || fehler "Der Ordner $(dirname "$env_datei") fehlt. Bitte zuerst anlegen."
env_datei=$(cd "$(dirname "$env_datei")" && pwd)/${env_datei##*/}
# Solange diese Datei liegt, ist die Installation nicht fertig und lässt sich fortsetzen.
offen=$env_datei.unvollstaendig

# Werte aus der Shell hätten in Compose Vorrang vor der Env-Datei.
for name in $(grep -v '^ *#' "$compose_datei" | tr '}' '\n' | sed -n 's/.*\${\([A-Z_]*\).*/\1/p' | sort -u) \
    COMPOSE_FILE COMPOSE_PROFILES COMPOSE_PROJECT_NAME; do
    unset "$name"
done

trap aufraeumen EXIT
trap 'exit 130' INT TERM HUP QUIT

pruefe_voraussetzungen
if [ -f "$offen" ] && [ -f "$env_datei" ]; then
    echo "Die begonnene Installation wird mit den Werten aus $env_datei fortgesetzt."
else
    pruefe_neuinstallation
    frage_git_server
    frage_datenbank
    schreibe_env
    echo "Images werden geladen."
    # Erst laden, dann speichern: Scheitert der Download, bleibt nichts zurück.
    compose "$temp" pull -q "backend frontend${postgres_passwort:+ postgres}${forgejo_mitliefern:+ forgejo}" ||
        fehler "Die Images ließen sich nicht laden. Es wurde nichts eingerichtet.
Sind Backend und Frontend für Version $tag unter $registry veröffentlicht? Fehlt ein Image, Weg A der Anleitung verwenden."
    # Ab hier darf nur ein Aufruf weitermachen, sonst räumte einer dem anderen Forgejo weg.
    mkdir "$env_datei.sperre" 2>/dev/null ||
        fehler "Ein anderer Aufruf richtet gerade KIKokon ein. Läuft keiner mehr, den Ordner $env_datei.sperre löschen und erneut starten."
    sperre=$env_datei.sperre
    pruefe_neuinstallation
    if [ "$datenbank" = extern ]; then
        echo "Die Datenbank wird geprüft."
        pruefe_datenbank KIKokon "$db_name" "$db_benutzer" "$db_passwort" >/dev/null
        if [ -n "$forgejo_mitliefern" ]; then
            verschluesselt=$(pruefe_datenbank Forgejo "$forgejo_db_name" "$forgejo_db_benutzer" "$forgejo_db_passwort") || exit 1
            echo "FORGEJO_DB_SSL_MODE=$verschluesselt" >> "$temp"
        fi
    fi
    if [ -n "$forgejo_mitliefern" ]; then
        [ "$datenbank" != mitgeliefert ] || richte_forgejo_datenbank_ein
        richte_forgejo_ein
        pruefe_neuinstallation
    fi
    # Env-Datei und Forgejo gehören ab jetzt zusammen: dazwischen kein Abbruch.
    trap '' INT TERM HUP QUIT
    : > "$offen"
    mv "$temp" "$env_datei"
    temp=
    eigene=
    trap 'exit 130' INT TERM HUP QUIT
    rmdir "$sperre" || :
    sperre=
    if [ -n "$forgejo_mitliefern" ]; then
        cat <<EOF

Forgejo läuft: $forgejo_url/ (im ganzen Netz erreichbar, ohne HTTPS)
  Konto: $forgejo_admin   Startpasswort: $forgejo_passwort
  Bitte jetzt notieren, es wird nicht gespeichert, und nach der Anmeldung ändern. Adresse und Zugangstoken sind in KIKokon schon eingetragen.

EOF
    fi
fi

# Läuft KIKokon nach einem früheren Abbruch schon, wird nichts neu gestartet oder aktualisiert.
antwortet || compose "$env_datei" up -d "" ||
    fehler "Der Start ist fehlgeschlagen. Oft ist Port 80 belegt, sonst hilft: docker logs kikokon-backend. Danach denselben Aufruf erneut starten."
warte_auf_kikokon ||
    fehler "KIKokon antwortet noch nicht. Ursache suchen mit: docker logs kikokon-backend. Danach denselben Aufruf erneut starten."
rm -f "$offen"

cat <<EOF

KIKokon läuft: http://localhost/ (nur auf diesem Rechner erreichbar)

Nächster Schritt: Seite öffnen und das Admin-Konto anlegen. Den Einrichtungscode zeigt
  docker exec kikokon-backend python manage.py write_protection --setup-code

Einstellungen und Geheimnisse: $env_datei
Bitte diese Datei sichern. Ohne sie sind verschlüsselt gespeicherte Zugangsdaten verloren.
KIKokon für andere Geräte öffnen: docs/installation.md, Abschnitt 3.4a
EOF
