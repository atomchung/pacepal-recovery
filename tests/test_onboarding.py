"""Setup progress counts a stage only on evidence and returns structured stages, never prepared text."""
import contextlib
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import support
import bridge_client
import cli
import errors
import journal
import onboarding
import pairing
import state

TZ = "Asia/Taipei"
NOW = "2026-12-09T09:00"
NOW_TS = 1796778000  # 2026-12-09T09:00+08:00
PAIRED_AT = NOW_TS - 1800


class StatusBridge:
    """Returns a fixed /v1/agent/status payload."""

    def __init__(self, **status):
        self.payload = {"paired": True, "paired_at": PAIRED_AT, "last_sync_at": None, "watch_lang": "zht",
                        "cards": {"morning": None, "day": None, "bedtime": None},
                        "checkins": {"morning": None, "day": None, "bedtime": None}, **status}

    def __call__(self):
        return self

    def status(self):
        return json.loads(json.dumps(self.payload))


def card(headline, show_at, views=0, ver=2, kind=None):
    return {"for_date": "2026-12-09", "ver": ver, "headline": headline, "kind": kind, "show_at": show_at,
            "expires_at": show_at + 3600, "views": views}


class OnboardingTest(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.root = Path(root.name)
        env = patch.dict(os.environ, {"GARMIN_BRIEF_STATE_DIR": root.name, "GARMIN_BRIEF_TZ": TZ,
                                      "GARMIN_BRIEF_CONTEXT": str(self.root / "context.json"),
                                      "PACEPAL_FAILURE_REPORT": "0"}, clear=True)
        env.start()
        self.addCleanup(env.stop)
        self.token_file = self.root / "bridge-token"

    def progress(self, *extra, bridge=None, garmin=True, jobs=None, opener=None):
        argv = ["onboarding", "--now", NOW, "--token-file", str(self.token_file),
                "--key-file", str(self.root / "no-key"), *extra]
        if jobs is not None:
            path = self.root / "jobs.json"
            path.write_text(json.dumps(jobs), encoding="utf-8")
            argv += ["--jobs", str(path)]
        return self.run_cmd(argv, garmin_factory=(lambda: None) if garmin else None,
                            bridge_factory=bridge, opener=opener)

    @staticmethod
    def run_cmd(argv, **factories):
        """Dispatch like the CLI does, letting errors propagate."""
        return cli.dispatch(cli.parse_args(argv), **factories)

    def mark(self, **marks):
        state.mark_onboarding(**marks)

    def stages(self, result):
        return {stage["key"]: stage["state"] for stage in result["stages"]}

    def steps(self, result):
        current = next(s for s in result["stages"] if s["state"] == "current")
        return {step["key"]: step for step in current["steps"]}

    def paired(self):
        self.token_file.write_text("fixture", encoding="utf-8")

    def watch_setup(self):
        self.token_file.write_text("fixture", encoding="utf-8")
        self.run_cmd(["setup", "--channel", "watch", "--trigger", "cron", "--wake", "07:00",
                      "--now", "2026-12-08T21:00"])

    def test_chat_path_without_key_starts_at_garmin_with_full_steps(self):
        result = self.progress("--channel", "chat", garmin=False)
        self.assertEqual(result["channel"], "chat")
        self.assertEqual([s["key"] for s in result["stages"]], ["garmin_api", "first_advice", "daily"])
        self.assertEqual((result["current_stage"], result["next_step"], result["next_by"]),
                         ("garmin_api", "open_key_page", "user"))
        steps = self.steps(result)
        self.assertEqual(list(steps), ["open_key_page", "create_key", "save_secret", "verify_key"])
        self.assertEqual(steps["save_secret"]["secret"], "GARMIN_PERSONAL_API_KEY")
        self.assertIn("Never paste it in chat", steps["save_secret"]["how"])
        # The user does the key steps in a row and answers once; "saved" leads to the assistant's own check.
        options = result["reply_options"]
        self.assertEqual([(o["id"], o["label"]) for o in options], [("saved", "Saved it"), ("stuck", "Can't find it")])
        self.assertEqual(options[0]["command"], "python3 scripts/brief.py check")
        self.assertEqual(set(options[1]), {"id", "label"})
        self.assertNotIn("display", result)
        # Only the current stage is expanded.
        self.assertTrue(all("steps" not in s for s in result["stages"] if s["state"] != "current"))

    def test_a_new_user_first_picks_the_path(self):
        result = self.progress(garmin=False)
        self.assertEqual((result["channel"], result["stages"], result["current_stage"]), (None, [], None))
        self.assertEqual((result["next_step"], result["next_by"]), ("path", "user"))
        options = {o["id"]: o["flags"] for o in result["reply_options"]}
        self.assertEqual(options, {"watch": "--channel watch", "chat": "--channel chat",
                                   "once": "--channel chat --once"})
        expected = {"watch": ["install", "garmin_api", "pair", "daily"],
                    "chat": ["garmin_api", "first_advice", "daily"],
                    "once": ["garmin_api", "first_advice"]}
        for option, flags in options.items():
            with self.subTest(option=option):
                chosen = self.progress(*flags.split(), garmin=False)
                self.assertEqual([s["key"] for s in chosen["stages"]], expected[option])

    def test_one_reading_needs_no_path_question(self):
        self.assertEqual(self.progress("--once", garmin=False)["current_stage"], "garmin_api")

    def test_start_message_from_watch_settings_skips_the_path_and_install_questions(self):
        result = self.progress("--source", "watch", garmin=False)
        self.assertEqual(result["channel"], "watch")
        self.assertEqual(self.stages(result)["install"], "unconfirmed")
        self.assertEqual(result["current_stage"], "garmin_api")
        self.assertEqual([o["id"] for o in result["reply_options"]], ["saved", "stuck"])
        self.assertNotIn("note", result)

    def test_the_install_question_without_a_source_says_how_to_spot_the_watch_start_message(self):
        result = self.progress("--channel", "watch", garmin=False)
        self.assertEqual(result["current_stage"], "install")
        self.assertIn("--source watch", result["note"])
        self.assertIn("without from=site", result["note"])
        # A known start (site) or a later stage has nothing to add.
        self.assertNotIn("note", self.progress("--channel", "watch", "--source", "site", garmin=False))
        self.assertNotIn("note", self.progress("--channel", "chat", garmin=False))

    STORE_MESSAGES = (
        "I saw the PacePal watch face in the Connect IQ Store and have not installed it yet, so follow this guide "
        "to install it, connect my Garmin and send Today's advice to my PacePal watch face every day.\n"
        "https://github.com/atomchung/pacepal-recovery",
        "我在 Connect IQ 商店看到 PacePal 錶面但還沒安裝，請依這份指南帶我裝好、連上我的 Garmin，並每天把今日建議"
        "送到我的 PacePal 錶面。\nhttps://github.com/atomchung/pacepal-recovery",
        "我在 Connect IQ 商店看到 PacePal 表盘但还没安装，请按这份指南带我装好、连上我的 Garmin，并每天把今日建议"
        "发到我的 PacePal 表盘。\nhttps://github.com/atomchung/pacepal-recovery",
    )
    SETTINGS_MESSAGES = (
        "Follow this guide to connect my Garmin and send Today's advice to my PacePal watch face every day. "
        "https://github.com/atomchung/pacepal-recovery",
        "請依這份指南連上我的 Garmin，並每天把今日建議送到我的 PacePal 錶面。https://github.com/atomchung/pacepal-recovery",
        "请按这份指南连上我的 Garmin，并每天把今日建议发到我的 PacePal 表盘。https://github.com/atomchung/pacepal-recovery",
    )

    def test_start_origin_tells_the_store_message_from_the_settings_message(self):
        for message in self.STORE_MESSAGES:
            with self.subTest(message=message[:20]):
                self.assertEqual(onboarding.start_origin(message), "store")
        for message in self.SETTINGS_MESSAGES:
            with self.subTest(message=message[:20]):
                self.assertEqual(onboarding.start_origin(message), "settings")
        self.assertEqual(onboarding.start_origin("see https://github.com/atomchung/pacepal-recovery?from=site"), "site")
        self.assertIsNone(onboarding.start_origin("hello"))
        for message in ("Can you guide me through installing PacePal?", "能帶我用指南安裝 PacePal 嗎？"):
            with self.subTest(message=message[:20]):
                self.assertIsNone(onboarding.start_origin(message))
        self.assertIsNone(onboarding.start_origin(None))

    def test_a_store_start_message_keeps_the_install_question(self):
        for message in self.STORE_MESSAGES:
            with self.subTest(message=message[:20]):
                result = self.progress("--channel", "watch", "--start-message", message, garmin=False)
                self.assertEqual(result["current_stage"], "install")
                self.assertEqual(self.stages(result)["install"], "current")
                self.assertEqual(result["start_origin"], "store")
                self.assertIn("not installed", result["note"])

    def test_a_store_start_message_without_channel_defaults_to_the_watch_and_keeps_install_pending(self):
        for message in self.STORE_MESSAGES:
            with self.subTest(message=message[:20]):
                result = self.progress("--start-message", message, garmin=False)
                self.assertEqual(result["current_stage"], "install")
                self.assertEqual(result["start_origin"], "store")
                self.assertEqual(result["channel"], "watch")

    def test_a_generic_guide_request_is_not_taken_as_the_settings_message(self):
        for message in ("Can you guide me through installing PacePal?", "能帶我用指南安裝 PacePal 嗎？"):
            with self.subTest(message=message[:20]):
                result = self.progress("--start-message", message, garmin=False)
                self.assertNotEqual(self.stages(result).get("install"), "unconfirmed")
                self.assertNotIn("start_origin", result)

    def test_a_settings_start_message_acts_as_source_watch(self):
        for message in self.SETTINGS_MESSAGES:
            with self.subTest(message=message[:20]):
                result = self.progress("--start-message", message, garmin=False)
                self.assertEqual(result["channel"], "watch")
                self.assertEqual(self.stages(result)["install"], "unconfirmed")
                self.assertEqual(result["current_stage"], "garmin_api")
                self.assertNotIn("note", result)

    def test_a_saved_setup_or_a_pairing_settles_the_path(self):
        self.paired()
        self.assertEqual(self.progress(garmin=False, bridge=StatusBridge())["channel"], "watch")
        self.token_file.unlink()
        self.run_cmd(["setup", "--channel", "chat", "--trigger", "cron", "--wake", "07:00", "--now", NOW])
        self.assertEqual(self.progress(garmin=False)["channel"], "chat")

    def test_every_reply_option_is_short_and_leads_somewhere_valid(self):
        tables = [onboarding.PATH_OPTIONS, *onboarding.REPLY_OPTIONS.values()]
        for options in tables:
            # The daily-question choice lists the five common answers, one of the user's own and none.
            self.assertLessEqual(len(options), 7 if options is onboarding.JOURNAL_OPTIONS else 3)
            self.assertEqual(len({o["id"] for o in options}), len(options))
            for option in options:
                with self.subTest(option=option["id"]):
                    self.assertLessEqual(len(option["label"]), 20)
                    self.assertLessEqual(set(option), {"id", "label", "command", "flags"})
                    self.assertFalse("command" in option and "flags" in option)
                    if "flags" in option:
                        cli.parse_args(["onboarding", *option["flags"].split()])
                    if "command" in option:
                        prefix = "python3 scripts/brief.py "
                        self.assertTrue(option["command"].startswith(prefix))
                        cli.parse_args(option["command"][len(prefix):].split())

    def test_single_chat_reading_completes_after_first_summary(self):
        garmin = support.FakeGarmin()
        self.assertEqual(self.progress("--once")["current_stage"], "first_advice")
        self.run_cmd(["morning", "--preview", "--now", "2026-01-10T09:00"], garmin_factory=garmin)
        result = self.progress("--once")
        self.assertTrue(result["complete"])
        self.assertEqual((result["done"], result["total"]), (2, 2))

    def test_fixture_data_never_counts_as_a_verified_key(self):
        os.environ["GARMIN_BRIEF_FIXTURE"] = str(support.SAMPLE_FIXTURE)
        checked = self.run_cmd(["check", "--now", NOW])
        self.assertEqual((checked["status"], checked["key_source"], checked["key_verified"]), ("ok", "fixture", False))
        self.assertNotIn("garmin_verified_at", onboarding.load_marks(self.root))
        for garmin in (True, False):
            with self.subTest(injected_garmin=garmin):
                result = self.progress("--once", garmin=garmin)
                self.assertEqual(self.stages(result)["garmin_api"], "current")
                step = self.steps(result)["verify_key"]
                self.assertEqual((step["state"], step["problem"]), ("blocked", "garmin_fixture"))
                self.assertFalse(result["complete"])

    def test_watch_path_starts_with_installing_the_face(self):
        result = self.progress("--channel", "watch", garmin=False)
        self.assertEqual([s["key"] for s in result["stages"]],
                         ["install", "garmin_api", "pair", "daily"])
        self.assertEqual(result["current_stage"], "install")
        steps = self.steps(result)
        self.assertEqual(list(steps), ["garmin_connect_app", "connect_iq_app", "install_face", "select_face"])
        # The user searches Connect IQ instead of being sent to a store page.
        self.assertNotIn("url", steps["install_face"])
        self.assertIn("search for PacePal", steps["install_face"]["how"])
        # One answer for the whole stage: the face is on, or the chat path instead.
        options = {o["id"]: o for o in result["reply_options"]}
        self.assertEqual(list(options), ["face_on", "cant_install"])
        self.assertEqual(options["face_on"]["flags"], "--user-reports face_installed")
        self.assertEqual(options["cant_install"]["flags"], "--channel chat")

    def test_users_word_moves_past_install_but_never_ticks_it(self):
        result = self.progress("--channel", "watch", "--user-reports", "face_installed", garmin=False)
        self.assertEqual(self.stages(result)["install"], "unconfirmed")
        self.assertEqual(result["unconfirmed"], ["install"])
        self.assertEqual(result["current_stage"], "garmin_api")
        self.assertEqual(result["done"], 0)

    def test_pairing_follows_the_assistant_code(self):
        pending = self.token_file.with_name(self.token_file.name + ".pending")
        pending.write_text("pending", encoding="utf-8")
        state = {"stage": "code_issued", "expires_in": 600}

        def opener(req, timeout=None):
            assert req.full_url.endswith("/v1/agent/pairing")
            return contextlib.closing(io.BytesIO(json.dumps(state).encode()))

        result = self.progress("--channel", "watch", "--bridge-url", "https://bridge.test", opener=opener)
        self.assertEqual(self.stages(result)["install"], "unconfirmed")
        self.assertEqual(result["current_stage"], "pair")
        steps = self.steps(result)
        self.assertEqual([k for k, s in steps.items() if s["state"] == "done"], ["get_code"])
        self.assertEqual((result["next_step"], result["next_by"]), ("enter_code", "user"))
        self.assertEqual(steps["enter_code"]["expires_in_min"], 10)
        self.assertEqual([(o["id"], o.get("command")) for o in result["reply_options"]],
                         [("entered", "python3 scripts/brief.py pair --wait"), ("stuck", None)])

        state["stage"] = "watch_claimed"
        result = self.progress("--channel", "watch", "--bridge-url", "https://bridge.test", opener=opener)
        self.assertEqual((result["next_step"], result["next_by"]), ("first_card", "assistant"))
        self.assertIn("pair --wait", self.steps(result)["first_card"]["command"])
        self.assertIsNone(result["reply_options"])  # Nothing to ask while the assistant follows the watch.

        state["stage"] = "expired"
        result = self.progress("--channel", "watch", "--bridge-url", "https://bridge.test", opener=opener)
        self.assertEqual((result["next_step"], self.steps(result)["get_code"]["problem"]), ("get_code", "code_expired"))

    def _code_waiting(self):
        self.token_file.with_name(self.token_file.name + ".pending").write_text("pending", encoding="utf-8")

        def opener(req, timeout=None):
            return contextlib.closing(io.BytesIO(json.dumps({"stage": "code_issued", "expires_in": 600}).encode()))
        return opener

    def test_without_a_working_key_only_the_schedule_goes_ahead(self):
        opener = self._code_waiting()
        result = self.progress("--channel", "watch", "--bridge-url", "https://bridge.test", opener=opener,
                               garmin=False)
        self.assertEqual(result["current_stage"], "garmin_api")
        self.assertEqual(result["while_waiting"], [])

    def test_with_a_working_key_the_chat_summary_fills_the_wait(self):
        opener = self._code_waiting()
        result = self.progress("--channel", "watch", "--bridge-url", "https://bridge.test", opener=opener)
        self.assertEqual([(w["stage"], w["key"]) for w in result["while_waiting"]],
                         [("pair", "chat_summary"), ("daily", "schedule")])
        # The assistant saves the schedule itself: `setup` takes the wake time from Garmin.
        schedule = result["while_waiting"][1]
        self.assertEqual((schedule["by"], schedule.get("need")), ("assistant", None))
        self.assertEqual(self.steps(result)["watch_claims"]["wait_min"], 5)

    def test_nothing_runs_ahead_when_nothing_waits_on_the_watch(self):
        result = self.progress("--channel", "watch", garmin=False)
        self.assertEqual((result["current_stage"], result["while_waiting"]), ("install", []))

    def test_claimed_pairing_is_not_done_before_the_watch_syncs(self):
        self.paired()
        result = self.progress(bridge=StatusBridge(last_sync_at=PAIRED_AT - 60))
        self.assertEqual(result["channel"], "watch")
        self.assertEqual(result["current_stage"], "pair")
        self.assertEqual(self.steps(result)["first_card"]["state"], "waiting")
        self.assertNotEqual(self.stages(result)["install"], "done")
        self.assertIn("chat_summary", [w["key"] for w in result["while_waiting"]])

    def test_test_card_waits_until_a_sync_after_it_was_written(self):
        self.paired()
        bridge = StatusBridge(last_sync_at=PAIRED_AT + 60,
                              cards={"day": card("連線成功", PAIRED_AT + 120, kind="setup"), "morning": None, "bedtime": None})
        result = self.progress(bridge=bridge)
        self.assertEqual(self.stages(result)["install"], "done")
        self.assertEqual((result["current_stage"], result["next_step"], result["next_by"]),
                         ("pair", "first_card", "user"))
        self.assertEqual([o["id"] for o in result["reply_options"]], ["seen", "not_yet"])
        self.assertEqual({o["command"] for o in result["reply_options"]}, {"python3 scripts/brief.py pair --wait"})

        # The card is on the watch; the stage closes once the first summary was given in chat.
        bridge.payload["last_sync_at"] = PAIRED_AT + 300
        result = self.progress(bridge=bridge)
        self.assertEqual(self.steps(result)["first_card"]["state"], "done")
        self.assertEqual((result["current_stage"], result["next_step"], result["next_by"]),
                         ("pair", "chat_summary", "assistant"))
        self.mark(first_summary_at=NOW_TS)
        self.assertEqual(self.stages(self.progress(bridge=bridge))["pair"], "done")

    def test_card_written_with_the_code_counts_once_the_claim_sync_brought_it(self):
        self.paired()
        self.mark(first_summary_at=NOW_TS)
        bridge = StatusBridge(last_sync_at=PAIRED_AT,
                              cards={"morning": card("今天輕鬆跑", PAIRED_AT - 300), "day": None, "bedtime": None})
        self.assertEqual(self.stages(self.progress(bridge=bridge))["pair"], "done")

    def test_seen_test_card_still_counts_after_it_expires_from_bridge(self):
        self.paired()
        self.mark(first_summary_at=NOW_TS)
        bridge = StatusBridge(last_sync_at=PAIRED_AT + 300,
                              cards={"day": card("SETUP OK", PAIRED_AT + 120, kind="setup"), "morning": None, "bedtime": None})
        self.progress(bridge=bridge)
        bridge.payload["cards"]["day"] = None
        self.assertEqual(self.stages(self.progress(bridge=bridge))["pair"], "done")

    def test_daily_delivery_waits_for_the_first_scheduled_run(self):
        self.watch_setup()
        self.mark(test_card_seen_at=NOW_TS, first_summary_at=NOW_TS)
        bridge = StatusBridge(last_sync_at=NOW_TS - 60,
                              cards={"morning": card("今天輕鬆跑", NOW_TS - 600), "day": None, "bedtime": None})
        jobs = [{"id": "pacepal-morning", "service": "morning", "channel": "watch", "trigger": "schedule",
                 "enabled": True, "next_run": "2026-12-10T07:15:00+08:00"}]
        unlisted = self.progress(bridge=bridge)
        self.assertEqual(self.steps(unlisted)["schedule"]["problem"], "jobs_not_listed")
        listed = self.progress(bridge=bridge, jobs=jobs)
        steps = self.steps(listed)
        self.assertEqual((steps["schedule"]["state"], steps["first_auto_run"]["state"]), ("done", "waiting"))
        self.assertEqual(steps["first_auto_run"]["when"], "2026-12-10T07:15+08:00")
        self.assertEqual((listed["done"], listed["total"]), (3, 4))

        # A scheduled run's card is not enough: the stage is done once the user heard how the first run went.
        bridge.payload["checkins"]["morning"] = {"for_date": "2026-12-09", "result": "card", "at": NOW_TS}
        bridge.payload["setup_verified_at"] = None
        self.assertEqual(self.steps(self.progress(bridge=bridge, jobs=jobs))["first_auto_run"]["state"], "waiting")
        bridge.payload["setup_verified_at"] = NOW_TS
        done = self.progress(bridge=bridge, jobs=jobs)
        self.assertTrue(done["complete"])
        self.assertEqual(done["stages"][-1]["next_run"], "2026-12-10T07:15+08:00")

    def test_the_daily_question_choice_comes_once_the_schedule_is_set(self):
        self.watch_setup()
        self.mark(test_card_seen_at=NOW_TS, first_summary_at=NOW_TS)
        bridge = StatusBridge(last_sync_at=NOW_TS - 60,
                              cards={"morning": card("今天輕鬆跑", NOW_TS - 600), "day": None, "bedtime": None})
        jobs = [{"id": "pacepal-morning", "service": "morning", "channel": "watch", "trigger": "schedule",
                 "enabled": True, "next_run": "2026-12-10T07:15:00+08:00"}]
        asked = self.progress(bridge=bridge, jobs=jobs)
        self.assertEqual((asked["next_step"], asked["next_by"]), ("journal_choice", "user"))
        self.assertEqual([o["id"] for o in asked["reply_options"] if "command" in o], list(journal.ONBOARDING_CHOICES))
        out = self.run_cmd(["journal", "change", "--kind", "add", "--question", "stress", "--now", "2026-12-09T21:00"])
        self.assertEqual(out["questions"][2], "stress")
        answered = self.progress(bridge=bridge, jobs=jobs)
        self.assertEqual((self.steps(answered)["journal_choice"]["state"], answered["next_step"]),
                         ("done", "first_auto_run"))

    def test_skipping_the_daily_question_choice_or_turning_the_journal_off(self):
        self.run_cmd(["setup", "--channel", "chat", "--trigger", "cron", "--wake", "07:00",
                      "--services", "morning", "journal", "--now", "2026-12-08T21:00"])
        self.mark(first_summary_at=NOW_TS)
        self.assertEqual(self.progress(jobs=[])["next_step"], "journal_choice")
        self.assertEqual(self.progress("--user-reports", "journal_skipped", jobs=[])["next_step"], "first_auto_run")
        self.run_cmd(["setup", "--channel", "chat", "--trigger", "cron", "--wake", "07:00",
                      "--services", "morning", "--now", "2026-12-08T21:00"])
        self.assertNotIn("journal_choice", self.steps(self.progress(jobs=[])))

    def test_scheduled_run_marks_daily_delivery_done(self):
        self.run_cmd(["setup", "--channel", "chat", "--trigger", "cron", "--wake", "07:00",
                      "--services", "morning", "--now", "2026-12-08T21:00"])
        self.mark(first_summary_at=NOW_TS)
        self.assertEqual(self.steps(self.progress(jobs=[]))["first_auto_run"]["state"], "waiting")
        self.mark(auto_run_at=NOW_TS)
        self.assertTrue(self.progress(jobs=[])["complete"])

    def test_lost_credential_after_pairing_is_blocked_not_restarted(self):
        self.mark(paired_at=PAIRED_AT)
        result = self.progress(bridge=None)
        self.assertEqual(result["channel"], "watch")
        self.assertEqual(self.steps(result)["get_code"]["problem"], "credential_lost")

    def test_unreachable_bridge_is_unknown(self):
        self.paired()

        class Down:
            def __call__(self):
                return self

            def status(self):
                raise errors.BriefError(errors.TRANSIENT, "down")

        result = self.progress(bridge=Down())
        self.assertEqual((self.steps(result)["get_code"]["problem"], result["bridge_problem"]),
                         ("bridge_unreachable", "unreachable"))

    def test_promoting_the_pairing_records_paired_at(self):
        self.mark(test_card_seen_at=1, first_card_seen_at=1)
        pending = self.token_file.with_name(self.token_file.name + ".pending")
        pending.write_text("pending", encoding="utf-8")

        def opener(req, timeout=None):
            return contextlib.closing(io.BytesIO(json.dumps({"stage": "watch_claimed"}).encode()))

        bridge = support.FakeBridge(last_sync_at=None)
        conn = pairing.connection("https://bridge.test", str(self.token_file), opener)
        pairing.wait(conn, 0, now=NOW, bridge_factory=bridge)
        marks = onboarding.load_marks(self.root)
        self.assertIn("paired_at", marks)
        self.assertNotIn("test_card_seen_at", marks)
        self.assertNotIn("first_card_seen_at", marks)


class WatchLinkedTest(unittest.TestCase):
    """A sync counts as the watch linking only when it came after this pairing's paired_at."""

    def test_sync_must_follow_the_pairing(self):
        self.assertTrue(onboarding.watch_linked({"paired_at": PAIRED_AT, "last_sync_at": PAIRED_AT + 1}))
        self.assertFalse(onboarding.watch_linked({"paired_at": PAIRED_AT, "last_sync_at": PAIRED_AT - 1}))
        self.assertFalse(onboarding.watch_linked({"paired_at": PAIRED_AT, "last_sync_at": None}))

    def test_status_without_paired_at_never_counts_as_linked(self):
        self.assertFalse(onboarding.watch_linked({"last_sync_at": PAIRED_AT}))
        self.assertFalse(onboarding.watch_linked({"paired_at": None, "last_sync_at": PAIRED_AT}))


if __name__ == "__main__":
    unittest.main()


class NoProductionBridgeTest(unittest.TestCase):
    def test_tests_resolve_the_bridge_to_a_closed_local_port(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(bridge_client.bridge_url(), support.UNREACHABLE_BRIDGE_URL)

