# syntax=docker/dockerfile:1
ARG PYTHON_IMAGE=python:3.12-slim-bookworm@sha256:632b142d1919e68b62ff253ce73cec78dc0ea7ae7809f096f50e36311ac3d0b2

FROM ${PYTHON_IMAGE} AS build
ENV PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_NO_CACHE_DIR=1 UV_PROJECT_ENVIRONMENT=/app/.venv
WORKDIR /src
# Le secret facultatif « ca » sert derrière un proxy qui intercepte TLS.
RUN --mount=type=secret,id=ca,required=false \
    if [ -f /run/secrets/ca ]; then export PIP_CERT=/run/secrets/ca; fi; \
    pip install uv==0.11.32
COPY pyproject.toml uv.lock README.md LICENSE ./
COPY src ./src
RUN --mount=type=secret,id=ca,required=false \
    if [ -f /run/secrets/ca ]; then export SSL_CERT_FILE=/run/secrets/ca; fi; \
    uv sync --frozen --no-dev --no-editable --python-preference only-system

FROM ${PYTHON_IMAGE} AS runtime
LABEL org.opencontainers.image.title="DDL Bridge FR" \
      org.opencontainers.image.description="Indexeur DDL (Newznab) et addon Stremio" \
      org.opencontainers.image.source="https://github.com/cerede2000/DDL-Bridge"
ENV PATH="/app/.venv/bin:$PATH" PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN groupadd --system --gid 10001 bridge \
 && useradd --system --uid 10001 --gid bridge --home-dir /data --shell /usr/sbin/nologin bridge \
 && install -d -o bridge -g bridge -m 0700 /data /stream-cache \
 && install -d -m 0755 /config \
 && install -d -o bridge -g bridge -m 0755 /profiles
COPY --from=build /app/.venv /app/.venv
# Mention de droits et notices des composants tiers, livrées avec le programme.
COPY LICENSE THIRD_PARTY_NOTICES.md /app/
# Commit dont l'image est construite (« scripts/image.sh » et la CI le fournissent).
ARG REVISION=inconnue
LABEL org.opencontainers.image.revision="${REVISION}"
ENV DDL_BRIDGE_REVISION="${REVISION}"
USER 10001:10001
EXPOSE 8787
VOLUME ["/data"]
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 CMD ["ddl-bridge", "healthcheck"]
ENTRYPOINT ["ddl-bridge"]
CMD ["serve"]
