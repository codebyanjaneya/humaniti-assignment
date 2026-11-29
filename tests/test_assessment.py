import sys, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import assessment as A
import audio_signals as S
import rubric as R


def seg(i, a, b, text, conf=None):
    d = {"id": f"seg-{i:04d}", "start": a, "end": b, "text": text}
    if conf is not None:
        d["conf"] = conf
    return d


def crit(name, score, status="scored"):
    return {"criterion": name, "title": R.TITLES[name], "status": status, "score": score}


class Conditions(unittest.TestCase):
    def test_silences_and_overlaps(self):
        segs = [seg(1, 0, 10, "a"), seg(2, 20, 30, "b"), seg(3, 29.5, 35, "c")]
        c = S.conditions(segs, None, 40)
        self.assertEqual(c["long_silences"]["count"], 1)
        self.assertEqual(c["long_silences"]["longest_s"], 10.0)
        self.assertEqual(c["overlaps"]["count"], 1)
        self.assertAlmostEqual(c["speech_share"], 0.625, places=2)

    def test_speech_rate_flags_fast_and_slow(self):
        fast = " ".join(["word"] * 30)          # 30 words in 5 s = 360 wpm
        slow = " ".join(["word"] * 8)           # 8 words in 10 s = 48 wpm
        r = S.speech_rate([seg(1, 0, 5, fast), seg(2, 6, 16, slow)])
        self.assertEqual(r["segments_rated"], 2)
        self.assertEqual(r["share_fast"], 0.5)
        self.assertEqual(r["share_slow"], 0.5)

    def test_short_segments_not_rated(self):
        self.assertIsNone(S.speech_rate([seg(1, 0, 3, "yes sir")]))

    def test_recognition_confidence(self):
        r = S.recognition([seg(1, 0, 3, "a", 0.95), seg(2, 4, 6, "b", 0.4)])
        self.assertEqual(r["low_confidence_share"], 0.5)
        self.assertEqual(r["low_confidence_segments"][0]["segment_id"], "seg-0002")
        self.assertIsNone(S.recognition([seg(1, 0, 3, "a")]))

    def test_background_needs_enough_windows(self):
        segs = [seg(1, 0, 20, "a")]
        self.assertIsNone(S.background(segs, [-20.0] * 30))              # no quiet windows
        levels = [-20.0] * 40 + [-60.0] * 40                              # 0-20 s speech, 20-40 s quiet
        b = S.background(segs, levels)
        self.assertEqual(b["label"], "clear")
        self.assertEqual(b["margin_db"], 40.0)
        noisy = [-20.0] * 40 + [-30.0] * 40
        self.assertEqual(S.background(segs, noisy)["label"], "noisy")

    def test_parse_rms_handles_inf(self):
        txt = "lavfi.astats.Overall.RMS_level=-14.8\nlavfi.astats.Overall.RMS_level=-inf\n"
        self.assertEqual(S.parse_rms(txt), [-14.8, -120.0])

    def test_conditions_never_say_who_spoke(self):
        self.assertIn("who was speaking", S.conditions([seg(1, 0, 5, "a")], None, 10)["note"])


class Cues(unittest.TestCase):
    def full(self):
        return {"duration_s": 1000.0, "segments": [
            seg(1, 2, 6, "Hello everyone, welcome to class."), seg(2, 300, 310, "Your homework is page four."),
            seg(3, 500, 505, "Good morning again"),            # a greeting too late to count
            seg(4, 960, 970, "Okay, bye everyone, see you next class.")]}

    def test_found_cues_carry_timestamps(self):
        c = A.speech_cues(self.full())
        self.assertTrue(c["greeting"]["found"])
        self.assertEqual(c["greeting"]["segment_id"], "seg-0001")
        self.assertTrue(c["farewell"]["found"] and c["next_class"]["found"] and c["homework"]["found"])
        self.assertFalse(c["recap"]["found"])
        self.assertEqual(c["homework"]["start"], 300)

    def test_greeting_only_counts_near_start(self):
        full = {"duration_s": 1000.0, "segments": [seg(1, 400, 405, "Good morning"), seg(2, 500, 510, "text")]}
        self.assertFalse(A.speech_cues(full)["greeting"]["found"])

    def test_farewell_only_counts_near_end(self):
        full = {"duration_s": 1000.0, "segments": [seg(1, 100, 105, "bye"), seg(2, 500, 510, "text")]}
        self.assertFalse(A.speech_cues(full)["farewell"]["found"])


class NextSteps(unittest.TestCase):
    def test_only_below_top_and_scored(self):
        cs = [crit("explanation_clarity", 3), crit("practice_and_checks", 2),
              crit("responsiveness_feedback", None, "insufficient_evidence"), crit("lesson_structure", 1)]
        ns = A.next_steps(cs)
        self.assertEqual([n["criterion"] for n in ns], ["practice_and_checks", "lesson_structure"])
        self.assertEqual(ns[0]["to_reach_next"], R.ANCHORS["practice_and_checks"][3])
        self.assertEqual(ns[1]["next_score"], 2)


class Confidence(unittest.TestCase):
    def full(self, dur=1800.0, conf=None):
        s = [seg(1, 0, 10, "a", conf)]
        return {"duration_s": dur, "segments": s, "audio": S.conditions(s, None, dur)}

    def all_scored(self):
        return [crit(c, 2) for c in R.CRITERIA]

    def test_moderate_never_high(self):
        c = A.confidence(2.0, self.all_scored(), self.full(), {"sampled": False})
        self.assertEqual(c["level"], "moderate")
        self.assertEqual(c["reasons"], [])
        self.assertEqual(len(c["limits"]), 2)

    def test_lowered_by_each_reason(self):
        full = self.full()
        self.assertEqual(A.confidence(2.0, self.all_scored(), full, {"sampled": True, "reviewed_fraction": 0.4})["level"], "low")
        gap = self.all_scored(); gap[2] = crit("responsiveness_feedback", None, "insufficient_evidence")
        self.assertEqual(A.confidence(2.0, gap, full, {"sampled": False})["level"], "low")
        self.assertEqual(A.confidence(2.5, self.all_scored(), full, {"sampled": False})["level"], "low")      # on a boundary
        self.assertEqual(A.confidence(2.0, self.all_scored(), self.full(dur=120.0), {"sampled": False})["level"], "low")
        self.assertEqual(A.confidence(2.0, self.all_scored(), self.full(conf=0.3), {"sampled": False})["level"], "low")

    def test_calibration_note_is_honest(self):
        self.assertIn("too high", A.CAL_NOTE)


if __name__ == "__main__":
    unittest.main()
