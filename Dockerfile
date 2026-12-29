# DocClean Studio Web — Linux single-team deployment image (no PySide6).
# Build from the repository root: docker build -t docclean-studio-web:local .
FROM python:3.12-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PYTHONUTF8=1 \
    DOCCLEAN_CONFIG_DIR=/data/config \
    DOCCLEAN_PROCESS_DIR=/data/process

WORKDIR /app

RUN groupadd --gid 10001 docclean \
    && useradd --uid 10001 --gid 10001 --create-home --home-dir /home/docclean --shell /usr/sbin/nologin docclean \
    && mkdir -p /data /app \
    && chown -R docclean:docclean /data /app

COPY requirements-web.txt /app/requirements-web.txt
RUN python -m pip install --no-cache-dir -r /app/requirements-web.txt

COPY --chown=docclean:docclean docclean /app/docclean

USER 10001:10001
# The container binds 0.0.0.0 because Docker port publishing requires it.
# Publish only to host loopback: -p 127.0.0.1:8765:8765 (see docs/Web使用与Linux部署.md).
WORKDIR /app
EXPOSE 8765
VOLUME ["/data"]
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8765/api/health', timeout=3)" || exit 1
ENTRYPOINT ["python", "-m", "docclean.web"]
CMD ["--host", "0.0.0.0", "--port", "8765", "--data", "/data", "--no-browser"]
