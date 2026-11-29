"""Rubric evaluator with a configurable scoring provider (Groq or Anthropic): one model call per review,
plus at most one correction call.

Trust boundary:
  * The model returns scores, rationales and observations that cite transcript segment IDs.
  * Python resolves each ID against the REAL transcript to get the displayed excerpt and
    timestamps. The model never supplies a displayed quote or timestamp.
  * Python computes the overall rating from rubric.py. The model never supplies it.

Configuration (server-side environment only): SCORER=groq|anthropic (default groq); GROQ_API_KEY, GROQ_MODEL; optional GROQ_REASONING_EFFORT (low|medium|high) and GROQ_MAX_COMPLETION_TOKENS (both unset by default = provider defaults);
ANTHROPIC_API_KEY, ANTHROPIC_MODEL, ANTHROPIC_MAX_OUTPUT_TOKENS, ANTHROPIC_EFFORT.
Keys are never printed, logged or placed in error messages.
"""
from __future__ import annotations

import collections
import copy
import json
import os
import re
import threading
import time
from typing import Callable, Literal, Optional

from pydantic import BaseModel, Field, ValidationError, model_validator

import rubric as R
import sampling as SP

Criterion = Literal["explanation_clarity", "practice_and_checks",
                    "responsiveness_feedback", "lesson_structure"]


class ReviewError(Exception):
    """`retryable` = the same request may succeed if the user tries again (transient scoring problems).
    Configuration and input errors are never retryable."""

    def __init__(self, code: str, message: str, retryable: bool = False, details: dict | None = None):
        super().__init__(message)
        self.code, self.message, self.retryable, self.details = code, message, retryable, details
        self.offender: str | None = None     # which criterion/observation caused a validation failure (for the correction prompt)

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
    """Segment IDs and text only. No timestamps, so the model has none to repeat. For a sampled transcript a neutral
    marker line shows where parts of the lesson are not shown (without saying how long they are)."""
    orig = (tr.get("sampling") or {}).get("orig_index")
    by_after = {p["after_segment"]: p for p in pauses(tr)} if not orig else {}
    lines = []
    prev = None
    for s_ in tr["segments"]:
        if orig is not None:
            idx = orig[s_["id"]]
            if prev is not None and idx != prev + 1:
                lines.append("(a part of the lesson is not shown here)")
            prev = idx
        lines.append(f"[{s_['id']}] {s_['text']}")
        if s_["id"] in by_after:
            lines.append(f"(silence of about {by_after[s_['id']]['seconds']:.0f} seconds follows; "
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


SAMPLED_NOTICE = (
    "IMPORTANT: this is a SAMPLE of a longer lesson. Only the parts shown below were reviewed; a line reading "
    "'(a part of the lesson is not shown here)' marks each omission. Judge only what is shown. Do not claim that anything "
    "is absent from the lesson as a whole: use no transcript_wide observation. A missing element may be reported only as "
    "absent from a part that is shown and where it would be expected. If a criterion cannot be judged from the parts "
    "shown, set it to insufficient_evidence.\n\n")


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
- Each observation is ONE narrow claim about ONE thing, and cites ONLY the segments needed to support that claim
  (usually 1 or 2, never more than 4). If a claim seems to need more than 4 segments, narrow it or split it into
  several observations. If you credit an opening and a recap, write two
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
- EVERY scored criterion needs its OWN supported observation: at least one observation of kind "strength" or "concern"
  with scope "segments" whose "criterion" field is that criterion, citing segments that support it. Do not rely on
  another criterion's observation. The only alternative is an allowed transcript-wide finding (below).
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
                + (SAMPLED_NOTICE if tr.get("sampling") else "")
                + "Transcript:\n" + transcript_for_model(tr))}]


# ---------------- model call ----------------

def _scrub(text: str) -> str:
    for name in ("GROQ_API_KEY", "ANTHROPIC_API_KEY"):
        key = os.environ.get(name)
        if key:
            text = text.replace(key, "[REDACTED]")
    return text



from envfile import load_env_file, anthropic_key_diag  # noqa: E402  (shared loader; allow-listed names only)


_req = threading.local()            # evaluate() sets a per-request completion cap here for SAMPLED requests only
_usage = threading.local()          # provider functions record token usage here; evaluate() collects it per call

DEFAULT_ANTHROPIC_MODEL = "claude-opus-5-5"
DEFAULT_ANTHROPIC_MAX_OUTPUT_TOKENS = 16000     # explicit output budget (covers the model's thinking and the JSON report)
DEFAULT_ANTHROPIC_EFFORT = "medium"
SCORERS = ("groq", "anthropic")


def scorer_provider() -> str:
    """Which provider scores reviews (SCORER, default groq). An unknown value is a configuration error."""
    load_env_file()
    return (os.environ.get("SCORER") or "groq").strip().lower()


def _extract_json(text: str) -> str:
    """The model is told to return only JSON; tolerate a code fence or a stray sentence around it."""
    t = text.strip()
    if t.startswith("```"):
        t = re.sub(r"^```[a-zA-Z]*\s*|\s*```$", "", t).strip()
    if not t.startswith("{") and "{" in t and "}" in t:
        t = t[t.index("{"): t.rindex("}") + 1]
    return t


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
        extra: dict = {}
        effort = (os.environ.get("GROQ_REASONING_EFFORT") or "").strip().lower()
        if effort:
            if effort not in ("low", "medium", "high"):
                raise ReviewError("scorer_not_configured", "Scoring is misconfigured: GROQ_REASONING_EFFORT must be low, medium or high.")
            extra["reasoning_effort"] = effort
        cap = str(getattr(_req, "cap", None) or os.environ.get("GROQ_MAX_COMPLETION_TOKENS") or "").strip()   # sampled requests override
        if cap:
            if not cap.isdigit() or int(cap) < 256:
                raise ReviewError("scorer_not_configured", "Scoring is misconfigured: GROQ_MAX_COMPLETION_TOKENS must be a number of at least 256.")
            extra["max_completion_tokens"] = int(cap)
        resp = Groq(api_key=key, max_retries=0).chat.completions.create(   # max_retries=0: the deadline is strict
            model=model, messages=messages, temperature=0,
            response_format={"type": "json_object"}, timeout=timeout_s, **extra)
        u = getattr(resp, "usage", None)
        _usage.last = {"provider": "groq", "model": model, "input_tokens": getattr(u, "prompt_tokens", None),
                       "output_tokens": getattr(u, "completion_tokens", None)}
        return resp.choices[0].message.content or ""
    except ReviewError:
        raise
    except APITimeoutError:
        raise ReviewError("scoring_timeout", "The scoring service did not answer in time. Please try again.", retryable=True)
    except Exception as e:  # never surface headers or keys
        raise ReviewError("scorer_failed", f"The scoring service call failed ({type(e).__name__}): {_scrub(str(e))[:200]}",
                          retryable=True)


def _log_anthropic_auth_failure(e: Exception, model: str) -> None:
    """PRIVATE one-line server-log diagnostic for a 401/403. Fixed, allow-listed fields only: HTTP status, SDK error class,
    model id, provider request id, credential source, Secret File duplicate count and selected line number.
    Never the key, its length or hash, headers, file contents or the response body."""
    import re, sys
    status = getattr(e, "status_code", None)
    rid = getattr(e, "request_id", None)
    rid = rid if isinstance(rid, str) and re.fullmatch(r"[A-Za-z0-9_\-]{1,80}", rid) else None
    mdl = model if re.fullmatch(r"[A-Za-z0-9_.:/\-]{1,80}", model or "") else "?"
    d = anthropic_key_diag()
    entries = d.get("secret_file_entries", 0)
    print(f"ANTHROPIC_AUTH_DIAG status={status if isinstance(status, int) else None} error_class={type(e).__name__} "
          f"model={mdl} request_id={rid} credential_source={d.get('source')} "
          f"secret_file_anthropic_entries={entries} duplicate_entries={entries > 1} "
          f"selected_line={d.get('selected_line')}", file=sys.stderr, flush=True)


def anthropic_call(messages: list[dict], timeout_s: float | None = None) -> str:
    """One Anthropic Messages call; returns the reply as JSON text. Config from the environment only.

    Uses the same prompt and conversation shape as the Groq path (the system prompt is passed as `system`;
    the correction call adds an assistant turn and a user turn). An explicit output-token budget is always sent.
    No sampling parameters, prefill or thinking budget are sent (newer Claude models reject them)."""
    load_env_file()
    key = os.environ.get("ANTHROPIC_API_KEY")
    if not key:
        raise ReviewError("scorer_not_configured", "Scoring is not configured: ANTHROPIC_API_KEY is not set on the server.")
    model = os.environ.get("ANTHROPIC_MODEL") or DEFAULT_ANTHROPIC_MODEL
    try:
        max_tokens = int(os.environ.get("ANTHROPIC_MAX_OUTPUT_TOKENS") or DEFAULT_ANTHROPIC_MAX_OUTPUT_TOKENS)
    except ValueError:
        raise ReviewError("scorer_not_configured", "Scoring is misconfigured: ANTHROPIC_MAX_OUTPUT_TOKENS is not a number.")
    effort = os.environ.get("ANTHROPIC_EFFORT") or DEFAULT_ANTHROPIC_EFFORT
    system = "\n\n".join(m["content"] for m in messages if m["role"] == "system")
    turns = [{"role": m["role"], "content": m["content"]} for m in messages if m["role"] != "system"]
    try:
        import anthropic
        client = anthropic.Anthropic(api_key=key, max_retries=0)          # max_retries=0: the shared deadline is strict
        kwargs = dict(model=model, max_tokens=max_tokens, system=system, messages=turns,
                      output_config={"effort": effort}, timeout=timeout_s)
        resp = client.messages.create(**kwargs)
        u = getattr(resp, "usage", None)
        _usage.last = {"provider": "anthropic", "model": getattr(resp, "model", None) or model,
                       "input_tokens": getattr(u, "input_tokens", None), "output_tokens": getattr(u, "output_tokens", None),
                       "max_output_tokens": max_tokens, "stop_reason": getattr(resp, "stop_reason", None)}
        if resp.stop_reason == "refusal":
            raise ReviewError("scorer_refused", "The scoring model declined to assess this recording.")
        text = "".join(b.text for b in resp.content if getattr(b, "type", None) == "text")
        # A reply cut off by the output budget (stop_reason "max_tokens") is returned as is: it fails validation as
        # invalid JSON and so gets the single correction call. The stop reason stays in the recorded usage.
        return _extract_json(text)
    except ReviewError:
        raise
    except Exception as e:            # never surface headers or keys
        name = type(e).__name__
        if name == "APITimeoutError":
            raise ReviewError("scoring_timeout", "The scoring service did not answer in time. Please try again.", retryable=True)
        if name == "NotFoundError":
            raise ReviewError("scorer_not_configured", f"The configured scoring model '{model}' was not found.")
        if name in ("AuthenticationError", "PermissionDeniedError"):
            _log_anthropic_auth_failure(e, model)
            raise ReviewError("scorer_failed", f"The scoring service rejected this server's credentials ({name}).")
        retry = name in ("RateLimitError", "InternalServerError", "APIConnectionError", "OverloadedError") or \
            (getattr(e, "status_code", 0) or 0) >= 500
        raise ReviewError("scorer_failed", f"The scoring service call failed ({name}): {_scrub(str(e))[:200]}", retryable=retry)


def score_call(messages: list[dict], timeout_s: float | None = None) -> str:
    """Default model call: dispatches to the provider named by SCORER."""
    provider = scorer_provider()
    if provider == "anthropic":
        return anthropic_call(messages, timeout_s)
    if provider == "groq":
        return groq_call(messages, timeout_s)
    raise ReviewError("scorer_not_configured", f"Scoring is misconfigured: unknown scoring provider '{provider}'.")


# ---------------- citation resolution and report assembly ----------------

def resolve_citations(model_report: ModelReport, tr: dict) -> list[dict]:
    """Look up each cited ID in the real transcript. Unknown IDs reject the whole report."""
    by_id = {s["id"]: s for s in tr["segments"]}
    unknown = sorted({sid for o in model_report.observations for sid in o.segment_ids if sid not in by_id})
    if unknown:
        err = ReviewError("unknown_citation",
                          f"The scorer cited segments that do not exist in the transcript: {', '.join(unknown)}. "
                          "The report was rejected.")
        for i, o in enumerate(model_report.observations):
            if any(sid not in by_id for sid in o.segment_ids):
                err.offender = f"observation #{i + 1} (criterion '{o.criterion}', kind '{o.kind}') cites a segment that does not exist"
                break
        raise err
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


def _find_offender(data, first_error: dict) -> str | None:
    """Name the criterion or observation behind a validation error, from indexes and criterion names only
    (never the model's free text), so the correction call can point at the exact problem."""
    loc, msg = list(first_error.get("loc", ())), str(first_error.get("msg", ""))
    try:
        if len(loc) >= 2 and loc[0] == "observations" and isinstance(loc[1], int) and isinstance(data, dict):
            o = data["observations"][loc[1]]
            n = len(o.get("segment_ids") or []) if isinstance(o, dict) else 0
            field = loc[2] if len(loc) > 2 else "this observation"
            extra = f" and cites {n} segment(s)" if field == "segment_ids" else ""
            return f"observation #{loc[1] + 1} (criterion '{o.get('criterion')}', kind '{o.get('kind')}'){extra}; field: {field}"
        if len(loc) >= 2 and loc[0] == "criteria" and isinstance(loc[1], int) and isinstance(data, dict):
            return f"the entry for criterion '{data['criteria'][loc[1]].get('criterion')}'"
    except (KeyError, IndexError, TypeError, AttributeError):
        pass
    m = re.search(r"\b(" + "|".join(R.CRITERIA) + r")\b", msg)
    return f"criterion '{m.group(1)}'" if m else None


def parse_model_output(raw: str) -> ModelReport:
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        raise ReviewError("invalid_scorer_output", "The scorer did not return valid JSON.")
    try:
        return ModelReport.model_validate(data)
    except ValidationError as e:
        first = e.errors()[0]
        err = ReviewError("invalid_scorer_output",
                          f"The scorer's report failed validation: {first['msg']} "
                          f"({'.'.join(str(p) for p in first['loc'])}).")
        err.offender = _find_offender(data, first)
        raise err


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


def build_report(model_report: ModelReport, tr: dict, full: dict | None = None) -> dict:
    full = full or tr                      # context signals describe the whole recording, citations only what was shown
    observations = resolve_citations(model_report, tr)
    scores = {c.criterion: (c.score if c.status == "scored" else None) for c in model_report.criteria}
    import assessment as A, scoring as SC, talk as TK
    cues = A.speech_cues(full)
    stretch = TK.longest(full["segments"])
    try:
        agg = SC.aggregate(scores, stretch["longest_s"], cues)
        rating, mean = agg["band"], agg["mean"]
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
    dims = [{"key": d, "title": SC.TITLES[d], "level": agg["levels"][d], "weight": R.DIMENSION_WEIGHTS[d],
             "source": ("model" if d in SC.MODEL_DIMS else "measured" if d == "teacher_monologue" else "cue")}
            for d in R.DIMENSION_WEIGHTS]
    conf = A.confidence(mean, criteria_out, full, SP.describe(tr if tr.get("sampling") else None, full))
    if agg["gates"]:
        conf = {**conf, "level": "low", "reasons": conf["reasons"] + ["a fixed gate limited the band (see how the rating was reached)"]}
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
            "pauses": pauses(full),
            "segments": len(full["segments"]),
            "speech_seconds": round(sum(s["end"] - s["start"] for s in full["segments"]), 1),
            "note": "No speaker labels are available; pauses, talk ratio and camera state are not scored.",
        },
        "dimensions": dims, "gates": agg["gates"], "talk_stretch": stretch,
        "confidence": conf,
        "next_steps": A.next_steps(criteria_out),
        "speech_cues": cues,
        "recording_conditions": full.get("audio"),
    }


def _correction_message(err: ReviewError, tr: dict, compact: bool = False) -> dict:
    """The follow-up that asks for a corrected report. `compact` (token-limited providers) leaves out the list of every
    segment ID, because the prompt already shows them and the list alone could push the request over the limit."""
    where = (f"The problem is in: {err.offender}.\n" if err.offender else "")
    ids = ("Cite only segment IDs that appear in the transcript shown above. " if compact
           else f"Cite only these segment IDs: {', '.join(x['id'] for x in tr['segments'])}. ")
    return {"role": "user", "content": (
        f"Your previous report was rejected by validation: {err.message}\n{where}"
        "Return the COMPLETE corrected JSON report: all four criteria and ALL observations, not only the one that was wrong. "
        "Keep each observation to one narrow claim that cites only the segments needed (at most 4), and give every scored "
        "criterion its own supported observation (or an allowed transcript-wide finding), following every rule in the "
        f"instructions, for the same transcript. {ids}Return only JSON.")}


def _validate(raw: str, tr: dict, full: dict | None = None) -> dict:
    mr = parse_model_output(raw)
    if tr.get("sampling"):
        for i, o in enumerate(mr.observations):
            if o.scope == "transcript_wide":
                err = ReviewError("invalid_scorer_output",
                                  "A transcript-wide observation is not allowed because only parts of the lesson were reviewed; "
                                  "report a concern only for a shown part, or use insufficient_evidence.")
                err.offender = f"observation #{i + 1} (criterion '{o.criterion}') is transcript-wide"
                raise err
    return build_report(mr, tr, full)


TPM_MARGIN = 400              # tokens kept free under the per-minute limit for a SAMPLED request
FULL_MARGIN = 250             # smaller margin when deciding that the COMPLETE request fits (its estimate is tighter)
DEFAULT_GROQ_TPM = 8000       # Groq free tier, openai/gpt-oss-120b (measured from rate-limit headers)
DEFAULT_FULL_CAP = 3000       # the existing full-transcript completion cap (cloud image default)
DEFAULT_SAMPLED_CAP = 2200    # completion cap for sampled requests, leaving room for transcript
FULL_FIT_CHARS_PER_TOKEN = 3.8   # measured 3.9 on a complete 10-minute prompt; used only to decide that a request fits


def _num(name: str, default: float) -> float | None:
    try:
        return float(os.environ.get(name) or default)
    except ValueError:
        return None


def token_limits() -> dict | None:
    """Per-minute token limit and completion caps for the active provider, or None when no such limit applies (Anthropic).
    Groq counts input plus the requested completion tokens against its per-minute limit."""
    if scorer_provider() != "groq":
        return None
    load_env_file()
    limit, full_cap, sampled_cap = (_num("GROQ_TPM_LIMIT", DEFAULT_GROQ_TPM), _num("GROQ_MAX_COMPLETION_TOKENS", DEFAULT_FULL_CAP),
                                    _num("GROQ_SAMPLED_MAX_COMPLETION_TOKENS", DEFAULT_SAMPLED_CAP))
    if None in (limit, full_cap, sampled_cap):
        return None
    return {"limit": limit, "full_cap": full_cap, "sampled_cap": sampled_cap}


def sampling_budget() -> float | None:
    """Estimated TRANSCRIPT tokens that fit one SAMPLED request (system prompt + sampled notice + transcript + sampled cap
    + margin <= limit), or None when no per-minute limit applies."""
    lim = token_limits()
    if lim is None:
        return None
    system_chars = len(build_prompt({"segments": [{"id": "seg-0001", "start": 0.0, "end": 1.0, "text": "x"}], "duration_s": 1.0})[0]["content"])
    system_chars += len(SAMPLED_NOTICE) + 160                      # sampled notice and the coverage line
    return max(500.0, lim["limit"] - lim["sampled_cap"] - TPM_MARGIN - SP.est_tokens(system_chars))


def _full_request_fits(tr: dict, lim: dict) -> bool:
    """Does the COMPLETE request (whole transcript, existing completion cap) fit the per-minute limit?"""
    chars = sum(len(m["content"]) for m in build_prompt(tr))
    return chars / FULL_FIT_CHARS_PER_TOKEN + lim["full_cap"] <= lim["limit"] - FULL_MARGIN


def _request_fits(messages: list[dict], lim: dict | None, cap: float) -> bool:
    """Can this request be sent at all under the per-minute token limit (input + requested output)?"""
    if lim is None:
        return True
    return SP.est_tokens(sum(len(m["content"]) for m in messages)) + cap <= lim["limit"] - 150


def _wait_for_token_window(calls: list[dict], messages: list[dict], lim: dict | None, cap: float,
                           deadline_s: float, clock, start: float, sleep, first_n: int | None = None) -> bool:
    """Prepare a correction call under a per-minute token limit. It re-sends the whole prompt, so (1) if the request alone
    would exceed the limit it can never succeed (HTTP 413), and this returns False; (2) if it would exceed the limit together
    with the first call within the same minute (HTTP 429), wait for the window to clear, as long as the shared deadline allows.
    Returns True when the correction call may be made."""
    if lim is None:
        return True
    first = calls[0] if calls else {}
    u = first.get("usage") or {}
    first_in = u.get("input_tokens")
    if first_in and first_n is not None:      # calibrate on the first call's MEASURED input, estimate only what was added
        need = first_in + SP.est_tokens(sum(len(m["content"]) for m in messages[first_n:])) + cap
    else:
        need = SP.est_tokens(sum(len(m["content"]) for m in messages)) + cap
    if need > lim["limit"] - 150:                                # cannot fit even on its own
        return False
    used = (u.get("input_tokens") or 0) + (u.get("output_tokens") or 0)
    if used + need <= lim["limit"]:
        return True
    wait = max(0.0, 61.0 - (clock() - start))                       # the first call began at `start`
    if wait > 0:
        if (deadline_s - (clock() - start)) > wait + 20:
            sleep(wait)
        else:
            return False                                         # the shared deadline cannot absorb the wait
    return True


def _too_large(e: Exception) -> bool:
    m = str(getattr(e, "message", e))
    return "413" in m or "Request too large" in m


def _evaluate_impl(tr: dict, call_model: Callable[..., str] = score_call,
             deadline_s: float = R.SCORING_DEADLINE_SECONDS, clock: Callable[[], float] = time.monotonic,
             token_budget: float | None = None, sleep: Callable[[float], None] = time.sleep) -> dict:
    """Score a transcript from app/transcribe.py. Raises ReviewError.

    Flow: one model call. If the OUTPUT fails validation (invalid_scorer_output / unknown_citation), make ONE
    correction call with the same transcript and the specific error, then revalidate the whole report.
    Both calls share one deadline. Configuration, input and legitimate-result errors never trigger a correction.
    `call_model(messages, timeout_s)` is injectable for tests.

    Per-minute token limits (Groq): when the COMPLETE request fits, nothing changes (whole transcript, existing completion
    cap). Otherwise the transcript is sampled within a token budget, the SAMPLED completion cap is used for that request,
    and the report discloses what was reviewed. If the provider still refuses a complete request as too large, it is
    retried once as a sample.
    """
    check_transcript(tr)
    full = tr
    lim = token_limits()
    sampled = None
    cap = lim["full_cap"] if lim else 0.0
    if token_budget is not None:                                    # explicit budget (tests, tools)
        sampled = SP.select(tr, token_budget)
        if sampled and lim:
            cap = lim["sampled_cap"]
    elif lim is not None and not _full_request_fits(tr, lim):
        sampled = SP.select(tr, sampling_budget())
        cap = lim["sampled_cap"]
    if sampled:
        tr = sampled
    _req.cap = int(cap) if (sampled and lim) else None
    start = clock()
    calls: list[dict] = []

    def call(messages: list[dict]) -> str:
        remaining = deadline_s - (clock() - start)
        if remaining <= 0:
            raise ReviewError("scoring_timeout", f"Scoring did not finish within {deadline_s:.0f} s. Please try again.",
                              retryable=True, details={"calls": calls})
        t0 = clock()
        _usage.last = None
        try:
            return call_model(messages, remaining)
        finally:
            entry = {"call_s": round(clock() - t0, 2)}
            if getattr(_usage, "last", None):
                entry["usage"] = _usage.last
            calls.append(entry)

    messages = build_prompt(tr)
    try:
        try:
            raw1 = call(messages)
        except ReviewError as e0:
            # A complete request the provider still calls too large: retry once as a sample (never for an already sampled one).
            if lim is not None and not sampled and _too_large(e0):
                sampled = SP.select(tr, sampling_budget())      # None if the whole transcript fits the sampled budget
                cap = lim["sampled_cap"]; _req.cap = int(cap)    # the smaller completion cap alone may be enough
                if sampled:
                    tr = sampled
                messages = build_prompt(tr)
                raw1 = call(messages)
            else:
                raise
        return _finish(raw1, tr, full, sampled, messages, call, calls, lim, cap, deadline_s, clock, start, sleep)
    finally:
        _req.cap = None


def _finish(raw1, tr, full, sampled, messages, call, calls, lim, cap, deadline_s, clock, start, sleep) -> dict:
    first_error: ReviewError | None = None
    try:
        report = _validate(raw1, tr, full)
    except ReviewError as e1:
        if e1.code not in RETRYABLE_OUTPUT_CODES:
            raise                                   # e.g. insufficient_evidence is a real result, not a retry case
        first_error = e1
        # The full correction echoes the previous reply and lists every segment ID. Under a per-minute token limit it
        # may not fit, so fall back to a compact one (no echo, no ID list); if that does not fit either it fails below.
        corr = [{"role": "assistant", "content": raw1}, _correction_message(e1, tr)]
        # A correction rewrites a report that already exists, so it needs only the smaller (sampled) completion cap; that also
        # keeps a short clip's correction inside the per-minute window without waiting.
        corr_cap = min(cap, lim["sampled_cap"]) if lim else cap
        if not _request_fits(messages + corr, lim, corr_cap):
            corr = [_correction_message(e1, tr, compact=True)]
        if not _wait_for_token_window(calls, messages + corr, lim, corr_cap, deadline_s, clock, start, sleep, first_n=len(messages)):
            raise ReviewError("scoring_failed_after_correction",
                              "The scorer's first report was invalid, and a corrected attempt would not fit the scoring service's "
                              "token limit. Please try again.", retryable=True,
                              details={"first_error": {"code": e1.code, "message": e1.message}, "calls": calls})
        if lim:
            _req.cap = int(corr_cap)
        try:
            raw2 = call(messages + corr)
        except ReviewError as e:
            e.details = {**(e.details or {}), "first_error": {"code": e1.code, "message": e1.message}}
            raise
        try:
            report = _validate(raw2, tr, full)
        except ReviewError as e2:
            if e2.code not in RETRYABLE_OUTPUT_CODES:
                raise
            raise ReviewError(
                "scoring_failed_after_correction",
                "The scorer produced an invalid report twice, so no rating was given. Please try again.",
                retryable=True,
                details={"first_error": {"code": e1.code, "message": e1.message},
                         "second_error": {"code": e2.code, "message": e2.message}, "calls": calls})
    report["sampling"] = SP.describe(sampled, full)
    report["timing_s"] = {"scoring": round(clock() - start, 2), "model_calls": [c["call_s"] for c in calls]}
    usage = [c.get("usage") for c in calls]
    first_usage = next((u for u in usage if u), None)
    report["scoring"] = {"calls": len(calls), "corrected": first_error is not None,
                         "provider": first_usage["provider"] if first_usage else None,
                         "model": first_usage["model"] if first_usage else None, "usage": usage,
                         "first_error": None if first_error is None else
                         {"code": first_error.code, "message": first_error.message}}
    return report


# ---- Repeat submissions -------------------------------------------------------------------------
# The scoring model can answer slightly differently on identical input. So that the SAME transcript always gets the SAME
# report within one server session, a finished report is kept (in memory only, bounded) under a hash of the transcript text
# and times and the rubric version, and returned (flagged) if the same transcript is scored again. It is not persisted.
_REPEAT_CACHE: "collections.OrderedDict[str, dict]" = collections.OrderedDict()
REPEAT_CACHE_MAX = 32


def transcript_key(tr: dict) -> str:
    import hashlib
    parts = [R.RUBRIC_VERSION, os.environ.get("SCORER") or "", os.environ.get("ANTHROPIC_MODEL") or "", str(tr.get("duration_s"))]
    parts += [f"{s['start']}|{s['end']}|{s['text']}" for s in tr["segments"]]
    return hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()


def evaluate(tr: dict, call_model: Callable[..., str] | None = None, **kw) -> dict:
    """evaluate with a repeat cache for production calls (an injected `call_model`, as in tests, is never cached)."""
    if call_model is not None:
        return _evaluate_impl(tr, call_model=call_model, **kw)
    check_transcript(tr)
    key = transcript_key(tr)
    hit = _REPEAT_CACHE.get(key)
    if hit is not None:
        _REPEAT_CACHE.move_to_end(key)
        return {**copy.deepcopy(hit), "repeat_of_earlier_review": True}
    rep = _evaluate_impl(tr, **kw)
    _REPEAT_CACHE[key] = copy.deepcopy(rep)
    while len(_REPEAT_CACHE) > REPEAT_CACHE_MAX:
        _REPEAT_CACHE.popitem(last=False)
    return rep
