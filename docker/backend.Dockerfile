# Minimal Python 3.12 Slim base image optimized for ARM64 (Raspberry Pi) and OpenShift Enterprise
FROM python:3.12-slim-trixie@sha256:d348349087e79cfc52b4a3eda389c62ff9cee8f71f01cafb9e0f4e3e7eb70c14

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DEBIAN_FRONTEND=noninteractive \
    PIP_DEFAULT_TIMEOUT=120 \
    PIP_RETRIES=10

WORKDIR /app

# Install essential system dependencies (curl for healthcheck, pango for WeasyPrint,
# openssh-client für Container-Stages per SSH mit geprüftem Hostschlüssel, TW-205)
# Kein gcc/libc6-dev (TW-502): pip installiert nur Wheels (--only-binary=:all:), es wird nichts
# kompiliert; ohne die Compiler-Pakete fällt auch linux-libc-dev aus dem Image.
# Der signierte Debian-Snapshot fixiert auch alle transitiven APT-Abhängigkeiten.
# Historische Release-Dateien behalten ihre Signaturprüfung, aber kein Ablaufdatum.
RUN printf '%s\n' \
    'deb [check-valid-until=no signed-by=/usr/share/keyrings/debian-archive-keyring.gpg] https://snapshot.debian.org/archive/debian/20261220T000000Z/ trixie main' \
    'deb [check-valid-until=no signed-by=/usr/share/keyrings/debian-archive-keyring.gpg] https://snapshot.debian.org/archive/debian/20261220T000000Z/ trixie-updates main' \
    'deb [check-valid-until=no signed-by=/usr/share/keyrings/debian-archive-keyring.gpg] https://snapshot.debian.org/archive/debian-security/20261220T000000Z/ trixie-security main' \
    > /etc/apt/sources.list \
    && rm -f /etc/apt/sources.list.d/debian.sources \
    && apt-get update && apt-get install -y --no-install-recommends \
    curl=8.14.1-2+deb13u7 \
    openssh-client=1:10.0p1-7+deb13u4 \
    libpango-1.0-0=1.56.3-1 \
    libharfbuzz0b=10.2.0-1+deb13u1 \
    libpangoft2-1.0-0=1.56.3-1 \
    && rm -rf /var/lib/apt/lists/*

# Copy and install python dependencies
COPY requirements.lock requirements-organisation.lock ./
ARG BACKEND_REQUIREMENTS=requirements.lock
# Netzaussetzer zu PyPI (vor allem im emulierten arm64-Build) nicht gleich als Build-Fehler werten
RUN for i in 1 2 3; do \
      pip install --no-cache-dir --only-binary=:all: --require-hashes -r "$BACKEND_REQUIREMENTS" && break; \
      [ "$i" = 3 ] && exit 1; \
      echo "pip-Versuch $i fehlgeschlagen, neuer Versuch in 20 s"; sleep 20; \
    done

# Copy backend code
COPY . .

# TW-442: Eine lokale .env darf auch in keiner Builder-Schicht liegen.
RUN test ! -e /app/.env

# Fix CRLF line endings on entrypoint.sh and grant execute permissions
RUN sed -i 's/\r$//' /app/entrypoint.sh && \
    chmod +x /app/entrypoint.sh

# Create persistent folders and grant GID 0 write permissions for OpenShift Restricted SCC
RUN mkdir -p /app/data /app/data/backups /app/staticfiles && \
    python manage.py collectstatic --noinput 2>/dev/null || true && \
    chgrp -R 0 /app && \
    chmod -R g=u /app

# Commit-Kennung erst hier setzen: Stünde sie weiter oben, würde jeder Commit die apt- und
# pip-Schichten ungültig machen und sie müssten (für arm64 emuliert) jedes Mal neu gebaut werden.
ARG CI_COMMIT_SHA=""
ENV CI_COMMIT_SHA=${CI_COMMIT_SHA}

EXPOSE 8000

# Automated self-healing migration and server launch
ENTRYPOINT ["/app/entrypoint.sh"]
