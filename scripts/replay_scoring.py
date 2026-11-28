"""Replay a SAVED transcript through the configured scoring provider and report model, tokens, time and validity.
usage: SCORER=anthropic python scripts/replay_scoring.py <transcript.json> <name>
Synthetic data only. Saves the raw model reply of each call (data/synthetic/reviews/<name>.raw[.N].json) and the report."""
import json, os, sys, time
from pathlib import Path
sys.path.insert(0, "app")
import evaluate as E

src, name = sys.argv[1], sys.argv[2]
tr = json.load(open(src))
out = Path("data/synthetic/reviews"); out.mkdir(parents=True, exist_ok=True)
n = 0
def call(messages, timeout_s=None):
    global n
    n += 1
    raw = E.score_call(messages, timeout_s)
    (out / (f"{name}.raw.json" if n == 1 else f"{name}.raw.{n}.json")).write_text(raw)    # saved before validation
    return raw

print(f"provider: {E.scorer_provider()} | segments: {len(tr['segments'])} | media: {tr.get('duration_s')} s")
t0 = time.perf_counter()
try:
    rep = E.evaluate(tr, call_model=call)
    ok, err = True, None
except E.ReviewError as e:
    rep, ok, err = e.to_dict(), False, e
elapsed = time.perf_counter() - t0
(out / f"{name}.report.json").write_text(json.dumps(rep, indent=1, ensure_ascii=False, default=str))
print(f"elapsed: {elapsed:.1f} s | model calls made: {n} | final report validates: {ok}")
if ok:
    s = rep["scoring"]
    print(f"model id: {s['model']} | corrected: {s['corrected']} | first_error: {s['first_error']}")
    for i, u in enumerate(s["usage"], 1): print(f"  call {i}: {u}")
    print("rating:", rep["rating"], rep["mean_score"], "| scores:", {c["criterion"]: (c["score"] if c["status"] == "scored" else "insufficient") for c in rep["criteria"]})
else:
    print("ERROR:", json.dumps(rep["error"], ensure_ascii=False)[:800])
