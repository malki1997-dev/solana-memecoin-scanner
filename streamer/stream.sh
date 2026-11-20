#!/usr/bin/env bash
set -euo pipefail

export DISPLAY=:99
FRONTEND_URL="${FRONTEND_URL:-http://frontend:80/?autoplay=1}"
YOUTUBE_RTMP_BASE="${YOUTUBE_RTMP_URL:-rtmp://a.rtmp.youtube.com/live2}"
STREAM_KEY="${YOUTUBE_STREAM_KEY:-}"

echo "[streamer] Initializing 24/7 Solana Memecoin Live Streamer (1920x1080 @ 30fps)..."

# ------------------------------------------------------------------------------
# 1. Start PulseAudio virtual null-sink to capture Chromium audio (Edge-TTS + BGM)
# ------------------------------------------------------------------------------
rm -rf /tmp/pulse-* /var/run/pulse/* 2>/dev/null || true
pulseaudio -D --exit-idle-time=-1 --system=false --disallow-exit || true
sleep 1

pactl load-module module-null-sink sink_name=virtual_speaker sink_properties=device.description="Virtual_Speaker" || true
pactl set-default-sink virtual_speaker || true
pactl set-default-source virtual_speaker.monitor || true

# ------------------------------------------------------------------------------
# 2. Start Xvfb virtual framebuffer display (:99 at 1920x1080x24)
# ------------------------------------------------------------------------------
rm -f /tmp/.X99-lock
Xvfb :99 -screen 0 1920x1080x24 -ac +extension GLX +render -noreset &
XVFB_PID=$!
sleep 2

# ------------------------------------------------------------------------------
# 3. Launch Chromium in 1920x1080 Kiosk / Fullscreen mode with Autoplay enabled
# ------------------------------------------------------------------------------
echo "[streamer] Launching Chromium pointing to ${FRONTEND_URL}..."
chromium \
  --no-sandbox \
  --disable-dev-shm-usage \
  --disable-gpu \
  --disable-software-rasterizer \
  --kiosk \
  --start-fullscreen \
  --autoplay-policy=no-user-gesture-required \
  --window-size=1920,1080 \
  --window-position=0,0 \
  --hide-scrollbars \
  --disable-infobars \
  --disable-notifications \
  --disable-translate \
  --no-first-run \
  "${FRONTEND_URL}" &
CHROMIUM_PID=$!
sleep 4

# ------------------------------------------------------------------------------
# 4. Auto-restarting FFmpeg RTMP stream loop to YouTube Live
# ------------------------------------------------------------------------------
while true; do
  if [[ -z "${STREAM_KEY}" || "${STREAM_KEY}" == "your_youtube_stream_key_here" ]]; then
    echo "[streamer] WARNING: YOUTUBE_STREAM_KEY is not set. Waiting 30s before re-checking..."
    sleep 30
    STREAM_KEY="${YOUTUBE_STREAM_KEY:-}"
    continue
  fi

  # Ensure Xvfb and Chromium are still alive; restart if either crashed
  if ! kill -0 "${XVFB_PID}" 2>/dev/null; then
    echo "[streamer] Restarting Xvfb :99..."
    rm -f /tmp/.X99-lock
    Xvfb :99 -screen 0 1920x1080x24 -ac +extension GLX +render -noreset &
    XVFB_PID=$!
    sleep 2
  fi

  if ! kill -0 "${CHROMIUM_PID}" 2>/dev/null; then
    echo "[streamer] Restarting Chromium..."
    chromium \
      --no-sandbox \
      --disable-dev-shm-usage \
      --disable-gpu \
      --disable-software-rasterizer \
      --kiosk \
      --start-fullscreen \
      --autoplay-policy=no-user-gesture-required \
      --window-size=1920,1080 \
      --window-position=0,0 \
      --hide-scrollbars \
      --disable-infobars \
      --no-first-run \
      "${FRONTEND_URL}" &
    CHROMIUM_PID=$!
    sleep 3
  fi

  echo "[streamer] Starting FFmpeg RTMP stream to ${YOUTUBE_RTMP_BASE}/****..."
  ffmpeg -loglevel warning \
    -thread_queue_size 1024 \
    -f x11grab -video_size 1920x1080 -framerate 30 -draw_mouse 0 -i :99.0 \
    -thread_queue_size 1024 \
    -f pulse -i virtual_speaker.monitor \
    -c:v libx264 -preset veryfast -pix_fmt yuv420p -r 30 \
    -b:v 4500k -maxrate 4500k -bufsize 9000k \
    -g 60 -keyint_min 60 \
    -c:a aac -b:a 128k -ar 44100 -ac 2 \
    -f flv "${YOUTUBE_RTMP_BASE}/${STREAM_KEY}" || true

  echo "[streamer] FFmpeg process exited. Reconnecting in 5 seconds..."
  sleep 5
done
