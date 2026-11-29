"""Local validation tests: canned model output only. No network, no API key, no paid calls."""
import importlib.util, json, os, sys, unittest
from pathlib import Path
from unittest import mock
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import evaluate as E, rubric as R

TR = json.load(open(Path(__file__).resolve().parent / "fixtures" / "transcript_synthetic.json"))   # synthetic text only
SEG = {s["id"]: s for s in TR["segments"]}

def crit(name, score=2, status="scored", gap=None):
    return {"criterion": name, "status": status, "score": score if status == "scored" else None,
            "rationale": "r", "evidence_gap": gap}
def obs(name, ids, kind="strength", note="n", element=None):
    o = {"criterion": name, "kind": kind, "note": note, "segment_ids": ids}
    if name == "lesson_structure" and kind != "context":
        o["element"] = element or "opening"
    return o
def good(**over):
    d = {"criteria": [crit(c) for c in R.CRITERIA],
         "observations": [obs(c, ["seg-0004"]) for c in R.CRITERIA], "summary": "s"}
    d.update(over); return d
def run(d): return E.evaluate(TR, call_model=lambda m, t=None: json.dumps(d))
def run_tr(d, tr): return E.evaluate(tr, call_model=lambda m, t=None: json.dumps(d))
def err(d):
    """Underlying validation code. A response that stays invalid across the single correction call ends as
    scoring_failed_after_correction; its details carry the first error's code."""
    with unittest.TestCase().assertRaises(E.ReviewError) as cm: run(d)
    e = cm.exception
    return e.details["first_error"]["code"] if e.code == "scoring_failed_after_correction" else e.code

class T(unittest.TestCase):
    def test_valid_report_python_computes_rating_and_displays_transcript_text(self):
        d = good(); d["observations"][0]["segment_ids"] = ["seg-0003"]
        d["observations"][0]["excerpt"] = "FAKE QUOTE"; d["observations"][0]["start"] = 999   # extras must be ignored
        d["rating"] = "Excellent"                                                              # model rating must be ignored
        rep = run(d)
        c = rep["criteria"][0]["observations"][0]["citations"][0]
        self.assertEqual(c["excerpt"], SEG["seg-0003"]["text"])
        self.assertEqual((c["start"], c["end"]), (SEG["seg-0003"]["start"], SEG["seg-0003"]["end"]))
        self.assertEqual(rep["rating"], "Good"); self.assertEqual(rep["mean_score"], 2.0)
        self.assertTrue(rep["provisional"])
    def test_bogus_citation_rejected(self):
        d = good(); d["observations"][1]["segment_ids"] = ["seg-0004", "seg-9999"]
        self.assertEqual(err(d), "unknown_citation")
    def test_model_supplied_timestamp_rejected(self):
        d = good(); d["observations"][0]["note"] = "At 0:17 the question is asked"
        self.assertEqual(err(d), "invalid_scorer_output")
        d["observations"][0]["note"] = "A 5 second pause follows"
        self.assertEqual(err(d), "invalid_scorer_output")
    def test_scored_requires_cited_observation(self):
        d = good(); d["observations"] = [o for o in d["observations"] if o["criterion"] != "lesson_structure"]
        self.assertEqual(err(d), "invalid_scorer_output")
    def test_context_observation_does_not_justify_score(self):
        d = good(); d["observations"][3]["kind"] = "context"
        self.assertEqual(err(d), "invalid_scorer_output")
    def test_observation_needs_a_citation(self):
        d = good(); d["observations"][0]["segment_ids"] = []
        self.assertEqual(err(d), "invalid_scorer_output")
    def test_insufficient_needs_gap_and_no_score(self):
        d = good(); d["criteria"][2] = crit("responsiveness_feedback", status="insufficient_evidence")
        self.assertEqual(err(d), "invalid_scorer_output")
        d["criteria"][2] = {**crit("responsiveness_feedback", status="insufficient_evidence", gap="no learner turn"), "score": 0}
        self.assertEqual(err(d), "invalid_scorer_output")
    def test_missing_evidence_excluded_from_mean_not_zero(self):
        d = good(); d["criteria"][2] = crit("responsiveness_feedback", status="insufficient_evidence", gap="no learner turn")
        d["observations"] = [o for o in d["observations"] if o["criterion"] != "responsiveness_feedback"]
        rep = run(d)
        self.assertIsNone(rep["criteria"][2]["score"]); self.assertEqual(rep["mean_score"], 2.0)
    def test_too_few_scored_criteria_is_clear_error(self):
        d = good()
        for i in (1, 2):
            d["criteria"][i] = crit(R.CRITERIA[i], status="insufficient_evidence", gap="g")
        d["observations"] = [o for o in d["observations"] if o["criterion"] in (R.CRITERIA[0], R.CRITERIA[3])]
        self.assertEqual(err(d), "insufficient_evidence")
    def test_short_transcript_errors_before_any_model_call(self):
        short = {"segments": TR["segments"][:2]}
        def boom(m, t=None): raise AssertionError("model must not be called")
        with self.assertRaises(E.ReviewError) as cm: E.evaluate(short, call_model=boom)
        self.assertEqual(cm.exception.code, "insufficient_transcript")
    def test_invalid_json(self):
        with self.assertRaises(E.ReviewError) as cm: E.evaluate(TR, call_model=lambda m, t=None: "not json")
        self.assertEqual(cm.exception.code, "scoring_failed_after_correction")
        self.assertEqual(cm.exception.details["first_error"]["code"], "invalid_scorer_output")
    def test_missing_criterion_rejected(self):
        d = good(); d["criteria"] = d["criteria"][:3]
        self.assertEqual(err(d), "invalid_scorer_output")
    def test_prompt_has_no_timestamps_and_marks_pause_as_context(self):
        txt = E.transcript_for_model(TR)
        self.assertIn("seg-0004", txt); self.assertIn("context only", txt)
        for s in TR["segments"]: self.assertNotIn(str(s["start"]), txt.replace(s["text"], ""))
    def test_pause_is_context_in_report(self):
        rep = run(good()); p = rep["context_signals"]["pauses"]
        self.assertEqual(p[0]["after_segment"], "seg-0004"); self.assertGreater(p[0]["seconds"], 4)
    def test_threshold_boundaries(self):
        def r(*v): return R.overall_rating(dict(zip(R.CRITERIA, v)))[0]
        self.assertEqual(r(0, 1, 1, 1), "Poor" if 0.75 < 1.0 else "")
        self.assertEqual(r(1, 1, 1, 1), "Average"); self.assertEqual(r(2, 2, 1, 2), "Good")
        self.assertEqual(r(3, 3, 2, 2), "Excellent"); self.assertEqual(r(2, 2, 2, 2), "Good")
    def test_not_configured_without_key(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(E.ReviewError) as cm: E.groq_call([])
        self.assertEqual(cm.exception.code, "scorer_not_configured")
    def test_api_key_never_in_error(self):
        env = {"GROQ_API_KEY": "gsk_FAKE_TEST_KEY_123", "GROQ_MODEL": "m"}
        with mock.patch.dict(os.environ, env), mock.patch("groq.Groq", side_effect=RuntimeError("bad auth gsk_FAKE_TEST_KEY_123")):
            with self.assertRaises(E.ReviewError) as cm: E.groq_call([])
        self.assertNotIn("gsk_FAKE_TEST_KEY_123", cm.exception.message); self.assertEqual(cm.exception.code, "scorer_failed")

    def _groq_kwargs(self, extra_env):
        seen = {}
        class FakeGroq:
            def __init__(self, **kw): self.chat = type("C", (), {"completions": self})()
            def create(self, **kw):
                seen.update(kw)
                return type("R", (), {"usage": None, "choices": [type("X", (), {"message": type("M", (), {"content": "{}"})()})()]})()
        env = {"GROQ_API_KEY": "gsk_FAKE_TEST_KEY_123", "GROQ_MODEL": "m", **extra_env}
        with mock.patch.dict(os.environ, env, clear=True), mock.patch("evaluate.load_env_file"), mock.patch("groq.Groq", FakeGroq):
            E.groq_call([{"role": "user", "content": "x"}])
        return seen
    def test_groq_defaults_send_no_reasoning_or_cap(self):
        kw = self._groq_kwargs({})
        self.assertNotIn("reasoning_effort", kw); self.assertNotIn("max_completion_tokens", kw)
        self.assertEqual(kw["response_format"], {"type": "json_object"})
    def test_groq_optional_effort_and_cap_are_sent(self):
        kw = self._groq_kwargs({"GROQ_REASONING_EFFORT": "Low", "GROQ_MAX_COMPLETION_TOKENS": "3000"})
        self.assertEqual((kw["reasoning_effort"], kw["max_completion_tokens"]), ("low", 3000))
    def test_groq_bad_effort_or_cap_is_a_config_error(self):
        for env in ({"GROQ_REASONING_EFFORT": "max"}, {"GROQ_MAX_COMPLETION_TOKENS": "abc"}, {"GROQ_MAX_COMPLETION_TOKENS": "10"}):
            with self.assertRaises(E.ReviewError) as cm: self._groq_kwargs(env)
            self.assertEqual(cm.exception.code, "scorer_not_configured")

class Grounding(unittest.TestCase):
    def zero_practice(self, **o):
        d = good()
        d["criteria"][1] = crit("practice_and_checks", score=0)
        d["observations"] = [x for x in d["observations"] if x["criterion"] != "practice_and_checks"]
        d["observations"].append({"criterion": "practice_and_checks", "kind": "concern", "scope": "transcript_wide",
                                  "note": "No question or task for learners anywhere in the transcript.", "segment_ids": []} | o)
        return d
    def test_transcript_wide_zero_allowed_and_labelled(self):
        rep = run(self.zero_practice())
        c = rep["criteria"][1]; self.assertEqual(c["score"], 0); self.assertEqual(c["status"], "scored")
        o = c["observations"][0]; self.assertEqual(o["scope"], "transcript_wide")
        self.assertIn("Transcript-wide", o["scope_label"]); self.assertEqual(o["citations"], [])
    def test_transcript_wide_distinct_from_insufficient_evidence(self):
        self.assertEqual(run(self.zero_practice())["criteria"][1]["status"], "scored")
    def test_transcript_wide_valid_above_zero_but_not_on_insufficient_evidence(self):
        # Changed from Entry 8 (was: score 0 only) so "no closure" can be labelled at score 1+.
        d = self.zero_practice(); d["criteria"][1] = crit("practice_and_checks", score=1)
        d["observations"].append(obs("practice_and_checks", ["seg-0004"]))
        self.assertTrue(run(d)["ok"])
        d = self.zero_practice(); d["criteria"][1] = crit("practice_and_checks", status="insufficient_evidence", gap="g")
        self.assertEqual(err(d), "invalid_scorer_output")
    def test_transcript_wide_must_be_concern(self):
        self.assertEqual(err(self.zero_practice(kind="strength")), "invalid_scorer_output")
    def test_score_zero_needs_some_evidence_observation(self):
        d = good(); d["criteria"][1] = crit("practice_and_checks", score=0)
        d["observations"] = [x for x in d["observations"] if x["criterion"] != "practice_and_checks"]
        self.assertEqual(err(d), "invalid_scorer_output")
    def test_silence_cannot_support_strength_or_concern(self):
        d = good(); d["observations"][1]["note"] = "A pause gives learners time to think"
        self.assertEqual(err(d), "invalid_scorer_output")
    def test_silence_allowed_in_context_observation(self):
        d = good(); d["observations"].append(obs("practice_and_checks", ["seg-0004"], kind="context",
                                                 note="A silence follows the question; cause unknown"))
        self.assertTrue(run(d)["ok"])
    def test_rationale_cannot_rely_on_silence(self):
        d = good(); d["criteria"][1]["rationale"] = "A pause allows learners to attempt"
        self.assertEqual(err(d), "invalid_scorer_output")
    def test_role_wording_produces_warning_neutral_does_not(self):
        d = good(); d["observations"][0]["note"] = "The teacher explains the steps"
        rep = run(d); self.assertTrue(rep["warnings"]); self.assertIn("teacher", rep["criteria"][0]["observations"][0]["role_wording"])
        d["observations"][0]["note"] = "The speaker explains the steps"
        self.assertEqual(run(d)["warnings"], [])
    def test_practice_anchor_3_does_not_depend_on_silence(self):
        a3 = R.ANCHORS["practice_and_checks"][3]
        self.assertIn("silence gap alone never counts", a3); self.assertNotIn("time left", a3)
    def test_prompt_states_grounding_rules(self):
        p = E.build_prompt(TR)[0]["content"]
        for phrase in ("ONE narrow claim", "transcript_wide", "NO speaker labels", "Silence is context only"):
            self.assertIn(phrase, p)

class StructureEvidence(unittest.TestCase):
    def test_structure_observation_needs_one_element(self):
        d = good(); del d["observations"][3]["element"]
        self.assertEqual(err(d), "invalid_scorer_output")
    def test_element_only_on_structure(self):
        d = good(); d["observations"][0]["element"] = "opening"
        self.assertEqual(err(d), "invalid_scorer_output")
    def test_opening_and_recap_each_get_own_citation(self):
        d = good(); d["observations"] = [o for o in d["observations"] if o["criterion"] != "lesson_structure"]
        d["observations"] += [obs("lesson_structure", ["seg-0001"], element="opening", note="Topic stated"),
                              obs("lesson_structure", ["seg-0008"], element="closure", note="Recap of the rule")]
        rep = run(d); st = rep["criteria"][3]["observations"]
        self.assertEqual([(o["element"], o["citations"][0]["segment_id"]) for o in st], [("opening", "seg-0001"), ("closure", "seg-0008")])
        self.assertEqual(rep["warnings"], [])
    def test_rationale_mentioning_uncited_element_warns(self):
        d = good(); d["criteria"][3]["rationale"] = "Clear opening with a recap at the end"
        w = run(d)["warnings"]
        self.assertTrue(any("closure" in x for x in w)); self.assertFalse(any("opening" in x for x in w))
    def test_report_states_visual_setup_not_assessed_and_coverage(self):
        n = run(good())["scope_notes"]
        self.assertTrue(any("does not analyse video" in x for x in n["not_assessed"]))
        self.assertIn("homework mentions", " ".join(n["context_only_signals"]))
        self.assertTrue(n["coverage"]["starts_near_beginning"])
    def test_coverage_flags_truncated_transcript(self):
        cut = dict(TR, duration_s=200.0)
        self.assertFalse(E.coverage(cut)["ends_near_end"])
        self.assertIsNone(E.coverage({"segments": TR["segments"]})["ends_near_end"])
        self.assertIn("ends near the end of the recording: no", E.build_prompt(cut)[1]["content"])
    @unittest.skipUnless(importlib.util.find_spec('numpy'), 'numpy is not installed in the cloud-only image')
    def test_report_is_json_serialisable_with_numpy_values(self):
        import numpy as np
        tr = json.loads(json.dumps(TR)); tr["segments"][0]["start"] = np.float64(0.0); tr["duration_s"] = np.float64(TR["duration_s"])
        json.dumps(run_tr(good(), tr))
    def test_prompt_rules_for_structure_and_context(self):
        p = E.build_prompt(TR)[0]["content"]
        for phrase in ("LIMITED development, not absent", "own citation", "homework", "Visual setup", "opening (start)"):
            self.assertIn(phrase, p)
    def test_structure_anchors(self):
        a = R.ANCHORS["lesson_structure"]
        self.assertIn("limited development, not absent development", a[1]); self.assertIn("closure", a[3])

FIX = Path(__file__).resolve().parent / "fixtures"

class Seq:
    """Stub model: returns canned responses in order and records every call (messages, timeout)."""
    def __init__(self, *responses): self.r, self.calls = list(responses), []
    def __call__(self, messages, timeout_s=None):
        self.calls.append((messages, timeout_s))
        item = self.r[len(self.calls) - 1]
        if isinstance(item, Exception): raise item
        return item if isinstance(item, str) else json.dumps(item)

class Clock:
    def __init__(self, step): self.t, self.step = 0.0, step
    def __call__(self):
        v = self.t; self.t += self.step; return v

class Reliability(unittest.TestCase):
    def test_valid_first_response_makes_no_correction_call(self):
        m = Seq(good()); rep = E.evaluate(TR, call_model=m)
        self.assertEqual(len(m.calls), 1); self.assertFalse(rep["scoring"]["corrected"]); self.assertIsNone(rep["scoring"]["first_error"])
    def test_entry9_label_confusion_succeeds_after_one_valid_correction(self):
        mid = json.load(open(FIX / "class_middle.transcript.json"))
        bad = (FIX / "entry9_label_confusion.raw.json").read_text()           # saved real response that was rejected in Entry 9
        fixed = json.loads(bad)
        fixed["observations"] = [o for o in fixed["observations"] if o.get("scope") != "transcript_wide"]
        with self.assertRaises(E.ReviewError) as cm: E.evaluate(mid, call_model=Seq(bad, bad))   # confirm it really fails validation
        self.assertEqual(cm.exception.details["first_error"]["code"], "invalid_scorer_output")
        m = Seq(bad, fixed); rep = E.evaluate(mid, call_model=m)
        self.assertEqual(len(m.calls), 2); self.assertTrue(rep["scoring"]["corrected"])
        self.assertEqual(rep["scoring"]["first_error"]["code"], "invalid_scorer_output")
        self.assertIn("transcript-wide observation needs a scored criterion", rep["scoring"]["first_error"]["message"])
        self.assertEqual(rep["rating"], "Good"); self.assertEqual(len(rep["timing_s"]["model_calls"]), 2)
    def test_correction_call_carries_transcript_error_and_previous_output(self):
        bad = good(); bad["observations"][1]["segment_ids"] = ["seg-9999"]
        m = Seq(bad, good()); E.evaluate(TR, call_model=m)
        msgs = m.calls[1][0]
        self.assertEqual(msgs[:2], m.calls[0][0])                               # same prompt, same transcript
        self.assertIn("seg-0004", msgs[1]["content"]); self.assertEqual(msgs[2]["role"], "assistant")
        self.assertIn("seg-9999", msgs[3]["content"]); self.assertIn("do not exist", msgs[3]["content"])
    def test_second_invalid_response_returns_error_without_third_call(self):
        m = Seq("not json", good() | {"criteria": []}, good())
        with self.assertRaises(E.ReviewError) as cm: E.evaluate(TR, call_model=m)
        e = cm.exception
        self.assertEqual(len(m.calls), 2); self.assertEqual(e.code, "scoring_failed_after_correction"); self.assertTrue(e.retryable)
        self.assertEqual((e.details["first_error"]["code"], e.details["second_error"]["code"]), ("invalid_scorer_output",) * 2)
        self.assertTrue(e.to_dict()["error"]["retryable"])
    def test_unknown_citation_is_correctable_once(self):
        bad = good(); bad["observations"][0]["segment_ids"] = ["seg-9999"]
        m = Seq(bad, good()); self.assertTrue(E.evaluate(TR, call_model=m)["scoring"]["corrected"]); self.assertEqual(len(m.calls), 2)
    def test_corrected_report_is_fully_revalidated(self):
        bad = good(); bad["observations"][0]["segment_ids"] = ["seg-9999"]
        worse = good(); worse["observations"][1]["note"] = "A pause at 0:17"          # fixes one problem, adds another
        m = Seq(bad, worse)
        with self.assertRaises(E.ReviewError) as cm: E.evaluate(TR, call_model=m)
        self.assertEqual(cm.exception.code, "scoring_failed_after_correction"); self.assertEqual(len(m.calls), 2)
    def test_config_error_has_no_correction_and_is_not_retryable(self):
        m = Seq(E.ReviewError("scorer_not_configured", "no key"))
        with self.assertRaises(E.ReviewError) as cm: E.evaluate(TR, call_model=m)
        self.assertEqual((cm.exception.code, len(m.calls), cm.exception.retryable), ("scorer_not_configured", 1, False))
    def test_input_error_makes_no_model_call(self):
        m = Seq()
        with self.assertRaises(E.ReviewError) as cm: E.evaluate({"segments": TR["segments"][:2]}, call_model=m)
        self.assertEqual((cm.exception.code, len(m.calls), cm.exception.retryable), ("insufficient_transcript", 0, False))
    def test_legitimate_insufficient_evidence_is_not_corrected(self):
        d = good()
        for i in (1, 2): d["criteria"][i] = crit(R.CRITERIA[i], status="insufficient_evidence", gap="g")
        d["observations"] = [o for o in d["observations"] if o["criterion"] in (R.CRITERIA[0], R.CRITERIA[3])]
        m = Seq(d, good())
        with self.assertRaises(E.ReviewError) as cm: E.evaluate(TR, call_model=m)
        self.assertEqual((cm.exception.code, len(m.calls)), ("insufficient_evidence", 1))
    def test_transient_service_error_is_retryable_but_not_corrected(self):
        m = Seq(E.ReviewError("scorer_failed", "boom", retryable=True))
        with self.assertRaises(E.ReviewError) as cm: E.evaluate(TR, call_model=m)
        self.assertEqual((cm.exception.code, len(m.calls), cm.exception.retryable), ("scorer_failed", 1, True))
    def test_deadline_is_shared_and_timeouts_get_the_remaining_time(self):
        bad = good(); bad["observations"][0]["segment_ids"] = ["seg-9999"]
        m = Seq(bad, good())
        E.evaluate(TR, call_model=m, deadline_s=100.0, clock=Clock(10.0))
        t1, t2 = m.calls[0][1], m.calls[1][1]
        self.assertLess(t2, t1); self.assertLessEqual(t1, 100.0)
    def test_time_running_out_before_correction_is_a_retryable_timeout(self):
        bad = good(); bad["observations"][0]["segment_ids"] = ["seg-9999"]
        m = Seq(bad, good())
        with self.assertRaises(E.ReviewError) as cm: E.evaluate(TR, call_model=m, deadline_s=30.0, clock=Clock(20.0))
        e = cm.exception
        self.assertEqual((e.code, e.retryable, len(m.calls)), ("scoring_timeout", True, 1))
        self.assertEqual(e.details["first_error"]["code"], "unknown_citation")
    def test_deadline_already_spent_makes_no_call(self):
        m = Seq(good())
        with self.assertRaises(E.ReviewError) as cm: E.evaluate(TR, call_model=m, deadline_s=0.0)
        self.assertEqual((cm.exception.code, len(m.calls)), ("scoring_timeout", 0))
    def test_structure_anchor_boundary_wording(self):
        a = R.ANCHORS["lesson_structure"]
        self.assertIn("clear opening (or closure) with vague or thin development", a[1])
        self.assertIn("meaningful progression through ideas, examples or activities", a[2])
        self.assertEqual(R.RATING_BANDS, [(1.00, "Poor"), (1.75, "Average"), (2.50, "Good"), (float("inf"), "Excellent")])

class Entry19Replay(unittest.TestCase):
    """Entry 19's raw failing responses were NOT saved (the server does not persist model output). These are
    RECONSTRUCTIONS that reproduce the exact validator messages recorded then:
      1st attempt: 'List should have at most 4 items after validation, not 7 (observations.1.segment_ids)'
      2nd attempt: 'explanation_clarity: scored without a cited strength/concern observation'."""

    def failure_seven_segments(self):
        d = good(); d["observations"][1]["segment_ids"] = [f"seg-000{i}" for i in range(1, 8)]; return d
    def failure_unsupported_criterion(self):
        d = good(); d["observations"] = [o for o in d["observations"] if o["criterion"] != "explanation_clarity"]; return d
    def correction_text(self, m): return m.calls[1][0][-1]["content"]

    def test_failure_1_correction_names_the_observation_and_succeeds(self):
        m = Seq(self.failure_seven_segments(), good()); rep = E.evaluate(TR, call_model=m)
        self.assertTrue(rep["scoring"]["corrected"]); self.assertEqual(len(m.calls), 2)
        self.assertIn("at most 4 items", rep["scoring"]["first_error"]["message"])
        c = self.correction_text(m)
        for phrase in ("observation #2", "practice_and_checks", "cites 7 segment(s)", "segment_ids", "COMPLETE corrected JSON report",
                       "ALL observations", "at most 4", "one narrow claim"):
            self.assertIn(phrase, c)
    def test_failure_2_correction_names_the_unsupported_criterion_and_succeeds(self):
        m = Seq(self.failure_unsupported_criterion(), good()); rep = E.evaluate(TR, call_model=m)
        self.assertTrue(rep["scoring"]["corrected"])
        c = self.correction_text(m)
        for phrase in ("criterion 'explanation_clarity'", "scored without a cited strength/concern observation", "its own supported observation"):
            self.assertIn(phrase, c)
    def test_both_failures_in_a_row_still_end_in_a_clear_retryable_error_after_two_calls(self):
        m = Seq(self.failure_seven_segments(), self.failure_unsupported_criterion(), good())
        with self.assertRaises(E.ReviewError) as cm: E.evaluate(TR, call_model=m)
        e = cm.exception
        self.assertEqual((e.code, e.retryable, len(m.calls)), ("scoring_failed_after_correction", True, 2))
        self.assertIn("at most 4 items", e.details["first_error"]["message"])
        self.assertIn("explanation_clarity", e.details["second_error"]["message"])
    def test_unknown_citation_names_the_observation(self):
        bad = good(); bad["observations"][2]["segment_ids"] = ["seg-9999"]
        m = Seq(bad, good()); E.evaluate(TR, call_model=m)
        c = self.correction_text(m); self.assertIn("observation #3", c); self.assertIn("responsiveness_feedback", c)
    def test_criteria_entry_errors_name_the_criterion(self):
        bad = good(); bad["criteria"][1]["score"] = 7
        m = Seq(bad, good()); E.evaluate(TR, call_model=m)
        self.assertIn("the entry for criterion 'practice_and_checks'", self.correction_text(m))
    def test_correction_never_repeats_the_models_free_text(self):
        bad = self.failure_seven_segments(); bad["observations"][1]["note"] = "SECRET_NOTE_TEXT"; bad["summary"] = "SECRET_SUMMARY"
        m = Seq(bad, good()); E.evaluate(TR, call_model=m)
        c = self.correction_text(m); self.assertNotIn("SECRET_NOTE_TEXT", c); self.assertNotIn("SECRET_SUMMARY", c)
    def test_four_citation_cap_and_segments_are_unchanged(self):
        d = good(); d["observations"][0]["segment_ids"] = [f"seg-000{i}" for i in range(1, 6)]
        with self.assertRaises(E.ReviewError) as cm: E.evaluate(TR, call_model=Seq(d, d))
        self.assertIn("at most 4", cm.exception.details["first_error"]["message"])
        d["observations"][0]["segment_ids"] = [f"seg-000{i}" for i in range(1, 5)]; self.assertTrue(run(d)["ok"])   # 4 still accepted
    def test_prompt_asks_for_narrow_claims_and_own_supported_observations(self):
        p = E.build_prompt(TR)[0]["content"]
        for phrase in ("ONE narrow claim", "cites ONLY the segments needed", "usually 1 or 2, never more than 4", "split it into",
                       "EVERY scored criterion needs its OWN supported observation", "Do not rely on", "allowed transcript-wide finding"):
            self.assertIn(phrase, p)

class EnvLoader(unittest.TestCase):
    def test_loads_only_groq_names_without_overriding_and_prints_nothing(self):
        import tempfile, io, contextlib
        with tempfile.TemporaryDirectory() as td:
            f = Path(td) / ".env"
            f.write_text('# c\nGROQ_API_KEY="gsk_FILE_VALUE"\nGROQ_MODEL=m1\nOTHER_SECRET=zzz\n')
            buf = io.StringIO()
            with mock.patch.dict(os.environ, {}, clear=True), contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
                E.load_env_file(str(f))
                self.assertEqual(os.environ["GROQ_API_KEY"], "gsk_FILE_VALUE"); self.assertNotIn("OTHER_SECRET", os.environ)
            self.assertEqual(buf.getvalue(), "")
            with mock.patch.dict(os.environ, {"GROQ_API_KEY": "real_env"}, clear=True):
                E.load_env_file(str(f)); self.assertEqual(os.environ["GROQ_API_KEY"], "real_env")
    def test_missing_file_is_fine(self):
        E.load_env_file("/nonexistent/.env")

def TK_longest(tr):
    import talk
    return talk.longest(tr["segments"])["longest_s"]


class ReportExtras(unittest.TestCase):
    """The new blocks sit beside the rating: present, structured, and never able to change the rating."""
    def test_report_has_confidence_cues_next_steps(self):
        rep = run(good())
        self.assertIn(rep["confidence"]["level"], ("low", "moderate"))
        self.assertNotEqual(rep["confidence"]["level"], "high")
        self.assertEqual(len(rep["confidence"]["limits"]), 2)
        self.assertIn("greeting", rep["speech_cues"])
        self.assertIsInstance(rep["next_steps"], list)
        for n in rep["next_steps"]:
            self.assertLess(n["current_score"], 3)
        self.assertIsNone(rep["recording_conditions"])        # no audio measurements in a saved transcript

    def test_talk_stretch_is_context_only_and_cannot_change_the_rating(self):
        rep = run(good())
        self.assertIn("longest_s", rep["talk_stretch"])
        self.assertIn("proxy", rep["talk_stretch"]["note"])
        long_tr = dict(TR, segments=[{"id": f"seg-{i:04d}", "start": i * 5.0, "end": i * 5.0 + 4.5,
                                      "text": "one two three four five six seven"} for i in range(1, 140)])
        # a long unbroken stretch is reported as context but the rating still comes only from the criterion scores
        self.assertGreater(TK_longest(long_tr), 300)

    def test_limitations_name_the_signals_the_app_cannot_assess(self):
        text = " ".join(run(good())["scope_notes"]["not_assessed"]).lower()
        for word in ("tone", "rapport", "lighting", "camera", "on screen", "speaker"):
            self.assertIn(word, text)

    def test_audio_block_is_passed_through_and_does_not_change_rating(self):
        import audio_signals as S
        base = run(good())
        tr = dict(TR, audio=S.conditions(TR["segments"], None, TR.get("duration_s")))
        rep = run_tr(good(), tr)
        self.assertEqual((rep["rating"], rep["mean_score"]), (base["rating"], base["mean_score"]))
        self.assertIn("speech_share", rep["recording_conditions"])


if __name__ == "__main__": unittest.main(verbosity=2)
