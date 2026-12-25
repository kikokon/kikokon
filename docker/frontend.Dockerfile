# Multi-stage build for React 19 + Vite frontend
FROM --platform=$BUILDPLATFORM node:22-alpine@sha256:83d923b3c7447fd998cbada9d918d67f64efc7375a104f4ce681f0e8cd496400 AS builder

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
FROM nginx:alpine@sha256:25a0ee122bb000ec1286aa01f6dd34c8e01fb1a2c730e723398c513093cdc2c8

ARG VITE_APP_COMMIT=""
LABEL org.opencontainers.image.revision=${VITE_APP_COMMIT}

ENV BACKEND_UPSTREAM=http://backend:8000 \
    NGINX_ENVSUBST_FILTER=BACKEND_UPSTREAM

COPY --from=builder /app/dist /usr/share/nginx/html
COPY docker/nginx.conf /etc/nginx/templates/default.conf.template

# OpenShift arbitrary UID compatibility (GID 0 write permissions)
RUN chgrp -R 0 /var/cache/nginx /var/run /var/log/nginx /etc/nginx/conf.d && \
    chmod -R g=u /var/cache/nginx /var/run /var/log/nginx /etc/nginx/conf.d && \
    sed -i 's|/var/run/nginx.pid|/tmp/nginx.pid|g' /etc/nginx/nginx.conf

EXPOSE 80 8080

CMD ["nginx", "-g", "daemon off;"]
