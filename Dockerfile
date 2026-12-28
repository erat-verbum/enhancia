# syntax=docker/dockerfile:1.7

FROM node:24-bookworm-slim@sha256:57701ab7c5e907b8a28c043c4ae5dad66156fc2016bc05602f07d688cf2c0202 AS frontend
WORKDIR /build/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

FROM python:3.12-slim-bookworm@sha256:632b142d1919e68b62ff253ce73cec78dc0ea7ae7809f096f50e36311ac3d0b2

ARG ENHANCIA_UID=1000
ARG ENHANCIA_GID=1000
ARG ENHANCIA_VERSION=0.1.0
ARG VCS_REF=unknown

LABEL org.opencontainers.image.title="enhancia-server" \
      org.opencontainers.image.description="Orchestrator and web GUI for enhancia video processing workers" \
      org.opencontainers.image.source="https://github.com/erat-verbum/enhancia" \
      org.opencontainers.image.licenses="MIT" \
      org.opencontainers.image.version="${ENHANCIA_VERSION}" \
      org.opencontainers.image.revision="${VCS_REF}"

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    ENHANCIA_LIBRARY=/library \
    ENHANCIA_STATE=/state \
    ENHANCIA_HOST=0.0.0.0 \
    ENHANCIA_PORT=8090

RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY LICENSE ./LICENSE
COPY enhancia_server ./enhancia_server
COPY --from=frontend /build/enhancia_server/static ./enhancia_server/static

RUN groupadd --gid "${ENHANCIA_GID}" enhancia \
    && useradd --uid "${ENHANCIA_UID}" --gid enhancia --create-home --home-dir /home/enhancia enhancia \
    && mkdir -p /library /state \
    && chown -R enhancia:enhancia /library /state /app

USER enhancia
EXPOSE 8090
VOLUME ["/library", "/state"]

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import os, urllib.request; port = os.environ.get('ENHANCIA_PORT', '8090'); urllib.request.urlopen('http://127.0.0.1:' + port + '/api/state', timeout=3)"

CMD ["python", "-m", "enhancia_server"]
