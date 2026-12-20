FROM --platform=$BUILDPLATFORM node:22-bookworm-slim AS web
WORKDIR /build/web
COPY web/package.json web/package-lock.json ./
RUN npm ci
COPY web/build.mjs ./
COPY web/src/ ./src/
RUN npm run build

FROM python:3.12-slim-bookworm AS dependencies
WORKDIR /app
RUN apt-get update \
    && apt-get install -y --no-install-recommends build-essential libjpeg-dev zlib1g-dev \
    && rm -rf /var/lib/apt/lists/*
RUN python -m venv /opt/mooncord
COPY pyproject.toml LICENSE ./
COPY mooncord/ ./mooncord/
# Defaults, locales and assets are loaded relative to the source tree.
RUN /opt/mooncord/bin/pip install --no-cache-dir -e .

FROM python:3.12-slim-bookworm
ENV PATH="/opt/mooncord/bin:$PATH" \
    HOME=/home/mooncord \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    MALLOC_ARENA_MAX=2 \
    NO_COLOR=1
WORKDIR /app
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg graphicsmagick tini \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --uid 1000 mooncord \
    && chmod a+x /home/mooncord \
    && install -d -o mooncord -g mooncord /config /home/mooncord/printer_data/logs
COPY --from=dependencies /opt/mooncord/ /opt/mooncord/
COPY --from=dependencies /app/ /app/
COPY scripts/configs/ ./scripts/configs/
COPY scripts/mooncord_full.cfg ./scripts/mooncord_full.cfg
COPY assets/ ./assets/
COPY locales/ ./locales/
COPY moonraker/ ./moonraker/
COPY --from=web /build/web/dist/index.html ./web/dist/index.html

USER mooncord
STOPSIGNAL SIGINT
ENTRYPOINT ["/usr/bin/tini", "--", "mooncord"]
CMD ["/config"]
