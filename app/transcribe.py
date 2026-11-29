"""Local transcription path: FFmpeg audio extraction + faster-whisper.

Output segments carry stable IDs, start/end seconds and text. Plain Whisper
timestamps do NOT identify speakers, so no speaker field is emitted here.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path


class TranscriptionError(Exception):
    """User-presentable failure. `code` is machine-readable, `message` is for people."""

    def __init__(self, code: str, message: str, retryable: bool = False):
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable      # True only for transient transcription-SERVICE problems

    def to_dict(self) -> dict:
        return {"ok": False, "error": {"code": self.code, "message": self.message, "retryable": self.retryable}}


def _run(cmd: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True)


def probe(path: Path) -> dict:
    """Validate the input with ffprobe; return duration and stream info."""
    if not path.is_file():
        raise TranscriptionError("file_not_found", f"File not found: {path.name}")
    if path.stat().st_size == 0:
        raise TranscriptionError("empty_file", "The uploaded file is empty (0 bytes).")
    r = _run(["ffprobe", "-v", "error", "-show_entries",
              "format=duration:stream=codec_type", "-of", "json", str(path)])
    if r.returncode != 0:
        raise TranscriptionError(
            "unreadable_media",
            "This file could not be read as audio or video. It may be corrupt or an "
            "unsupported format. Please re-export it (MP4, MOV, MKV, WAV, MP3) and try again.")
    info = json.loads(r.stdout or "{}")
    kinds = [s.get("codec_type") for s in info.get("streams", [])]
    if "audio" not in kinds:
        raise TranscriptionError(
            "no_audio_stream",
            "The recording has no audio track, so there is nothing to transcribe.")
    try:
        duration = float(info["format"]["duration"])
    except (KeyError, ValueError, TypeError):
        raise TranscriptionError("unreadable_media", "Could not determine the recording length.")
    return {"duration": duration, "has_video": "video" in kinds}


def extract_audio(path: Path, wav_out: Path) -> None:
    """Decode to 16 kHz mono PCM WAV (what Whisper expects)."""
    r = _run(["ffmpeg", "-y", "-v", "error", "-i", str(path), "-vn",
              "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(wav_out)])
    if r.returncode != 0 or not wav_out.exists() or wav_out.stat().st_size < 1000:
        raise TranscriptionError(
            "audio_extraction_failed",
            "FFmpeg could not decode the audio. The file may be truncated or corrupt.")


def max_volume_db(wav: Path) -> float | None:
    r = _run(["ffmpeg", "-i", str(wav), "-af", "volumedetect", "-f", "null", "-"])
    m = re.search(r"max_volume:\s*(-?[\d.]+) dB", r.stderr)
    return float(m.group(1)) if m else None


def rms_levels(wav: Path, window_s: float = 0.5, rate: int = 16000) -> list[float] | None:
    """Loudness (RMS dB) per `window_s` window, for the recording-conditions block. None if FFmpeg cannot measure it."""
    n = int(rate * window_s)
    r = _run(["ffmpeg", "-v", "error", "-i", str(wav), "-vn", "-ac", "1", "-ar", str(rate), "-af",
              f"asetnsamples=n={n}:p=0,astats=metadata=1:reset=1,ametadata=print:key=lavfi.astats.Overall.RMS_level:file=-",
              "-f", "null", "-"])
    if r.returncode != 0:
        return None
    from audio_signals import parse_rms
    levels = parse_rms(r.stdout, window_s)
    return levels or None


_MODEL_CACHE: dict = {}


def load_model(model_size: str, device: str, compute_type: str):
    key = (model_size, device, compute_type)
    if key not in _MODEL_CACHE:
        from faster_whisper import WhisperModel
        _MODEL_CACHE[key] = WhisperModel(model_size, device=device, compute_type=compute_type)
    return _MODEL_CACHE[key]


def transcribe(path: str | Path, model_size: str = "small", device: str = "cpu",
               compute_type: str = "int8", language: str | None = None) -> dict:
    """Return {"ok": True, meta..., "segments": [...]} or raise TranscriptionError."""
    path = Path(path)
    t0 = time.perf_counter()
    info = probe(path)
    with tempfile.TemporaryDirectory() as td:
        wav = Path(td) / "audio.wav"
        extract_audio(path, wav)
        t_extract = time.perf_counter() - t0
        vol = max_volume_db(wav)
        if vol is not None and vol < -60:
            raise TranscriptionError(
                "silent_audio",
                f"The audio track is silent (peak level {vol:.0f} dB). Check that the "
                "recording captured sound.")
        t1 = time.perf_counter()
        model = load_model(model_size, device, compute_type)
        t_load = time.perf_counter() - t1
        t2 = time.perf_counter()
        seg_iter, tinfo = model.transcribe(
            str(wav), language=language, vad_filter=True, beam_size=5,
            word_timestamps=True)  # word-level ends stop segments stretching across pauses
        segments = [
            {"id": f"seg-{i:04d}",
             "start": round(float(s.words[0].start if s.words else s.start), 2),
             "end": round(float(s.words[-1].end if s.words else s.end), 2),
             "text": s.text.strip()}
            for i, s in enumerate(seg_iter, start=1) if s.text.strip()
        ]
        t_transcribe = time.perf_counter() - t2
    if not segments:
        raise TranscriptionError(
            "no_speech_detected",
            "No speech was detected in the recording. It may be music, noise or silence.")
    total = time.perf_counter() - t0
    return {
        "ok": True,
        "source": path.name,
        "duration_s": round(info["duration"], 2),
        "model": model_size, "device": device, "compute_type": compute_type,
        "language": tinfo.language, "language_probability": round(tinfo.language_probability, 3),
        "timing_s": {"extract": round(t_extract, 2), "model_load": round(t_load, 2),
                     "transcribe": round(t_transcribe, 2), "total": round(total, 2)},
        "segments": segments,
    }


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print("usage: transcribe.py <media> [out.json] [model_size]", file=sys.stderr)
        return 2
    model_size = argv[3] if len(argv) > 3 else "small"
    try:
        result = transcribe(argv[1], model_size=model_size)
        rc = 0
    except TranscriptionError as e:
        result, rc = e.to_dict(), 1
    text = json.dumps(result, indent=1, ensure_ascii=False)
    if len(argv) > 2:
        Path(argv[2]).write_text(text)
    print(text)
    return rc


if __name__ == "__main__":
    sys.exit(main(sys.argv))
