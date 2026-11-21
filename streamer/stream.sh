#!/usr/bin/env bash
set -euo pipefail

export DISPLAY=:99
export HOME=/root
export XDG_RUNTIME_DIR=/tmp/runtime-root
mkdir -p "${XDG_RUNTIME_DIR}"
chmod 700 "${XDG_RUNTIME_DIR}"

FRONTEND_URL="${FRONTEND_URL:-http://localhost:4200/?autoplay=1}"
YOUTUBE_RTMP_BASE="${YOUTUBE_RTMP_URL:-rtmp://a.rtmp.youtube.com/live2}"
STREAM_KEY="${YOUTUBE_STREAM_KEY:-}"
# 11 hours 45 minutes (42300 seconds) max per session to stay under YouTube's 12-hour VOD archiving limit
MAX_STREAM_DURATION_SEC="${MAX_STREAM_DURATION_SEC:-42300}"
ROTATION_PAUSE_SEC="${ROTATION_PAUSE_SEC:-180}"
CRASH_RESTART_PAUSE_SEC="${CRASH_RESTART_PAUSE_SEC:-5}"
BG_MUSIC_FILE="${BG_MUSIC_FILE:-/app/bg-music.mp3}"
BG_MUSIC_VOLUME="${BG_MUSIC_VOLUME:-0.15}"

echo "[streamer] Initializing 24/7 Solana Memecoin Live Streamer (1920x1080 @ 30fps, 11h45 cycle=${MAX_STREAM_DURATION_SEC}s)..."

# ------------------------------------------------------------------------------
# 0. Start D-Bus system daemon so Chromium does not spam dbus errors
# ------------------------------------------------------------------------------
mkdir -p /run/dbus
rm -f /run/dbus/pid
dbus-daemon --system --fork 2>/dev/null || true

# ------------------------------------------------------------------------------
# 1. Start PulseAudio virtual null-sink to capture Chromium audio (Edge-TTS + Alert Beeps)
# ------------------------------------------------------------------------------
rm -rf /tmp/pulse-* /var/run/pulse/* /root/.config/pulse 2>/dev/null || true
unset PULSE_SERVER

pulseaudio -D --exit-idle-time=-1 \
  --load="module-native-protocol-unix auth-anonymous=1 socket=/tmp/pulse-socket" \
  --load="module-null-sink sink_name=virtual_speaker sink_properties=device.description=Virtual_Speaker" \
  2>/dev/null || true
sleep 1

export PULSE_SERVER=unix:/tmp/pulse-socket
pactl set-default-sink virtual_speaker || true
pactl set-default-source virtual_speaker.monitor || true
echo "[streamer] PulseAudio sinks ready:"
pactl list short sinks || true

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
  --disk-cache-dir=/dev/null \
  --disk-cache-size=1 \
  --media-cache-size=1 \
  --no-first-run \
  "${FRONTEND_URL}" &
CHROMIUM_PID=$!
sleep 5

# ------------------------------------------------------------------------------
# 4. Auto-restarting FFmpeg RTMP stream loop (11h45m = 42300s cycle for YouTube VOD limit)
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
      --disable-notifications \
      --disable-translate \
      --no-first-run \
      "${FRONTEND_URL}" &
    CHROMIUM_PID=$!
    sleep 3
  fi

  echo "[streamer] Starting FFmpeg RTMP stream (max duration ${MAX_STREAM_DURATION_SEC}s / 11h45m) to ${YOUTUBE_RTMP_BASE}/****..."
  STREAM_START_TS=$(date +%s)
  FFMPEG_EXIT=0

  if [[ -f "${BG_MUSIC_FILE}" ]]; then
    echo "[streamer] Mixing local background music (${BG_MUSIC_FILE} at volume=${BG_MUSIC_VOLUME}) with automatic sidechain ducking for Edge-TTS..."
    timeout --signal=TERM --kill-after=10 "$((MAX_STREAM_DURATION_SEC + 15))" \
      ffmpeg -hide_banner -loglevel info \
        -thread_queue_size 1024 \
        -f x11grab -video_size 1920x1080 -framerate 30 -draw_mouse 0 -i :99.0 \
        -thread_queue_size 1024 \
        -f pulse -i virtual_speaker.monitor \
        -stream_loop -1 -i "${BG_MUSIC_FILE}" \
        -filter_complex "[2:a]volume=${BG_MUSIC_VOLUME}[bgm];[1:a]asplit=2[voice][sc];[bgm][sc]sidechaincompress=threshold=0.003:ratio=16:attack=50:release=1200:makeup=1[bgm_ducked];[voice][bgm_ducked]amix=inputs=2:duration=first:dropout_transition=2:normalize=0[aout]" \
        -map 0:v -map "[aout]" \
        -c:v libx264 -preset veryfast -pix_fmt yuv420p -r 30 \
        -b:v 4500k -maxrate 4500k -bufsize 9000k \
        -g 60 -keyint_min 60 \
        -c:a aac -b:a 128k -ar 44100 -ac 2 \
        -t "${MAX_STREAM_DURATION_SEC}" \
        -f flv "${YOUTUBE_RTMP_BASE}/${STREAM_KEY}" || FFMPEG_EXIT=$?
  else
    timeout --signal=TERM --kill-after=10 "$((MAX_STREAM_DURATION_SEC + 15))" \
      ffmpeg -hide_banner -loglevel info \
        -thread_queue_size 1024 \
        -f x11grab -video_size 1920x1080 -framerate 30 -draw_mouse 0 -i :99.0 \
        -thread_queue_size 1024 \
        -f pulse -i virtual_speaker.monitor \
        -c:v libx264 -preset veryfast -pix_fmt yuv420p -r 30 \
        -b:v 4500k -maxrate 4500k -bufsize 9000k \
        -g 60 -keyint_min 60 \
        -c:a aac -b:a 128k -ar 44100 -ac 2 \
        -t "${MAX_STREAM_DURATION_SEC}" \
        -f flv "${YOUTUBE_RTMP_BASE}/${STREAM_KEY}" || FFMPEG_EXIT=$?
  fi

  STREAM_ELAPSED_SEC=$(( $(date +%s) - STREAM_START_TS ))

  if (( STREAM_ELAPSED_SEC >= MAX_STREAM_DURATION_SEC - 30 )); then
    echo "[streamer] Reached 11h45m (${MAX_STREAM_DURATION_SEC}s) max stream duration (elapsed=${STREAM_ELAPSED_SEC}s). Entering ${ROTATION_PAUSE_SEC}-second rotation pause so YouTube cleanly ends the current broadcast before starting a new one..."
    sleep "${ROTATION_PAUSE_SEC}"
  else
    echo "[streamer] FFmpeg exited unexpectedly after ${STREAM_ELAPSED_SEC}s (exit=${FFMPEG_EXIT}). Fast-restarting in ${CRASH_RESTART_PAUSE_SEC} seconds..."
    sleep "${CRASH_RESTART_PAUSE_SEC}"
  fi
done
