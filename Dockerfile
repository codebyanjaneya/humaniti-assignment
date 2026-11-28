# syntax=docker/dockerfile:1
# Production image: React UI + FastAPI served from ONE process on ONE origin.
# One process matters because jobs and transcripts are held in memory.
# No credentials, no organiser files and no .env are copied in (see .dockerignore); pass settings at run time.

# ---- 1. build the React UI -------------------------------------------------------------------
FROM node:22-alpine AS ui
WORKDIR /ui
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/index.html frontend/tsconfig.json frontend/vite.config.ts ./
COPY frontend/src ./src
RUN npm run build

# ---- 2. runtime ------------------------------------------------------------------------------
FROM python:3.12-slim-bookworm
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 \
    HF_HOME=/opt/hf WHISPER_MODEL=small MAX_UPLOAD_MB=200
RUN apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg \
 && rm -rf /var/lib/apt/lists/*
WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
# Bake the local Whisper model into the image (public weights) so the first request needs no download.
RUN python -c "from faster_whisper import download_model; download_model('${WHISPER_MODEL}')" \
 && chmod -R a+rX /opt/hf
COPY app ./app
COPY server ./server
COPY --from=ui /ui/dist ./frontend/dist
RUN useradd --system --uid 10001 --no-create-home app
USER app
# Offline at run time: the model is already in the image.
ENV HF_HUB_OFFLINE=1
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=4).status==200 else 1)"
# Exactly one worker: never add --workers (in-memory jobs would not be shared).
CMD ["python", "-m", "uvicorn", "server.main:app", "--host", "0.0.0.0", "--port", "8000"]
