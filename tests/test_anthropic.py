"""Anthropic scoring provider: stubbed SDK client, no network, no key, no cost."""
import json, os, sys, unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "app"))
import anthropic, httpx
import evaluate as E, rubric as R
import server.main as M

TR = json.load(open(ROOT / "tests/fixtures/transcript_synthetic.json"))
KEY = "sk-ant-FAKE_TEST_KEY_123"
REQ = httpx.Request("POST", "https://api.anthropic.com/v1/messages")

def crit(n, s=2): return {"criterion": n, "status": "scored", "score": s, "rationale": "r", "evidence_gap": None}
def good():
    obs = []
    for c in R.CRITERIA:
        o = {"criterion": c, "kind": "strength", "note": "n", "segment_ids": ["seg-0004"]}
        if c == "lesson_structure": o["element"] = "opening"
        obs.append(o)
    return {"criteria": [crit(c) for c in R.CRITERIA], "observations": obs, "summary": "s"}

class Fake:
    """Stands in for anthropic.Anthropic. Records constructor and create() kwargs; returns/raises queued items."""
    queue, calls, init = [], [], {}
    def __init__(self, **kw): Fake.init = kw; self.messages = SimpleNamespace(create=self._create)
    def _create(self, **kw):
        Fake.calls.append(kw); item = Fake.queue.pop(0)
        if isinstance(item, Exception): raise item
        return item
    @classmethod
    def reset(cls, *items): cls.queue, cls.calls, cls.init = list(items), [], {}

def resp(text, stop="end_turn", model="claude-opus-5-5", i=1234, o=567):
    return SimpleNamespace(content=[SimpleNamespace(type="text", text=text)], stop_reason=stop, model=model,
                           usage=SimpleNamespace(input_tokens=i, output_tokens=o))
def status_err(cls, code, msg="boom"): return cls(msg, response=httpx.Response(code, request=REQ), body=None)

ENV = {"ANTHROPIC_API_KEY": KEY}

class P(unittest.TestCase):
    def setUp(self):
        E._REPEAT_CACHE.clear()          # repeat cache must not carry results between tests
        self.pe = mock.patch.dict(os.environ, ENV, clear=True); self.pe.start()
        self.pl = mock.patch("evaluate.load_env_file"); self.pl.start()
        self.pa = mock.patch("anthropic.Anthropic", Fake); self.pa.start()
    def tearDown(self): self.pa.stop(); self.pl.stop(); self.pe.stop()
    MSGS = [{"role": "system", "content": "SYS"}, {"role": "user", "content": "Transcript..."}]

    def test_request_shape_explicit_budget_and_no_forbidden_params(self):
        Fake.reset(resp('{"a": 1}')); E.anthropic_call(self.MSGS, 30.0)
        kw = Fake.calls[0]
        self.assertEqual((kw["model"], kw["max_tokens"], kw["system"]), ("claude-opus-5-5", 16000, "SYS"))
        self.assertEqual(kw["messages"], [{"role": "user", "content": "Transcript..."}])      # system is NOT in messages
        self.assertEqual(kw["output_config"], {"effort": "medium"}); self.assertEqual(kw["timeout"], 30.0)
        for banned in ("temperature", "top_p", "top_k", "thinking", "betas", "fallbacks"): self.assertNotIn(banned, kw)
        self.assertEqual((Fake.init["api_key"], Fake.init["max_retries"]), (KEY, 0))             # strict shared deadline

    def test_budget_model_and_effort_come_from_server_config(self):
        env = dict(ENV, ANTHROPIC_MODEL="claude-sonnet-5-5", ANTHROPIC_MAX_OUTPUT_TOKENS="8000", ANTHROPIC_EFFORT="low")
        with mock.patch.dict(os.environ, env, clear=True):
            Fake.reset(resp("{}")); E.anthropic_call(self.MSGS)
        kw = Fake.calls[0]; self.assertEqual((kw["model"], kw["max_tokens"], kw["output_config"]), ("claude-sonnet-5-5", 8000, {"effort": "low"}))
    def test_bad_budget_is_a_clear_config_error_without_calling(self):
        with mock.patch.dict(os.environ, dict(ENV, ANTHROPIC_MAX_OUTPUT_TOKENS="lots"), clear=True):
            Fake.reset(resp("{}"))
            with self.assertRaises(E.ReviewError) as cm: E.anthropic_call(self.MSGS)
        self.assertEqual((cm.exception.code, len(Fake.calls)), ("scorer_not_configured", 0))

    def test_correction_conversation_is_passed_in_order(self):
        msgs = self.MSGS + [{"role": "assistant", "content": "FIRST"}, {"role": "user", "content": "FIX IT"}]
        Fake.reset(resp("{}")); E.anthropic_call(msgs)
        self.assertEqual([m["role"] for m in Fake.calls[0]["messages"]], ["user", "assistant", "user"])

    def test_json_is_extracted_from_fences_and_stray_text(self):
        for text in ('```json\n{"a": 1}\n```', 'Here you go: {"a": 1} Hope that helps', '  {"a": 1}  '):
            Fake.reset(resp(text)); self.assertEqual(json.loads(E.anthropic_call(self.MSGS)), {"a": 1})

    def test_usage_and_model_id_are_recorded_and_reported(self):
        Fake.reset(resp(json.dumps(good()), i=4321, o=765))
        with mock.patch.dict(os.environ, dict(ENV, SCORER="anthropic"), clear=True):
            rep = E.evaluate(TR)                                              # default call_model dispatches by SCORER
        s = rep["scoring"]
        self.assertEqual((s["provider"], s["model"], s["calls"], s["corrected"]), ("anthropic", "claude-opus-5-5", 1, False))
        self.assertEqual((s["usage"][0]["input_tokens"], s["usage"][0]["output_tokens"], s["usage"][0]["max_output_tokens"]), (4321, 765, 16000))
        self.assertEqual(rep["rating"], "Good"); self.assertEqual(Fake.calls[0]["output_config"], {"effort": "medium"})
    def test_correction_uses_the_same_provider_and_reports_both_calls(self):
        bad = good(); bad["observations"][1]["segment_ids"] = [f"seg-000{i}" for i in range(1, 6)]
        Fake.reset(resp(json.dumps(bad), i=100, o=50), resp(json.dumps(good()), i=200, o=60))
        with mock.patch.dict(os.environ, dict(ENV, SCORER="anthropic"), clear=True): rep = E.evaluate(TR)
        self.assertTrue(rep["scoring"]["corrected"]); self.assertEqual(len(Fake.calls), 2)
        self.assertEqual([(u["input_tokens"], u["output_tokens"]) for u in rep["scoring"]["usage"]], [(100, 50), (200, 60)])
        c = Fake.calls[1]["messages"][-1]["content"]; self.assertIn("observation #2", c); self.assertIn("COMPLETE corrected JSON report", c)

    def test_truncated_reply_is_an_output_error_and_gets_the_correction_call(self):
        Fake.reset(resp('{"criteria": [', stop="max_tokens"), resp(json.dumps(good())))
        with mock.patch.dict(os.environ, dict(ENV, SCORER="anthropic"), clear=True): rep = E.evaluate(TR)
        self.assertTrue(rep["scoring"]["corrected"]); self.assertEqual(rep["scoring"]["first_error"]["code"], "invalid_scorer_output")
        self.assertEqual(rep["scoring"]["usage"][0]["stop_reason"], "max_tokens")          # visible in the report
    def test_refusal_is_a_clear_non_retryable_error_without_correction(self):
        Fake.reset(resp("", stop="refusal"), resp(json.dumps(good())))
        with mock.patch.dict(os.environ, dict(ENV, SCORER="anthropic"), clear=True):
            with self.assertRaises(E.ReviewError) as cm: E.evaluate(TR)
        self.assertEqual((cm.exception.code, cm.exception.retryable, len(Fake.calls)), ("scorer_refused", False, 1))

    def test_errors_are_classified_and_never_contain_the_key(self):
        cases = [(anthropic.APITimeoutError(request=REQ), "scoring_timeout", True),
                 (status_err(anthropic.RateLimitError, 429, f"limit {KEY}"), "scorer_failed", True),
                 (status_err(anthropic.InternalServerError, 500, f"down {KEY}"), "scorer_failed", True),
                 (status_err(anthropic.AuthenticationError, 401, f"bad {KEY}"), "scorer_failed", False),
                 (status_err(anthropic.NotFoundError, 404, "no model"), "scorer_not_configured", False),
                 (anthropic.APIConnectionError(request=REQ), "scorer_failed", True)]
        for exc, code, retry in cases:
            Fake.reset(exc)
            with self.assertRaises(E.ReviewError) as cm: E.anthropic_call(self.MSGS)
            e = cm.exception; self.assertEqual((e.code, e.retryable), (code, retry), type(exc).__name__); self.assertNotIn(KEY, e.message)
    def test_missing_key_makes_no_call(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            Fake.reset(resp("{}"))
            with self.assertRaises(E.ReviewError) as cm: E.anthropic_call(self.MSGS)
        self.assertEqual((cm.exception.code, len(Fake.calls)), ("scorer_not_configured", 0))

    def test_provider_selection(self):
        Fake.reset(resp(json.dumps(good())))
        with mock.patch.dict(os.environ, {"SCORER": "bogus"}, clear=True):
            with self.assertRaises(E.ReviewError) as cm: E.score_call(self.MSGS)
        self.assertEqual(cm.exception.code, "scorer_not_configured")
        with mock.patch.dict(os.environ, {}, clear=True):                   # default is Groq (unconfigured here, so it refuses)
            self.assertEqual(E.scorer_provider(), "groq")
            with self.assertRaises(E.ReviewError) as cm: E.score_call(self.MSGS)
        self.assertIn("GROQ", cm.exception.message); self.assertEqual(len(Fake.calls), 0)

class Config(unittest.TestCase):
    """Server configuration checks follow the chosen scoring provider."""
    def cfg(self, env):
        ps = [mock.patch(n) for n in ("server.main.load_env_file", "transcribe_deepgram.load_env_file", "evaluate.load_env_file")]
        [p.start() for p in ps]; self.addCleanup(lambda: [p.stop() for p in ps])
        pe = mock.patch.dict(os.environ, env, clear=True); pe.start(); self.addCleanup(pe.stop)
    def test_cloud_only_anthropic_needs_only_its_own_key(self):
        self.cfg({"CLOUD_ONLY": "true", "SCORER": "anthropic", "DEEPGRAM_API_KEY": "dg", "ANTHROPIC_API_KEY": "a"})
        self.assertEqual(M.missing_config(), [])                           # no Groq variables required
    def test_cloud_only_anthropic_missing_key_names_anthropic(self):
        self.cfg({"CLOUD_ONLY": "true", "SCORER": "anthropic", "DEEPGRAM_API_KEY": "dg"})
        self.assertEqual(M.missing_config(), [("scoring (Anthropic)", ["ANTHROPIC_API_KEY"])])
    def test_cloud_only_unknown_scorer_is_reported(self):
        self.cfg({"CLOUD_ONLY": "true", "SCORER": "x", "DEEPGRAM_API_KEY": "dg"})
        self.assertIn("unknown provider", M.missing_config()[0][0])
    def test_groq_remains_the_default(self):
        self.cfg({"CLOUD_ONLY": "true", "DEEPGRAM_API_KEY": "dg"})
        self.assertEqual(M.missing_config(), [("scoring (Groq)", ["GROQ_API_KEY", "GROQ_MODEL"])])
    def test_health_reports_the_scorer_without_secrets(self):
        from starlette.testclient import TestClient
        self.cfg({"SCORER": "anthropic", "ANTHROPIC_API_KEY": "sk-ant-SECRET_VALUE"})
        j = TestClient(M.app).get("/api/health"); h = j.json()
        self.assertEqual((h["scorer"], h["scoring_configured"]), ("anthropic", True)); self.assertNotIn("SECRET_VALUE", j.text)


class AuthDiag(unittest.TestCase):
    """Private 401/403 diagnostic: stubbed responses, no network. Fixed fields only, never secrets."""
    MSGS = [{"role": "system", "content": "SYS"}, {"role": "user", "content": "T"}]

    def setUp(self):
        E._REPEAT_CACHE.clear()          # repeat cache must not carry results between tests
        import envfile
        self.envfile = envfile
        self.pe = mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": KEY, "ANTHROPIC_MODEL": "claude-sonnet-5-5"}, clear=True)
        self.pe.start()
        self.pl = mock.patch("evaluate.load_env_file"); self.pl.start()
        self.pa = mock.patch("anthropic.Anthropic", Fake); self.pa.start()
        self.saved = dict(envfile._anthropic_diag)
    def tearDown(self):
        self.envfile._anthropic_diag.clear(); self.envfile._anthropic_diag.update(self.saved)
        self.pa.stop(); self.pl.stop(); self.pe.stop()

    def _run(self, cls, code, secret_body="Bearer " + KEY + " invalid x-api-key"):
        import io, contextlib
        err = cls(secret_body, response=httpx.Response(code, request=REQ, headers={"request-id": "req_011FAKEID123", "x-api-key": KEY},
                                                       text=secret_body), body={"error": secret_body})
        Fake.reset(err); buf = io.StringIO()
        with contextlib.redirect_stderr(buf):
            with self.assertRaises(E.ReviewError) as cm:
                E.anthropic_call(self.MSGS, 10.0)
        return buf.getvalue(), cm.exception

    def test_401_logs_status_class_model_request_id_source(self):
        self.envfile._anthropic_diag.update(source="runtime_env", secret_file_entries=0, selected_line=None)
        out, e = self._run(anthropic.AuthenticationError, 401)
        self.assertIn("status=401", out); self.assertIn("error_class=AuthenticationError", out)
        self.assertIn("model=claude-sonnet-5-5", out); self.assertIn("request_id=req_011FAKEID123", out)
        self.assertIn("credential_source=runtime_env", out); self.assertIn("duplicate_entries=False", out)
        self.assertEqual(e.code, "scorer_failed")

    def test_403_logs_status_and_class(self):
        out, _ = self._run(anthropic.PermissionDeniedError, 403)
        self.assertIn("status=403", out); self.assertIn("error_class=PermissionDeniedError", out)

    def test_never_logs_key_headers_or_body(self):
        for cls, code in ((anthropic.AuthenticationError, 401), (anthropic.PermissionDeniedError, 403)):
            out, e = self._run(cls, code)
            for banned in (KEY, "FAKE_TEST_KEY", "x-api-key", "Bearer", "invalid x-api-key", "sk-ant"):
                self.assertNotIn(banned, out); self.assertNotIn(banned, e.message)
            self.assertEqual(len(out.strip().splitlines()), 1)          # one line, fixed fields

    def test_missing_request_id_and_malformed_id_are_none(self):
        import io, contextlib
        err = anthropic.AuthenticationError("x", response=httpx.Response(401, request=REQ), body=None)
        Fake.reset(err); buf = io.StringIO()
        with contextlib.redirect_stderr(buf), self.assertRaises(E.ReviewError): E.anthropic_call(self.MSGS, 10.0)
        self.assertIn("request_id=None", buf.getvalue())
        err = anthropic.AuthenticationError("x", response=httpx.Response(401, request=REQ, headers={"request-id": "bad id\nsk-ant-leak"}), body=None)
        Fake.reset(err); buf = io.StringIO()
        with contextlib.redirect_stderr(buf), self.assertRaises(E.ReviewError): E.anthropic_call(self.MSGS, 10.0)
        self.assertIn("request_id=None", buf.getvalue()); self.assertNotIn("leak", buf.getvalue())

    def test_other_errors_do_not_emit_the_auth_diag(self):
        import io, contextlib
        Fake.reset(status_err(anthropic.RateLimitError, 429)); buf = io.StringIO()
        with contextlib.redirect_stderr(buf), self.assertRaises(E.ReviewError): E.anthropic_call(self.MSGS, 10.0)
        self.assertNotIn("ANTHROPIC_AUTH_DIAG", buf.getvalue())

    def _secret(self, text, env=None):
        import tempfile
        with tempfile.TemporaryDirectory() as td, mock.patch.dict(os.environ, env or {}, clear=False):
            os.environ.pop("ANTHROPIC_API_KEY", None) if env is None else None
            f = Path(td) / ".env"; f.write_text(text)
            self.envfile._anthropic_diag.update(source="runtime_env", secret_file_entries=0, selected_line=None)
            self.envfile.load_secret_file(str(f))
            return self.envfile.anthropic_key_diag()

    def test_secret_file_duplicate_entries_and_selected_line(self):
        d = self._secret("# c\nDEEPGRAM_API_KEY=d\nANTHROPIC_API_KEY=old\nANTHROPIC_API_KEY=new\n")
        self.assertEqual((d["source"], d["secret_file_entries"], d["selected_line"]), ("secret_file", 2, 3))

    def test_secret_file_single_entry(self):
        d = self._secret("ANTHROPIC_API_KEY=only\n")
        self.assertEqual((d["source"], d["secret_file_entries"], d["selected_line"]), ("secret_file", 1, 1))

    def test_runtime_env_wins_and_source_stays_runtime(self):
        d = self._secret("ANTHROPIC_API_KEY=fromfile\n", env={"ANTHROPIC_API_KEY": "runtime"})
        self.assertEqual((d["source"], d["selected_line"]), ("runtime_env", None))

    def test_health_is_unchanged(self):
        st = self.envfile.secret_file_status()
        self.assertEqual(set(st), {"present", "readable", "error", "keys_found", "used"})


if __name__ == "__main__": unittest.main(verbosity=2)
