# Linux amd64. Keep the base image digest locked and use a pinned, signed vendor RPM snapshot.
FROM public.ecr.aws/amazonlinux/amazonlinux:2023.12.20261210.0-minimal@sha256:7947ffab94047b754b4a0d487d3423e31ffe098cf404162145d6b0f3ff3ddace AS runtime-deps
# Keep the vendor RPM database, signatures, package changelogs/licenses, and CA roots.
# AWS ALAS2023-2026-3561 covers Python; ALAS2023-2026-3657 covers the Expat update.
RUN dnf --releasever=2023.12.20261218 --setopt=amazonlinux.gpgcheck=1 --setopt=amazonlinux.repo_gpgcheck=1 --setopt=amazonlinux.skip_if_unavailable=0 --setopt=install_weak_deps=0 -y \
      install python3.13-3.13.18-1.amzn2023.0.2 python3.13-libs-3.13.18-1.amzn2023.0.2 expat-2.11.0-1.amzn2023.0.2 ca-certificates libstdc++ && \
    dnf clean all && \
    rpm -qf /usr/bin/python3.13 && \
    test "$(rpm -q --qf '%{NAME}-%{VERSION}-%{RELEASE}.%{ARCH}' expat)" = 'expat-2.11.0-1.amzn2023.0.2.x86_64' && \
    python3.13 -c 'import ssl, sqlite3, sys, pyexpat; assert sys.version_info[:3] == (3, 13, 18); assert pyexpat.version_info == (2, 11, 0); print(ssl.OPENSSL_VERSION, sqlite3.sqlite_version, pyexpat.EXPAT_VERSION)' && \
    ln -s /usr/bin/python3.13 /usr/local/bin/python

FROM runtime-deps AS dependency-tools
RUN dnf --releasever=2023.12.20261218 --setopt=amazonlinux.gpgcheck=1 --setopt=amazonlinux.repo_gpgcheck=1 --setopt=amazonlinux.skip_if_unavailable=0 --setopt=install_weak_deps=0 -y install python3.13-pip && \
    dnf clean all

FROM dependency-tools AS dependencies-headless
WORKDIR /build
COPY requirements.txt ./
RUN umask 022 && python -m pip install --no-cache-dir --no-deps --require-hashes --only-binary=:all: --no-compile --target=/opt/packages -r requirements.txt

FROM dependency-tools AS dependencies-ui
WORKDIR /build
COPY requirements-ui.registry.txt requirements-ui.wheel.txt ./
RUN umask 022 && python -m pip install --no-cache-dir --no-deps --require-hashes --only-binary=:all: --no-compile --target=/opt/packages -r requirements-ui.registry.txt
COPY vendor/gateway-ui/streamlit-1.66.1+gateway.local1-py3-none-any.whl vendor/gateway-ui/streamlit-1.66.1+gateway.local1-py3-none-any.whl
RUN --network=none umask 022 && python -m pip install --no-index --no-cache-dir --no-deps --require-hashes --only-binary=:all: --no-compile --target=/opt/packages -r requirements-ui.wheel.txt

FROM runtime-deps AS runtime-base
ARG SOURCE_REVISION=uncommitted
LABEL org.opencontainers.image.title="AI Gateway Multi-Node" \
      org.opencontainers.image.description="Self-hosted FastAPI inference routing with bounded Cloudflare Workers AI and Ollama fallback" \
      org.opencontainers.image.source="https://github.com/hzjanuary/ai-gateway-multi-node" \
      org.opencontainers.image.licenses="MIT" \
      org.opencontainers.image.revision=$SOURCE_REVISION
RUN python -c 'import importlib.util; assert importlib.util.find_spec("pip") is None' && \
    command -v getent >/dev/null && ! getent passwd 10001 && ! getent group 10001 && \
    printf '%s\n' 'gateway:x:10001:' >> /etc/group && \
    printf '%s\n' 'gateway:x:10001:10001:gateway:/home/gateway:/sbin/nologin' >> /etc/passwd && \
    mkdir -p /var/lib/gateway /home/gateway && \
    chown 10001:10001 /var/lib/gateway /home/gateway && \
    chmod 0700 /var/lib/gateway /home/gateway
WORKDIR /app
ENV PYTHONPATH=/opt/packages:/app PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    HOME=/home/gateway GATEWAY_CONFIG_DIR=/var/lib/gateway
COPY gateway /app/gateway
COPY LICENSE NOTICE /app/
COPY licenses /app/third-party-licenses
COPY --chmod=755 scripts/gateway /usr/local/bin/gateway
USER 10001:10001
EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=3s --start-period=5s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=2).close()"]
ENTRYPOINT ["gateway"]
CMD ["serve"]

FROM runtime-base AS runtime-ui
COPY --from=dependencies-ui /opt/packages /opt/packages

FROM runtime-base AS runtime-headless
COPY --from=dependencies-headless /opt/packages /opt/packages
ARG INSTALL_UI=false
RUN test "$INSTALL_UI" = false || (printf '%s\n' 'Use --target runtime-ui and supply the verified wheel' >&2; exit 1)
