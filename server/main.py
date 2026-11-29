"""FastAPI app: upload a recording, poll a bounded background job, read the report.
Reuses app/transcribe.py (FFmpeg + faster-whisper) and app/evaluate.py (rubric + Groq). Keys stay server-side."""
from __future__ import annotations

import logging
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
from envfile import load_env_file, secret_file_status               # noqa: E402
from server.jobs import Busy, JobManager                            # noqa: E402

MAX_UPLOAD_MB = int(os.environ.get("MAX_UPLOAD_MB", "200"))   # configured limit; larger sizes are untested
ALLOWED_SUFFIXES = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v", ".mp3", ".m4a", ".wav", ".ogg", ".flac"}
WHISPER_MODEL = os.environ.get("WHISPER_MODEL", "small")


def _err(status: int, code: str, message: str, retryable: bool = False) -> JSONResponse:
    return JSONResponse(status_code=status, content={"error": {"code": code, "message": message, "retryable": retryable}})


def _flag(name: str) -> bool:
    load_env_file()
    return os.environ.get(name, "").strip().lower() in {"1", "true", "yes", "on"}


def cloud_only() -> bool:
    """CLOUD_ONLY: FFmpeg -> Deepgram -> Groq only. Local Whisper is refused by the API and hidden in the UI."""
    return _flag("CLOUD_ONLY")


def deepgram_enabled() -> bool:
    """Cloud transcription is on when CLOUD_ONLY is set, or ENABLE_DEEPGRAM is set. A key alone is NOT enough."""
    return cloud_only() or _flag("ENABLE_DEEPGRAM")


def missing_config() -> list[tuple[str, list[str]]]:
    """Cloud-only mode: providers that are not configured, as (provider, env var names). Never secret values."""
    if not cloud_only():
        return []
    load_env_file()
    miss = []
    if not os.environ.get("DEEPGRAM_API_KEY"):
        miss.append(("transcription (Deepgram)", ["DEEPGRAM_API_KEY"]))
    provider = E.scorer_provider()
    if provider == "anthropic":
        if not os.environ.get("ANTHROPIC_API_KEY"):
            miss.append(("scoring (Anthropic)", ["ANTHROPIC_API_KEY"]))
    elif provider == "groq":
        names = [n for n in ("GROQ_API_KEY", "GROQ_MODEL") if not os.environ.get(n)]
        if names:
            miss.append(("scoring (Groq)", names))
    else:
        miss.append((f"scoring (unknown provider '{provider}')", ["SCORER"]))
    return miss


def _transcribe(path: Path, backend: str = "whisper") -> dict:
    """Local faster-whisper by default; Deepgram (cloud, sends audio) only when enabled by configuration AND selected."""
    if cloud_only() and backend != "deepgram":                  # cloud image: local Whisper is not installed
        raise T.TranscriptionError("transcriber_not_available", "Local transcription is not available on this server.")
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
    miss = missing_config()
    for provider, names in miss:                        # fail clearly in the log; uploads are refused with a 503
        logging.getLogger("review").error("cloud-only mode: %s is not configured; set %s", provider, ", ".join(names))
    if miss:                                            # names and booleans only, never values or file contents
        st = secret_file_status()
        logging.getLogger("review").error(
            "secret file diagnostics: present=%s readable=%s error=%s key names found=%s used=%s",
            st["present"], st["readable"], st["error"], st["keys_found"] or "none", st["used"] or "none")
    yield
    if manager:
        manager.shutdown()


app = FastAPI(title="Class quality review", lifespan=lifespan)


def _install_cors(application: FastAPI) -> list[str]:
    """Allow a separately hosted frontend (for example Firebase Hosting) to call this API from the browser.
    Off unless CORS_ORIGINS is set (comma-separated exact origins); no credentials, no wildcard."""
    load_env_file()
    origins = [o.strip().rstrip("/") for o in (os.environ.get("CORS_ORIGINS") or "").split(",") if o.strip() and o.strip() != "*"]
    if origins:
        from fastapi.middleware.cors import CORSMiddleware
        application.add_middleware(CORSMiddleware, allow_origins=origins, allow_methods=["GET", "POST"],
                                   allow_headers=["*"], allow_credentials=False, max_age=600)
    return origins


_install_cors(app)


@app.get("/api/health")
def health():
    E.load_env_file()
    provider = E.scorer_provider()
    scoring = bool(os.environ.get("ANTHROPIC_API_KEY")) if provider == "anthropic" else \
        bool(provider == "groq" and os.environ.get("GROQ_API_KEY") and os.environ.get("GROQ_MODEL"))
    dg_available = deepgram_enabled() and DG.configured()
    miss = [p for p, _ in missing_config()]
    return {"ok": True, "scoring_configured": scoring, "scorer": provider,
            "deepgram_enabled": deepgram_enabled(), "deepgram_configured": DG.configured(),
            "deepgram_available": dg_available, "max_upload_mb": MAX_UPLOAD_MB,
            "cloud_only": cloud_only(), "ready": not miss, "missing": miss, "secret_file": secret_file_status(),
            "transcribers": ["deepgram"] if cloud_only() else (["whisper", "deepgram"] if dg_available else ["whisper"])}


@app.post("/api/reviews", status_code=202)
async def create_review(file: UploadFile = File(...), transcriber: str | None = Form(None)):
    m = get_manager()
    miss = missing_config()
    if miss:                                              # cloud-only and a provider is not configured: fail clearly
        return _err(503, "service_not_configured",
                    "This server is not fully set up: " + " and ".join(p for p, _ in miss)
                    + (" are" if len(miss) > 1 else " is") + " not configured. Please contact the administrator.")
    if transcriber is None:
        transcriber = "deepgram" if cloud_only() else "whisper"
    if cloud_only() and transcriber == "whisper":
        return _err(400, "transcriber_not_available", "Local transcription is not available on this server.")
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
