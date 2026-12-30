"""`brief.py pair` asks Wrist Bridge for a code and `pair --wait` follows the watch to its first cards."""
import contextlib
import io
import json
import os
import time
import unittest
import urllib.error
from unittest import mock

import support
import bridge_client
import cli
import errors
import pairing
import protocol
import services
import state

TOKEN = "wb_agt_fixture_pending"
URL = "https://bridge.test"
NOW = "2026-12-09T09:00"


class PairingEndpoints:
    """Pairing endpoints of Wrist Bridge, driven through the opener hook."""

    def __init__(self):
        self.stage = "code_issued"
        self.replaced = None  # the kind Bridge reports this pairing replaced, once the watch claimed
        self.calls = []
        self.unpaired = []
        self.issued = []
        self.code = "123456"

    def __call__(self, req, timeout=None):
        self.calls.append((req.get_method(), req.full_url.split("://", 1)[1].split("/", 1)[1]))
        path = "/" + self.calls[-1][1]
        if path == "/v1/agent/pairings":
            self.code_format = dict((k.lower(), v) for k, v in req.header_items()).get("x-pacepal-pairing")
            self.issued.append(json.loads(req.data or b"{}"))
            return self._json({"code": self.code, "token": TOKEN, "expires_in": 1800})
        if path == "/v1/agent/pair" and req.get_method() == "DELETE":
            self.unpaired.append(req.get_header("Authorization"))
            if req.get_header("Authorization") != "Bearer wb_agt_old_live":
                raise urllib.error.HTTPError(req.full_url, 401, "unauthorized", {}, io.BytesIO(b"{}"))
            return self._json({"unpaired": True})
        if path == "/v1/agent/pairing" and req.get_method() == "DELETE":
            self.unpaired.append(req.get_header("Authorization"))
            return self._json({"withdrawn": True})
        if path == "/v1/agent/pairing":
            if req.get_header("Authorization") != f"Bearer {TOKEN}" or self.stage == "gone":
                raise urllib.error.HTTPError(req.full_url, 401, "unauthorized", {}, io.BytesIO(b"{}"))
            body = {"stage": self.stage}
            if self.stage == "code_issued":
                body["expires_in"] = 600
            elif self.replaced:
                body["replaced_assistant"] = self.replaced
            return self._json(body)
        raise AssertionError(path)

    @staticmethod
    def _json(body):
        return contextlib.closing(io.BytesIO(json.dumps(body).encode()))


class AgentBridge(support.FakeBridge):
    """The /v1/agent/* client once the token works; the watch syncs when the pairing says so."""

    def __init__(self, endpoints):
        super().__init__(lang="zht", last_sync_at=None)
        self.endpoints = endpoints
        self.views = 0
        self.synced_at = 1796083800
        self.clock = support.epoch(NOW)

    def status(self):
        out = super().status()
        out["last_sync_at"] = self.synced_at if self.endpoints.stage == "watch_synced" else None
        for slot, card in out["cards"].items():
            if card is not None:
                out["cards"][slot] = dict(card, views=self.views)
        return out


def nights(day="2026-12-09"):
    """A week of usual sleep ending last night, on synthetic dates in December."""
    rows = [support.night(f"2026-12-{d:02d}", 420) for d in range(2, 9)]
    return rows + [support.night(day, 400, start="2026-12-09T00:10:00", end="2026-12-09T06:50:00")]


HRV = {"hrvSummary": dict(support.READY_HRV["hrvSummary"], calendarDate="2026-12-09",
                          createTimeStamp="2026-12-09T00:30:00.0")}


def usual_waker():
    """An account whose nights carry their end times, so `setup` takes a usual wake time from Garmin."""
    rows = [support.night(f"2026-12-{d:02d}", 420, start=f"2026-12-{d:02d}T00:00:00", end=f"2026-12-{d:02d}T07:00:00")
            for d in range(2, 9)]
    return support.FakeGarmin(hrv=HRV, nights=rows + nights()[-1:])


class PairFlowTest(support.CliCase):
    def setUp(self):
        super().setUp()
        self.token_file = self.root / "wrist-bridge-token"
        self.pending = self.token_file.with_name("wrist-bridge-token.pending")
        self.endpoints = PairingEndpoints()
        self.agent = AgentBridge(self.endpoints)
        self.garmin = support.FakeGarmin(hrv=HRV, nights=nights())
        self.clock = [0.0]
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        host = mock.patch.object(state, "DEFAULT_AGENT_HOST_FILE", self.root / "agent-host")
        host.start()
        self.addCleanup(host.stop)

    def pair(self, *extra, sleep=None, tz=True):
        """`pair` through the same functions the CLI dispatches to, with a fake clock for --wait."""
        args = cli.parse_args(["pair", "--bridge-url", URL, "--token-file", str(self.token_file),
                               *(("--tz", support.TZ) if tz else ()), "--now", NOW, *extra])

        def tick(seconds):
            self.clock[0] += seconds

        conn = pairing.connection(args.bridge_url, args.token_file, self.endpoints)
        if args.wait is None:
            return pairing.issue(conn, host=args.host, source=args.source, new=args.new,
                                 print_token=args.print_token, lang=args.lang,
                                 bridge_factory=self.agent, now=args.now)
        return pairing.wait(conn, args.wait, tz_name=args.tz, plan=args.plan, lang=args.lang,
                            key_file=args.key_file, now=args.now, garmin_factory=self.garmin,
                            bridge_factory=self.agent, sleep=sleep or tick, clock=lambda: self.clock[0])

    def see_test_card(self, tz=True):
        """Pair until the watch has shown the SETUP OK card; returns that `pair --wait` result."""
        self.pair()
        self.endpoints.stage = "watch_synced"
        self.pair("--wait", "0", tz=tz)
        self.agent.views = 1
        out = self.pair("--wait", "0", tz=tz)
        self.assertEqual(out["stage"], "test_card_seen")
        return out

    def setup(self):
        """`setup --channel watch` through the real command line, on this test's pairing files."""
        return self.ok("setup", "--channel", "watch", "--trigger", "cron", "--tz", support.TZ, "--wake", "07:00",
                       "--bridge-url", URL, "--token-file", str(self.token_file), "--now", NOW,
                       garmin=self.garmin, bridge=self.agent)

    def publish_morning(self, task):
        code, res = self.submit(task, {"detail": "Keep today easy.", "recovery_score": 60, "sub": "Easy 30min"},
                                now=NOW, garmin=self.garmin, bridge=self.agent)
        self.assertEqual((code, res["actions_taken"][0]["result"]), (0, "published"), res)

    def cli(self, *extra):
        """The real command line, for exit codes and printed JSON (never with a --wait that sleeps)."""
        return self.call("pair", "--bridge-url", URL, "--token-file", str(self.token_file), "--now", NOW, *extra,
                         bridge=self.agent, opener=self.endpoints)

    def assert_next(self, out, command, run, options=None):
        """The next step; one that waits for the user also carries the ids of its reply options."""
        step = out["next"]
        keys = {"say", "command", "run", "guide"} | ({"reply_options"} if options else set())
        self.assertEqual(set(step), keys)
        self.assertEqual((step["command"], step["run"], step["guide"]), (command, run, protocol.SETUP_GUIDE))
        if options:
            self.assertEqual([o["id"] for o in step["reply_options"]], options)
        return step["say"]

    def test_issue_tells_bridge_where_setup_started(self):
        self.pair("--source", "site")
        self.pair("--new")
        self.assertEqual(self.endpoints.issued, [{"source": "site"}, {}])

    def test_new_pairing_keeps_branded_host_through_claim(self):
        os.environ.pop("WRIST_BRIDGE_URL", None)
        with mock.patch.object(bridge_client, "DEFAULT_BRIDGE_URL", URL):
            self.assertEqual(bridge_client.bridge_url(None, str(self.token_file)), URL)
            self.pair()
            self.assertEqual(bridge_client.bridge_url(None, str(self.token_file)), URL)
            self.pending.rename(str(self.token_file))
            self.assertEqual(bridge_client.make_bridge(token_file=str(self.token_file)).base_url, URL)

    def test_preexisting_pending_and_paired_jobs_keep_their_approved_host(self):
        os.environ.pop("WRIST_BRIDGE_URL", None)
        with mock.patch.object(bridge_client, "LEGACY_BRIDGE_URL", URL):
            self.pending.write_text(TOKEN)
            self.assertEqual(pairing.connection(None, str(self.token_file))["url"], URL)
            self.pending.rename(str(self.token_file))
            self.assertEqual(bridge_client.bridge_url(None, str(self.token_file)), URL)
            os.environ["WRIST_BRIDGE_URL"] = "https://env.test"
            self.assertEqual(bridge_client.bridge_url(None, str(self.token_file)), "https://env.test")
            self.assertEqual(bridge_client.bridge_url("https://override.test", str(self.token_file)),
                             "https://override.test")

    def test_issue_saves_token_as_pending_and_shows_code(self):
        code, out = self.cli()
        self.assertEqual(code, 0)
        self.assertEqual((out["stage"], out["code"], out["expires_in_min"], out["paired"]),
                         ("code_issued", "123456", 30, False))
        # The user reads the code only once the reply is sent, so the watch is followed after they entered it.
        say = self.assert_next(out, pairing.WAIT_COMMAND, "after_user_confirms", ["entered", "stuck"])
        self.assertEqual(out["next"]["reply_options"][0]["command"], pairing.WAIT_COMMAND)
        self.assertIn("123456", say)
        self.assertIn("Connect IQ", say)
        self.assertIn("one assistant at a time", say)
        self.assertNotIn(TOKEN, json.dumps(out))
        self.assertEqual(self.pending.read_text().strip(), TOKEN)
        self.assertEqual(self.pending.stat().st_mode & 0o777, 0o600)
        self.assertFalse(self.token_file.exists())

    def test_legacy_switch_replaces_pending_code_and_omits_numeric_header(self):
        self.assertEqual(self.cli()[0], 0)
        self.assertEqual(self.endpoints.code_format, "digits")
        self.endpoints.code = "abcd2345"
        code, out = self.cli("--legacy")
        self.assertEqual(code, 0)
        self.assertIsNone(self.endpoints.code_format)
        self.assertEqual(out["code"], self.endpoints.code)
        self.assertNotIn("6 digits", out["next"]["say"])

    def test_beta_reuses_unclaimed_eight_until_explicit_reissue(self):
        self.endpoints.code = "abcd2345"
        self.assertEqual(self.cli()[0], 0)
        self.endpoints.code = "012345"
        self.assertEqual(self.cli("--beta")[1]["code"], "abcd2345")
        self.assertEqual(self.endpoints.unpaired, [])
        code, out = self.cli("--beta", "--new")
        self.assertEqual((code, out["code"]), (0, "012345"))
        self.assertEqual(self.endpoints.code_format, "beta-1.2.2")
        self.assertEqual(self.endpoints.unpaired, [f"Bearer {TOKEN}"])
        self.assertEqual(self.cli("--beta")[1]["code"], "012345")
        self.assertEqual(len(self.endpoints.issued), 2)

    def test_beta_excludes_legacy_and_wait(self):
        for option in ("--legacy", "--wait"):
            self.assertNotEqual(self.cli("--beta", option)[0], 0)
        self.assertEqual(self.endpoints.issued, [])

    def test_beta_reuses_old_bridge_fallback_and_respects_claim(self):
        self.endpoints.code = "abcd2345"
        for _ in range(2):
            self.assertEqual(self.cli("--beta")[1]["code"], "abcd2345")
        self.endpoints.stage = "watch_claimed"
        self.assertEqual(self.cli("--beta")[1]["stage"], "watch_claimed")
        self.assertEqual(len(self.endpoints.issued), 1)
        self.assertEqual(self.endpoints.unpaired, [])

    def test_older_bridge_can_ignore_the_new_header(self):
        self.endpoints.code = "abcd2345"
        code, out = self.cli()
        self.assertEqual(code, 0)
        self.assertEqual(out["code"], self.endpoints.code)

    def test_a_zero_prefixed_code_reaches_the_user_as_bridge_sent_it(self):
        self.endpoints.code = "001234"
        code, out = self.cli()
        self.assertEqual(code, 0)
        self.assertEqual((out["stage"], out["code"]), ("code_issued", "001234"))
        self.assertIn("001234", out["next"]["say"])
        self.assertNotIn("123456", json.dumps(out))
        self.assertEqual(self.pending.read_text().strip(), TOKEN)

    def test_a_code_outside_the_alphabet_is_refused_in_either_case(self):
        for bad in ("12345a", "12345O", "12345", "1234567"):
            with self.subTest(code=bad):
                self.endpoints.code = bad
                code, out = self.cli()
                self.assertNotEqual(code, 0)
                self.assertNotIn(bad, json.dumps(out))
                self.assertFalse(self.pending.exists())

    def test_synced_phone_label_tracks_watch_language_independently_of_the_card(self):
        self.pair()
        self.endpoints.stage = "watch_synced"
        for language, label in (("zht", "連線成功"), ("zhs", "连接成功"), ("ja", "接続済み"),
                                ("fr", "Connecté"), ("en", "Connected")):
            with self.subTest(language=language):
                self.agent.watch_lang = language
                out = self.pair("--wait", "0", "--lang", "en")
                self.assertIn("now read " + label + ",", out["next"]["say"])
                self.assertIn("SETUP OK", out["next"]["say"])

    def test_wait_reports_each_stage_and_only_synced_counts_as_paired(self):
        self.pair()
        out = self.pair("--wait", "0")
        self.assertEqual((out["stage"], out["paired"], out["expires_in_min"]), ("code_issued", False, 10))
        self.assert_next(out, pairing.WAIT_COMMAND, "now")

        self.endpoints.stage = "watch_claimed"
        out = self.pair("--wait", "0")
        self.assertEqual((out["stage"], out["paired"], out["setup_card"]), ("watch_claimed", False, "sent"))
        self.assertEqual(out["test_card_headline"], "連線成功")
        self.assertNotIn("expires_in_min", out)
        self.assertEqual(self.token_file.read_text().strip(), TOKEN)
        self.assertFalse(self.pending.exists())
        self.assertEqual(len(self.agent.put_calls), 1)

        self.endpoints.stage = "watch_synced"
        out = self.pair("--wait", "0")
        self.assertEqual((out["stage"], out["paired"]), ("watch_synced", True))
        self.assertEqual(len(self.agent.put_calls), 1, "the setup card is sent once")
        self.assertIn("連線成功", self.assert_next(out, pairing.WAIT_COMMAND, "after_user_confirms",
                                                    ["seen", "not_yet"]))
        self.assertNotIn("first_cards", out)

        self.agent.views = 1
        out = self.pair("--wait", "0")
        self.assertEqual((out["stage"], out["paired"]), ("test_card_seen", True))
        self.assertIn("first_cards", out)

    def test_a_user_who_already_sees_the_card_is_not_sent_to_wait_again(self):
        self.pair()
        self.endpoints.stage = "watch_claimed"
        out = self.pair("--wait", "0")
        say = out["next"]["say"]
        self.assertIn("if the user already sees it, run `pair --wait` again at once", say)
        self.assertIn("If that still says watch_claimed, the watch has not synced", say)  # really offline
        retry = say.split("If that still says watch_claimed", 1)[1]
        self.assertIn("minutes", retry)
        self.assertIn("找「連線成功」", out["reply"])
        self.assertNotIn("settings", say.lower())
        # Claim and first sync in one connection: the next check moves on at once.
        self.endpoints.stage, self.agent.views = "watch_synced", 1
        self.assertEqual(self.pair("--wait", "0")["stage"], "test_card_seen")

    def test_claimed_watch_gets_a_reply_instead_of_a_silent_wait(self):
        self.pair()
        self.endpoints.stage = "watch_claimed"
        out = self.pair("--wait", "0")
        say = self.assert_next(out, pairing.WAIT_COMMAND, "after_user_confirms", ["seen", "not_yet"])
        # Either tap leads to the assistant's own check, never to taking the user's word for it.
        self.assertEqual({o["command"] for o in out["next"]["reply_options"]}, {pairing.WAIT_COMMAND})
        self.assertIn("長按 PacePal 錶面中央", out["reply"])
        self.assertIn("連線成功", out["reply"])
        self.assertIn("only the complete reply once", say)

    def test_setup_card_bridge_wrote_at_the_claim_is_used_not_sent_again(self):
        self.pair()
        # A newer watch sends its date with the claim, Bridge stores the card and the watch syncs at once.
        self.agent.put_card("day", pairing.build_check_test_card("2026-12-09", lang="zht"))
        self.agent.put_calls.clear()
        self.agent.synced_at = support.epoch(NOW) + 60
        self.endpoints.stage = "watch_synced"
        out = self.pair("--wait", "0")
        self.assertEqual((out["stage"], out["setup_card"], out["setup_card_on_watch"]),
                         ("watch_synced", "bridge", True))
        self.assertEqual(self.agent.put_calls, [])
        self.assertIn("already on the watch", out["next"]["say"])

        self.agent.views = 1
        out = self.pair("--wait", "0")
        self.assertEqual(out["stage"], "test_card_seen")
        self.assertIn("first_cards", out)

    def test_overdue_failed_card_does_not_send_the_user_to_find_an_unsent_card(self):
        self.pair()
        self.endpoints.stage = "watch_claimed"
        self.agent.paired_at = support.epoch(NOW) - 13 * 60
        self.agent.put_answers = [{}]
        out = self.pair("--wait", "0")
        self.assertEqual(out["setup_card"], "failed")
        self.assertEqual(out["next"]["run"], "now")
        self.assertNotIn("reply", out)
        self.assertIn("Garmin Connect app", out["next"]["say"])
        self.assertNotIn("hold the center", out["next"]["say"])

    def test_claim_reply_preserves_title_wait_and_fallback_in_every_language(self):
        self.pair()
        self.endpoints.stage = "watch_claimed"
        self.agent.paired_at = support.epoch(NOW) - 3 * 60
        for lang, word in (("en", "hold the center"), ("zht", "長按"), ("zhs", "长按"),
                           ("fr", "appuyez longuement"), ("ja", "長押し")):
            with self.subTest(lang=lang):
                out = self.pair("--wait", "0", "--lang", lang)
                for item in (word, out["test_card_headline"], "7", "Garmin Connect"):
                    self.assertIn(item, out["reply"])

    def test_wait_says_how_long_each_watch_step_takes(self):
        self.pair()
        out = self.pair("--wait", "0")
        self.assertEqual(out["wait_min"], 5)
        self.assertIn("within about 5 minutes", out["next"]["say"])

        # Bridge's claim time, not this copy's files, sets the countdown to the first sync.
        self.endpoints.stage = "watch_claimed"
        self.agent.paired_at = support.epoch(NOW) - 3 * 60
        out = self.pair("--wait", "0")
        self.assertEqual(out["wait_min"], 7)
        self.assertIn("約 7 分鐘", out["reply"])
        for text in ("7", "連線成功", "Garmin Connect"):
            self.assertIn(text, out["reply"])
        self.assertIn("長按 PacePal 錶面中央找", out["reply"])
        self.assertIn("如果沒看到，請開啟藍牙", out["reply"])
        self.assertNotIn("Updating", out["next"]["say"])
        self.assertNotIn("Garmin Connect app", out["next"]["say"])

        # Twelve minutes after the claim without a sync, waiting longer will not help.
        self.agent.paired_at = support.epoch(NOW) - 13 * 60
        out = self.pair("--wait", "0")
        self.assertEqual(out["stage"], "watch_claimed")
        self.assertIn("13 minutes", out["next"]["say"])
        self.assertNotIn("reply", out)
        say = out["next"]["say"]
        self.assertLess(say.index("Garmin Connect app"), say.index("wait about 5 minutes"))
        self.assertIn("look for 連線成功", say)
        self.assertIn("Garmin Connect app", out["next"]["say"])

        # The SETUP OK card was written after the last sync: holding the face fetches it.
        self.endpoints.stage = "watch_synced"
        out = self.pair("--wait", "0")
        self.assertEqual((out["setup_card_on_watch"], out["wait_min"]), (False, 5))
        self.assertIn("within about 5 minutes", out["next"]["say"])

        # A sync after the card was written carried it to the watch.
        self.agent.synced_at = support.epoch(NOW) + 60
        out = self.pair("--wait", "0")
        self.assertEqual((out["setup_card_on_watch"], out["wait_min"]), (True, 0))
        self.assertIn("already on the watch", out["next"]["say"])

    def test_unsent_setup_card_is_not_promised_to_the_watch(self):
        self.pair()
        self.endpoints.stage = "watch_synced"
        self.agent.put_answers = [{}]  # Bridge answers without a version: the card was not stored.
        out = self.pair("--wait", "0")
        self.assertEqual(out["setup_card"], "failed")
        self.assertNotIn("wait_min", out)
        self.assertIn("was not sent", out["next"]["say"])
        self.assertNotIn("hold the center", out["next"]["say"])
        self.assertEqual((out["next"]["command"], out["next"]["run"]), (pairing.WAIT_COMMAND, "now"))
        self.assertNotIn("reply_options", out["next"])

    def test_seen_test_card_prepares_todays_first_cards(self):
        # 09:00: workouts that ended 30 minutes and 3.5 hours ago both go to the coach, oldest first.
        self.garmin._acts = [support.workout(901, "05:00", "walking", day="2026-12-09"),
                             support.workout(902, "08:00", "running", day="2026-12-09")]
        self.pair()
        self.endpoints.stage = "watch_synced"
        self.pair("--wait", "0")
        self.agent.views = 1
        out = self.pair("--wait", "0")
        self.assertEqual(out["stage"], "test_card_seen")
        say = self.assert_next(out, None, None)
        self.assertIn("first_cards", say)

        first = out["first_cards"]
        protocol.check(first, "run_result")
        self.assertEqual((first["kind"], first["command"], first["status"]), ("run_result", "pair --wait", "needs_agent"))
        kinds = [t["kind"] for t in first["tasks"]]
        self.assertEqual(kinds, ["activity_card", "morning_card"])
        activity = self.task(first, "activity_card")
        self.assertEqual((activity["evidence"]["activity"]["id"], activity["evidence"]["remaining_activities"]), (901, 1))
        self.assertEqual(activity["evidence"]["activity"]["ended_minutes_ago"], 210)
        self.assertEqual([c for _, c in self.agent.put_calls if c.get("record_only")], [])
        self.assertEqual(activity["submit"]["command"], protocol.submit_command(activity["task_id"]))

        # The stored task needs no flags: submit works from its snapshot, then the next workout follows.
        code, res = self.submit(activity, {"decision": "record_only"}, now="2026-12-09T09:05", bridge=self.agent)
        self.assertEqual((code, res["actions_taken"][0]["result"]), (0, "recorded"))
        nxt = self.task(res, "activity_card")
        self.assertEqual(nxt["evidence"]["activity"]["id"], 902)
        code, res = self.submit(nxt, {"detail": "Easy cool-down done."}, now="2026-12-09T09:06", bridge=self.agent)
        self.assertEqual(code, 0, res)
        self.assertEqual(res["actions_taken"][0]["result"], "published")
        support.assert_card_valid(self, "day", self.sent("day", self.agent))

    def test_first_cards_go_with_the_code_and_the_card_placed_at_the_claim_is_tracked(self):
        conn = pairing.connection(URL, str(self.token_file), self.endpoints)
        out = pairing.issue(conn, tz_name=support.TZ, now=NOW, garmin_factory=self.garmin,
                            bridge_factory=self.agent)
        say = out["next"]["say"]
        self.assertIn("keep the code to themselves", say)
        self.assertIn("before showing the code", say)
        self.assertIn("queued until the watch syncs", say)
        self.assertIn("any caveats before the pairing steps", say)
        self.assertIn("Never claim it reached the face at code issue", say)
        self.assertIn("Move any status note above the steps", say)
        self.assertIn("End with the code", say)
        self.assertIn("once they tap Save", say)
        self.assertNotIn("While the user enters the code", say)
        self.assertIn("first_reading", say)
        self.assertNotIn("resting heart rate", say)
        first = out["first_cards"]
        protocol.check(first, "run_result")
        self.assertEqual((first["command"], first["status"]), ("pair", "needs_agent"))
        task = self.task(first, "morning_card")
        self.assertTrue(state.load_task(task["task_id"])["options"]["pairing"])
        self.publish_morning(task)
        headline = self.sent("morning", self.agent)["headline"]

        # Bridge moved the card to the new pairing at the claim and the watch fetched it in that sync.
        self.agent.put_calls.clear()
        self.agent.synced_at = support.epoch(NOW) + 600
        self.endpoints.stage = "watch_synced"
        out = self.pair("--wait", "0")
        self.assertEqual((out["setup_card"], out["setup_card_on_watch"]), ("first_card", True))
        self.assertEqual(self.agent.put_calls, [], "no SETUP OK card after a real one")
        self.assertEqual(out["test_card_headline"], headline)
        self.assertIn("already on the watch", out["next"]["say"])

        self.agent.views = 1
        out = self.pair("--wait", "0")
        self.assertEqual(out["stage"], "test_card_seen")
        self.assertEqual(out["first_cards"]["tasks"], [])

    def test_the_code_comes_back_when_the_first_cards_fail(self):
        def broken():
            raise RuntimeError("unexpected Garmin data")
        conn = pairing.connection(URL, str(self.token_file), self.endpoints)
        out = pairing.issue(conn, tz_name=support.TZ, now=NOW, garmin_factory=broken, bridge_factory=self.agent)
        self.assertEqual((out["status"], out["code"]), ("code_issued", "123456"))
        self.assertNotIn("first_cards", out)
        self.assertIn("could not go with this code (RuntimeError)", out["next"]["say"])

    def test_cards_for_the_pairing_in_progress_use_its_pending_token(self):
        self.pair()
        self.assertEqual(bridge_client.make_bridge(URL, str(self.token_file), pairing=True).token, TOKEN)
        state.write_private_text(self.token_file, "wb_agt_old_live")  # the pairing it replaces
        self.assertEqual(bridge_client.make_bridge(URL, str(self.token_file)).token, "wb_agt_old_live")
        self.assertEqual(bridge_client.make_bridge(URL, str(self.token_file), pairing=True).token, TOKEN)

    def test_first_cards_wait_for_a_timezone(self):
        self.pair()
        self.endpoints.stage = "watch_synced"
        self.pair("--wait", "0")
        self.agent.views = 1
        conn = pairing.connection(URL, str(self.token_file), self.endpoints)
        out = pairing.wait(conn, 0, now=NOW, garmin_factory=self.garmin, bridge_factory=self.agent)
        self.assertEqual((out["stage"], out["first_cards"]["status"]), ("test_card_seen", "skipped"))
        self.assertIn("--tz", out["first_cards"]["reason"])

    def test_setup_sends_the_first_cards_a_pairing_without_timezone_skipped(self):
        out = self.see_test_card(tz=False)
        self.assertEqual(out["first_cards"]["status"], "skipped")
        res = self.setup()
        self.assertTrue(res["required_triggers"])
        first = res["first_cards"]
        protocol.check(first, "run_result")
        self.assertEqual((first["command"], first["status"]), ("setup", "needs_agent"))
        self.assertEqual([t["kind"] for t in first["tasks"]], ["morning_card"])
        self.assertIn("first_cards", self.assert_next(res, None, None))
        # The task carries the setup's choices, so submit runs its follow-ups as the host jobs would.
        task = first["tasks"][0]
        options = state.load_task(task["task_id"])["options"]
        self.assertEqual((options["tz"], options["wake"], options["services"]),
                         (support.TZ, "07:00", list(services.WATCH_DEFAULT_SERVICES)))
        self.publish_morning(task)

        again = self.setup()
        self.assertEqual((again["first_cards"]["status"], again["first_cards"]["tasks"]), ("done", []))
        self.assertNotIn("next", again)

    def test_wait_without_tz_uses_the_saved_setup_timezone(self):
        self.assertNotIn("first_cards", self.setup())
        out = self.see_test_card(tz=False)
        task = self.task(out["first_cards"], "morning_card")
        self.assertEqual(state.load_task(task["task_id"])["options"]["tz"], support.TZ)

    def test_setup_sends_no_cards_before_the_watch_shows_the_test_card(self):
        self.assertNotIn("first_cards", self.setup())
        self.pair()
        self.assertNotIn("first_cards", self.setup())
        self.endpoints.stage = "watch_synced"
        self.pair("--wait", "0", tz=False)
        self.assertNotIn("first_cards", self.setup())
        self.assertEqual([slot for slot, _ in self.agent.put_calls], ["day"], "only the SETUP OK card")

    def test_setup_after_handled_first_cards_adds_no_task(self):
        out = self.see_test_card()
        self.publish_morning(self.task(out["first_cards"], "morning_card"))
        mornings = sum(1 for slot, _ in self.agent.put_calls if slot == "morning")
        res = self.setup()
        self.assertEqual((res["first_cards"]["status"], res["first_cards"]["tasks"]), ("done", []))
        self.assertEqual(sum(1 for slot, _ in self.agent.put_calls if slot == "morning"), mornings)

    def test_setup_after_a_scheduled_run_leaves_cards_to_the_jobs(self):
        self.see_test_card(tz=False)
        state.mark_onboarding(auto_run_at=support.epoch(NOW))
        self.assertNotIn("first_cards", self.setup())

    def test_bridge_error_during_first_cards_keeps_the_setup(self):
        self.see_test_card(tz=False)

        def down():
            raise errors.BriefError(errors.TRANSIENT, "Wrist Bridge is down")

        self.agent.status = down
        res = self.setup()
        self.assertEqual((res["first_cards"]["status"], res["first_cards"]["error"]["kind"]), ("error", "transient"))
        self.assertTrue(res["required_triggers"])
        self.assertNotIn("next", res)
        self.assertEqual(services.saved_setup()["timezone"], support.TZ)

    # --- the wake time taken from Garmin ---

    def setup_inferred(self):
        """`setup --channel watch` without --wake, so the jobs use Garmin's usual wake time."""
        res = self.ok("setup", "--channel", "watch", "--trigger", "cron", "--tz", support.TZ, "--bridge-url", URL,
                      "--token-file", str(self.token_file), "--now", NOW, garmin=self.garmin, bridge=self.agent)
        self.assertEqual(res["config"]["schedule"]["wake_source"], "garmin_median_14d")
        return res

    def test_the_wake_question_waits_for_the_first_card_while_the_user_enters_the_code(self):
        self.garmin = usual_waker()
        self.pair()
        res = self.setup_inferred()
        wake = res["config"]["schedule"]["wake"]
        self.assertIn("say in one line that they use this time", res["next"]["say"])
        self.assertIn("`pair --wait` brings the question about it once the watch shows its first card", res["next"]["say"])
        self.assertNotIn("Do not ask yet", res["next"]["say"])
        say = self.see_test_card()["next"]["say"]
        self.assertIn(f"{wake} is when the user usually woke", say)
        self.assertIn("In this reply, ask whether it is right", say)
        self.assertNotIn("usually woke", self.pair("--wait", "0")["next"]["say"])  # asked once

    def test_the_wake_question_also_waits_between_the_claim_and_the_first_card(self):
        self.garmin = usual_waker()
        self.pair()
        self.endpoints.stage = "watch_synced"
        self.pair("--wait", "0")
        say = self.setup_inferred()["next"]["say"]
        self.assertIn("`pair --wait` brings the question about it once the watch shows its first card", say)
        self.assertNotIn("Do not ask yet", say)

    def test_after_the_first_card_the_wake_question_comes_with_the_jobs(self):
        self.garmin = usual_waker()
        self.see_test_card()
        self.assertIn("ask in the same reply whether it is right", self.setup_inferred()["next"]["say"])
        self.assertNotIn("usually woke", self.pair("--wait", "0")["next"]["say"])

    def test_a_wake_time_the_user_gave_is_not_asked_about(self):
        self.pair()
        self.assertNotIn("usually woke", (self.setup().get("next") or {}).get("say", ""))
        self.assertNotIn("usually woke", self.see_test_card()["next"]["say"])

    def test_pairing_done_names_the_assistant_it_replaced(self):
        os.environ["PACEPAL_AGENT_HOST"] = "muse"
        self.endpoints.replaced = "grok"
        say = self.see_test_card()["next"]["say"]
        self.assertIn("Pairing is done", say)
        self.assertIn("paired with Grok Bot before: Grok Bot no longer sends it cards", say)

    def test_pairing_done_says_when_it_replaced_the_same_kind(self):
        os.environ["PACEPAL_AGENT_HOST"] = "muse"
        self.endpoints.replaced = "muse"
        self.assertIn("also with Meta Muse", self.see_test_card()["next"]["say"])

    def test_pairing_done_names_the_replaced_assistant_once(self):
        os.environ["PACEPAL_AGENT_HOST"] = "muse"
        self.endpoints.replaced = "grok"
        self.assertIn("Grok Bot", self.see_test_card()["next"]["say"])
        self.assertNotIn("Grok Bot", self.pair("--wait", "0")["next"]["say"])

    def test_a_host_keeping_the_token_in_secrets_names_the_replaced_assistant(self):
        os.environ.update(PACEPAL_AGENT_HOST="muse", WRIST_BRIDGE_TOKEN=TOKEN)
        self.endpoints.replaced = "grok"
        self.endpoints.stage = "watch_synced"
        self.pair("--wait", "0")
        self.agent.views = 1
        out = self.pair("--wait", "0")
        self.assertEqual(out["stage"], "test_card_seen")
        self.assertIn("paired with Grok Bot before", out["next"]["say"])

    def test_pairing_again_on_the_same_machine_names_no_one(self):
        os.environ["PACEPAL_AGENT_HOST"] = "muse"
        self.token_file.write_text("wb_agt_old_live\n")
        self.endpoints.replaced = "muse"
        self.pair("--new")
        say = self.see_test_card()["next"]["say"]
        self.assertNotIn("earlier pairing", say)

    def test_pairing_done_without_a_previous_assistant_names_none(self):
        say = self.see_test_card()["next"]["say"]
        self.assertNotIn("paired with", say)
        self.assertNotIn("earlier pairing", say)

    def test_new_pairing_removes_the_previous_pairing_on_bridge(self):
        # The face was deleted before Agent Mode was turned off, so Bridge still holds the old pairing.
        self.token_file.write_text("wb_agt_old_live\n")
        self.pair("--new")
        out = self.pair("--wait", "0")
        self.assertEqual(out["stage"], "code_issued")
        self.assertEqual(self.endpoints.unpaired, [], "the old pairing stays until the watch claims the new code")

        self.endpoints.stage = "watch_claimed"
        out = self.pair("--wait", "0")
        self.assertEqual(out["previous_pairing"], "removed")
        self.assertEqual(self.endpoints.unpaired, ["Bearer wb_agt_old_live"])
        self.assertEqual(self.token_file.read_text().strip(), TOKEN)

    def test_new_code_withdraws_the_code_no_watch_took(self):
        # Bridge then drops the cards it held for that code.
        self.pair()
        self.pair("--new")
        self.assertEqual(self.endpoints.unpaired, [f"Bearer {TOKEN}"])

    def test_replacement_preserves_pending_state_when_bridge_is_unreachable(self):
        self.issue_with(support.TZ)
        record = state.pending_code_file(str(self.token_file))
        before = self.pending.read_bytes(), record.read_bytes()
        for flag in ("--new", "--legacy"):
            for target, method in ((pairing, "pairing_progress"), (pairing.BridgeClient, "withdraw_code")):
                with self.subTest(flag=flag, method=method):
                    with mock.patch.object(target, method, side_effect=errors.BriefError(errors.TRANSIENT, "timeout")):
                        code, out = self.cli(flag)
                    self.assertEqual(code, errors.exit_code(errors.TRANSIENT))
                    self.assertTrue(out["error"]["retryable"])
                    self.assertEqual(len(self.endpoints.issued), 1)
                    self.assertEqual((self.pending.read_bytes(), record.read_bytes()), before)

    def test_replacement_on_expiry_or_missing_token_skips_withdrawal(self):
        self.pair()
        for stage in ("expired", "gone"):
            self.endpoints.stage = stage
            self.assertEqual(self.pair("--new")["stage"], "code_issued")
        self.assertEqual(self.endpoints.unpaired, [])
        self.assertEqual(len(self.endpoints.issued), 3)

    def test_claim_during_withdrawal_keeps_the_live_watch(self):
        self.pair()
        def claimed():
            self.endpoints.stage = "watch_claimed"
            return False
        with mock.patch.object(pairing.BridgeClient, "withdraw_code", side_effect=claimed):
            self.assertEqual(self.pair("--new")["stage"], "watch_claimed")
        self.assertEqual(self.endpoints.unpaired, [])
        self.assertEqual(len(self.endpoints.issued), 1)
        self.assertEqual(self.token_file.read_text().strip(), TOKEN)

    def test_claim_during_auth_lookup_is_rechecked(self):
        self.pair()
        def claimed():
            self.endpoints.stage = "watch_claimed"
            raise errors.BriefError(errors.AUTH, "token in transition")
        with mock.patch.object(pairing.BridgeClient, "withdraw_code", side_effect=claimed):
            self.assertEqual(self.pair("--new")["stage"], "watch_claimed")
        self.assertEqual(len(self.endpoints.issued), 1)
        self.assertEqual(self.token_file.read_text().strip(), TOKEN)

    def test_lost_withdrawal_response_allows_retry(self):
        self.pair()
        def lost():
            self.endpoints.stage = "gone"
            raise errors.BriefError(errors.TRANSIENT, "timeout")
        with mock.patch.object(pairing.BridgeClient, "withdraw_code", side_effect=lost):
            self.assertNotEqual(self.cli("--new")[0], 0)
        self.assertTrue(self.pending.exists())
        self.assertEqual(self.pair("--new")["stage"], "code_issued")
        self.assertEqual(len(self.endpoints.issued), 2)

    def test_new_code_leaves_a_claimed_code_alone(self):
        self.pair()
        self.endpoints.stage = "watch_claimed"
        self.assertEqual(self.pair("--new")["stage"], "watch_claimed")
        self.assertEqual(self.endpoints.unpaired, [])
        self.assertEqual(len(self.endpoints.issued), 1)
        self.assertEqual(self.token_file.read_text().strip(), TOKEN)

    def test_new_code_preserves_synced_token(self):
        self.pair()
        self.endpoints.stage = "watch_synced"
        self.assertEqual(self.pair("--new")["stage"], "watch_synced")
        self.assertEqual(self.endpoints.unpaired, [])
        self.assertEqual(len(self.endpoints.issued), 1)
        self.assertEqual(self.token_file.read_text().strip(), TOKEN)

    def test_older_bridge_never_falls_back_to_deleting_the_live_pair(self):
        self.pair()
        def old_server(req, timeout=None):
            if req.get_method() == "DELETE":
                self.assertTrue(req.full_url.endswith("/v1/agent/pairing"))
                raise urllib.error.HTTPError(req.full_url, 405, "method not allowed", {}, io.BytesIO(b"{}"))
            return self.endpoints(req, timeout)
        with mock.patch.object(pairing, "BridgeClient", side_effect=lambda url, token, **kw:
                               bridge_client.BridgeClient(url, token, opener=old_server)):
            self.assertNotEqual(self.cli("--new")[0], 0)
        self.assertTrue(self.pending.exists())
        self.assertEqual(len(self.endpoints.issued), 1)

    def test_new_pairing_skips_a_previous_pairing_already_gone(self):
        os.environ["WRIST_BRIDGE_TOKEN"] = "wb_agt_old_unpaired"
        self.pair("--new")
        self.endpoints.stage = "watch_claimed"
        out = self.pair("--wait", "0")
        self.assertEqual(out["previous_pairing"], "already_removed")
        self.assertEqual(self.token_file.read_text().strip(), TOKEN)

    def test_first_pairing_unpairs_nothing(self):
        self.pair()
        self.endpoints.stage = "watch_claimed"
        out = self.pair("--wait", "0")
        self.assertNotIn("previous_pairing", out)
        self.assertEqual(self.endpoints.unpaired, [])

    def test_wait_keeps_polling_until_the_stage_moves(self):
        self.pair()
        calls_before = len(self.endpoints.calls)

        def advance(seconds):
            self.clock[0] += seconds
            if self.clock[0] >= 60:
                self.endpoints.stage = "watch_claimed"

        out = self.pair("--wait", sleep=advance)
        self.assertEqual(out["stage"], "watch_claimed")
        self.assertEqual(len(self.endpoints.calls) - calls_before, 3)
        self.assertEqual(self.clock[0], 60)

    def test_wait_gives_up_at_the_deadline(self):
        self.pair()
        out = self.pair("--wait", "90")
        self.assertEqual(out["stage"], "code_issued")
        self.assertLessEqual(self.clock[0], 90)

    def test_expired_code_asks_for_a_new_one(self):
        self.pair()
        self.endpoints.stage = "expired"
        out = self.pair("--wait")
        self.assertEqual((out["stage"], out["paired"]), ("expired", False))
        self.assert_next(out, pairing.PAIR_COMMAND, "now")
        self.assertFalse(self.pending.exists())

    def test_unknown_pending_code_counts_as_expired(self):
        self.pair()
        self.endpoints.stage = "gone"
        out = self.pair("--wait", "0")
        self.assertEqual(out["stage"], "expired")
        self.assert_next(out, pairing.PAIR_COMMAND, "now")
        self.assertFalse(self.pending.exists())

    def test_wait_without_a_pairing_is_a_config_error(self):
        code, out = self.cli("--wait", "0")
        self.assertEqual((code, out["status"], out["error"]["kind"]), (errors.exit_code(errors.CONFIG), "error", "config"))
        self.assertIn("brief.py pair", out["error"]["message"])
        self.assertFalse(out["error"]["retryable"])

    def test_pair_again_keeps_a_waiting_code(self):
        self.pair()

        def posts():
            return sum(1 for m, path in self.endpoints.calls if m == "POST")

        out = self.pair()
        self.assertEqual((out["status"], out["stage"], out["expires_in_min"]), ("code_pending", "code_issued", 10))
        self.assertEqual(out["code"], "123456")
        say = self.assert_next(out, pairing.WAIT_COMMAND, "after_user_confirms", ["entered", "stuck"])
        self.assertIn("123456", say)
        self.assertIn("--new", say)
        self.assertEqual(posts(), 1)
        out = self.pair("--new")
        self.assertEqual((out["stage"], out["code"]), ("code_issued", "123456"))
        self.assertEqual(posts(), 2)

    def test_issue_names_ai_assistant_mode_and_host_guide(self):
        out = self.pair("--host", "grok")
        self.assertIn("step 2 (AI Assistant Mode)", out["next"]["say"])
        self.assertEqual(out["host_guide"], "references/host-grok.md")
        setup_out = self.ok("setup", "--channel", "watch", "--trigger", "webhook", "--tz", support.TZ,
                            "--wake", "07:00", "--host", "grok", "--bridge-url", URL,
                            "--token-file", str(self.token_file), "--now", NOW,
                            garmin=self.garmin, bridge=self.agent)
        self.assertEqual(setup_out["host_guide"], "references/host-grok.md")

    def test_adopt_claimed_code_promotes_pending_token_and_drops_expired(self):
        conn = pairing.connection(URL, str(self.token_file), self.endpoints)
        self.pair()
        self.assertEqual(pairing.adopt_claimed_code(conn), "code_issued")
        self.assertTrue(self.pending.exists())
        self.assertFalse(self.token_file.exists())

        self.endpoints.stage = "watch_claimed"
        self.assertEqual(pairing.adopt_claimed_code(conn), "watch_claimed")
        self.assertEqual(self.token_file.read_text().strip(), TOKEN)
        self.assertFalse(self.pending.exists())
        self.assertFalse(state.pending_code_file(str(self.token_file)).exists())

        # Expired pending code is cleaned up so scheduled runs report token_missing cleanly.
        self.token_file.unlink()
        self.endpoints.stage = "code_issued"
        self.pair()
        self.endpoints.stage = "expired"
        self.assertEqual(pairing.adopt_claimed_code(conn), "expired")
        self.assertFalse(self.pending.exists())
        self.assertFalse(state.pending_code_file(str(self.token_file)).exists())

    def issue_with(self, tz=None, garmin=None):
        conn = pairing.connection(URL, str(self.token_file), self.endpoints)
        return pairing.issue(conn, tz_name=tz, now=NOW, garmin_factory=garmin or self.garmin,
                             bridge_factory=self.agent)

    def test_a_code_issued_before_the_timezone_gets_its_first_cards_once_one_is_set(self):
        out = self.issue_with()
        self.assertNotIn("first_cards", out)
        self.assertIn("Run `pair --tz <IANA name>`", out["next"]["say"])

        out = self.issue_with(support.TZ)
        self.assertEqual(out["status"], "code_pending")
        self.assertEqual(out["code"], "123456")
        first = out["first_cards"]
        protocol.check(first, "run_result")
        self.assertEqual((first["command"], first["status"]), ("pair", "needs_agent"))
        self.assertEqual(out["first_reading"]["resting_hr"], {"today": 50, "avg_7d": 48})
        morning_task = self.task(first, "morning_card")
        self.assertTrue(state.load_task(morning_task["task_id"])["options"]["pairing"])
        # Usually right after `pair --tz` in the same turn: the user may not have the code yet.
        say = self.assert_next(out, pairing.WAIT_COMMAND, "after_user_confirms",
                               [o["id"] for o in pairing.onboarding.CODE_OPTIONS])
        self.assertIn("before showing the code", say)
        self.assertIn("queued until the watch syncs", say)
        self.assertIn("any caveats before the pairing steps", say)
        self.assertIn("Never claim it reached the face at code issue", say)
        self.assertIn("Move any status note above the steps", say)
        self.assertIn("End with the code", say)
        self.assertIn("once they tap Save", say)
        self.assertNotIn("While the user enters the code", say)
        self.assertIn("first_reading", say)
        self.assertNotIn("resting heart rate", say)
        self.assertIn("show it to them", say)
        self.assertIn(pairing.code_steps(out["code"], out["expires_in_min"]), say)
        self.assertNotIn("--new", say)
        self.assertNotIn("--tz", say)

        # Before submit, re-running `pair` still hands back the open task and code (idempotent if stdout was cut off).
        before_submit = self.issue_with(support.TZ)
        self.assertEqual(before_submit["code"], "123456")
        self.assertEqual(self.task(before_submit["first_cards"], "morning_card")["task_id"], morning_task["task_id"])

        self.publish_morning(morning_task)
        again = self.issue_with(support.TZ)
        self.assertEqual(again["status"], "code_pending")
        self.assertNotIn("first_cards", again, "the cards already went with this code")

    def test_a_waiting_code_whose_first_cards_failed_tries_them_again(self):
        def broken():
            raise RuntimeError("unexpected Garmin data")
        out = self.issue_with(support.TZ, broken)
        self.assertNotIn("first_cards", out)
        self.assertIn("`pair --wait` prepares it once the watch shows its first card", out["next"]["say"])
        out = self.issue_with(support.TZ, broken)
        self.assertEqual(out["status"], "code_pending")
        self.assertIn("could not go with this code",
                      self.assert_next(out, pairing.WAIT_COMMAND, "after_user_confirms", ["entered", "stuck"]))
        recovered = self.issue_with(support.TZ)
        self.assertEqual(recovered["first_cards"]["status"], "needs_agent")
        self.assertIn(pairing.code_steps(recovered["code"], recovered["expires_in_min"]), recovered["next"]["say"])
        self.assertEqual(len(self.endpoints.issued), 1)

    def test_pending_token_alone_never_invents_a_code_when_cards_are_added(self):
        self.issue_with()
        state.pending_code_file(str(self.token_file)).unlink()
        out = self.issue_with(support.TZ)
        self.assertNotIn("code", out)
        for attempt in (out, self.issue_with(support.TZ)):
            self.assertIn(pairing.CODE_PENDING, attempt["next"]["say"])
            self.assertIn(pairing.FIRST_CARDS_SAY, attempt["next"]["say"])
            self.assertNotIn("End with the code", attempt["next"]["say"])
            self.assertIn("first_cards", attempt)
        self.assertEqual(len(self.endpoints.issued), 1)

    def test_a_bad_timezone_says_why_the_card_comes_later(self):
        out = self.issue_with("Mars/Olympus")
        self.assertEqual(out["status"], "code_issued")
        self.assertNotIn("first_cards", out)
        self.assertIn("Today's first card could not go with this code (", out["next"]["say"])

    def test_a_new_code_gets_its_own_first_cards(self):
        first_out = self.issue_with(support.TZ)
        self.assertIn("first_cards", first_out)
        self.publish_morning(self.task(first_out["first_cards"], "morning_card"))
        self.assertNotIn("first_cards", self.issue_with(support.TZ))
        conn = pairing.connection(URL, str(self.token_file), self.endpoints)
        out = pairing.issue(conn, new=True, tz_name=support.TZ, now=NOW, garmin_factory=self.garmin,
                            bridge_factory=self.agent)
        self.assertEqual(out["status"], "code_issued")
        self.assertIn("first_cards", out)

    def test_pair_again_after_the_watch_claimed_follows_it(self):
        self.pair()
        self.endpoints.stage = "watch_claimed"
        out = self.pair()
        self.assertEqual((out["stage"], out["setup_card"]), ("watch_claimed", "sent"))
        self.assertEqual(self.token_file.read_text().strip(), TOKEN)
        self.assertEqual(sum(1 for m, path in self.endpoints.calls if m == "POST"), 1)

    def test_pair_again_after_expiry_gets_a_new_code(self):
        self.pair()
        self.endpoints.stage = "expired"
        out = self.pair()
        self.assertEqual((out["stage"], out["code"]), ("code_issued", "123456"))
        self.assertEqual(sum(1 for m, path in self.endpoints.calls if m == "POST"), 2)

    def test_print_token_for_hosts_without_files(self):
        out = self.pair("--print-token")
        self.assertEqual(out["token"], TOKEN)
        self.assertIn("token_persistence", out)

    def test_truncated_beta_reply_returns_same_pending_token_only_on_request(self):
        flags = ("--host", "grok", "--beta", "--print-token")
        first = self.cli(*flags)[1]
        retry = self.cli(*flags)[1]
        self.assertEqual(retry["status"], "code_pending")
        for key in ("code", "token", "token_persistence"):
            self.assertEqual(retry[key], first[key])
        ordinary = self.cli("--host", "grok", "--beta")[1]
        self.assertEqual(ordinary["code"], first["code"])
        self.assertNotIn("token", ordinary)
        self.assertNotIn("token_persistence", ordinary)
        self.assertNotIn(TOKEN, json.dumps(ordinary))
        self.assertEqual(len(self.endpoints.issued), 1)

    def test_wait_reads_a_token_kept_in_secrets(self):
        self.pair()
        self.pending.unlink()
        os.environ["WRIST_BRIDGE_TOKEN"] = TOKEN
        out = self.pair("--wait", "0")
        self.assertEqual(out["stage"], "code_issued")
        self.endpoints.stage = "watch_synced"
        out = self.pair("--wait", "0")
        self.assertEqual((out["stage"], out["setup_card"], out["paired"]), ("watch_synced", "sent", True))
        self.assertFalse(self.token_file.exists(), "a Secrets token is not copied to a file")
        self.endpoints.stage = "gone"  # Bridge dropped the code row after the first sync.
        self.agent.views = 1
        out = self.pair("--wait", "0")
        self.assertEqual(out["stage"], "test_card_seen")

    def test_default_wait_fits_short_tool_timeouts(self):
        args = cli.parse_args(["pair", "--wait"])
        self.assertLessEqual(args.wait, 90)

    def test_new_and_wait_are_exclusive(self):
        code, out = self.call("pair", "--new", "--wait")
        self.assertEqual((code, out["error"]["kind"]), (errors.exit_code(errors.CONFIG), errors.CONFIG))
        self.assertIn("not allowed with", out["error"]["message"])


if __name__ == "__main__":
    unittest.main()
