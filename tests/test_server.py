"""API tests with stubbed transcription/scoring: no model, no network, no key."""
import io, os, sys, tempfile, threading, time, unittest
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "app"))
from starlette.testclient import TestClient
import evaluate as E, transcribe as T
import server.main as M
from server.jobs import JobManager

REPORT = {"ok": True, "rating": "Good", "criteria": [], "scope_notes": {}}
TR = {"segments": [{"id": "seg-0001", "start": 0, "end": 5, "text": "x"}] * 5, "duration_s": 10}

def wait(client, jid, states=("done", "error"), timeout=10):
    t0 = time.time()
    while time.time() - t0 < timeout:
        d = client.get(f"/api/reviews/{jid}").json()
        if d["state"] in states: return d
        time.sleep(0.02)
    raise AssertionError("timeout waiting for job")

class Base(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.calls = {"transcribe": 0, "evaluate": 0}
        self.seen_paths = []; self.backends = []
        def tr(p, backend="whisper"):
            self.backends.append(backend); self.calls["transcribe"] += 1; self.seen_paths.append(Path(p))
            assert Path(p).exists(); return self.tr_impl(p)
        def ev(t): self.calls["evaluate"] += 1; return self.ev_impl(t)
        self.tr_impl = lambda p, *a: TR
        self.ev_impl = lambda t: dict(REPORT)
        self.mgr = JobManager(tr, ev, self.root / "u", workers=1, max_waiting=1, ttl_s=60)
        M.manager = self.mgr
        self.c = TestClient(M.app)
    def tearDown(self):
        self.mgr.shutdown(); M.manager = None
    def post(self, name="lesson.mp4", data=b"x" * 100, **form):
        return self.c.post("/api/reviews", files={"file": (name, io.BytesIO(data), "video/mp4")}, data=form or None)
    def leftover(self): return list((self.root / "u").glob("*"))

class Api(Base):
    def test_success_flow_and_recording_deleted(self):
        r = self.post(); self.assertEqual(r.status_code, 202)
        d = wait(self.c, r.json()["id"]); self.assertEqual(d["state"], "done"); self.assertEqual(d["report"]["rating"], "Good")
        self.assertFalse(self.seen_paths[0].exists()); self.assertEqual(self.leftover(), [])
    def test_stages_are_reported_while_running(self):
        gate = threading.Event(); self.tr_impl = lambda p, *a: (gate.wait(5), TR)[1]
        jid = self.post().json()["id"]
        self.assertEqual(wait(self.c, jid, ("transcribing",))["state"], "transcribing")
        gate.set(); self.assertEqual(wait(self.c, jid)["state"], "done")
    def test_assessing_stage_visible(self):
        gate = threading.Event(); self.ev_impl = lambda t: (gate.wait(5), dict(REPORT))[1]
        jid = self.post().json()["id"]
        self.assertEqual(wait(self.c, jid, ("assessing",))["state"], "assessing"); gate.set(); wait(self.c, jid)
    def test_transcription_error_is_plain_not_retryable_and_cleans_up(self):
        def boom(p, *a): raise T.TranscriptionError("unreadable_media", "This file could not be read.")
        self.tr_impl = boom
        d = wait(self.c, self.post().json()["id"])
        self.assertEqual((d["state"], d["error"]["code"], d["error"]["kind"], d["can_retry"]), ("error", "unreadable_media", "input", False))
        self.assertFalse(self.seen_paths[0].exists()); self.assertEqual(self.leftover(), [])
    def test_retryable_scoring_error_retries_scoring_only(self):
        n = {"i": 0}
        def ev(t):
            n["i"] += 1
            if n["i"] == 1: raise E.ReviewError("scoring_failed_after_correction", "Invalid twice.", retryable=True)
            return dict(REPORT)
        self.ev_impl = ev
        jid = self.post().json()["id"]; d = wait(self.c, jid)
        self.assertEqual((d["state"], d["error"]["kind"], d["can_retry"]), ("error", "scoring", True))
        self.assertEqual(self.leftover(), [])                               # recording already gone before the retry
        self.assertEqual(self.c.post(f"/api/reviews/{jid}/retry").status_code, 202)
        self.assertEqual(wait(self.c, jid)["state"], "done"); self.assertEqual(self.calls["transcribe"], 1)
    def test_non_retryable_scoring_error_cannot_be_retried(self):
        self.ev_impl = lambda t: (_ for _ in ()).throw(E.ReviewError("scorer_not_configured", "No key."))
        jid = self.post().json()["id"]; d = wait(self.c, jid)
        self.assertFalse(d["can_retry"]); self.assertEqual(self.c.post(f"/api/reviews/{jid}/retry").status_code, 409)
    def test_input_error_from_scoring_stage_is_marked_input(self):
        self.ev_impl = lambda t: (_ for _ in ()).throw(E.ReviewError("insufficient_transcript", "Not enough speech."))
        d = wait(self.c, self.post().json()["id"]); self.assertEqual(d["error"]["kind"], "input")
    def test_unexpected_error_hides_details_and_cleans_up(self):
        self.tr_impl = lambda p, *a: (_ for _ in ()).throw(RuntimeError("secret path /home/x token=abc"))
        with self.assertLogs("review", level="ERROR") as logs:
            d = wait(self.c, self.post().json()["id"])
        self.assertEqual(d["error"]["code"], "internal_error"); self.assertNotIn("secret", d["error"]["message"])
        out = "\n".join(logs.output); self.assertIn("RuntimeError", out); self.assertNotIn("secret", out); self.assertNotIn("token=abc", out)
        self.assertEqual(self.leftover(), [])
    def test_bounded_queue_rejects_when_full(self):
        gate = threading.Event(); self.tr_impl = lambda p, *a: (gate.wait(5), TR)[1]
        ids = [self.post().json()["id"] for _ in range(2)]                    # 1 running + 1 waiting = capacity 2
        r = self.post(); self.assertEqual((r.status_code, r.json()["error"]["code"], r.json()["error"]["retryable"]), (429, "server_busy", True))
        self.assertEqual(self.leftover().__len__(), 2)                         # rejected upload was removed immediately
        gate.set(); [wait(self.c, i) for i in ids]
        self.assertEqual(self.post().status_code, 202)                         # capacity frees up
    def test_unsupported_type_rejected_before_saving(self):
        r = self.post("notes.txt"); self.assertEqual((r.status_code, r.json()["error"]["code"]), (415, "unsupported_file_type"))
        self.assertEqual(self.leftover(), []); self.assertEqual(self.calls["transcribe"], 0)
    def test_oversize_rejected_and_removed(self):
        old = M.MAX_UPLOAD_MB; M.MAX_UPLOAD_MB = 0
        try: r = self.post(data=b"x" * 10)
        finally: M.MAX_UPLOAD_MB = old
        self.assertEqual((r.status_code, r.json()["error"]["code"]), (413, "file_too_large")); self.assertEqual(self.leftover(), [])
    def test_client_filename_never_used_in_path(self):
        self.post("../../evil.mp4"); wait(self.c, next(iter(self.mgr._jobs)))
        self.assertTrue(all(p.name == "recording.mp4" and ".." not in str(p) for p in self.seen_paths))
    def test_unknown_job_and_bad_retry(self):
        self.assertEqual(self.c.get("/api/reviews/nope").status_code, 404)
        jid = self.post().json()["id"]; wait(self.c, jid)
        self.assertEqual(self.c.post(f"/api/reviews/{jid}/retry").status_code, 409)
    def test_health_reports_configuration_without_secrets(self):
        with unittest.mock.patch.dict(os.environ, {"GROQ_API_KEY": "gsk_SECRET_VALUE", "GROQ_MODEL": "m"}):
            body = self.c.get("/api/health").text
        self.assertIn('"scoring_configured":true', body.replace(" ", "")); self.assertNotIn("gsk_SECRET_VALUE", body)
    def test_finished_jobs_expire(self):
        jid = self.post().json()["id"]; wait(self.c, jid); self.mgr.ttl = 0.0; time.sleep(0.05)
        self.assertEqual(self.c.get(f"/api/reviews/{jid}").status_code, 404)

class Backends(Base):
    ENV_ON = {"DEEPGRAM_API_KEY": "dg_SECRET", "ENABLE_DEEPGRAM": "true"}
    def no_dotenv(self):
        return [unittest.mock.patch("server.main.load_env_file"), unittest.mock.patch("transcribe_deepgram.load_env_file"),
                unittest.mock.patch("evaluate.load_env_file")]
    def test_default_backend_is_local_whisper(self):
        wait(self.c, self.post().json()["id"]); self.assertEqual(self.backends, ["whisper"])
    def test_deepgram_selected_when_enabled_and_configured(self):
        ps = self.no_dotenv(); [p.start() for p in ps]
        try:
            with unittest.mock.patch.dict(os.environ, self.ENV_ON, clear=True): r = self.post(transcriber="deepgram")
        finally: [p.stop() for p in ps]
        self.assertEqual(r.status_code, 202); wait(self.c, r.json()["id"]); self.assertEqual(self.backends, ["deepgram"])
    def test_key_present_but_not_enabled_is_refused_before_saving(self):
        ps = self.no_dotenv(); [p.start() for p in ps]
        try:
            with unittest.mock.patch.dict(os.environ, {"DEEPGRAM_API_KEY": "dg_SECRET"}, clear=True):     # key, no ENABLE flag
                r = self.post(transcriber="deepgram")
            with unittest.mock.patch.dict(os.environ, {"DEEPGRAM_API_KEY": "dg_SECRET", "ENABLE_DEEPGRAM": "false"}, clear=True):
                r2 = self.post(transcriber="deepgram")
        finally: [p.stop() for p in ps]
        for x in (r, r2): self.assertEqual((x.status_code, x.json()["error"]["code"]), (400, "transcriber_disabled"))
        self.assertEqual(self.leftover(), []); self.assertEqual(self.backends, [])
    def test_enabled_without_key_is_refused(self):
        ps = self.no_dotenv(); [p.start() for p in ps]
        try:
            with unittest.mock.patch.dict(os.environ, {"ENABLE_DEEPGRAM": "true"}, clear=True): r = self.post(transcriber="deepgram")
        finally: [p.stop() for p in ps]
        self.assertEqual((r.status_code, r.json()["error"]["code"]), (400, "transcriber_not_configured"))
    def test_dispatcher_refuses_deepgram_when_disabled_even_with_a_key(self):
        ps = self.no_dotenv(); [p.start() for p in ps]
        try:
            with unittest.mock.patch.dict(os.environ, {"DEEPGRAM_API_KEY": "dg_SECRET"}, clear=True), \
                 unittest.mock.patch("transcribe_deepgram.transcribe_deepgram", side_effect=AssertionError("must not be called")):
                with self.assertRaises(T.TranscriptionError) as cm: M._transcribe(Path("x.mp4"), "deepgram")
        finally: [p.stop() for p in ps]
        self.assertEqual(cm.exception.code, "transcriber_disabled")
    def test_unknown_backend_rejected(self):
        r = self.post(transcriber="nope"); self.assertEqual((r.status_code, r.json()["error"]["code"]), (400, "invalid_transcriber"))
    def test_transcription_service_error_is_retryable_service_kind(self):
        def boom(p, *a): raise T.TranscriptionError("transcriber_unavailable", "Busy.", retryable=True)
        self.tr_impl = boom
        d = wait(self.c, self.post().json()["id"])
        self.assertEqual((d["error"]["kind"], d["error"]["retryable"], d["can_retry"]), ("service", True, False))
        self.assertEqual(self.leftover(), [])
    def test_job_reports_which_transcriber_was_used(self):
        self.tr_impl = lambda p, *a: dict(TR, provider="deepgram", model="deepgram/nova-3", device="cloud")
        d = wait(self.c, self.post().json()["id"]); self.assertEqual(d["transcription"]["model"], "deepgram/nova-3")
    def test_health_flags_without_secret(self):
        ps = self.no_dotenv(); [p.start() for p in ps]
        try:
            for env, enabled, avail in (({"DEEPGRAM_API_KEY": "dg_SECRET_VALUE"}, False, False),
                                        ({"DEEPGRAM_API_KEY": "dg_SECRET_VALUE", "ENABLE_DEEPGRAM": "1"}, True, True),
                                        ({"ENABLE_DEEPGRAM": "1"}, True, False)):
                with unittest.mock.patch.dict(os.environ, env, clear=True): j = self.c.get("/api/health"); body = j.text
                self.assertNotIn("dg_SECRET_VALUE", body)
                self.assertEqual((j.json()["deepgram_enabled"], j.json()["deepgram_available"]), (enabled, avail))
        finally: [p.stop() for p in ps]

import contextlib, subprocess

class CloudOnly(Base):
    FULL = {"CLOUD_ONLY": "true", "DEEPGRAM_API_KEY": "dg_SECRET_VALUE", "GROQ_API_KEY": "gsk_SECRET_VALUE", "GROQ_MODEL": "m"}

    @contextlib.contextmanager
    def cfg(self, env):
        ps = [unittest.mock.patch(n) for n in ("server.main.load_env_file", "transcribe_deepgram.load_env_file", "evaluate.load_env_file")]
        [p.start() for p in ps]
        try:
            with unittest.mock.patch.dict(os.environ, env, clear=True): yield
        finally: [p.stop() for p in ps]

    def test_default_transcriber_is_deepgram_and_ui_options_say_so(self):
        with self.cfg(self.FULL):
            r = self.post(); h = self.c.get("/api/health").json()
        self.assertEqual(r.status_code, 202); wait(self.c, r.json()["id"]); self.assertEqual(self.backends, ["deepgram"])
        self.assertEqual((h["cloud_only"], h["ready"], h["missing"], h["transcribers"]), (True, True, [], ["deepgram"]))
    def test_deepgram_enabled_without_the_enable_flag_in_cloud_only(self):
        with self.cfg(self.FULL): r = self.post(transcriber="deepgram")
        self.assertEqual(r.status_code, 202)
    def test_local_transcription_refused_before_saving(self):
        with self.cfg(self.FULL): r = self.post(transcriber="whisper")
        self.assertEqual((r.status_code, r.json()["error"]["code"]), (400, "transcriber_not_available"))
        self.assertEqual(self.leftover(), []); self.assertEqual(self.backends, [])
    def test_each_missing_provider_fails_clearly_without_saving(self):
        cases = {"DEEPGRAM_API_KEY": "Deepgram", "GROQ_API_KEY": "Groq", "GROQ_MODEL": "Groq"}
        for drop, provider in cases.items():
            with self.cfg({k: v for k, v in self.FULL.items() if k != drop}): r = self.post()
            e = r.json()["error"]
            self.assertEqual((r.status_code, e["code"]), (503, "service_not_configured"), drop)
            self.assertIn(provider, e["message"]); self.assertNotIn("SECRET", e["message"]); self.assertNotIn(drop, e["message"])
        self.assertEqual(self.leftover(), []); self.assertEqual(self.backends, [])
    def test_both_providers_missing_names_both(self):
        with self.cfg({"CLOUD_ONLY": "true"}): r = self.post()
        m = r.json()["error"]["message"]; self.assertIn("Deepgram", m); self.assertIn("Groq", m); self.assertIn(" are not configured", m)
    def test_health_reports_what_is_missing_without_secrets(self):
        with self.cfg({"CLOUD_ONLY": "true", "DEEPGRAM_API_KEY": "dg_SECRET_VALUE"}): j = self.c.get("/api/health")
        h = j.json(); self.assertEqual((h["ready"], h["missing"]), (False, ["scoring (Groq)"])); self.assertNotIn("SECRET", j.text)
    def test_normal_mode_unaffected_by_missing_keys(self):
        with self.cfg({}): r = self.post()
        self.assertEqual(r.status_code, 202)                              # local mode still works; scoring errors surface later
    def test_dispatcher_never_calls_local_whisper_in_cloud_only(self):
        with self.cfg(self.FULL), unittest.mock.patch("transcribe.transcribe", side_effect=AssertionError("local called")), \
             unittest.mock.patch("transcribe_deepgram.transcribe_deepgram", return_value=dict(TR)) as dg:
            with self.assertRaises(T.TranscriptionError) as cm: M._transcribe(Path("x.mp4"), "whisper")
            self.assertEqual(cm.exception.code, "transcriber_not_available")
            self.assertEqual(M._transcribe(Path("x.mp4"), "deepgram"), TR); dg.assert_called_once()
    def test_server_imports_and_runs_without_faster_whisper_installed(self):
        code = ("import sys; sys.modules['faster_whisper'] = None; sys.modules['ctranslate2'] = None; sys.modules['av'] = None; "
                f"sys.path.insert(0, {str(ROOT)!r}); import server.main as m; "
                "assert 'faster_whisper' not in [k for k, v in sys.modules.items() if v is not None]; print('ok')")
        out = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True)
        self.assertEqual((out.returncode, out.stdout.strip()), (0, "ok"), out.stderr[-300:])


import unittest.mock


class Cors(unittest.TestCase):
    """A separately hosted frontend (Firebase Hosting) may call the API only when its exact origin is configured."""
    def app_with(self, value):
        from fastapi import FastAPI
        a = FastAPI()
        @a.get("/api/health")
        def h(): return {"ok": True}
        env = dict(os.environ); env.pop("CORS_ORIGINS", None)
        if value is not None: env["CORS_ORIGINS"] = value
        with unittest.mock.patch.dict(os.environ, env, clear=True), unittest.mock.patch("server.main.load_env_file"):
            origins = M._install_cors(a)
        return a, origins

    def test_off_by_default(self):
        a, origins = self.app_with(None)
        self.assertEqual(origins, [])
        r = TestClient(a).get("/api/health", headers={"Origin": "https://x.web.app"})
        self.assertNotIn("access-control-allow-origin", r.headers)

    def test_a_configured_origin_is_allowed_and_others_are_not(self):
        a, origins = self.app_with("https://demo.web.app/, https://demo.firebaseapp.com")
        self.assertEqual(origins, ["https://demo.web.app", "https://demo.firebaseapp.com"])      # trailing slash removed
        c = TestClient(a)
        ok = c.get("/api/health", headers={"Origin": "https://demo.web.app"})
        self.assertEqual(ok.headers.get("access-control-allow-origin"), "https://demo.web.app")
        self.assertNotIn("access-control-allow-credentials", ok.headers)
        bad = c.get("/api/health", headers={"Origin": "https://evil.example"})
        self.assertNotIn("access-control-allow-origin", bad.headers)

    def test_preflight_for_the_upload_and_polling_calls(self):
        a, _ = self.app_with("https://demo.web.app")
        r = TestClient(a).options("/api/reviews", headers={"Origin": "https://demo.web.app", "Access-Control-Request-Method": "POST",
                                                           "Access-Control-Request-Headers": "content-type"})
        self.assertEqual(r.status_code, 200)
        self.assertIn("POST", r.headers.get("access-control-allow-methods", ""))

    def test_wildcard_is_ignored(self):
        a, origins = self.app_with("*")
        self.assertEqual(origins, [])
        self.assertNotIn("access-control-allow-origin", TestClient(a).get("/api/health", headers={"Origin": "https://x.web.app"}).headers)


if __name__ == "__main__": unittest.main(verbosity=2)
