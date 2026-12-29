# Web version: prepare chapters on the server, write them from a phone.
FROM python:3.12-slim

# ffmpeg does the splitting and the loudness measurement. Debian's build is
# LGPL, and it is installed here rather than bundled, so nothing GPL is
# redistributed in this image - see NOTICE.md.
RUN apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg tini \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements-web.txt .
RUN pip install --no-cache-dir -r requirements-web.txt

COPY abs_shokz ./abs_shokz
COPY webapp ./webapp
COPY assets ./assets
COPY LICENSE NOTICE.md README.md ./

# Settings, the download cache and prepared exports all live here, so one
# volume survives upgrades.
ENV ABS_SHOKZ_DATA=/data \
    XDG_CACHE_HOME=/data/cache \
    XDG_CONFIG_HOME=/data/config \
    PYTHONUNBUFFERED=1
RUN mkdir -p /data && useradd -u 1000 -m app && chown -R app /data /app
USER app
VOLUME ["/data"]
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/healthz',timeout=4).status==200 else 1)"

ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["uvicorn", "webapp.server:app", "--host", "0.0.0.0", "--port", "8000"]
