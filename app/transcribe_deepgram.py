"""Optional cloud transcription backend: FFmpeg audio extraction + Deepgram prerecorded API.

Output matches app/transcribe.py: {"ok", "segments": [{"id","start","end","text"}], ...} so the Groq evaluator and
the report UI work unchanged. The key is read from the environment / .env only and never printed or logged.
NOTE: this sends the extracted AUDIO to Deepgram. Use only where the data owner has approved it.
"""
from __future__ import annotations

import os
import tempfile
import time
from pathlib import Path

import httpx

import transcribe as T
from envfile import load_env_file

URL = "https://api.deepgram.com/v1/listen"
DEFAULT_MODEL = "nova-3"
TIMEOUT_S = 120.0


def configured() -> bool:
    load_env_file()
    return bool(os.environ.get("DEEPGRAM_API_KEY"))


def _scrub(text: str) -> str:
    k = os.environ.get("DEEPGRAM_API_KEY")
    return text.replace(k, "[REDACTED]") if k else text


def _segments(resp: dict) -> list[dict]:
    """Deepgram utterances -> stable segment IDs. Times come from the first and last word when available."""
    segs = []
    for u in resp.get("results", {}).get("utterances", []) or []:
        text = (u.get("transcript") or "").strip()
        if not text:
            continue
        words = u.get("words") or []
        start = float(words[0]["start"]) if words else float(u["start"])
        end = float(words[-1]["end"]) if words else float(u["end"])
        seg = {"id": f"seg-{len(segs) + 1:04d}", "start": round(start, 2), "end": round(end, 2), "text": text}
        confs = [float(w["confidence"]) for w in words if isinstance(w.get("confidence"), (int, float))]
        if confs:
            seg["conf"] = round(sum(confs) / len(confs), 3)       # mean word confidence (intelligibility proxy)
        segs.append(seg)
    return segs


def transcribe_deepgram(path: str | Path, model: str | None = None, language: str | None = None,
                        client: httpx.Client | None = None) -> dict:
    """Return the same dict shape as transcribe.transcribe(), or raise T.TranscriptionError."""
    load_env_file()
    key = os.environ.get("DEEPGRAM_API_KEY")
    if not key:
        raise T.TranscriptionError("transcriber_not_configured",
                                   "Cloud transcription is not configured on this server.")
    model = model or os.environ.get("DEEPGRAM_MODEL") or DEFAULT_MODEL
    language = language or os.environ.get("DEEPGRAM_LANGUAGE") or "en"
    path = Path(path)
    t0 = time.perf_counter()
    info = T.probe(path)
    with tempfile.TemporaryDirectory() as td:
        wav = Path(td) / "audio.wav"
        T.extract_audio(path, wav)
        t_extract = time.perf_counter() - t0
        vol = T.max_volume_db(wav)
        if vol is not None and vol < -60:           # never send silent audio to a paid service
            raise T.TranscriptionError("silent_audio", f"The audio track is silent (peak level {vol:.0f} dB). "
                                                       "Check that the recording captured sound.")
        audio = wav.read_bytes()
        try:
            levels = T.rms_levels(wav)
        except Exception:                                  # a measurement problem must never fail the review
            levels = None
    params = {"model": model, "smart_format": "true", "utterances": "true", "language": language}
    t1 = time.perf_counter()
    try:
        headers = {"Authorization": f"Token {key}", "Content-Type": "audio/wav"}
        if client is not None:
            r = client.post(URL, params=params, content=audio, headers=headers)
        else:
            with httpx.Client(timeout=TIMEOUT_S) as c:          # closed after the request
                r = c.post(URL, params=params, content=audio, headers=headers)
    except httpx.TimeoutException:
        raise T.TranscriptionError("transcriber_unavailable",
                                   "The cloud transcription service did not answer in time. Please try again.", retryable=True)
    except httpx.HTTPError as e:
        raise T.TranscriptionError("transcriber_unavailable",
                                   f"The cloud transcription service could not be reached ({type(e).__name__}). Please try again.",
                                   retryable=True)
    t_request = time.perf_counter() - t1
    if r.status_code in (401, 403):
        raise T.TranscriptionError("transcriber_auth_failed",
                                   "The cloud transcription service rejected this server's credentials. Please use local transcription.")
    if r.status_code == 402:
        raise T.TranscriptionError("transcriber_auth_failed",
                                   "The cloud transcription account has no remaining credit. Please use local transcription.")
    if r.status_code == 429 or r.status_code >= 500:
        raise T.TranscriptionError("transcriber_unavailable",
                                   "The cloud transcription service is busy or unavailable. Please try again.", retryable=True)
    if r.status_code >= 400:
        raise T.TranscriptionError("transcriber_unavailable",
                                   f"The cloud transcription service rejected the request (HTTP {r.status_code}).")
    try:
        body = r.json()
    except ValueError:
        raise T.TranscriptionError("transcriber_unavailable", "The cloud transcription service returned an unreadable response.",
                                   retryable=True)
    segments = _segments(body)
    if not segments:
        raise T.TranscriptionError("no_speech_detected",
                                   "No speech was detected in the recording. It may be music, noise or silence.")
    total = time.perf_counter() - t0
    from audio_signals import conditions
    return {
        "ok": True, "source": path.name, "duration_s": round(info["duration"], 2),
        "provider": "deepgram", "model": f"deepgram/{model}", "device": "cloud", "compute_type": None,
        "language": language,
        "timing_s": {"extract": round(t_extract, 2), "request": round(t_request, 2), "total": round(total, 2)},
        "segments": segments,
        "audio": conditions(segments, levels, round(info["duration"], 2)),
    }
