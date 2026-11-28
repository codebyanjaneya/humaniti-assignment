"""Deepgram backend tests with a mocked HTTP transport: no network, no key, no cost."""
import json, os, sys, unittest
from pathlib import Path
from unittest import mock
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
import httpx
import evaluate as E, transcribe as T, transcribe_deepgram as D

import shutil, subprocess, tempfile
KEY = "dg_FAKE_TEST_KEY_123"

# Media is generated here with FFmpeg (a tone, not speech: the HTTP call is mocked), so the repo needs no media files.
TMP = Path(tempfile.mkdtemp(prefix="dg-tests-"))
VIDEO, SILENT = TMP / "tone.mp4", TMP / "silent.wav"
CORRUPT, NO_AUDIO, EMPTY = TMP / "corrupt.mp4", TMP / "no_audio.mp4", TMP / "empty.mp4"

def setUpModule():
    ff = lambda *a: subprocess.run(["ffmpeg", "-y", "-v", "error", *a], check=True)
    ff("-f", "lavfi", "-i", "sine=frequency=440:duration=20", "-f", "lavfi", "-i", "color=c=black:s=64x64:r=5:d=20",
       "-shortest", "-pix_fmt", "yuv420p", str(VIDEO))
    ff("-f", "lavfi", "-i", "color=c=black:s=64x64:r=5:d=5", "-pix_fmt", "yuv420p", str(NO_AUDIO))
    ff("-f", "lavfi", "-i", "anullsrc=r=16000:cl=mono", "-t", "5", str(SILENT))
    CORRUPT.write_bytes(os.urandom(20000)); EMPTY.write_bytes(b"")

def tearDownModule(): shutil.rmtree(TMP, ignore_errors=True)

def words(*spec): return [{"word": w, "start": s, "end": e} for w, s, e in spec]
GOOD = {"results": {"utterances": [
    {"start": 0.0, "end": 2.0, "transcript": "Hello everyone.", "words": words(("Hello", 0.1, 0.5), ("everyone", 0.6, 1.9))},
    {"start": 2.2, "end": 9.0, "transcript": "Today we add fractions with the same denominator, and then we practise it.", "words": words(("Today", 2.3, 2.6), ("practise", 8.5, 8.8))},
    {"start": 9.5, "end": 12.0, "transcript": "  ", "words": []},
    {"start": 12.0, "end": 20.0, "transcript": "Now it is your turn. What is two fifths plus one fifth?", "words": words(("Now", 12.1, 12.3), ("fifth", 19.7, 19.95))},
    {"start": 25.0, "end": 26.5, "transcript": "Is it three tenths?", "words": words(("Is", 25.1, 25.2), ("tenths", 26.0, 26.4))},
]}}

def client(handler): return httpx.Client(transport=httpx.MockTransport(handler))
def ok(request): return httpx.Response(200, json=GOOD)

class T1(unittest.TestCase):
    def setUp(self):
        self.p = mock.patch.dict(os.environ, {"DEEPGRAM_API_KEY": KEY}); self.p.start()
        self.l = mock.patch("transcribe_deepgram.load_env_file"); self.l.start()
    def tearDown(self): self.p.stop(); self.l.stop()

    def test_converts_to_existing_segment_format(self):
        tr = D.transcribe_deepgram(VIDEO, client=client(ok))
        self.assertTrue(tr["ok"]); self.assertEqual([s["id"] for s in tr["segments"]], ["seg-0001", "seg-0002", "seg-0003", "seg-0004"])  # blank utterance skipped
        self.assertEqual(tr["segments"][0], {"id": "seg-0001", "start": 0.1, "end": 1.9, "text": "Hello everyone."})   # word times used
        self.assertEqual((tr["provider"], tr["device"], tr["model"]), ("deepgram", "cloud", "deepgram/nova-3"))
        self.assertEqual(set(tr["timing_s"]), {"extract", "request", "total"})
        E.check_transcript(tr); E.build_prompt(tr); json.dumps(tr)                # reusable by the evaluator and the UI

    def test_request_shape_and_key_only_in_auth_header(self):
        seen = {}
        def h(req):
            seen.update(url=str(req.url), auth=req.headers["authorization"], ctype=req.headers["content-type"], size=len(req.content))
            return httpx.Response(200, json=GOOD)
        D.transcribe_deepgram(VIDEO, client=client(h))
        self.assertTrue(seen["auth"].startswith("Token ")); self.assertNotIn(KEY, seen["url"])
        self.assertEqual(seen["ctype"], "audio/wav"); self.assertIn("model=nova-3", seen["url"]); self.assertIn("utterances=true", seen["url"])
        self.assertGreater(seen["size"], 100000)                                  # extracted audio, not the video container

    def test_errors_are_plain_and_never_contain_the_key(self):
        for status, code, retry in ((401, "transcriber_auth_failed", False), (402, "transcriber_auth_failed", False),
                                    (429, "transcriber_unavailable", True), (503, "transcriber_unavailable", True),
                                    (400, "transcriber_unavailable", False)):
            with self.assertRaises(T.TranscriptionError) as cm:
                D.transcribe_deepgram(VIDEO, client=client(lambda r, s=status: httpx.Response(s, text=f"echo {KEY}")))
            e = cm.exception; self.assertEqual((e.code, e.retryable), (code, retry), status); self.assertNotIn(KEY, e.message)

    def test_timeout_and_network_errors_are_retryable(self):
        def to(req): raise httpx.ReadTimeout("slow", request=req)
        def net(req): raise httpx.ConnectError(f"no route {KEY}", request=req)
        for h in (to, net):
            with self.assertRaises(T.TranscriptionError) as cm: D.transcribe_deepgram(VIDEO, client=client(h))
            self.assertEqual((cm.exception.code, cm.exception.retryable), ("transcriber_unavailable", True)); self.assertNotIn(KEY, cm.exception.message)

    def test_no_speech_and_bad_json(self):
        with self.assertRaises(T.TranscriptionError) as cm:
            D.transcribe_deepgram(VIDEO, client=client(lambda r: httpx.Response(200, json={"results": {"utterances": []}})))
        self.assertEqual(cm.exception.code, "no_speech_detected")
        with self.assertRaises(T.TranscriptionError) as cm:
            D.transcribe_deepgram(VIDEO, client=client(lambda r: httpx.Response(200, text="<html>")))
        self.assertEqual((cm.exception.code, cm.exception.retryable), ("transcriber_unavailable", True))

    def test_silent_or_unreadable_input_is_never_sent(self):
        sent = []
        def h(req): sent.append(1); return httpx.Response(200, json=GOOD)
        for path, code in ((SILENT, "silent_audio"), (CORRUPT, "unreadable_media"),
                           (NO_AUDIO, "no_audio_stream"), (EMPTY, "empty_file")):
            with self.assertRaises(T.TranscriptionError) as cm: D.transcribe_deepgram(path, client=client(h))
            self.assertEqual(cm.exception.code, code)
        self.assertEqual(sent, [])                                                # nothing reached the network

    def test_not_configured_makes_no_request(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(T.TranscriptionError) as cm: D.transcribe_deepgram(VIDEO, client=client(lambda r: self.fail("sent")))
        self.assertEqual((cm.exception.code, cm.exception.retryable), ("transcriber_not_configured", False))

    def test_env_loader_allows_deepgram_names_only(self):
        import tempfile, envfile
        with tempfile.TemporaryDirectory() as td:
            f = Path(td) / ".env"; f.write_text("DEEPGRAM_API_KEY=abc\nOTHER=zzz\n")
            with mock.patch.dict(os.environ, {}, clear=True):
                envfile.load_env_file(str(f)); self.assertEqual(os.environ.get("DEEPGRAM_API_KEY"), "abc"); self.assertNotIn("OTHER", os.environ)

if __name__ == "__main__": unittest.main(verbosity=2)
