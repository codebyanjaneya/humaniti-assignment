"""FastAPI app: upload a recording, poll a bounded background job, read the report.
Reuses app/transcribe.py (FFmpeg + faster-whisper) and app/evaluate.py (rubric + Groq). Keys stay server-side."""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))

from fastapi import FastAPI, File, Form, UploadFile                      # noqa: E402
from fastapi.responses import JSONResponse                          # noqa: E402
from fastapi.staticfiles import StaticFiles                         # noqa: E402

import evaluate as E                                                # noqa: E402
import transcribe as T                                              # noqa: E402
import transcribe_deepgram as DG                                    # noqa: E402
from envfile import load_env_file                                   # noqa: E402
from server.jobs import Busy, JobManager                            # noqa: E402

MAX_UPLOAD_MB = int(os.environ.get("MAX_UPLOAD_MB", "200"))   # configured limit; larger sizes are untested
ALLOWED_SUFFIXES = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v", ".mp3", ".m4a", ".wav", ".ogg", ".flac"}
WHISPER_MODEL = os.environ.get("WHISPER_MODEL", "small")


def _err(status: int, code: str, message: str, retryable: bool = False) -> JSONResponse:
    return JSONResponse(status_code=status, content={"error": {"code": code, "message": message, "retryable": retryable}})


def deepgram_enabled() -> bool:
    """Server configuration switch (ENABLE_DEEPGRAM). Off by default; a key being present is NOT enough."""
    load_env_file()
    return os.environ.get("ENABLE_DEEPGRAM", "").strip().lower() in {"1", "true", "yes", "on"}


def _transcribe(path: Path, backend: str = "whisper") -> dict:
    """Local faster-whisper by default; Deepgram (cloud, sends audio) only when enabled by configuration AND selected."""
    if backend == "deepgram":
        if not deepgram_enabled():                     # defence in depth: also guards retries and direct calls
            raise T.TranscriptionError("transcriber_disabled",
                                       "Cloud transcription is turned off on this server. Please use local transcription.")
        return DG.transcribe_deepgram(path)
    return T.transcribe(path, model_size=WHISPER_MODEL)


manager: JobManager | None = None


def get_manager() -> JobManager:
    global manager
    if manager is None:
        manager = JobManager(
            transcribe_fn=_transcribe,
            evaluate_fn=E.evaluate,
            upload_root=Path(tempfile.gettempdir()) / "humaniti-uploads")
    return manager


@asynccontextmanager
async def lifespan(app: FastAPI):
    get_manager()
    yield
    if manager:
        manager.shutdown()


app = FastAPI(title="Class quality review", lifespan=lifespan)


@app.get("/api/health")
def health():
    E.load_env_file()
    return {"ok": True, "scoring_configured": bool(os.environ.get("GROQ_API_KEY") and os.environ.get("GROQ_MODEL")),
            "deepgram_enabled": deepgram_enabled(), "deepgram_configured": DG.configured(),
            "deepgram_available": deepgram_enabled() and DG.configured(), "max_upload_mb": MAX_UPLOAD_MB}


@app.post("/api/reviews", status_code=202)
async def create_review(file: UploadFile = File(...), transcriber: str = Form("whisper")):
    m = get_manager()
    if transcriber not in ("whisper", "deepgram"):
        return _err(400, "invalid_transcriber", "Unknown transcription option. Please choose local or cloud transcription.")
    if transcriber == "deepgram" and not deepgram_enabled():
        return _err(400, "transcriber_disabled", "Cloud transcription is turned off on this server. Please use local transcription.")
    if transcriber == "deepgram" and not DG.configured():
        return _err(400, "transcriber_not_configured", "Cloud transcription is not configured on this server. Please use local transcription.")
    suffix = Path(file.filename or "").suffix.lower()     # the client filename is never used in a path
    if suffix not in ALLOWED_SUFFIXES:
        return _err(415, "unsupported_file_type",
                    "This file type is not supported. Please choose a video or audio recording (MP4, MOV, MKV, WebM, MP3, M4A or WAV).")
    job_id, workdir = m.new_workdir()
    path = workdir / f"recording{suffix}"
    limit, written = MAX_UPLOAD_MB * 1024 * 1024, 0
    try:
        with open(path, "wb") as out:
            while chunk := await file.read(1024 * 1024):
                written += len(chunk)
                if written > limit:
                    shutil.rmtree(workdir, ignore_errors=True)
                    return _err(413, "file_too_large", f"This recording is larger than the {MAX_UPLOAD_MB} MB limit. Please choose a smaller file.")
                out.write(chunk)
    except Exception:
        shutil.rmtree(workdir, ignore_errors=True)
        return _err(500, "upload_failed", "The upload could not be saved. Please try again.", retryable=True)
    try:
        m.submit(job_id, workdir, path, transcriber)
    except Busy:
        return _err(429, "server_busy", "The server is busy reviewing other recordings. Please try again in a minute.", retryable=True)
    return {"id": job_id}


@app.get("/api/reviews/{job_id}")
def get_review(job_id: str):
    job = get_manager().get(job_id)
    if job is None:
        return _err(404, "not_found", "This review has expired or does not exist. Please upload the recording again.")
    return job.public()


@app.post("/api/reviews/{job_id}/retry", status_code=202)
def retry_review(job_id: str):
    try:
        job = get_manager().retry(job_id)
    except Busy:
        return _err(429, "server_busy", "The server is busy reviewing other recordings. Please try again in a minute.", retryable=True)
    if job is None:
        return _err(409, "cannot_retry", "This review cannot be retried. Please upload the recording again.")
    return {"id": job.id}


_dist = ROOT / "frontend" / "dist"
if _dist.is_dir():                               # production: serve the built UI from the same origin
    app.mount("/", StaticFiles(directory=_dist, html=True), name="ui")
