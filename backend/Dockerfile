# syntax=docker/dockerfile:1
# Multi-arch compatible (linux/amd64, linux/arm64 - Oracle Cloud Ampere ready)
FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

COPY requirements.txt .
RUN pip install --upgrade pip && pip install -r requirements.txt

COPY . .

RUN mkdir -p /app/audio_cache

EXPOSE 8000

CMD ["sh", "-c", "uvicorn main:app --host ${BACKEND_HOST:-0.0.0.0} --port ${BACKEND_PORT:-8000}"]
