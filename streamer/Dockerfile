FROM debian:bookworm-slim

ENV DEBIAN_FRONTEND=noninteractive \
    DISPLAY=:99

RUN apt-get update && apt-get install -y --no-install-recommends \
    chromium \
    xvfb \
    pulseaudio \
    alsa-utils \
    libasound2-plugins \
    ffmpeg \
    ca-certificates \
    curl \
    dbus \
    dbus-x11 \
    fonts-liberation \
    fonts-noto-color-emoji \
    procps \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY bg-music.mp3 /app/bg-music.mp3
COPY stream.sh /app/stream.sh
RUN sed -i 's/\r$//' /app/stream.sh && chmod +x /app/stream.sh

ENTRYPOINT ["/app/stream.sh"]
