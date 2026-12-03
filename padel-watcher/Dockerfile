FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PADEL_WATCHER_CONFIG=/data/config.toml \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright \
    HOME=/tmp

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
 && playwright install --with-deps chromium \
 && useradd --create-home --uid 10001 watcher
COPY padel_watcher.py .

USER watcher
VOLUME ["/data"]
HEALTHCHECK --interval=2m --timeout=30s --start-period=5m --retries=2 \
  CMD ["python", "/app/padel_watcher.py", "health"]
ENTRYPOINT ["python", "/app/padel_watcher.py"]
CMD ["run"]
