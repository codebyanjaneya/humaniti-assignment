"""Deterministic rating from per-dimension levels. The same inputs always give the same band: no model call, no randomness.

Dimensions, each 0..3 or unavailable:
  model-evidenced (the scoring model's scores, each validated against cited transcript segments): explanation clarity,
    practice and checks, responsiveness and feedback, lesson structure;
  measured: the longest stretch of continuous lecture-style talk (app/talk.py);
  cue-based: opening and closing (greeting, farewell, recap/homework/next class), weighted half.
The band comes from the weighted mean and fixed gates (numbers in rubric.py). Recording conditions never enter."""
from __future__ import annotations

import rubric as R

MODEL_DIMS = ["explanation_clarity", "practice_and_checks", "responsiveness_feedback", "lesson_structure"]
TITLES = {**R.TITLES, "teacher_monologue": "Talk without a break", "opening_and_closing": "Opening and closing"}
ORDER = [name for _, name in R.RATING_BANDS]


def monologue_level(seconds: float | None) -> int | None:
    if seconds is None:
        return None
    for bound, level in R.MONOLOGUE_LEVELS:
        if seconds <= bound:
            return level
    return 0


def frame_level(cues: dict | None) -> int | None:
    if not cues:
        return None
    found = lambda k: bool((cues.get(k) or {}).get("found"))
    return int(found("greeting")) + int(found("farewell")) + int(found("recap") or found("homework") or found("next_class"))


def aggregate(model_scores: dict[str, int | None], longest_talk_s: float | None, cues: dict | None) -> dict:
    scored = [v for v in model_scores.values() if v is not None]
    if len(scored) < R.MIN_SCORED_CRITERIA:
        raise ValueError(f"only {len(scored)} criteria scored; need {R.MIN_SCORED_CRITERIA}")
    levels: dict[str, int | None] = {**{d: model_scores.get(d) for d in MODEL_DIMS},
                                     "teacher_monologue": monologue_level(longest_talk_s),
                                     "opening_and_closing": frame_level(cues)}
    used = {d: v for d, v in levels.items() if v is not None}
    mean = sum(R.DIMENSION_WEIGHTS[d] * v for d, v in used.items()) / sum(R.DIMENSION_WEIGHTS[d] for d in used)
    band = next(name for upper, name in R.RATING_BANDS if mean < upper)
    gates: list[str] = []

    def cap(to: str, why: str) -> None:
        nonlocal band
        if ORDER.index(band) > ORDER.index(to):
            band = to
            gates.append(why)

    if band == "Excellent":
        at3 = sum(v == 3 for v in used.values())
        if at3 < R.EXCELLENT_MIN_DIMENSIONS_AT_3:
            cap("Good", f"Excellent needs at least {R.EXCELLENT_MIN_DIMENSIONS_AT_3} dimensions at the top level; {at3} reached it")
        low = [TITLES[d] for d, v in used.items() if v < R.EXCELLENT_MIN_LEVEL]
        if low:
            cap("Good", f"Excellent needs every dimension at level {R.EXCELLENT_MIN_LEVEL} or above; below it: " + ", ".join(low))
    zero = [TITLES[d] for d, v in used.items() if v == 0]
    if zero:
        cap("Average", "A dimension at level 0 caps the band at Average: " + ", ".join(zero))
    return {"band": band, "mean": round(mean, 2), "levels": levels, "gates": gates}
