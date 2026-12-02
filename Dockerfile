FROM python:3.12-slim

# bluez gives the container a bluetoothctl client; it talks to the HOST's BlueZ
# over the mounted D-Bus socket (see docker-compose.yml). Harmless if unused.
RUN apt-get update \
 && apt-get install -y --no-install-recommends bluez \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY pyproject.toml README.md ./
COPY marquee ./marquee
RUN pip install --no-cache-dir ".[all]"

RUN useradd --system --uid 1000 --home /data marquee \
 && mkdir -p /data /config && chown marquee /data /config
USER marquee

ENV MARQUEE_CONFIG=/config/config.yaml \
    MARQUEE_DATA_DIR=/data \
    PYTHONUNBUFFERED=1

EXPOSE 8080
VOLUME ["/data"]
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s \
  CMD python -c "import urllib.request,sys; urllib.request.urlopen('http://127.0.0.1:8080/api/health', timeout=3)" || exit 1

CMD ["marquee"]
