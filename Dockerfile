FROM python:3.12-slim

RUN apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY server ./server

ENV TONEARM_DOCKER=1 \
    TONEARM_MUSIC=/music \
    TONEARM_DATA=/data \
    TONEARM_PORT=8686
VOLUME ["/data"]
EXPOSE 8686

CMD ["python", "-m", "server.main"]
