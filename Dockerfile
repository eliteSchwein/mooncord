FROM python:3.12-slim

WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg tini \
    && rm -rf /var/lib/apt/lists/*

COPY . .

RUN pip install --no-cache-dir -e . \
    && useradd --create-home mooncord

USER mooncord

# Mount the directory containing mooncord.cfg at /config.
ENTRYPOINT ["/usr/bin/tini", "--", "mooncord"]
CMD ["/config"]
