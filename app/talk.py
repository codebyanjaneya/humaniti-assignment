"""Longest stretch of continuous lecture-style talk, from segment lengths and gaps only (no speaker labels).

Why not speaker labels: cloud diarization was checked against the organiser's named captions on development classes and
was NOT reliable enough (in one class the teacher's voice was split in two and the longest teacher run came out at 73 s
instead of 447 s), so nothing here depends on who is speaking. A short reply or a pause ends a stretch; a long answer by a
learner can still extend one, so this is a proxy for 'the teacher talks for a long time without a break', not a measurement
of the teacher alone."""
from __future__ import annotations

import rubric as R

MAX_LISTED = 3


def stretches(segs: list[dict]) -> list[dict]:
    out: list[dict] = []
    cur = None
    for s in segs:
        long_enough = len(s["text"].split()) >= R.TALK_MIN_WORDS
        if long_enough and cur and s["start"] - cur["end"] <= R.TALK_MAX_GAP_S:
            cur["end"] = max(cur["end"], s["end"]); cur["last_id"] = s["id"]
        elif long_enough:
            cur = {"start": s["start"], "end": s["end"], "first_id": s["id"], "last_id": s["id"]}
            out.append(cur)
        else:
            cur = None
    for r in out:
        r["seconds"] = round(r["end"] - r["start"], 1)
    return out


def longest(segs: list[dict]) -> dict:
    runs = stretches(segs)
    top = sorted(runs, key=lambda r: -r["seconds"])[:MAX_LISTED]
    return {"longest_s": top[0]["seconds"] if top else 0.0,
            "longest": [{k: r[k] for k in ("start", "end", "seconds", "first_id", "last_id")} for r in top],
            "note": ("A stretch is consecutive lecture-style segments (at least %d words) with no pause over %.0f s. It is a proxy for "
                     "long teacher talk without a break; speaker labels are not used because they were not reliable enough."
                     % (R.TALK_MIN_WORDS, R.TALK_MAX_GAP_S))}
