# Kern-Worker für KIKokon. Bau aus diesem Ordner: docker build -t kikokon-worker .
# Beide Architekturen: docker buildx build --platform linux/amd64,linux/arm64 ... Rust wird dabei ohne Emulation übersetzt.

FROM --platform=$BUILDPLATFORM ghcr.io/rust-cross/cargo-zigbuild:0.25.1@sha256:e98041d7748fa23021dc2ceabd710cf86548bdec7e934da7cc6c152f15566e69 AS build
ARG TARGETARCH
WORKDIR /src
COPY Cargo.toml Cargo.lock ./
COPY src ./src
RUN set -eu; \
    case "$TARGETARCH" in \
        amd64) target=x86_64-unknown-linux-musl ;; \
        arm64) target=aarch64-unknown-linux-musl ;; \
        *) echo "Nicht unterstützt: $TARGETARCH" >&2; exit 1 ;; \
    esac; \
    cargo zigbuild --release --locked --target "$target"; \
    cp "target/$target/release/kikokon-worker" /kikokon-worker; \
    rm -rf target; \
    cd /usr/local/cargo/registry/src/*/; \
    find . -maxdepth 2 -type f \( -iname 'license*' -o -iname 'copying*' -o -iname 'notice*' \) \
        -exec install -D -m 0644 {} /licenses/rust/{} \;

FROM --platform=$BUILDPLATFORM docker.io/library/debian:trixie-slim@sha256:faa19aad47c2bab02ff384beff2e98af8a452d6a089015a639b502e123d48979 AS tools
ARG TARGETARCH
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates curl
WORKDIR /tools
RUN set -eu; \
    case "$TARGETARCH" in \
        amd64) arch=x64; \
            opencode=528ca8f31e1260ac12e3a1898227637fec5254fd0286f0b56dbe740b8ba87217; \
            gitleaks=551f6fc83ea457d62a0d98237cbad105af8d557003051f41f3e7ca7b3f2470eb ;; \
        arm64) arch=arm64; \
            opencode=0dfa90d9c80b232d017b6d14432306e47ed491eb9e99efdf2a8c2b4e261ee184; \
            gitleaks=e4a487ee7ccd7d3a7f7ec08657610aa3606637dab924210b3aee62570fb4b080 ;; \
        *) echo "Nicht unterstützt: $TARGETARCH" >&2; exit 1 ;; \
    esac; \
    github=https://github.com; \
    curl -fsSLo opencode.tgz "$github/anomalyco/opencode/releases/download/v2.6.7/opencode-linux-$arch.tar.gz"; \
    curl -fsSLo gitleaks.tgz "$github/gitleaks/gitleaks/releases/download/v8.30.1/gitleaks_8.30.1_linux_$arch.tar.gz"; \
    printf '%s  %s\n' "$opencode" opencode.tgz "$gitleaks" gitleaks.tgz | sha256sum -c -; \
    mkdir bin; \
    tar -xzf opencode.tgz -C bin opencode; \
    tar -xzf gitleaks.tgz -C bin gitleaks; \
    mkdir -p licenses/gitleaks licenses/opencode; \
    tar -xzf gitleaks.tgz -C licenses/gitleaks LICENSE; \
    curl -fsSLo licenses/opencode/LICENSE https://raw.githubusercontent.com/anomalyco/opencode/v2.6.7/LICENSE

FROM docker.io/library/debian:trixie-slim@sha256:faa19aad47c2bab02ff384beff2e98af8a452d6a089015a639b502e123d48979
RUN apt-get update \
    && apt-get install -y --no-install-recommends bash ca-certificates git libnss-wrapper openssh-client tini \
    && rm -rf /var/lib/apt/lists/* \
    && chmod 0111 /usr/bin/tini \
    && git config --system user.name "KIKokon-Worker" \
    && git config --system user.email "kikokon-worker@example.org" \
    && useradd --uid 10001 --home-dir /work/home --no-create-home --shell /bin/bash worker \
    && install -d -o worker -g 0 -m 0770 /work /work/home /work/repos /work/state
# OpenSSH bricht ab, wenn die Benutzer-ID nicht in /etc/passwd steht, etwa in OpenShift. Der Aufruf bekommt dann einen eigenen
# Eintrag, ohne dass /etc/passwd beschreibbar sein muss.
RUN printf '%s\n' \
        '#!/bin/sh' \
        'set -eu' \
        'if ! getent passwd "$(id -u)" > /dev/null; then' \
        '    umask 077' \
        '    echo "worker:x:$(id -u):$(id -g)::$HOME:/bin/bash" > "$HOME/.passwd.$$"' \
        '    mv "$HOME/.passwd.$$" "$HOME/.passwd"' \
        '    export LD_PRELOAD=libnss_wrapper.so NSS_WRAPPER_PASSWD="$HOME/.passwd" NSS_WRAPPER_GROUP=/etc/group' \
        'fi' \
        'exec /usr/bin/ssh "$@"' > /usr/local/bin/ssh \
    && chmod 0755 /usr/local/bin/ssh
COPY --from=tools --chown=root:root --chmod=0755 /tools/bin/ /usr/local/bin/
# Nur ausführbar, nicht lesbar: So sperrt der Kernel auch die Umgebung dieser Prozesse, in der die Geheimnisse stehen.
COPY --from=build --chmod=0111 /kikokon-worker /usr/local/bin/
COPY LICENSE THIRD_PARTY.md sbom.cdx.json /usr/share/doc/kikokon-worker/
COPY --from=build /licenses/ /usr/share/doc/kikokon-worker/
COPY --from=tools /tools/licenses/ /usr/share/doc/kikokon-worker/
# USER: Programme fragen den Namen dort ab, wenn die Benutzer-ID keinen Eintrag in /etc/passwd hat.
ENV HOME=/work/home USER=worker KIKOKON_WORKER_BIND=0.0.0.0:8099
USER 10001:10001
WORKDIR /work
VOLUME /work
EXPOSE 8099
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s CMD ["kikokon-worker", "healthcheck"]
ENTRYPOINT ["tini", "--", "kikokon-worker"]
ARG CI_COMMIT_SHA=""
LABEL org.opencontainers.image.revision=$CI_COMMIT_SHA
