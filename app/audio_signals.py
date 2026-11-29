"""Recording-condition measurements: silence, speech distribution, speech rate, overlaps, recognition confidence and
background level. These describe the RECORDING; they are reported separately and never feed the teaching rating
(a quiet room, a fast talker or a noisy microphone says nothing reliable about how well someone teaches).

Inputs are the transcript segments (and, when available, 0.5 s loudness levels from FFmpeg). No speaker labels exist,
so nothing here says who was speaking."""
from __future__ import annotations

import re
from statistics import median

LONG_SILENCE_S = 5.0          # a gap at least this long is listed as a long silence
OVERLAP_TOLERANCE_S = 0.3     # consecutive segments overlapping by more than this count as an overlap
FAST_WPM = 220.0              # descriptive bands for speech rate (words per minute): clearly fast / clearly slow.
SLOW_WPM = 100.0              # Conversational English is roughly 120-180 wpm; these are not validated norms.
MIN_WORDS_FOR_RATE = 8        # shorter segments are too short to give a stable rate
LOW_CONF = 0.7                # a segment whose mean word confidence is below this counts as low-confidence
MIN_NOISE_WINDOWS = 20        # need this many non-speech windows to estimate a background level
MAX_LISTED = 5


def parse_rms(stdout: str, window_s: float = 0.5) -> list[float]:
    """FFmpeg astats/ametadata text -> a list of RMS levels in dB, one per window (-120 for digital silence)."""
    out = []
    for m in re.finditer(r"lavfi\.astats\.Overall\.RMS_level=(-?inf|-?[\d.]+)", stdout):
        v = m.group(1)
        out.append(-120.0 if "inf" in v else max(-120.0, float(v)))
    return out


def _words(text: str) -> int:
    return len(re.findall(r"[A-Za-z0-9']+", text))


def _speech_seconds(segs: list[dict]) -> float:
    total, end = 0.0, None
    for s in sorted(segs, key=lambda x: x["start"]):
        a, b = s["start"], s["end"]
        if end is None or a > end:
            total += b - a
            end = b
        elif b > end:
            total += b - end
            end = b
    return total


def silences(segs: list[dict], duration: float | None = None) -> list[dict]:
    out = []
    for a, b in zip(segs, segs[1:]):
        gap = b["start"] - a["end"]
        if gap >= LONG_SILENCE_S:
            out.append({"start": round(a["end"], 2), "end": round(b["start"], 2), "seconds": round(gap, 1)})
    return out


def speech_rate(segs: list[dict]) -> dict | None:
    rated = [(s, _words(s["text"]) / max(s["end"] - s["start"], 0.1) * 60.0) for s in segs
             if _words(s["text"]) >= MIN_WORDS_FOR_RATE and s["end"] - s["start"] >= 2.0]
    if not rated:
        return None
    wpms = [w for _, w in rated]
    return {"median_wpm": round(median(wpms)), "segments_rated": len(rated),
            "share_fast": round(sum(w > FAST_WPM for w in wpms) / len(wpms), 3),
            "share_slow": round(sum(w < SLOW_WPM for w in wpms) / len(wpms), 3)}


def recognition(segs: list[dict]) -> dict | None:
    confs = [s["conf"] for s in segs if isinstance(s.get("conf"), (int, float))]
    if not confs:
        return None
    low = [s for s in segs if isinstance(s.get("conf"), (int, float)) and s["conf"] < LOW_CONF]
    return {"mean_confidence": round(sum(confs) / len(confs), 3), "low_confidence_share": round(len(low) / len(confs), 3),
            "low_confidence_segments": [{"segment_id": s["id"], "start": s["start"], "end": s["end"], "confidence": s["conf"]}
                                        for s in sorted(low, key=lambda x: x["conf"])[:MAX_LISTED]]}


def background(segs: list[dict], levels: list[float] | None, window_s: float = 0.5) -> dict | None:
    """Loudest-speech versus quietest-gaps level. Needs enough non-speech windows to say anything."""
    if not levels:
        return None
    spans = [(s["start"], s["end"]) for s in segs]
    speech, quiet = [], []
    j = 0
    for i, db in enumerate(levels):
        mid = (i + 0.5) * window_s
        while j < len(spans) and spans[j][1] < mid:
            j += 1
        (speech if j < len(spans) and spans[j][0] <= mid <= spans[j][1] else quiet).append(db)
    if len(speech) < MIN_NOISE_WINDOWS or len(quiet) < MIN_NOISE_WINDOWS:
        return None
    quiet.sort()
    floor = quiet[int(len(quiet) * 0.5)]            # median level between speech segments
    level = median(speech)
    snr = level - floor
    label = "clear" if snr >= 25 else ("moderate" if snr >= 15 else "noisy")
    return {"speech_level_db": round(level, 1), "background_level_db": round(floor, 1), "margin_db": round(snr, 1), "label": label}


def conditions(segs: list[dict], levels: list[float] | None = None, duration: float | None = None) -> dict:
    dur = duration or (segs[-1]["end"] if segs else 0.0)
    gaps = silences(segs, dur)
    overlaps = [{"start": round(b["start"], 2), "end": round(min(a["end"], b["end"]), 2)} for a, b in zip(segs, segs[1:])
                if a["end"] - b["start"] > OVERLAP_TOLERANCE_S]
    speech = _speech_seconds(segs)
    return {
        "speech_share": round(speech / dur, 3) if dur else None,
        "speech_seconds": round(speech, 1),
        "long_silences": {"threshold_s": LONG_SILENCE_S, "count": len(gaps),
                          "longest_s": max((g["seconds"] for g in gaps), default=0.0),
                          "total_s": round(sum(g["seconds"] for g in gaps), 1), "listed": gaps[:MAX_LISTED]},
        "overlaps": {"count": len(overlaps), "listed": overlaps[:MAX_LISTED]},
        "speech_rate": speech_rate(segs),
        "recognition": recognition(segs),
        "background": background(segs, levels),
        "note": ("Recording conditions only. They are not used in the rating: a silent stretch may be learners working, "
                 "a fast speaker may be fluent, and a noisy or quiet recording says nothing about teaching quality. "
                 "Without speaker labels, nothing here says who was speaking."),
    }
