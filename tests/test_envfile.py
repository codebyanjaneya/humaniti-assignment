"""Render Secret File fallback (/etc/secrets/.env): fake values only; no network, no real key."""
import contextlib, io, json, logging, os, stat, sys, tempfile, unittest
from pathlib import Path
from unittest import mock
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "app"))
import envfile

A, D = "ANTHROPIC_API_KEY", "DEEPGRAM_API_KEY"
FILE_A, FILE_D = "file-anthropic-FAKE-VALUE-1", "file-deepgram-FAKE-VALUE-2"
RUN_A = "runtime-anthropic-FAKE-VALUE-3"

class Base(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory(); self.addCleanup(self.td.cleanup)
        self.path = Path(self.td.name) / ".env"
        pe = mock.patch.dict(os.environ, {}, clear=True); pe.start(); self.addCleanup(pe.stop)
        pp = mock.patch.object(envfile, "SECRET_FILE_PATH", str(self.path)); pp.start(); self.addCleanup(pp.stop)
        pa = mock.patch.object(envfile, "ALLOWED", ()); pa.start(); self.addCleanup(pa.stop)   # never read the project's real .env
        ps = mock.patch.dict(envfile._secret_status, {}, clear=True); ps.start(); self.addCleanup(ps.stop)
    def write(self, text): self.path.write_text(text)

class Loading(Base):
    def test_loads_only_the_two_api_keys(self):
        self.write(f"{A}={FILE_A}\n{D}={FILE_D}\nGROQ_API_KEY=nope\nSCORER=groq\nOTHER_SECRET=nope\nCLOUD_ONLY=false\n")
        st = envfile.load_secret_file()
        self.assertEqual((os.environ[A], os.environ[D]), (FILE_A, FILE_D))
        for name in ("GROQ_API_KEY", "SCORER", "OTHER_SECRET", "CLOUD_ONLY"): self.assertNotIn(name, os.environ)
        self.assertEqual((sorted(st["keys_found"]), sorted(st["used"])), ([A, D], [A, D]))
    def test_non_empty_runtime_value_wins(self):
        os.environ[A] = RUN_A; self.write(f"{A}={FILE_A}\n{D}={FILE_D}\n")
        st = envfile.load_secret_file()
        self.assertEqual((os.environ[A], os.environ[D]), (RUN_A, FILE_D))                  # runtime kept, missing one filled
        self.assertEqual((sorted(st["keys_found"]), st["used"]), ([A, D], [D]))
    def test_empty_runtime_value_is_replaced_by_the_file(self):
        os.environ[A] = ""; os.environ[D] = ""; self.write(f"{A}={FILE_A}\n{D}={FILE_D}\n")
        envfile.load_secret_file(); self.assertEqual((os.environ[A], os.environ[D]), (FILE_A, FILE_D))
    def test_empty_value_in_the_file_is_not_a_key_found(self):
        self.write(f"{A}=\n{D}=''\n"); st = envfile.load_secret_file()
        self.assertEqual((st["keys_found"], st["used"], os.environ.get(A), os.environ.get(D)), ([], [], None, None))
    def test_partial_file_fills_only_what_it_has(self):
        self.write(f"{D}={FILE_D}\n"); st = envfile.load_secret_file()
        self.assertEqual((st["keys_found"], A in os.environ, os.environ[D]), ([D], False, FILE_D))
    def test_parsing_edge_cases(self):
        self.write(f"# comment\r\n\r\nexport {A}=\"{FILE_A}\"\r\n  {D} = 'a=b=c'  \r\nnot a line\r\n")
        envfile.load_secret_file()
        self.assertEqual(os.environ[A], FILE_A); self.assertEqual(os.environ[D], "a=b=c")   # '=' inside a value is kept

class Robustness(Base):
    def test_missing_file_is_normal_and_harmless(self):
        st = envfile.load_secret_file()
        self.assertEqual((st["present"], st["readable"], st["error"], st["keys_found"], dict(os.environ)), (False, False, None, [], {}))
    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "root can read anything")
    def test_unreadable_file_is_reported_not_raised(self):
        self.write(f"{A}={FILE_A}\n"); self.path.chmod(0)
        try: st = envfile.load_secret_file()
        finally: self.path.chmod(stat.S_IRUSR | stat.S_IWUSR)
        self.assertEqual((st["present"], st["readable"], st["error"], st["keys_found"], A in os.environ), (True, False, "PermissionError", [], False))
    def test_directory_instead_of_file_is_reported_not_raised(self):
        self.path.mkdir(); st = envfile.load_secret_file()
        self.assertEqual((st["present"], st["readable"], st["error"]), (True, False, "IsADirectoryError"))
    def test_used_is_cumulative_across_repeated_loads(self):
        self.write(f"{A}={FILE_A}\n"); envfile.load_secret_file(); st = envfile.load_secret_file()   # 2nd run finds the var already set
        self.assertEqual((st["used"], st["keys_found"]), ([A], [A]))
    def test_status_is_a_copy(self):
        self.write(f"{A}={FILE_A}\n"); envfile.load_secret_file(); s = envfile.secret_file_status(); s["keys_found"].append("X")
        self.assertEqual(envfile.secret_file_status()["keys_found"], [A])

class NothingSecretLeaks(Base):
    def test_no_output_no_logs_and_status_has_no_values(self):
        secret = "SUPER-SECRET-VALUE-123456"
        self.write(f"{A}={secret}\n{D}={secret}\nOTHER={secret}\n")
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), self.assertNoLogs(level=logging.DEBUG):
            envfile.load_env_file()                                   # the default path, including the Secret File step
            st = envfile.secret_file_status()
        self.assertEqual((out.getvalue(), err.getvalue()), ("", ""))
        self.assertNotIn(secret, json.dumps(st)); self.assertEqual(sorted(st["keys_found"]), [A, D])

class Integration(Base):
    def test_default_loader_uses_the_secret_file_but_an_explicit_path_does_not(self):
        self.write(f"{A}={FILE_A}\n")
        other = Path(self.td.name) / "other.env"; other.write_text(f"{D}={FILE_D}\n")
        with mock.patch.object(envfile, "ALLOWED", (D,)):
            envfile.load_env_file(str(other))                         # explicit path: Secret File is not consulted
            self.assertEqual((A in os.environ, os.environ.get(D)), (False, FILE_D))
            os.environ.pop(D)
            envfile.load_env_file()                                   # default: Secret File first
            self.assertEqual(os.environ[A], FILE_A)
    def test_local_dotenv_semantics_are_unchanged(self):
        # a variable defined but EMPTY is still "present" for the general .env loader (only the two API keys differ)
        other = Path(self.td.name) / "dev.env"; other.write_text("GROQ_MODEL=from-dotenv\nSCORER=anthropic\n")
        os.environ["GROQ_MODEL"] = ""
        with mock.patch.object(envfile, "ALLOWED", ("GROQ_MODEL", "SCORER")):
            envfile.load_env_file(str(other))
        self.assertEqual((os.environ["GROQ_MODEL"], os.environ["SCORER"]), ("", "anthropic"))
    def test_secret_file_beats_local_dotenv_for_the_two_keys_when_runtime_is_empty(self):
        self.write(f"{A}={FILE_A}\n"); dev = Path(self.td.name) / "dev.env"; dev.write_text(f"{A}=from-dotenv\n")
        os.environ[A] = ""
        envfile.load_secret_file(); self.assertEqual(os.environ[A], FILE_A)

class ServerDiagnostics(Base):
    def test_health_reports_names_and_booleans_only(self):
        from starlette.testclient import TestClient
        import server.main as M
        self.write(f"{A}={FILE_A}\n")
        with mock.patch.dict(os.environ, {"CLOUD_ONLY": "true", "SCORER": "anthropic"}):
            j = TestClient(M.app).get("/api/health")
        h = j.json()["secret_file"]
        self.assertEqual((h["present"], h["readable"], h["keys_found"], h["used"]), (True, True, [A], [A]))
        self.assertNotIn(FILE_A, j.text); self.assertEqual(j.json()["missing"], ["transcription (Deepgram)"])
    def test_startup_log_names_what_was_found_without_values(self):
        from starlette.testclient import TestClient
        import server.main as M
        from server.jobs import JobManager
        self.write(f"{A}={FILE_A}\n")                                  # Deepgram key absent everywhere -> a startup error is logged
        mgr = JobManager(lambda p, b="whisper": {}, lambda t: {}, Path(self.td.name) / "u")
        with mock.patch.object(M, "manager", mgr), mock.patch.dict(os.environ, {"CLOUD_ONLY": "true", "SCORER": "anthropic"}):
            with self.assertLogs("review", "ERROR") as logs:
                with TestClient(M.app): pass
        text = "\n".join(logs.output)
        self.assertIn("secret file diagnostics", text); self.assertIn("readable=True", text); self.assertIn(A, text)
        self.assertIn("transcription (Deepgram) is not configured", text); self.assertNotIn(FILE_A, text)

if __name__ == "__main__": unittest.main(verbosity=2)
