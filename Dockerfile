# Tonearm server image. Published as ghcr.io/globadyne/tonearm (amd64 and arm64).

# The phone app's web build, served at /app (built once, on the build machine's own architecture)
FROM --platform=$BUILDPLATFORM node:22-slim AS web
WORKDIR /mobile
COPY mobile/package.json mobile/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY mobile ./
RUN CI=1 npx expo export --platform web

FROM python:3.12-slim

RUN apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY server ./server
COPY --from=web /mobile/dist ./mobile/dist

# The upsampling engine, prebuilt for this architecture by CI (dsp/bin)
ARG TARGETARCH
COPY dsp/bin/tonearm-dsp-linux-* /tmp/dsp/
RUN arch=$([ "$TARGETARCH" = "arm64" ] && echo arm64 || echo x64) \
 && install -m 755 /tmp/dsp/tonearm-dsp-linux-$arch /usr/local/bin/tonearm-dsp && rm -rf /tmp/dsp

ENV TONEARM_DOCKER=1 \
    TONEARM_MUSIC=/music \
    TONEARM_DATA=/data \
    TONEARM_PORT=8686 \
    HOME=/data \
    PUID=99 \
    PGID=100 \
    PYTHONUNBUFFERED=1
VOLUME ["/data"]
EXPOSE 8686/tcp 8687/udp

HEALTHCHECK --interval=60s --timeout=5s --start-period=60s \
  CMD python -c "import urllib.request,os;urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"TONEARM_PORT\",\"8686\")}/api/info',timeout=4)" || exit 1

COPY docker/entrypoint.sh /usr/local/bin/tonearm-entrypoint
RUN chmod 755 /usr/local/bin/tonearm-entrypoint
ENTRYPOINT ["/usr/local/bin/tonearm-entrypoint"]
CMD ["python", "-m", "server.main"]
