"""Token-budgeted sampling of a long transcript, for scoring providers with a small per-minute token limit (Groq's free
tier: 8,000 tokens per minute, input and requested output together).

The sample keeps the opening and the ending of the recording plus evenly spaced windows between them, up to a budget in
estimated tokens. Selected segments keep their ORIGINAL ids and timestamps, so citations still resolve to the original
moment in the recording. The report discloses exactly which portions were reviewed (`describe`)."""
from __future__ import annotations

CHARS_PER_TOKEN = 3.4        # conservative: measured 3.9 on average, id-heavy short lines are denser
EDGE_SECONDS = 180.0         # try to keep this much of the opening and of the ending
EDGE_SHARE = 0.30            # at most this share of the budget goes to the two edges together
WINDOWS = 5                  # evenly spaced windows between the edges


def est_tokens(chars: int) -> float:
    return chars / CHARS_PER_TOKEN


def line_chars(seg: dict) -> int:
    return len(f"[{seg['id']}] {seg['text']}") + 1


def select(tr: dict, budget_tokens: float, edge_s: float = EDGE_SECONDS, windows: int = WINDOWS) -> dict | None:
    """Return a sampled copy of `tr` (segments kept in order, with a `sampling` entry) or None if everything fits."""
    segs = tr["segments"]
    budget = budget_tokens * CHARS_PER_TOKEN
    if sum(line_chars(s) for s in segs) <= budget:
        return None
    dur = tr.get("duration_s") or segs[-1]["end"]
    chosen: set[int] = set()
    spent = 0.0

    def take(idxs, limit):
        nonlocal spent
        used = 0.0
        for i in idxs:
            c = line_chars(segs[i])
            if i in chosen:
                continue
            if used + c > limit:
                break
            chosen.add(i); used += c
        spent += used

    edge_budget = budget * EDGE_SHARE / 2
    take([i for i, s in enumerate(segs) if s["start"] < edge_s], edge_budget)                          # opening, from the start
    take([i for i in range(len(segs) - 1, -1, -1) if segs[i]["end"] > dur - edge_s], edge_budget)    # ending, from the end
    per_window = max(0.0, (budget - spent) / windows)
    for k in range(1, windows + 1):
        centre = dur * k / (windows + 1)
        take(sorted(range(len(segs)), key=lambda i: abs((segs[i]["start"] + segs[i]["end"]) / 2 - centre)), per_window)
    keep = sorted(chosen)
    if not keep:
        keep = [0]
    sampled = dict(tr, segments=[segs[i] for i in keep])
    sampled["sampling"] = {"orig_index": {segs[i]["id"]: i for i in keep}, "total_segments": len(segs),
                           "total_seconds": round(float(dur), 2), "ranges": _ranges(segs, keep)}
    return sampled


def _ranges(segs: list[dict], keep: list[int]) -> list[dict]:
    """Merge selected segments that were adjacent in the original transcript into reviewed ranges."""
    out: list[dict] = []
    for i in keep:
        s = segs[i]
        if out and out[-1]["_last"] == i - 1:
            out[-1].update(end=s["end"], segments=out[-1]["segments"] + 1, _last=i)
        else:
            out.append({"start": s["start"], "end": s["end"], "segments": 1, "_last": i})
    return [{k: (round(float(v), 2) if k in ("start", "end") else v) for k, v in r.items() if k != "_last"} for r in out]


def describe(sampled: dict | None, full: dict) -> dict:
    """Public disclosure for the report: what was reviewed out of how much."""
    if not sampled:
        dur = full.get("duration_s") or (full["segments"][-1]["end"] if full.get("segments") else None)
        return {"sampled": False, "reviewed_fraction": 1.0, "total_seconds": round(float(dur), 2) if dur else None}
    info = sampled["sampling"]
    reviewed = sum(r["end"] - r["start"] for r in info["ranges"])
    total = info["total_seconds"]
    return {"sampled": True, "reviewed_ranges": info["ranges"], "reviewed_seconds": round(reviewed, 1),
            "total_seconds": total, "reviewed_fraction": round(reviewed / total, 3) if total else None,
            "reviewed_segments": len(sampled["segments"]), "total_segments": info["total_segments"]}
