FROM python:3.13-alpine
# No RUN steps: the image builds for every architecture without emulation.
COPY --chown=10001:10001 docker/data /data
COPY pipower5_monitor /app/pipower5_monitor
WORKDIR /app
# SQLITE_TMPDIR: long histories need temporary files, and only /data is writable in a read-only container.
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PM_DB=/data/pipower5-monitor.db SQLITE_TMPDIR=/data
USER 10001:10001
VOLUME /data
EXPOSE 8765
HEALTHCHECK --interval=60s --timeout=5s --start-period=30s \
  CMD ["python3", "-c", "import os,urllib.request as u; u.urlopen('http://127.0.0.1:%s/healthz' % os.environ.get('PM_PORT', '8765'), timeout=4)"]
ENTRYPOINT ["python3", "-m", "pipower5_monitor"]
