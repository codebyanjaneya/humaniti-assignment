"""Token-budgeted sampling for small-limit providers: synthetic transcripts and canned model output only."""
import json, os, re, sys, unittest
from pathlib import Path
from unittest import mock
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import evaluate as E, rubric as R, sampling as SP


def long_tr(n=400, step=6.0, gap_every=0):
    """n synthetic segments, one every `step` seconds, ~60 characters each (invented text)."""
    segs, t = [], 0.0
    for i in range(1, n + 1):
        if gap_every and i % gap_every == 0:
            t += 5.0                                               # a 5 s silence after every gap_every-th segment
        segs.append({"id": f"seg-{i:04d}", "start": round(t, 2), "end": round(t + 4.0, 2),
                     "text": f"Synthetic teaching line number {i} with some words to fill space."})
        t += step
    return {"source": "synthetic", "duration_s": round(t + 5, 2), "segments": segs}


def crit(n, s=2): return {"criterion": n, "status": "scored", "score": s, "rationale": "r", "evidence_gap": None}
def obs(n, ids, kind="strength", scope="segments", element=None):
    o = {"criterion": n, "kind": kind, "scope": scope, "note": "n", "segment_ids": ids}
    if n == "lesson_structure" and kind != "context": o["element"] = element or "opening"
    return o
def report_citing(ids):
    return {"criteria": [crit(c) for c in R.CRITERIA], "observations": [obs(c, ids[:1]) for c in R.CRITERIA], "summary": "s"}


class Select(unittest.TestCase):
    def test_fits_means_no_sampling(self):
        tr = long_tr(20)
        self.assertIsNone(SP.select(tr, 10_000))
        d = SP.describe(None, tr)
        self.assertEqual((d["sampled"], d["reviewed_fraction"], d["total_seconds"]), (False, 1.0, tr["duration_s"]))   # whole recording reviewed

    def test_sample_fits_the_budget_and_keeps_both_edges(self):
        tr = long_tr(400); budget = 1500
        s = SP.select(tr, budget)
        chars = sum(SP.line_chars(x) for x in s["segments"])
        self.assertLessEqual(chars, budget * SP.CHARS_PER_TOKEN)
        self.assertEqual(s["segments"][0]["id"], "seg-0001"); self.assertEqual(s["segments"][-1]["id"], "seg-0400")
        self.assertGreater(len(s["segments"]), 20)

    def test_windows_are_spread_through_the_lesson(self):
        tr = long_tr(400); s = SP.select(tr, 1500)
        rs = s["sampling"]["ranges"]; dur = tr["duration_s"]
        self.assertGreaterEqual(len(rs), 5)
        for lo, hi in ((0.15, 0.35), (0.35, 0.55), (0.55, 0.75), (0.75, 0.9)):    # something reviewed in each part of the lesson
            self.assertTrue(any(lo * dur <= (r["start"] + r["end"]) / 2 <= hi * dur for r in rs), (lo, hi, rs))

    def test_ids_order_and_timestamps_are_the_originals(self):
        tr = long_tr(400); by = {x["id"]: x for x in tr["segments"]}
        s = SP.select(tr, 1500)
        ids = [x["id"] for x in s["segments"]]
        self.assertEqual(ids, sorted(ids))
        for x in s["segments"]: self.assertEqual(x, by[x["id"]])
        self.assertEqual(len(tr["segments"]), 400)                              # the input is not modified
        self.assertNotIn("sampling", tr)

    def test_ranges_are_merged_runs_and_describe_discloses_them(self):
        tr = long_tr(400); s = SP.select(tr, 1500); d = SP.describe(s, tr)
        self.assertTrue(d["sampled"]); self.assertEqual(d["total_segments"], 400); self.assertEqual(d["reviewed_segments"], len(s["segments"]))
        self.assertEqual(sum(r["segments"] for r in d["reviewed_ranges"]), d["reviewed_segments"])
        self.assertAlmostEqual(d["reviewed_seconds"], sum(r["end"] - r["start"] for r in d["reviewed_ranges"]), places=0)
        self.assertTrue(0 < d["reviewed_fraction"] < 1)
        for a, b in zip(d["reviewed_ranges"], d["reviewed_ranges"][1:]): self.assertLess(a["end"], b["start"])
        json.dumps(d)                                                           # JSON-serialisable (no numpy, no sets)

    def test_tiny_budget_still_returns_something_valid(self):
        s = SP.select(long_tr(400), 10)
        self.assertTrue(len(s["segments"]) >= 1)


class PromptAndReport(unittest.TestCase):
    def setUp(self):
        E._REPEAT_CACHE.clear()          # repeat cache must not carry results between tests
        self.tr = long_tr(400, gap_every=7)                                    # 5 s silences appear in the full transcript
        self.s = SP.select(self.tr, 1500)

    def test_marker_only_where_parts_are_omitted_and_no_timestamps(self):
        text = E.transcript_for_model(self.s)
        self.assertIn("(a part of the lesson is not shown here)", text)
        self.assertEqual(text.count("(a part of the lesson is not shown here)"), len(self.s["sampling"]["ranges"]) - 1)
        self.assertFalse(re.search(r"\b\d{1,2}:\d{2}\b", text))                            # no timestamps for the model to repeat
        lines = text.split("\n")
        for i, line in enumerate(lines):
            if line.startswith("(a part of the lesson"):
                self.assertFalse(lines[i - 1].startswith("(silence"))                       # a silence note never bridges an omission
        full_silences = E.transcript_for_model(self.tr).count("(silence of about")
        self.assertGreater(full_silences, 0)                                                  # the full transcript does have them

    def test_user_message_carries_the_sampled_notice_only_when_sampled(self):
        self.assertIn("this is a SAMPLE", E.build_prompt(self.s)[1]["content"])
        self.assertNotIn("this is a SAMPLE", E.build_prompt(long_tr(20))[1]["content"])

    def evaluate(self, d, **kw):
        return E.evaluate(self.tr, call_model=lambda m, t=None: json.dumps(d), token_budget=1500, **kw)

    def test_report_discloses_what_was_reviewed_and_context_covers_the_whole_recording(self):
        shown = self.s["segments"][3]["id"]
        rep = self.evaluate(report_citing([shown]))
        self.assertTrue(rep["sampling"]["sampled"]); self.assertEqual(rep["sampling"]["total_segments"], 400)
        self.assertEqual(rep["context_signals"]["segments"], 400)              # not the sampled count
        c = rep["criteria"][0]["observations"][0]["citations"][0]
        orig = {x["id"]: x for x in self.tr["segments"]}[shown]
        self.assertEqual((c["start"], c["end"], c["excerpt"]), (orig["start"], orig["end"], orig["text"]))   # original moment
        self.assertEqual(c["play_start"], round(max(0, orig["start"] - R.PLAY_PAD_BEFORE_S), 2))

    def test_unsampled_report_says_so(self):
        rep = E.evaluate(long_tr(20), call_model=lambda m, t=None: json.dumps(report_citing(["seg-0003"])), token_budget=99999)
        self.assertEqual((rep["sampling"]["sampled"], rep["sampling"]["reviewed_fraction"]), (False, 1.0))

    def test_citing_a_segment_that_was_not_shown_is_rejected_and_corrected(self):
        shown = {x["id"] for x in self.s["segments"]}
        hidden = next(x["id"] for x in self.tr["segments"] if x["id"] not in shown)
        calls = []
        def model(m, t=None):
            calls.append(m); return json.dumps(report_citing([hidden] if len(calls) == 1 else [self.s["segments"][2]["id"]]))
        # a limit tight enough that the FULL correction (echo + id list) does not fit but the compact one does
        with mock.patch.dict(os.environ, {"SCORER": "groq", "GROQ_MAX_COMPLETION_TOKENS": "2200", "GROQ_TPM_LIMIT": "6300"}):
            rep = E.evaluate(self.tr, call_model=model, token_budget=1500, sleep=lambda x: None)
        self.assertEqual(len(calls), 2); self.assertTrue(rep["scoring"]["corrected"])
        self.assertEqual(rep["scoring"]["first_error"]["code"], "unknown_citation")
        corr = calls[1][-1]["content"]
        self.assertNotIn("seg-0001, seg-0002", corr)                            # no list of segment ids offered
        self.assertIn("Cite only segment IDs that appear in the transcript shown above", corr)
        self.assertEqual([m["role"] for m in calls[1]], ["system", "user", "user"])   # compact: no echo of the previous reply
        self.assertLess(len(corr), 900)                                         # and no list of every segment id

    def test_transcript_wide_claims_are_refused_for_a_sample(self):
        d = report_citing([self.s["segments"][2]["id"]])
        d["observations"].append(obs("practice_and_checks", [], kind="concern", scope="transcript_wide"))
        calls = []
        def model(m, t=None):
            calls.append(m); return json.dumps(d if len(calls) == 1 else report_citing([self.s["segments"][2]["id"]]))
        rep = E.evaluate(self.tr, call_model=model, token_budget=1500, sleep=lambda x: None)
        self.assertTrue(rep["scoring"]["corrected"]); self.assertIn("only parts of the lesson were reviewed", rep["scoring"]["first_error"]["message"])
        # the same claim stays valid for an unsampled transcript
        wide = report_citing(["seg-0003"])
        wide["observations"].append(obs("practice_and_checks", [], kind="concern", scope="transcript_wide"))
        rep2 = E.evaluate(long_tr(20), call_model=lambda m, t=None: json.dumps(wide), token_budget=99999)
        self.assertFalse(rep2["scoring"]["corrected"])


class Budget(unittest.TestCase):
    def test_anthropic_is_never_sampled(self):
        with mock.patch.dict(os.environ, {"SCORER": "anthropic"}):
            self.assertIsNone(E.sampling_budget())

    def test_groq_budget_follows_the_limit_and_the_sampled_cap(self):
        with mock.patch.dict(os.environ, {"SCORER": "groq", "GROQ_SAMPLED_MAX_COMPLETION_TOKENS": "2200", "GROQ_TPM_LIMIT": "8000"}):
            a = E.sampling_budget()
        with mock.patch.dict(os.environ, {"SCORER": "groq", "GROQ_SAMPLED_MAX_COMPLETION_TOKENS": "3000", "GROQ_TPM_LIMIT": "8000"}):
            b = E.sampling_budget()
        self.assertGreater(a, b); self.assertAlmostEqual(a - b, 800, delta=1)
        self.assertTrue(2500 < a < 4500)                                        # a few thousand transcript tokens, not the whole class

    def test_full_prompt_for_the_budget_stays_under_the_limit(self):
        with mock.patch.dict(os.environ, {"SCORER": "groq", "GROQ_SAMPLED_MAX_COMPLETION_TOKENS": "2200", "GROQ_TPM_LIMIT": "8000"}):
            budget = E.sampling_budget(); s = SP.select(long_tr(800), budget)
        msgs = E.build_prompt(s)
        est_input = SP.est_tokens(sum(len(m["content"]) for m in msgs))
        self.assertLessEqual(est_input + 2200, 8000 - E.TPM_MARGIN + 150)       # input + requested output + margin <= limit (with estimate slack)


class CorrectionWait(unittest.TestCase):
    """A correction call re-sends the prompt; with a per-minute token limit it must wait for the window to clear."""
    def run_case(self, scorer, deadline_s=90.0, used=(4800, 1000)):
        t = [0.0]; sleeps = []
        def clock(): return t[0]
        def sleep(x): sleeps.append(x); t[0] += x
        n = [0]
        def model(m, to=None):
            n[0] += 1; t[0] += 5.0
            E._usage.last = {"provider": "groq", "model": "m", "input_tokens": used[0], "output_tokens": used[1]}
            return "not json" if n[0] == 1 else json.dumps(report_citing(["seg-0003"]))
        with mock.patch.dict(os.environ, {"SCORER": scorer, "GROQ_MAX_COMPLETION_TOKENS": "2200", "GROQ_TPM_LIMIT": "8000"}):
            rep = E.evaluate(long_tr(20), call_model=model, deadline_s=deadline_s, clock=clock, sleep=sleep, token_budget=99999)
        return rep, sleeps

    def test_groq_waits_for_the_window_before_the_correction_call(self):
        rep, sleeps = self.run_case("groq")
        self.assertEqual(len(sleeps), 1); self.assertAlmostEqual(sleeps[0], 61.0 - 5.0, delta=1.0)
        self.assertTrue(rep["scoring"]["corrected"])

    def test_no_wait_for_anthropic(self):
        rep, sleeps = self.run_case("anthropic")
        self.assertEqual(sleeps, []); self.assertTrue(rep["scoring"]["corrected"])

    def test_no_wait_when_the_two_calls_fit_in_one_window(self):
        rep, sleeps = self.run_case("groq", used=(300, 100))
        self.assertEqual(sleeps, [])

    def test_a_wait_that_would_overrun_the_deadline_fails_cleanly_without_a_second_call(self):
        with self.assertRaises(E.ReviewError) as cm:
            self.run_case("groq", deadline_s=60.0)
        self.assertEqual(cm.exception.code, "scoring_failed_after_correction"); self.assertTrue(cm.exception.retryable)
        self.assertEqual(len(cm.exception.details["calls"]), 1)

    def test_a_correction_too_large_for_the_limit_is_never_sent(self):
        n = [0]
        def model(m, to=None):
            n[0] += 1; E._usage.last = {"provider": "groq", "model": "m", "input_tokens": 3000, "output_tokens": 100}   # measured input of the first call
            return "not json"
        with mock.patch.dict(os.environ, {"SCORER": "groq", "GROQ_MAX_COMPLETION_TOKENS": "2200", "GROQ_TPM_LIMIT": "4000"}):
            with self.assertRaises(E.ReviewError) as cm:
                E.evaluate(long_tr(20), call_model=model, token_budget=99999, sleep=lambda x: None)
        self.assertEqual(n[0], 1)                                                # a 413 would have followed; it was not attempted
        self.assertEqual(cm.exception.code, "scoring_failed_after_correction")
        self.assertIn("token limit", cm.exception.message)

    def test_a_short_clips_correction_does_not_wait(self):
        """Measured case: first call 1,726 in + 701 out; the correction (smaller cap) fits the same minute, so no 55 s wait."""
        rep, sleeps = self.run_case("groq", used=(1726, 701))
        self.assertEqual(sleeps, []); self.assertTrue(rep["scoring"]["corrected"])

    def test_the_correction_uses_the_smaller_completion_cap(self):
        caps = []
        def model(m, to=None):
            caps.append(getattr(E._req, "cap", None)); E._usage.last = {"provider": "groq", "model": "m", "input_tokens": 1700, "output_tokens": 700}
            return "not json" if len(caps) == 1 else json.dumps(report_citing(["seg-0003"]))
        env = {"SCORER": "groq", "GROQ_MAX_COMPLETION_TOKENS": "3000", "GROQ_SAMPLED_MAX_COMPLETION_TOKENS": "2200", "GROQ_TPM_LIMIT": "8000"}
        with mock.patch.dict(os.environ, env, clear=True), mock.patch("evaluate.load_env_file"):
            E.evaluate(long_tr(20), call_model=model, sleep=lambda x: None)
        self.assertEqual(caps, [None, 2200])                     # first call: the existing cap from the environment; correction: 2200
        self.assertIsNone(getattr(E._req, "cap", None))

    def test_full_correction_is_used_when_it_fits(self):
        n = []
        def model(m, to=None):
            n.append(m); return "not json" if len(n) == 1 else json.dumps(report_citing(["seg-0003"]))
        with mock.patch.dict(os.environ, {"SCORER": "groq", "GROQ_MAX_COMPLETION_TOKENS": "2200", "GROQ_TPM_LIMIT": "8000"}):
            E.evaluate(long_tr(20), call_model=model, token_budget=99999, sleep=lambda x: None)
        self.assertEqual([m["role"] for m in n[1]], ["system", "user", "assistant", "user"])   # echo kept for short transcripts
        self.assertIn("Cite only these segment IDs", n[1][-1]["content"])

    def test_compact_correction_is_much_smaller_than_the_full_one(self):
        tr = long_tr(400); e = E.ReviewError("invalid_scorer_output", "m"); e.offender = "observation #2"
        full = E._correction_message(e, tr)["content"]; compact = E._correction_message(e, tr, compact=True)["content"]
        self.assertGreater(len(full), 5 * len(compact)); self.assertIn("seg-0400", full); self.assertNotIn("seg-0400", compact)


from types import SimpleNamespace

class FakeGroq:
    """Stands in for groq.Groq: records create() kwargs, optionally refuses the first request as too large."""
    calls, fail_first = [], False
    def __init__(self, **kw): self.chat = SimpleNamespace(completions=self)
    @classmethod
    def reset(cls, fail_first=False): cls.calls, cls.fail_first = [], fail_first
    def create(self, **kw):
        FakeGroq.calls.append(kw)
        if FakeGroq.fail_first and len(FakeGroq.calls) == 1:
            raise RuntimeError("Error code: 413 - Request too large for model on tokens per minute (TPM)")
        user = [m for m in kw["messages"] if m["role"] == "user"][0]["content"]
        sid = re.search(r"\[(seg-\d+)\]", user).group(1)
        return SimpleNamespace(usage=SimpleNamespace(prompt_tokens=1000, completion_tokens=500),
                               choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps(report_citing([sid]))))])


class PlanAndCaps(unittest.TestCase):
    """The complete request keeps the existing settings; only a request that cannot fit is sampled and uses the sampled cap."""
    ENV = {"SCORER": "groq", "GROQ_API_KEY": "gsk_FAKE_TEST_KEY", "GROQ_MODEL": "m", "GROQ_REASONING_EFFORT": "low",
           "GROQ_MAX_COMPLETION_TOKENS": "3000", "GROQ_SAMPLED_MAX_COMPLETION_TOKENS": "2200", "GROQ_TPM_LIMIT": "8000"}

    def setUp(self):
        E._REPEAT_CACHE.clear()          # repeat cache must not carry results between tests

    def run_eval(self, tr, fail_first=False, env=None):
        FakeGroq.reset(fail_first)
        with mock.patch.dict(os.environ, env or self.ENV, clear=True), mock.patch("evaluate.load_env_file"), mock.patch("groq.Groq", FakeGroq):
            return E.evaluate(tr, sleep=lambda x: None)

    def test_a_request_that_fits_keeps_the_existing_settings(self):
        rep = self.run_eval(long_tr(60))
        kw = FakeGroq.calls[0]
        self.assertEqual((kw["max_completion_tokens"], kw["reasoning_effort"]), (3000, "low"))
        self.assertEqual((rep["sampling"]["sampled"], rep["sampling"]["reviewed_fraction"]), (False, 1.0))
        self.assertNotIn("this is a SAMPLE", kw["messages"][1]["content"])
        self.assertIn("[seg-0060]", kw["messages"][1]["content"])                     # the whole transcript was sent

    def test_a_request_that_cannot_fit_is_sampled_and_uses_the_sampled_cap(self):
        rep = self.run_eval(long_tr(400))
        kw = FakeGroq.calls[0]
        self.assertEqual(kw["max_completion_tokens"], 2200)
        self.assertEqual(kw["reasoning_effort"], "low")                               # other settings unchanged
        self.assertTrue(rep["sampling"]["sampled"]); self.assertIn("this is a SAMPLE", kw["messages"][1]["content"])
        est = SP.est_tokens(sum(len(m["content"]) for m in kw["messages"])) + 2200
        self.assertLessEqual(est, 8000 - E.TPM_MARGIN + 200)

    def test_the_threshold_is_the_complete_request_fitting(self):
        lim = {"limit": 8000.0, "full_cap": 3000.0, "sampled_cap": 2200.0}
        self.assertTrue(E._full_request_fits(long_tr(60), lim)); self.assertFalse(E._full_request_fits(long_tr(400), lim))
        lim2 = dict(lim, full_cap=6000.0)                                              # a bigger cap shrinks what fits
        self.assertFalse(E._full_request_fits(long_tr(60), lim2))

    def test_cap_override_is_cleared_after_every_evaluation(self):
        self.run_eval(long_tr(400)); self.assertIsNone(getattr(E._req, "cap", None))
        FakeGroq.reset()
        with mock.patch.dict(os.environ, self.ENV, clear=True), mock.patch("evaluate.load_env_file"), mock.patch("groq.Groq", FakeGroq):
            with self.assertRaises(E.ReviewError): E.evaluate(long_tr(400), call_model=lambda m, t=None: (_ for _ in ()).throw(E.ReviewError("scorer_failed", "x")))
        self.assertIsNone(getattr(E._req, "cap", None))

    def test_a_complete_request_refused_as_too_large_is_retried_with_the_smaller_cap(self):
        rep = self.run_eval(long_tr(60), fail_first=True)
        self.assertEqual([c["max_completion_tokens"] for c in FakeGroq.calls], [3000, 2200])
        self.assertEqual(rep["scoring"]["calls"], 2); self.assertFalse(rep["scoring"]["corrected"])
        self.assertEqual((rep["sampling"]["sampled"], rep["sampling"]["reviewed_fraction"]), (False, 1.0))                          # the whole transcript still fit

    def test_anthropic_is_never_sampled_and_sets_no_cap(self):
        seen = []
        def model(m, t=None):
            seen.append(getattr(E._req, "cap", None)); return json.dumps(report_citing(["seg-0003"]))
        with mock.patch.dict(os.environ, {"SCORER": "anthropic"}, clear=True), mock.patch("evaluate.load_env_file"):
            rep = E.evaluate(long_tr(400), call_model=model)
        self.assertEqual(seen, [None]); self.assertEqual((rep["sampling"]["sampled"], rep["sampling"]["reviewed_fraction"]), (False, 1.0))
        self.assertIn("[seg-0400]", E.build_prompt(long_tr(400))[1]["content"])


if __name__ == "__main__":
    unittest.main()
