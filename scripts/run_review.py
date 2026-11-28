"""Transcribe (app/transcribe.py) then score (app/evaluate.py). SYNTHETIC media only in this phase.
usage: run_review.py <media-or-saved-transcript.json> <name>
  media            -> transcribes, saves data/synthetic/transcripts/<name>.transcript.json
  transcript .json -> skips transcription and scores the saved transcript
outputs: data/synthetic/reviews/<name>.report.json and <name>.raw[.N].json (one raw file per model call)"""
import json, sys, time
from pathlib import Path
sys.path.insert(0, "app")
import transcribe as T, evaluate as E

src, name = sys.argv[1], sys.argv[2]
out = Path("data/synthetic/reviews"); out.mkdir(parents=True, exist_ok=True)
tdir = Path("data/synthetic/transcripts"); tdir.mkdir(parents=True, exist_ok=True)
n_calls = 0

def call(messages, timeout_s=None):
    global n_calls
    n_calls += 1
    raw = E.groq_call(messages, timeout_s)
    (out / (f"{name}.raw.json" if n_calls == 1 else f"{name}.raw.{n_calls}.json")).write_text(raw)   # saved BEFORE validation
    return raw

def clean(o):  # never let a stray numpy value stop the report being written
    return o.item() if hasattr(o, "item") else str(o)

t0 = time.perf_counter()
stages = {}
try:
    if src.endswith(".json"):
        tr = json.load(open(src)); stages["transcription"] = "saved transcript (not re-transcribed)"
    else:
        tr = T.transcribe(src)
        stages["transcription"] = tr["timing_s"]
        (tdir / f"{name}.transcript.json").write_text(json.dumps(tr, indent=1, ensure_ascii=False, default=clean))
    rep = E.evaluate(tr, call_model=call)
    rep["media_duration_s"] = tr.get("duration_s")
except (T.TranscriptionError, E.ReviewError) as e:
    rep = e.to_dict()
rep["stages_s"] = {**stages, "end_to_end": round(time.perf_counter() - t0, 2), "model_calls_made": n_calls}
(out / f"{name}.report.json").write_text(json.dumps(rep, indent=1, ensure_ascii=False, default=clean))
print(json.dumps({k: rep.get(k) for k in ("ok", "rating", "mean_score", "error", "scoring", "stages_s")}, indent=1, default=clean)[:900])
