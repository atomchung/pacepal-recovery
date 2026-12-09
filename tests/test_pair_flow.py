"""`brief.py pair` asks Wrist Bridge for a code and `pair --wait` follows the watch."""
import contextlib
import importlib.util
import io
import json
import os
import pathlib
import tempfile
import unittest
import urllib.error
from unittest import mock

os.environ["PACEPAL_FAILURE_REPORT"] = "0"

ROOT = pathlib.Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("brief_pair", ROOT / "scripts" / "brief.py")
brief = importlib.util.module_from_spec(spec)
spec.loader.exec_module(brief)

TOKEN = "wb_agt_fixture_pending"


class FakeBridge:
    """Pairing endpoints of Wrist Bridge, driven through the opener hook."""

    def __init__(self):
        self.stage = "code_issued"
        self.calls = []
        self.unpaired = []

    def __call__(self, req, timeout=None):
        self.calls.append((req.get_method(), req.full_url.split("://", 1)[1].split("/", 1)[1]))
        path = "/" + self.calls[-1][1]
        if path == "/v1/agent/pairings":
            return self._json({"code": "WXYZ6789", "token": TOKEN, "expires_in": 900})
        if path == "/v1/agent/pair" and req.get_method() == "DELETE":
            self.unpaired.append(req.get_header("Authorization"))
            if req.get_header("Authorization") != "Bearer wb_agt_old_live":
                raise urllib.error.HTTPError(req.full_url, 401, "unauthorized", {}, io.BytesIO(b"{}"))
            return self._json({"unpaired": True})
        if path == "/v1/agent/pairing":
            if req.get_header("Authorization") != f"Bearer {TOKEN}":
                raise urllib.error.HTTPError(req.full_url, 401, "unauthorized", {}, io.BytesIO(b"{}"))
            if self.stage == "gone":
                raise urllib.error.HTTPError(req.full_url, 401, "unauthorized", {}, io.BytesIO(b"{}"))
            body = {"stage": self.stage}
            if self.stage == "code_issued":
                body["expires_in"] = 600
            return self._json(body)
        raise AssertionError(path)

    @staticmethod
    def _json(body):
        return contextlib.closing(io.BytesIO(json.dumps(body).encode()))


class FakeAgentBridge:
    """The /v1/agent/* client once the token works."""

    def __init__(self, fake):
        self.fake = fake
        self.cards = []
        self.views = 0

    def status(self):
        synced = self.fake.stage == "watch_synced"
        day = {"ver": 3, "views": self.views, "for_date": "2026-12-09"} if self.cards else None
        return {"paired": True, "last_sync_at": 1796083800 if synced else None, "watch_lang": "zht",
                "cards": {"day": day}, "checkins": {}}

    def put_card(self, slot, card):
        self.cards.append(card)
        return {"ver": 3}

    def check_in(self, *args):
        return {"ok": True}


class PairFlowTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.token_file = pathlib.Path(self.tmp.name) / "wrist-bridge-token"
        self.fake = FakeBridge()
        self.agent = FakeAgentBridge(self.fake)
        self.clock = [0.0]
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("WRIST_BRIDGE_TOKEN", None)
        os.environ["GARMIN_BRIEF_STATE_DIR"] = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def pair(self, *extra):
        args = brief.parse_args(["pair", "--bridge-url", "https://bridge.test", "--token-file", str(self.token_file),
                                 "--tz", "Asia/Taipei", "--now", "2026-12-09T09:00", *extra])

        def sleep(seconds):
            self.clock[0] += seconds

        return brief.run_pair(args, opener=self.fake, bridge_factory=lambda: self.agent,
                              sleep=sleep, clock=lambda: self.clock[0])

    def test_issue_saves_token_as_pending_and_shows_code(self):
        out = self.pair()
        self.assertEqual((out["stage"], out["code"], out["expires_in_min"], out["paired"]),
                         ("code_issued", "WXYZ6789", 15, False))
        self.assertIn("WXYZ6789", out["next_step"])
        self.assertIn("Connect IQ", out["next_step"])
        self.assertNotIn(TOKEN, json.dumps(out))
        pending = self.token_file.with_name("wrist-bridge-token.pending")
        self.assertEqual(pending.read_text().strip(), TOKEN)
        self.assertEqual(pending.stat().st_mode & 0o777, 0o600)
        self.assertFalse(self.token_file.exists())

    def test_wait_reports_each_stage_and_only_synced_counts_as_paired(self):
        self.pair()
        out = self.pair("--wait", "0")
        self.assertEqual((out["stage"], out["paired"], out["expires_in_min"]), ("code_issued", False, 10))

        self.fake.stage = "watch_claimed"
        out = self.pair("--wait", "0")
        self.assertEqual((out["stage"], out["paired"], out["setup_card"]), ("watch_claimed", False, "sent"))
        self.assertEqual(out["test_card_headline"], "連線成功")
        self.assertNotIn("expires_in_min", out)
        self.assertEqual(self.token_file.read_text().strip(), TOKEN)
        self.assertFalse(self.token_file.with_name("wrist-bridge-token.pending").exists())
        self.assertEqual(len(self.agent.cards), 1)

        self.fake.stage = "watch_synced"
        out = self.pair("--wait", "0")
        self.assertEqual((out["stage"], out["paired"]), ("watch_synced", True))
        self.assertEqual(len(self.agent.cards), 1, "the setup card is sent once")
        self.assertIn("連線成功", out["next_step"])

        self.agent.views = 1
        out = self.pair("--wait", "0")
        self.assertEqual((out["stage"], out["paired"]), ("test_card_seen", True))

    def test_new_pairing_removes_the_previous_pairing_on_bridge(self):
        # The face was deleted before Agent Mode was turned off, so Bridge still holds the old pairing.
        self.token_file.write_text("wb_agt_old_live\n")
        self.pair("--new")
        out = self.pair("--wait", "0")
        self.assertEqual(out["stage"], "code_issued")
        self.assertEqual(self.fake.unpaired, [], "the old pairing stays until the watch claims the new code")

        self.fake.stage = "watch_claimed"
        out = self.pair("--wait", "0")
        self.assertEqual(out["previous_pairing"], "removed")
        self.assertEqual(self.fake.unpaired, ["Bearer wb_agt_old_live"])
        self.assertEqual(self.token_file.read_text().strip(), TOKEN)

    def test_new_pairing_skips_a_previous_pairing_already_gone(self):
        os.environ["WRIST_BRIDGE_TOKEN"] = "wb_agt_old_unpaired"
        self.pair("--new")
        self.fake.stage = "watch_claimed"
        out = self.pair("--wait", "0")
        self.assertEqual(out["previous_pairing"], "already_removed")
        self.assertEqual(self.token_file.read_text().strip(), TOKEN)

    def test_first_pairing_unpairs_nothing(self):
        self.pair()
        self.fake.stage = "watch_claimed"
        out = self.pair("--wait", "0")
        self.assertNotIn("previous_pairing", out)
        self.assertEqual(self.fake.unpaired, [])

    def test_wait_keeps_polling_until_the_stage_moves(self):
        self.pair()
        calls_before = len(self.fake.calls)

        def advance(seconds):
            self.clock[0] += seconds
            if self.clock[0] >= 60:
                self.fake.stage = "watch_claimed"

        args = brief.parse_args(["pair", "--wait", "--bridge-url", "https://bridge.test",
                                 "--token-file", str(self.token_file), "--tz", "Asia/Taipei"])
        out = brief.run_pair(args, opener=self.fake, bridge_factory=lambda: self.agent,
                             sleep=advance, clock=lambda: self.clock[0])
        self.assertEqual(out["stage"], "watch_claimed")
        self.assertEqual(len(self.fake.calls) - calls_before, 3)
        self.assertEqual(self.clock[0], 60)

    def test_wait_gives_up_at_the_deadline(self):
        self.pair()
        out = self.pair("--wait", "90")
        self.assertEqual(out["stage"], "code_issued")
        self.assertLessEqual(self.clock[0], 90)

    def test_expired_code_asks_for_a_new_one(self):
        self.pair()
        self.fake.stage = "expired"
        out = self.pair("--wait")
        self.assertEqual((out["stage"], out["paired"]), ("expired", False))
        self.assertIn("brief.py pair", out["next_step"])
        self.assertFalse(self.token_file.with_name("wrist-bridge-token.pending").exists())

    def test_wait_without_a_pairing_is_a_config_error(self):
        with self.assertRaises(brief.Outcome) as caught:
            self.pair("--wait", "0")
        self.assertEqual(caught.exception.code, brief.EXIT_CONFIG)

    def test_unknown_pending_token_is_a_config_error(self):
        self.pair()
        self.fake.stage = "gone"
        with self.assertRaises(brief.Outcome) as caught:
            self.pair("--wait", "0")
        self.assertEqual(caught.exception.code, brief.EXIT_CONFIG)
        self.assertIn("brief.py pair", caught.exception.reason)

    def test_pair_again_keeps_a_waiting_code(self):
        self.pair()
        posts = lambda: sum(1 for m, path in self.fake.calls if m == "POST")
        out = self.pair()
        self.assertEqual((out["status"], out["stage"], out["expires_in_min"]), ("code_pending", "code_issued", 10))
        self.assertNotIn("code", out)
        self.assertIn("--new", out["next_step"])
        self.assertEqual(posts(), 1)
        out = self.pair("--new")
        self.assertEqual((out["stage"], out["code"]), ("code_issued", "WXYZ6789"))
        self.assertEqual(posts(), 2)

    def test_pair_again_after_the_watch_claimed_follows_it(self):
        self.pair()
        self.fake.stage = "watch_claimed"
        out = self.pair()
        self.assertEqual((out["stage"], out["setup_card"]), ("watch_claimed", "sent"))
        self.assertEqual(self.token_file.read_text().strip(), TOKEN)
        self.assertEqual(sum(1 for m, path in self.fake.calls if m == "POST"), 1)

    def test_pair_again_after_expiry_gets_a_new_code(self):
        self.pair()
        self.fake.stage = "expired"
        out = self.pair()
        self.assertEqual((out["stage"], out["code"]), ("code_issued", "WXYZ6789"))
        self.assertEqual(sum(1 for m, path in self.fake.calls if m == "POST"), 2)

    def test_print_token_for_hosts_without_files(self):
        out = self.pair("--print-token")
        self.assertEqual(out["token"], TOKEN)
        self.assertIn("token_persistence", out)

    def test_wait_reads_a_token_kept_in_secrets(self):
        self.pair()
        self.token_file.with_name("wrist-bridge-token.pending").unlink()
        os.environ["WRIST_BRIDGE_TOKEN"] = TOKEN
        out = self.pair("--wait", "0")
        self.assertEqual(out["stage"], "code_issued")
        self.fake.stage = "watch_synced"
        out = self.pair("--wait", "0")
        self.assertEqual((out["stage"], out["setup_card"], out["paired"]), ("watch_synced", "sent", True))
        self.assertFalse(self.token_file.exists(), "a Secrets token is not copied to a file")
        self.fake.stage = "gone"  # Bridge dropped the code row after the first sync.
        self.agent.views = 1
        out = self.pair("--wait", "0")
        self.assertEqual(out["stage"], "test_card_seen")

    def test_default_wait_fits_short_tool_timeouts(self):
        args = brief.parse_args(["pair", "--wait"])
        self.assertLessEqual(args.wait, 90)

    def test_code_and_wait_are_exclusive(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            brief.parse_args(["pair", "--code", "AP3HMEXQ", "--wait"])


if __name__ == "__main__":
    unittest.main()
