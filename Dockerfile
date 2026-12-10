# RCT Control – ein Dockerfile, zwei Ziele:
#   standalone     (Standard) – eigener Container für den Heimserver: docker compose up -d --build
#   homeassistant  – Image der Home-Assistant-App, gebaut von .github/workflows/homeassistant-app.yml
FROM python:3.13-slim AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_ROOT_USER_ACTION=ignore \
    TZ=Europe/Berlin \
    RCTCONTROL_BIND=0.0.0.0 \
    RCTCONTROL_PORT=8765 \
    RCTCONTROL_DATA=/data

# tzdata: Zeitpläne laufen in Ortszeit (TZ)
RUN apt-get update \
 && apt-get install -y --no-install-recommends tzdata \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt

COPY rctcontrol ./rctcontrol

EXPOSE 8765
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import os,urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"RCTCONTROL_PORT\",\"8765\")}/api/health', timeout=4)"

CMD ["python", "-m", "rctcontrol"]


# ---------------------------------------------------------------------------- Home-Assistant-App
# Der Supervisor startet das Image mit /data (Optionen, Einstellungen, Verlauf – wird mitgesichert)
# und setzt TZ passend zu Home Assistant. Die App läuft dort wie üblich als root, abgeschirmt durch
# AppArmor; /data gehört root. Erreichbar ist sie nur über Ingress (siehe rctcontrol/access.py).
FROM base AS homeassistant

ARG BUILD_VERSION=dev
LABEL io.hass.type="app" \
      io.hass.name="RCT Control" \
      io.hass.description="Lokale Steuerung für RCT-Power-Wechselrichter und -Batterien" \
      io.hass.url="https://github.com/lcsl90/RCT-Power-Control" \
      io.hass.version="${BUILD_VERSION}" \
      org.opencontainers.image.source="https://github.com/lcsl90/RCT-Power-Control"

ENV RCTCONTROL_HOMEASSISTANT=1


# ---------------------------------------------------------------------------- Heimserver (Standard)
FROM base AS standalone

# Ohne Root-Rechte laufen; /data gehört dem Dienstnutzer (benanntes Volume übernimmt das)
RUN useradd --uid 10001 --no-create-home --home-dir /app --shell /usr/sbin/nologin rct \
 && mkdir -p /data && chown rct:rct /data
USER rct
VOLUME ["/data"]
