"""Report extras that sit beside the rating and never change it: how far to trust the band, observable speech cues from
the organiser's own checklist (keyword matches), and the next step for each criterion below the top score."""
from __future__ import annotations

import re

import rubric as R

BORDER = 0.2                     # a mean within this distance of a band boundary is "borderline"
SHORT_RECORDING_S = 600.0
LOW_RECOGNITION_SHARE = 0.2
CAL_NOTE = ("A small check on three real, labelled classes the rubric was not tuned on gave one correct band; both misses "
            "were one band too high. Treat the band as a speech-only estimate, and Good or Excellent as 'no clear weakness "
            "found in what was said', not as proof of a great class.")
SPEECH_ONLY = ("Speech only: tone and energy, camera, lighting, background, what is on screen and what learners do without "
               "speaking are not assessed, and they matter to how a class is judged.")

CUES = {
    "greeting": (r"\b(hello|hi|hey|good (morning|afternoon|evening)|welcome)\b", "start", 120.0, "A greeting or welcome near the start"),
    "farewell": (r"\b(bye|goodbye|see you|take care|that'?s all for today)\b", "end", 120.0, "A farewell near the end"),
    "recap": (r"\b(to summari[sz]e|recap|today we (learned|learnt|covered)|in today'?s class)\b", "any", 0.0, "A recap of the lesson"),
    "homework": (r"\b(homework|home work|assignment)\b", "any", 0.0, "Homework or an assignment mentioned"),
    "next_class": (r"\bnext (class|session|week|time)\b", "any", 0.0, "The next class mentioned"),
}


def speech_cues(full: dict) -> dict:
    segs = full["segments"]
    dur = full.get("duration_s") or (segs[-1]["end"] if segs else 0.0)
    out = {}
    for key, (pat, where, window, label) in CUES.items():
        rx = re.compile(pat, re.I)
        hit = None
        for s in segs:
            if where == "start" and s["start"] > window:
                break
            if where == "end" and s["end"] < dur - window:
                continue
            if rx.search(s["text"]):
                hit = s
                break
        entry = {"label": label, "found": bool(hit)}
        if hit:
            entry.update(segment_id=hit["id"], start=hit["start"], end=hit["end"],
                         play_start=round(max(0.0, hit["start"] - R.PLAY_PAD_BEFORE_S), 2),
                         play_end=round(hit["end"] + R.PLAY_PAD_AFTER_S, 2), excerpt=hit["text"][:200])
        out[key] = entry
    out["note"] = ("Keyword matches in the transcript, shown as context. They do not change the rating, and a missing match "
                   "may only mean the words differ or the part was not in the recording.")
    return out


def next_steps(criteria: list[dict]) -> list[dict]:
    """For each scored criterion below 3: what the next level looks like (the rubric's own anchor)."""
    out = []
    for c in criteria:
        if c["status"] == "scored" and c["score"] is not None and c["score"] < 3:
            out.append({"criterion": c["criterion"], "title": c["title"], "current_score": c["score"],
                        "next_score": c["score"] + 1, "to_reach_next": R.ANCHORS[c["criterion"]][c["score"] + 1]})
    return out


def _near_boundary(mean: float) -> bool:
    return any(abs(mean - upper) < BORDER for upper, _ in R.RATING_BANDS if upper != float("inf"))


def confidence(mean: float, criteria: list[dict], full: dict, sampling: dict | None) -> dict:
    """'low' or 'moderate' only. There is no 'high': the rubric is provisional and the check on real classes was small."""
    reasons = []
    if sampling and sampling.get("sampled"):
        reasons.append(f"only about {round(100 * (sampling.get('reviewed_fraction') or 0))}% of the recording was reviewed")
    gaps = [c["title"] for c in criteria if c["status"] != "scored"]
    if gaps:
        reasons.append("not enough evidence to score: " + ", ".join(gaps))
    if _near_boundary(mean):
        reasons.append(f"the mean score ({mean:.2f}) is close to a band boundary, so a small change would move the rating")
    dur = full.get("duration_s") or (full["segments"][-1]["end"] if full["segments"] else 0.0)
    if dur < SHORT_RECORDING_S:
        reasons.append("the recording is short (under 10 minutes)")
    rec = (full.get("audio") or {}).get("recognition")
    if rec and rec["low_confidence_share"] > LOW_RECOGNITION_SHARE:
        reasons.append("a large share of the speech was transcribed with low confidence, so some wording may be wrong")
    return {"level": "low" if reasons else "moderate", "reasons": reasons, "limits": [SPEECH_ONLY, CAL_NOTE]}
