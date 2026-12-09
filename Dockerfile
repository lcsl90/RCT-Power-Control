# RCT Control – Container für den Heimserver
FROM python:3.13-slim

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

# Ohne Root-Rechte laufen; /data gehört dem Dienstnutzer (benanntes Volume übernimmt das)
RUN useradd --uid 10001 --no-create-home --home-dir /app --shell /usr/sbin/nologin rct \
 && mkdir -p /data && chown rct:rct /data
USER rct
VOLUME ["/data"]
EXPOSE 8765

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import os,urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"RCTCONTROL_PORT\",\"8765\")}/api/health', timeout=4)"

CMD ["python", "-m", "rctcontrol"]
