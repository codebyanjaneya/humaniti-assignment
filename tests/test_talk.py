import sys, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import talk as TK


def seg(i, a, b, text="one two three four five six"):
    return {"id": f"seg-{i:04d}", "start": a, "end": b, "text": text}


class Talk(unittest.TestCase):
    def test_longest_stretch_joins_long_segments_and_breaks_on_short_reply_or_pause(self):
        segs = [seg(1, 0, 20), seg(2, 21, 50), seg(3, 50.5, 70),            # one stretch 0-70
                seg(4, 70.5, 71, "yes sir"),                                 # a short reply ends it
                seg(5, 72, 90), seg(6, 100, 130)]                            # a 10 s pause ends it
        t = TK.longest(segs)
        self.assertEqual(t["longest_s"], 70.0)
        self.assertEqual(t["longest"][0]["first_id"], "seg-0001")
        self.assertEqual(len(t["longest"]), 3)

    def test_no_long_segments(self):
        self.assertEqual(TK.longest([seg(1, 0, 3, "yes sir")])["longest_s"], 0.0)

    def test_note_says_it_is_a_proxy_not_a_speaker_measurement(self):
        self.assertIn("proxy", TK.longest([seg(1, 0, 9)])["note"])


if __name__ == "__main__":
    unittest.main()
