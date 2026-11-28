"""Groq-based rubric evaluator (one model call per review).

Trust boundary:
  * The model returns scores, rationales and observations that cite transcript segment IDs.
  * Python resolves each ID against the REAL transcript to get the displayed excerpt and
    timestamps. The model never supplies a displayed quote or timestamp.
  * Python computes the overall rating from rubric.py. The model never supplies it.

Configuration (server-side environment only): GROQ_API_KEY, GROQ_MODEL.
Keys are never printed, logged or placed in error messages.
"""
from __future__ import annotations

import json
import os
import re
import time
from typing import Callable, Literal, Optional

from pydantic import BaseModel, Field, ValidationError, model_validator

import rubric as R

Criterion = Literal["explanation_clarity", "practice_and_checks",
                    "responsiveness_feedback", "lesson_structure"]


class ReviewError(Exception):
    """`retryable` = the same request may succeed if the user tries again (transient scoring problems).
    Configuration and input errors are never retryable."""

    def __init__(self, code: str, message: str, retryable: bool = False, details: dict | None = None):
        super().__init__(message)
        self.code, self.message, self.retryable, self.details = code, message, retryable, details

    def to_dict(self) -> dict:
        err = {"code": self.code, "message": self.message, "retryable": self.retryable}
        if self.details:
            err["details"] = self.details
        return {"ok": False, "error": err}


# Only model-OUTPUT validation failures may trigger the single correction call.
RETRYABLE_OUTPUT_CODES = {"invalid_scorer_output", "unknown_citation"}


# ---------------- model output schema (validated with Pydantic) ----------------

class CriterionAssessment(BaseModel):
    criterion: Criterion
    status: Literal["scored", "insufficient_evidence"]
    score: Optional[int] = Field(default=None, ge=0, le=3)
    rationale: str = Field(min_length=1, max_length=400)
    evidence_gap: Optional[str] = Field(default=None, max_length=300)

    @model_validator(mode="after")
    def _consistent(self):
        if SILENCE_WORDS.search(self.rationale):
            raise ValueError(f"{self.criterion}: rationale relies on silence or pauses, which are context only")
        if self.status == "scored" and self.score is None:
            raise ValueError(f"{self.criterion}: status 'scored' requires a score")
        if self.status == "insufficient_evidence":
            if self.score is not None:
                raise ValueError(f"{self.criterion}: insufficient_evidence must not carry a score")
            if not self.evidence_gap:
                raise ValueError(f"{self.criterion}: insufficient_evidence requires evidence_gap")
        return self


SILENCE_WORDS = re.compile(r"\b(pause[sd]?|silen(ce|t)|wait[- ]?time|time to (think|attempt|respond)|thinking time)\b", re.I)
ROLE_WORDS = re.compile(r"\b(teacher|tutor|instructor|student|learner|pupil|child|children|kids?)s?\b", re.I)


class Observation(BaseModel):
    """One material claim. Compound claims must be split into separate observations."""
    criterion: Criterion
    kind: Literal["strength", "concern", "context"]
    scope: Literal["segments", "transcript_wide"] = "segments"
    element: Optional[Literal["opening", "development", "closure", "next_steps"]] = None
    note: str = Field(min_length=1, max_length=300)
    segment_ids: list[str] = Field(default_factory=list, max_length=4)

    @model_validator(mode="after")
    def _grounded(self):
        # The model must not supply timestamps or quotes; those come from the transcript.
        if re.search(r"\b\d{1,2}:\d{2}\b|\b\d+(\.\d+)?\s?(s|secs?|seconds?|mins?|minutes?)\b", self.note, re.I):
            raise ValueError("observation note contains a timestamp; cite segment_ids instead")
        if self.scope == "segments" and not self.segment_ids:
            raise ValueError("a segment-scoped observation must cite at least one segment id")
        if self.scope == "transcript_wide" and self.kind != "concern":
            raise ValueError("a transcript-wide observation must be kind 'concern' (it records an absence)")
        # Silence is context, never evidence for a strength or concern.
        if self.kind in ("strength", "concern") and SILENCE_WORDS.search(self.note):
            raise ValueError("silence or pauses cannot support a strength or concern; use kind 'context'")
        return self


class ModelReport(BaseModel):
    criteria: list[CriterionAssessment]
    observations: list[Observation]
    summary: str = Field(min_length=1, max_length=600)

    @model_validator(mode="after")
    def _complete(self):
        got = [c.criterion for c in self.criteria]
        if sorted(got) != sorted(R.CRITERIA):
            raise ValueError(f"criteria must be exactly {R.CRITERIA}, got {got}")
        for o in self.observations:
            if o.criterion == "lesson_structure" and o.kind in ("strength", "concern") and o.element is None:
                raise ValueError("lesson_structure observations must name one element (opening, development, closure, next_steps)")
            if o.criterion != "lesson_structure" and o.element is not None:
                raise ValueError("only lesson_structure observations carry an element")
        for c in self.criteria:
            mine = [o for o in self.observations if o.criterion == c.criterion]
            cited = [o for o in mine if o.kind in ("strength", "concern") and o.scope == "segments"]
            wide = [o for o in mine if o.scope == "transcript_wide"]
            if wide and c.status != "scored":
                raise ValueError(f"{c.criterion}: a transcript-wide observation needs a scored criterion; "
                                 "use insufficient_evidence when the evidence is unobservable")
            if c.status == "scored":
                if c.score == 0:
                    if not (cited or wide):
                        raise ValueError(f"{c.criterion}: score 0 needs a cited concern or a transcript-wide observation")
                elif not cited:
                    raise ValueError(f"{c.criterion}: scored without a cited strength/concern observation")
        return self


# ---------------- transcript handling ----------------

def check_transcript(tr: dict) -> None:
    segs = tr.get("segments", [])
    speech = sum(s["end"] - s["start"] for s in segs)
    if len(segs) < R.MIN_SEGMENTS or speech < R.MIN_SPEECH_SECONDS:
        raise ReviewError(
            "insufficient_transcript",
            f"Not enough speech to rate this recording ({len(segs)} segments, {speech:.0f} s of speech; "
            f"need at least {R.MIN_SEGMENTS} segments and {R.MIN_SPEECH_SECONDS:.0f} s).")


def pauses(tr: dict) -> list[dict]:
    """Gaps between consecutive segments. Context only; never used as evidence of learning."""
    out = []
    segs = tr["segments"]
    for a, b in zip(segs, segs[1:]):
        gap = b["start"] - a["end"]
        if gap >= R.PAUSE_CONTEXT_SECONDS:
            out.append({"after_segment": a["id"], "before_segment": b["id"],
                        "start": a["end"], "end": b["start"], "seconds": round(gap, 2)})
    return out


def transcript_for_model(tr: dict) -> str:
    """Segment IDs and text only. No timestamps, so the model has none to repeat."""
    by_after = {p["after_segment"]: p for p in pauses(tr)}
    lines = []
    for s in tr["segments"]:
        lines.append(f"[{s['id']}] {s['text']}")
        if s["id"] in by_after:
            lines.append(f"(silence of about {by_after[s['id']]['seconds']:.0f} seconds follows; "
                         "context only, cause unknown)")
    return "\n".join(lines)


def coverage(tr: dict) -> dict:
    """Does the transcript reach both edges of the recording? Context for 'missing element' claims."""
    segs = tr["segments"]
    dur = tr.get("duration_s")
    starts = bool(segs[0]["start"] <= R.COVERAGE_EDGE_SECONDS)       # bool(): numpy bools are not JSON-serialisable
    ends = None if dur is None else bool((dur - segs[-1]["end"]) <= R.COVERAGE_EDGE_SECONDS)
    return {"starts_near_beginning": starts, "ends_near_end": ends}


def _yn(v) -> str:
    return "unknown" if v is None else ("yes" if v else "no")


def build_prompt(tr: dict) -> list[dict]:
    anchors = "\n".join(
        f"- {c} ({R.TITLES[c]}):\n" + "\n".join(f"    {k}: {v}" for k, v in R.ANCHORS[c].items())
        for c in R.CRITERIA)
    system = f"""You review one online class for children from its transcript only. Rubric {R.RUBRIC_VERSION} (provisional).

Score each criterion 0-3 using these observable anchors (what is HEARD in the transcript):
{anchors}

Rules:
- If the transcript cannot show a criterion (e.g. no learner turn is audible for responsiveness, or the
  activity may be silent or on-screen), set status "insufficient_evidence", score null, and explain evidence_gap.
  That is different from a transcript-wide absence (below).
- Silence is context only. Never use a silence gap, or time given for an attempt, as evidence for any score.
  Do not mention pauses or silence in strengths, concerns or rationales.
- Each observation is ONE material claim about ONE thing. If you credit an opening and a recap, write two
  observations, each citing the segment IDs that contain that element alone. Never mention something in a note or
  rationale (a question, an example, a follow-up, a recap) that is not backed by an observation with its own citation.
  Do not repeat in a rationale a claim you have not cited.
- Every lesson_structure observation (strength or concern) must set "element" to exactly one of
  "opening", "development", "closure", "next_steps". Other criteria must not set "element".
- Structure: look for a clear opening (topic or goal stated), a development, and a closure or next steps, when observable.
  A vague or thin body is LIMITED development, not absent development; describe it as limited and cite it.
  Say an element is missing only if the part of the recording where it would occur is available: the coverage line
  below says whether the transcript starts near the beginning and ends near the end of the recording. If it does not
  reach an edge, do not claim the opening (start) or closure (end) is missing.
- Cite 1-4 segment IDs exactly as they appear, e.g. "seg-0004". Do not quote the transcript and do not write
  times or durations; the system adds quotes and timestamps itself.
- Each scored criterion needs at least one observation of kind "strength" or "concern" with scope "segments".
- An absence across the whole transcript (for example no question or task anywhere, or no closure when the transcript
  reaches the end) uses scope "transcript_wide", kind "concern". It may list zero or a few segment IDs only as examples.
  It is valid on any scored criterion, and it is not the same as insufficient_evidence.
- Rapport cues (greetings, using names, encouragement) are descriptive context: you may record them neutrally in
  a "context" observation. Mentions of homework and questions addressed to individuals must never, on their own,
  raise or lower any score or the overall impression.
- Visual setup (camera, lighting, background, face visibility) is outside this evaluation. Do not comment on it.
- The transcript has NO speaker labels, and one segment can contain several speakers. Do not infer who is speaking.
  Use neutral wording ("the speaker asks...", "a line that reads as an answer"). Use "teacher" or "student" only when
  the words themselves clearly establish the role (for example a line that explicitly addresses 'class' and sets
  work, or explicitly corrects an answer just given). Never attribute a turn by guessing.
- Do not infer attention, engagement, understanding or learning outcomes.
- Be specific about what was said or done; avoid generic praise.

Return ONLY JSON of this shape:
{{"criteria":[{{"criterion":"explanation_clarity","status":"scored","score":2,"rationale":"...","evidence_gap":null}}, ... all four criteria ...],
 "observations":[{{"criterion":"lesson_structure","kind":"strength","scope":"segments","element":"opening","note":"...","segment_ids":["seg-0001"]}}, ...],
 "summary":"2-3 sentences"}}"""
    return [{"role": "system", "content": system},
            {"role": "user", "content": (
                f"Coverage: transcript begins near the start of the recording: {_yn(coverage(tr)['starts_near_beginning'])}; "
                f"ends near the end of the recording: {_yn(coverage(tr)['ends_near_end'])}.\n\n"
                "Transcript:\n" + transcript_for_model(tr))}]


# ---------------- model call ----------------

def _scrub(text: str) -> str:
    key = os.environ.get("GROQ_API_KEY")
    return text.replace(key, "[REDACTED]") if key else text



from envfile import load_env_file  # noqa: E402  (shared loader; allow-listed names only)


def groq_call(messages: list[dict], timeout_s: float | None = None) -> str:
    """One Groq chat completion; returns the raw JSON text. Config from environment only.
    `timeout_s` bounds this call (the caller passes the time left in the scoring deadline)."""
    load_env_file()
    key, model = os.environ.get("GROQ_API_KEY"), os.environ.get("GROQ_MODEL")
    if not key:
        raise ReviewError("scorer_not_configured", "Scoring is not configured: GROQ_API_KEY is not set on the server.")
    if not model:
        raise ReviewError("scorer_not_configured", "Scoring is not configured: GROQ_MODEL is not set on the server.")
    try:
        from groq import APITimeoutError, Groq
        resp = Groq(api_key=key, max_retries=0).chat.completions.create(   # max_retries=0: the deadline is strict
            model=model, messages=messages, temperature=0,
            response_format={"type": "json_object"}, timeout=timeout_s)
        return resp.choices[0].message.content or ""
    except ReviewError:
        raise
    except APITimeoutError:
        raise ReviewError("scoring_timeout", "The scoring service did not answer in time. Please try again.", retryable=True)
    except Exception as e:  # never surface headers or keys
        raise ReviewError("scorer_failed", f"The scoring service call failed ({type(e).__name__}): {_scrub(str(e))[:200]}",
                          retryable=True)


# ---------------- citation resolution and report assembly ----------------

def resolve_citations(model_report: ModelReport, tr: dict) -> list[dict]:
    """Look up each cited ID in the real transcript. Unknown IDs reject the whole report."""
    by_id = {s["id"]: s for s in tr["segments"]}
    unknown = sorted({sid for o in model_report.observations for sid in o.segment_ids if sid not in by_id})
    if unknown:
        raise ReviewError("unknown_citation",
                          f"The scorer cited segments that do not exist in the transcript: {', '.join(unknown)}. "
                          "The report was rejected.")
    resolved = []
    for o in model_report.observations:
        resolved.append({
            "criterion": o.criterion, "kind": o.kind, "scope": o.scope, "element": o.element, "note": o.note,
            "scope_label": ("Transcript-wide observation: an absence across the whole transcript, "
                            "not tied to one moment" if o.scope == "transcript_wide" else None),
            "role_wording": sorted({m.group(0).lower() for m in ROLE_WORDS.finditer(o.note)}),
            "citations": [{
                "segment_id": sid,
                "start": by_id[sid]["start"], "end": by_id[sid]["end"],
                "play_start": round(max(0.0, by_id[sid]["start"] - R.PLAY_PAD_BEFORE_S), 2),
                "play_end": round(by_id[sid]["end"] + R.PLAY_PAD_AFTER_S, 2),
                "excerpt": by_id[sid]["text"],        # from the transcript, never from the model
            } for sid in o.segment_ids],
        })
    return resolved


def parse_model_output(raw: str) -> ModelReport:
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        raise ReviewError("invalid_scorer_output", "The scorer did not return valid JSON.")
    try:
        return ModelReport.model_validate(data)
    except ValidationError as e:
        first = e.errors()[0]
        raise ReviewError("invalid_scorer_output",
                          f"The scorer's report failed validation: {first['msg']} "
                          f"({'.'.join(str(p) for p in first['loc'])}).")


_ELEMENT_WORDS = {
    "opening": re.compile(r"\b(opening|introduc\w*|greet\w*|goal|topic)\b", re.I),
    "development": re.compile(r"\b(development|explanation|explain\w*|example|body)\b", re.I),
    "closure": re.compile(r"\b(recap|closure|closing|wrap[- ]?up|sign[- ]?off|goodbye|conclusion)\b", re.I),
    "next_steps": re.compile(r"\b(next (week|class|time|lesson)|next steps|homework)\b", re.I),
}


def rationale_warnings(model_report: ModelReport) -> list[str]:
    """Heuristic: a lesson_structure rationale that mentions an element with no observation for it."""
    out = []
    for c in model_report.criteria:
        if c.criterion != "lesson_structure":
            continue
        have = {o.element for o in model_report.observations if o.criterion == c.criterion}
        for el, rx in _ELEMENT_WORDS.items():
            if el not in have and rx.search(c.rationale):
                out.append(f"lesson_structure rationale mentions {el} but no observation with its own citation covers it")
    return out


def build_report(model_report: ModelReport, tr: dict) -> dict:
    observations = resolve_citations(model_report, tr)
    scores = {c.criterion: (c.score if c.status == "scored" else None) for c in model_report.criteria}
    try:
        rating, mean = R.overall_rating(scores)
    except ValueError:
        gaps = [c.criterion for c in model_report.criteria if c.status != "scored"]
        raise ReviewError("insufficient_evidence",
                          "Too little observable evidence for a defensible rating: these criteria could not be "
                          f"assessed from the recording: {', '.join(gaps)}.")
    criteria_out = []
    for c in model_report.criteria:
        criteria_out.append({
            "criterion": c.criterion, "title": R.TITLES[c.criterion], "status": c.status, "score": c.score,
            "anchor": R.ANCHORS[c.criterion][c.score] if c.score is not None else None,
            "rationale": c.rationale, "evidence_gap": c.evidence_gap,
            "observations": [o for o in observations if o["criterion"] == c.criterion],
        })
    return {
        "ok": True, "provisional": True, "rubric_version": R.RUBRIC_VERSION,
        "rating": rating, "mean_score": mean, "summary": model_report.summary,
        "criteria": criteria_out,
        "scope_notes": {"not_assessed": R.NOT_ASSESSED, "context_only_signals": R.CONTEXT_ONLY_SIGNALS,
                        "coverage": coverage(tr)},
        "warnings": rationale_warnings(model_report) + [f"{o['criterion']}: note uses role wording {o['role_wording']}; verify the cited dialogue "
                     "clearly supports it (the transcript has no speaker labels)"
                     for o in observations if o["role_wording"]],
        "context_signals": {   # context only; not used in the rating
            "pauses": pauses(tr),
            "segments": len(tr["segments"]),
            "speech_seconds": round(sum(s["end"] - s["start"] for s in tr["segments"]), 1),
            "note": "No speaker labels are available; pauses, talk ratio and camera state are not scored.",
        },
    }


def _correction_message(err: ReviewError, tr: dict) -> dict:
    ids = ", ".join(x["id"] for x in tr["segments"])
    return {"role": "user", "content": (
        f"Your previous report was rejected by validation: {err.message}\n"
        "Return the COMPLETE corrected JSON report (all four criteria and all observations), following every rule "
        f"in the instructions, for the same transcript. Cite only these segment IDs: {ids}. Return only JSON.")}


def _validate(raw: str, tr: dict) -> dict:
    return build_report(parse_model_output(raw), tr)


def evaluate(tr: dict, call_model: Callable[..., str] = groq_call,
             deadline_s: float = R.SCORING_DEADLINE_SECONDS, clock: Callable[[], float] = time.monotonic) -> dict:
    """Score a transcript from app/transcribe.py. Raises ReviewError.

    Flow: one model call. If the OUTPUT fails validation (invalid_scorer_output / unknown_citation), make ONE
    correction call with the same transcript and the specific error, then revalidate the whole report.
    Both calls share one deadline. Configuration, input and legitimate-result errors never trigger a correction.
    `call_model(messages, timeout_s)` is injectable for tests.
    """
    check_transcript(tr)
    start = clock()
    calls: list[dict] = []

    def call(messages: list[dict]) -> str:
        remaining = deadline_s - (clock() - start)
        if remaining <= 0:
            raise ReviewError("scoring_timeout", f"Scoring did not finish within {deadline_s:.0f} s. Please try again.",
                              retryable=True, details={"calls": calls})
        t0 = clock()
        try:
            return call_model(messages, remaining)
        finally:
            calls.append({"call_s": round(clock() - t0, 2)})

    messages = build_prompt(tr)
    raw1 = call(messages)
    first_error: ReviewError | None = None
    try:
        report = _validate(raw1, tr)
    except ReviewError as e1:
        if e1.code not in RETRYABLE_OUTPUT_CODES:
            raise                                   # e.g. insufficient_evidence is a real result, not a retry case
        first_error = e1
        try:
            raw2 = call(messages + [{"role": "assistant", "content": raw1}, _correction_message(e1, tr)])
        except ReviewError as e:
            e.details = {**(e.details or {}), "first_error": {"code": e1.code, "message": e1.message}}
            raise
        try:
            report = _validate(raw2, tr)
        except ReviewError as e2:
            if e2.code not in RETRYABLE_OUTPUT_CODES:
                raise
            raise ReviewError(
                "scoring_failed_after_correction",
                "The scorer produced an invalid report twice, so no rating was given. Please try again.",
                retryable=True,
                details={"first_error": {"code": e1.code, "message": e1.message},
                         "second_error": {"code": e2.code, "message": e2.message}, "calls": calls})
    report["timing_s"] = {"scoring": round(clock() - start, 2), "model_calls": [c["call_s"] for c in calls]}
    report["scoring"] = {"calls": len(calls), "corrected": first_error is not None,
                         "first_error": None if first_error is None else
                         {"code": first_error.code, "message": first_error.message}}
    return report
