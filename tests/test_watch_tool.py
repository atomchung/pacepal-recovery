"""evals/watch.py, the emulated watch for real hosts, against a fake Bridge on this machine."""
import contextlib
import http.server
import importlib.util
import io
import json
import pathlib
import stat
import tempfile
import threading
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("pacepal_watch_tool", ROOT / "evals" / "watch.py")
tool = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tool)

CREDENTIAL = "watch-credential-value"


class FakeBridge(http.server.BaseHTTPRequestHandler):
    def answer(self, status, data):
        raw = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def handle_one(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or "null")
        self.server.seen.append((self.command, self.path, body))
        if self.path.endswith("/claim"):
            if body["code"] != "GOOD42":
                return self.answer(404, {"error": "not_found"})
            self.server.paired = True
            return self.answer(200, {"credential": CREDENTIAL})
        if not self.server.paired or self.headers.get("Authorization") != f"Bearer {CREDENTIAL}":
            return self.answer(401, {"error": "unauthorized"})
        if self.command == "DELETE":
            self.server.paired = False
            return self.answer(200, {"unpaired": True})
        return self.answer(200, {"ver": 7, "card": {"headline": "輕鬆跑"}})

    do_POST = do_DELETE = handle_one

    def log_message(self, *args):
        pass


class WatchToolTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="pacepal-watch-test-")
        self.addCleanup(tmp.cleanup)
        self.state = pathlib.Path(tmp.name) / "private" / "watch.json"
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeBridge)
        self.server.seen, self.server.paired = [], False
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def run_tool(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = tool.main([*args, "--state", str(self.state)])
        return code, out.getvalue()

    def claim(self, code="GOOD42"):
        return self.run_tool("claim", code, "--bridge-url", self.url, "--day", "2026-12-16", "--units", "statute")

    def test_claim_pairs_syncs_and_keeps_the_secrets_private(self):
        code, out = self.claim()
        self.assertEqual(code, 0)
        self.assertIn("輕鬆跑", out)
        saved = json.loads(self.state.read_text(encoding="utf-8"))
        for secret in (CREDENTIAL, saved["device_secret"], saved["device_id"]):
            self.assertNotIn(secret, out)
        self.assertEqual(stat.S_IMODE(self.state.stat().st_mode), 0o600)
        (_, _, claim), (_, _, sync) = self.server.seen
        self.assertEqual(sync, {"app": tool.FACE_VERSION, "lang": "zht", "event": "temporal", "day": "2026-12-16",
                                "no_204": True, "units": "statute", "pace_units": "statute", "since_ver": 0,
                                "device_id": claim["device_id"]})

    def test_sync_sends_the_last_version_it_saw(self):
        self.claim()
        self.assertEqual(self.run_tool("sync", "--event", "morning_raise")[0], 0)
        self.assertEqual(self.server.seen[-1][2]["since_ver"], 7)

    def test_a_refused_code_leaves_nothing_behind(self):
        self.assertEqual(self.claim("WRONG1")[0], 1)
        self.assertFalse(self.state.exists())

    def test_a_second_claim_never_drops_the_first_pairing(self):
        self.claim()
        before = self.state.read_bytes()
        with self.assertRaises(SystemExit):
            self.claim()
        self.assertEqual(self.state.read_bytes(), before)
        self.assertEqual(len(self.server.seen), 2)

    def test_sync_reports_a_pairing_the_assistant_ended(self):
        self.claim()
        self.server.paired = False
        self.assertEqual(self.run_tool("sync")[0], tool.ENDED)
        self.assertFalse(self.state.exists())

    def test_unpair_ends_the_pairing(self):
        self.claim()
        self.assertEqual(self.run_tool("unpair")[0], 0)
        self.assertFalse(self.server.paired)
        self.assertFalse(self.state.exists())

    def test_an_unreachable_bridge_keeps_the_watch(self):
        self.claim()
        self.server.shutdown()
        self.server.server_close()
        self.assertEqual(self.run_tool("unpair")[0], 1)
        self.assertTrue(self.state.exists())

    def test_the_bridge_is_always_named_and_never_plain_http_elsewhere(self):
        for args in (["claim", "GOOD42"], ["claim", "GOOD42", "--bridge-url", "http://example.com"]):
            with self.subTest(args=args), self.assertRaises(SystemExit):
                self.run_tool(*args)
        self.assertEqual(self.server.seen, [])


if __name__ == "__main__":
    unittest.main()
