import copy, sys, unittest
from pathlib import Path
from unittest import mock
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import evaluate as E
import rubric as R
import scoring as S
import talk as TK

FULL = {"explanation_clarity": 3, "practice_and_checks": 3, "responsiveness_feedback": 3, "lesson_structure": 3}
ALL_CUES = {"greeting": {"found": True}, "farewell": {"found": True}, "recap": {"found": True}}
NO_CUES = {k: {"found": False} for k in ("greeting", "farewell", "recap", "homework", "next_class")}


def seg(i, a, b, text="one two three four five six"):
    return {"id": f"seg-{i:04d}", "start": a, "end": b, "text": text}


class Talk(unittest.TestCase):
    def test_longest_stretch_joins_long_segments_and_breaks_on_short_reply_or_pause(self):
        segs = [seg(1, 0, 20), seg(2, 21, 50), seg(3, 50.5, 70),            # one stretch 0-70
                seg(4, 70.5, 71, "yes sir"),                                 # short reply ends it
                seg(5, 72, 90), seg(6, 100, 130)]                            # 10 s pause ends it
        t = TK.longest(segs)
        self.assertEqual(t["longest_s"], 70.0)
        self.assertEqual(t["longest"][0]["first_id"], "seg-0001")
        self.assertEqual(len(t["longest"]), 3)

    def test_no_long_segments(self):
        self.assertEqual(TK.longest([seg(1, 0, 3, "yes sir")])["longest_s"], 0.0)


class Levels(unittest.TestCase):
    def test_monologue_levels(self):
        self.assertEqual([S.monologue_level(x) for x in (30, 60, 61, 120, 300, 301, 447)], [3, 3, 2, 2, 1, 0, 0])
        self.assertIsNone(S.monologue_level(None))

    def test_frame_level_counts_elements(self):
        self.assertEqual(S.frame_level(ALL_CUES), 3)
        self.assertEqual(S.frame_level(NO_CUES), 0)
        self.assertEqual(S.frame_level({"homework": {"found": True}, "recap": {"found": True}}), 1)   # closing counted once
        self.assertIsNone(S.frame_level(None))


class Aggregate(unittest.TestCase):
    def test_strong_class_is_excellent(self):
        a = S.aggregate(FULL, 40, ALL_CUES)
        self.assertEqual((a["band"], a["mean"], a["gates"]), ("Excellent", 3.0, []))

    def test_same_inputs_same_band_always(self):
        runs = {str(S.aggregate(dict(FULL), 118, dict(ALL_CUES))) for _ in range(50)}
        self.assertEqual(len(runs), 1)

    def test_excellent_needs_three_dimensions_at_top(self):
        scores = {**FULL, "explanation_clarity": 2, "practice_and_checks": 2, "responsiveness_feedback": 2, "lesson_structure": 3}
        a = S.aggregate(scores, 130, ALL_CUES)                    # mean high only because of cues; only 1-2 dims at 3
        self.assertNotEqual(a["band"], "Excellent")

    def test_excellent_needs_every_dimension_at_two(self):
        scores = {**FULL, "responsiveness_feedback": 1}
        a = S.aggregate(scores, 40, ALL_CUES)
        self.assertEqual(a["band"], "Good")
        self.assertTrue(any("level 2" in g for g in a["gates"]))

    def test_long_unbroken_talk_caps_at_average(self):
        a = S.aggregate(FULL, 447, ALL_CUES)                       # model dims all 3, but a 7.5 minute stretch
        self.assertEqual(a["band"], "Average")
        self.assertTrue(any("level 0" in g for g in a["gates"]))

    def test_insufficient_evidence_dimension_is_left_out_not_zero(self):
        a = S.aggregate({**FULL, "responsiveness_feedback": None}, 40, ALL_CUES)
        self.assertIsNone(a["levels"]["responsiveness_feedback"])
        self.assertEqual(a["band"], "Excellent")

    def test_too_few_model_criteria_raises(self):
        with self.assertRaises(ValueError):
            S.aggregate({**FULL, "responsiveness_feedback": None, "lesson_structure": None}, 40, ALL_CUES)

    def test_recording_conditions_cannot_change_the_band(self):
        import inspect
        self.assertNotIn("audio", inspect.signature(S.aggregate).parameters)

    def test_weights_cover_exactly_the_dimensions(self):
        self.assertEqual(set(R.DIMENSION_WEIGHTS), set(S.MODEL_DIMS) | {"teacher_monologue", "opening_and_closing"})


class RepeatCache(unittest.TestCase):
    def setUp(self):
        E._REPEAT_CACHE.clear()
        self.tr = {"duration_s": 100.0, "segments": [seg(i, i * 10, i * 10 + 8) for i in range(1, 8)]}

    def test_identical_transcript_returns_identical_report_without_a_second_model_call(self):
        calls = []
        def impl(tr, **kw):
            calls.append(1); return {"rating": "Good", "mean_score": 2.0, "n": len(calls)}
        with mock.patch.object(E, "_evaluate_impl", impl):
            a = E.evaluate(self.tr); b = E.evaluate(copy.deepcopy(self.tr))
        self.assertEqual(len(calls), 1)
        self.assertEqual((b["rating"], b["n"]), (a["rating"], a["n"]))
        self.assertTrue(b["repeat_of_earlier_review"])
        self.assertNotIn("repeat_of_earlier_review", a)

    def test_changed_transcript_is_scored_again(self):
        calls = []
        def impl(tr, **kw):
            calls.append(1); return {"rating": "Good"}
        other = copy.deepcopy(self.tr); other["segments"][0]["text"] += " extra"
        with mock.patch.object(E, "_evaluate_impl", impl):
            E.evaluate(self.tr); E.evaluate(other)
        self.assertEqual(len(calls), 2)

    def test_injected_model_is_never_cached(self):
        calls = []
        def impl(tr, call_model=None, **kw):
            calls.append(1); return {"rating": "Good"}
        with mock.patch.object(E, "_evaluate_impl", impl):
            E.evaluate(self.tr, call_model=lambda m, t=None: ""); E.evaluate(self.tr, call_model=lambda m, t=None: "")
        self.assertEqual(len(calls), 2)

    def test_cache_is_bounded(self):
        with mock.patch.object(E, "_evaluate_impl", lambda tr, **kw: {"rating": "Good"}):
            for i in range(E.REPEAT_CACHE_MAX + 5):
                t = copy.deepcopy(self.tr); t["segments"][0]["text"] = f"one two three four five six {i}"; E.evaluate(t)
        self.assertLessEqual(len(E._REPEAT_CACHE), E.REPEAT_CACHE_MAX)


if __name__ == "__main__":
    unittest.main()
