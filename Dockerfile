# Build Tonearm's upsampling engine (Rust) in its own stage
FROM rust:1-slim AS dsp
WORKDIR /src
COPY dsp ./dsp
RUN cd dsp && cargo build --release

FROM python:3.12-slim

RUN apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY server ./server
COPY --from=dsp /src/dsp/target/release/tonearm-dsp /usr/local/bin/tonearm-dsp

ENV TONEARM_DOCKER=1 \
    TONEARM_MUSIC=/music \
    TONEARM_DATA=/data \
    TONEARM_PORT=8686
VOLUME ["/data"]
EXPOSE 8686

CMD ["python", "-m", "server.main"]
