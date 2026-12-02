FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PADEL_WATCHER_CONFIG=/data/config.toml

RUN useradd --create-home --uid 10001 watcher
WORKDIR /app
COPY padel_watcher.py .

USER watcher
VOLUME ["/data"]
ENTRYPOINT ["python", "/app/padel_watcher.py"]
CMD ["run"]
