"""Provisional rubric: criteria, observable anchors and ALL scoring thresholds.

PROVISIONAL: not validated. Synthetic tests pass; on a small set of real labelled classes the rating tended to be too high
and did not separate the labels (see README, 'Testing status and limits').
Scores are 0-3 per criterion, or None with status "insufficient_evidence".
0 means the transcript affirmatively shows the behaviour is absent.
It never means "could not tell".
"""
from __future__ import annotations

RUBRIC_VERSION = "provisional-1.0"   # 1.0: adds the stretch-of-talk and opening/closing dimensions and fixed gates; 0.4: structure 1/2 boundary

CRITERIA = ["explanation_clarity", "practice_and_checks", "responsiveness_feedback", "lesson_structure"]

TITLES = {
    "explanation_clarity": "Explanation clarity",
    "practice_and_checks": "Opportunities to practice or check understanding",
    "responsiveness_feedback": "Responsiveness and feedback",
    "lesson_structure": "Lesson structure",
}

# Observable anchors, speech/transcript only. Each describes what is HEARD, never inner states.
ANCHORS: dict[str, dict[int, str]] = {
    "explanation_clarity": {
        0: "Content is unintelligible or the explanation contradicts itself.",
        1: "Statements are vague or asserted without reasons, steps or examples.",
        2: "Ideas are stated in an understandable order, with a reason or an example for some.",
        3: "Ideas are explained step by step, with a concrete worked example that spells out the reasoning.",
    },
    "practice_and_checks": {
        0: "Transcript-wide absence: across a transcript that covers the whole lesson, no question, task or check for understanding is heard.",
        1: "Only rhetorical or yes/no prompts (e.g. 'okay?', 'right?') with no task to attempt.",
        2: "At least one concrete question or task is posed for learners to attempt, with no audible attempt or follow-up.",
        3: "A concrete task or question is posed AND the transcript contains cited evidence of an audible attempt at it, or a substantive follow-up on the attempt or answer. A silence gap alone never counts.",
    },
    "responsiveness_feedback": {
        0: "Learner input is heard and ignored, dismissed, or answered incorrectly.",
        1: "Learner input is acknowledged without saying whether or why it is right or wrong.",
        2: "Learner input is acknowledged and judged correct or incorrect.",
        3: "Learner input is judged and the reason or a correction is explained.",
    },
    "lesson_structure": {
        0: "Across a transcript that covers the lesson, no opening, development or closure is discernible, or the content is unconnected.",
        1: "Little progression: at most one clear element, or a clear opening (or closure) with vague or thin development. A vague body is limited development, not absent development: ideas are asserted without moving through distinct ideas, examples or activities.",
        2: "A clear opening and a development with meaningful progression through ideas, examples or activities (more than one distinct step, example or activity); closure or next steps missing, or only a sign-off.",
        3: "A clear opening, a substantive development that progresses through steps or a worked example and then an activity, and a closure that recaps or points to next steps.",
    },
}

# Transcript-only reasons a criterion may be unobservable. Used in the prompt.
INSUFFICIENT_EXAMPLES = {
    "responsiveness_feedback": "No learner turn is audible, so there is nothing to respond to.",
    "practice_and_checks": "Silent work or on-screen tasks may exist that the transcript cannot show.",
}

# Signals outside the speech-based teaching score. Reported, never scored.
NOT_ASSESSED = [
    "camera presence, tutor face visibility, lighting and background/setup (visual; the current evaluator does not assess visual setup)",
    "tone, energy and pleasantness (not reliably visible in text)",
]
# Descriptive context only: must not decide any score or the rating on their own.
CONTEXT_ONLY_SIGNALS = ["rapport cues (greetings, names, encouragement)", "homework mentions", "individual questioning"]
STRUCTURE_ELEMENTS = ["opening", "development", "closure", "next_steps"]
COVERAGE_EDGE_SECONDS = 10.0     # transcript counts as starting/ending "near" the recording edge within this

SCORING_DEADLINE_SECONDS = 90.0   # one deadline for ALL model calls in a review (first call + at most one correction)

# ---- Thresholds: the ONLY place these live ---------------------------------------------
MIN_SEGMENTS = 4                 # fewer transcript segments than this -> error
MIN_SPEECH_SECONDS = 15.0        # less total speech than this -> error
MIN_SCORED_CRITERIA = 3          # fewer scored criteria than this -> error
# Overall rating = mean of scored criteria; first band whose upper bound exceeds it wins.
RATING_BANDS = [                 # (exclusive upper bound, rating)
    (1.00, "Poor"),
    (1.75, "Average"),
    (2.50, "Good"),
    (float("inf"), "Excellent"),
]
PAUSE_CONTEXT_SECONDS = 2.0      # gaps at least this long are listed as context only
PLAY_PAD_BEFORE_S = 0.2          # playback window padding (word ends run ~0.25 s early)
PLAY_PAD_AFTER_S = 0.3
# -----------------------------------------------------------------------------------------


def overall_rating(scores: dict[str, int | None]) -> tuple[str, float]:
    """Compute the rating from criterion scores. Raises ValueError if too few are scored."""
    scored = [v for v in scores.values() if v is not None]
    if len(scored) < MIN_SCORED_CRITERIA:
        raise ValueError(f"only {len(scored)} criteria scored; need {MIN_SCORED_CRITERIA}")
    mean = sum(scored) / len(scored)
    for upper, name in RATING_BANDS:
        if mean < upper:
            return name, round(mean, 2)
    raise AssertionError("unreachable")


# ---- Aggregation (rubric 1.0 draft): all numbers live here --------------------------------------
# Dimensions: the four model-evidenced criteria, one measured stretch-of-talk dimension and one cue dimension. Each has a
# level 0..3. The overall number is a weighted mean; fixed gates then limit the band (app/scoring.py).
TALK_MIN_WORDS = 5               # a segment of at least this many words counts as 'lecture-style' (replies are shorter)
TALK_MAX_GAP_S = 3.0             # a pause longer than this ends a stretch
MONOLOGUE_LEVELS = [(60.0, 3), (120.0, 2), (300.0, 1)]         # longest stretch in seconds: first row it fits under wins, else 0
DIMENSION_WEIGHTS = {"explanation_clarity": 1.0, "practice_and_checks": 1.0, "responsiveness_feedback": 1.0,
                     "lesson_structure": 1.0, "teacher_monologue": 1.0, "opening_and_closing": 0.5}
EXCELLENT_MIN_DIMENSIONS_AT_3 = 3
EXCELLENT_MIN_LEVEL = 2          # Excellent needs every dimension at this level or above
# -----------------------------------------------------------------------------------------
