# Wächter und kikokon doctor. Bau aus dem Wurzelverzeichnis des Repos:
#   docker build -f deploy/waechter/Dockerfile -t kikokon-waechter --build-arg CI_COMMIT_SHA=$(git rev-parse HEAD) tools/kikokon-doctor
# Beide Architekturen: docker buildx build --platform linux/amd64,linux/arm64 ... (Cross-Compile, ohne Emulation)
# Programm für den Docker-Rechner aus dem Image holen: siehe README.md

FROM --platform=$BUILDPLATFORM ghcr.io/rust-cross/cargo-zigbuild:0.25.1@sha256:e98041d7748fa23021dc2ceabd710cf86548bdec7e934da7cc6c152f15566e69 AS build
ARG TARGETARCH
WORKDIR /src
RUN apt-get update -qq && apt-get install -y --no-install-recommends file
COPY Cargo.toml Cargo.lock ./
COPY src ./src
RUN set -eu; \
    case "$TARGETARCH" in \
        amd64) target=x86_64-unknown-linux-musl ;; \
        arm64) target=aarch64-unknown-linux-musl ;; \
        *) echo "Nicht unterstützt: $TARGETARCH" >&2; exit 1 ;; \
    esac; \
    cargo zigbuild --release --locked --target "$target"; \
    cp "target/$target/release/kikokon" /kikokon; \
    cd /usr/local/cargo/registry/src/*/; \
    find . -maxdepth 2 -type f \( -iname 'license*' -o -iname 'copying*' -o -iname 'notice*' \) \
        -exec install -D -m 0644 {} /licenses/rust/{} \;

# Commit und Baudatum erst nach dem Übersetzen anhängen: Weiter oben würde jeder Commit alles neu übersetzen. Das Programm
# liest die Zeile am Ende der eigenen Datei (src/stand.rs) und lässt sie beim Vergleich zweier Programme weg.
ARG CI_COMMIT_SHA=
RUN printf '\nKIKOKON-STAND commit=%s datum=%s\n' "${CI_COMMIT_SHA:-unbekannt}" "$(date -u +%F)" >> /kikokon

# Buildx prüft das jeweilige Ergebnis für amd64 und arm64 vor der Übernahme ins Image.
RUN set -eu; \
    linkage=$(file -b /kikokon); \
    case "$linkage" in \
        *"statically linked"*|*"static-pie linked"*) ;; \
        *) echo "$TARGETARCH: kikokon ist nicht statisch gelinkt: $linkage" >&2; exit 1 ;; \
    esac

# busybox bringt eine Shell mit, damit die Konsole in Portainer funktioniert.
FROM busybox:1.38.0-musl@sha256:d08c8fa1bd2ff48a2e28bab531d5076edf66eed42730a526557206210ebe529c
COPY --from=build /etc/ssl/certs/ca-certificates.crt /etc/ssl/certs/ca-certificates.crt
COPY --from=build /kikokon /usr/local/bin/kikokon
COPY LICENSE /usr/share/doc/kikokon/
COPY --from=build /licenses/ /usr/share/doc/kikokon/
# Im Container immer nur lesend, unabhängig von der übrigen Konfiguration.
ENV KIKOKON_DOCTOR_READONLY=1
USER 65534:65534
EXPOSE 9109
HEALTHCHECK --interval=30s --timeout=5s --start-period=5s CMD ["nc", "-z", "127.0.0.1", "9109"]
ENTRYPOINT ["/usr/local/bin/kikokon"]
CMD ["waechter"]
