# Multi-stage build for React 19 + Vite frontend
FROM --platform=$BUILDPLATFORM docker.io/library/node:22-alpine@sha256:83d923b3c7447fd998cbada9d918d67f64efc7375a104f4ce681f0e8cd496400 AS builder

WORKDIR /app

COPY frontend/package*.json ./
# Install dependencies
RUN npm ci --legacy-peer-deps --no-audit --no-fund

COPY frontend/ ./
# Versionsnummer (TW-503): einzige Quelle backend/VERSION, vite.config.ts liest ../backend/VERSION.
COPY backend/VERSION /backend/VERSION

# TW-442: Eine lokale .env darf auch in keiner Builder-Schicht liegen.
RUN test ! -e /app/.env

ARG VITE_APP_COMMIT=""
ENV VITE_APP_COMMIT=${VITE_APP_COMMIT}

# Build production assets
RUN npm run build

# Nginx Production Stage (Supports both Portainer Port 80 and OpenShift Restricted UID on Port 8080)
FROM docker.io/library/nginx:alpine@sha256:25a0ee122bb000ec1286aa01f6dd34c8e01fb1a2c730e723398c513093cdc2c8

ARG VITE_APP_COMMIT=""
LABEL org.opencontainers.image.revision=${VITE_APP_COMMIT}

ENV BACKEND_UPSTREAM=http://backend:8000 \
    NGINX_ENVSUBST_FILTER=BACKEND_UPSTREAM

COPY --from=builder /app/dist /usr/share/nginx/html
COPY docker/nginx.conf /etc/nginx/templates/default.conf.template
# Läuft beim Start, nachdem das nginx-Image default.conf aus der Vorlage erzeugt hat (Skript 20).
COPY docker/nginx-port-80.sh /docker-entrypoint.d/25-nginx-port-80.sh
COPY docker/nginx-login-proxy.sh /docker-entrypoint.d/26-nginx-login-proxy.sh
COPY docker/nginx-base-path.sh /docker-entrypoint.d/27-nginx-base-path.sh
# Nur auf Wunsch: eigener Container als Brücke zu einem Portal (docs/installation/organisation.md, Abschnitt 8)
COPY docker/portal-bridge.sh /portal-bridge.sh

# OpenShift arbitrary UID compatibility (GID 0 write permissions)
RUN chgrp -R 0 /var/cache/nginx /var/run /var/log/nginx /etc/nginx/conf.d && \
    chmod -R g=u /var/cache/nginx /var/run /var/log/nginx /etc/nginx/conf.d && \
    sed -i 's|^pid[[:space:]].*|pid /tmp/nginx.pid;|' /etc/nginx/nginx.conf && \
    grep -q '^pid /tmp/nginx.pid;' /etc/nginx/nginx.conf && \
    sed -i 's/\r$//' /docker-entrypoint.d/25-nginx-port-80.sh /docker-entrypoint.d/26-nginx-login-proxy.sh /docker-entrypoint.d/27-nginx-base-path.sh /portal-bridge.sh && \
    chmod 755 /docker-entrypoint.d/25-nginx-port-80.sh /docker-entrypoint.d/26-nginx-login-proxy.sh /docker-entrypoint.d/27-nginx-base-path.sh /portal-bridge.sh

# Benutzer nginx mit Gruppe 0. Port 80 ist unter Docker auch ohne root frei, sonst bleibt 8080 (nginx-port-80.sh).
USER 101:0

EXPOSE 80 8080

CMD ["nginx", "-g", "daemon off;"]
