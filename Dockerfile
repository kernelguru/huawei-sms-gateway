FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DATA_DIR=/app/data

WORKDIR /app

# Zeitzonen-Daten, damit TZ=Europe/Berlin wirkt (Zeitstempel im Logbuch)
RUN apt-get update && apt-get install -y --no-install-recommends tzdata \
    && rm -rf /var/lib/apt/lists/*

# Python-Abhaengigkeiten installieren (alle reines Python, kein Compiler noetig)
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Eigener Benutzer ohne Root-Rechte fuer die Anwendung
RUN useradd --system --uid 1000 --no-create-home --shell /usr/sbin/nologin gateway \
    && mkdir -p /app/data

# Anwendungs-Code kopieren
COPY --chmod=755 docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh
COPY app.py database.py huawei_client.py ./
COPY templates ./templates
COPY static ./static

# 5000: Web-UI/API, 1025: SMTP
EXPOSE 5000 1025

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:5000/healthz', timeout=4).status == 200 else 1)"

ENTRYPOINT ["docker-entrypoint.sh"]
CMD ["python", "app.py"]
