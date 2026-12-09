"""Tests for deterministic `brief.py setup`, `run`, and `teardown` entrypoints (#89, #88, #84)."""
import datetime as dt
import io
import json
import os
import shlex
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo

import test_brief as fixtures
import services
import test_morning_sleep as morning_fixtures
import pairing  # noqa: E402
import cli  # noqa: E402
import orchestrator  # noqa: E402
import state as brief_state  # noqa: E402

brief = fixtures.brief
TZ = fixtures.TZ
DAY = morning_fixtures.DAY


class FakeBridge:
    def __init__(self, *, morning_card=None, activity_receipts=None, morning_wait=True):
        self.token = "test-bridge-token"
        self.cards = {}
        if morning_card is not None:
            self.cards["morning"] = morning_card
        self.activity_receipts = list(activity_receipts or [])
        self.morning_wait = morning_wait
        self.checkins = []
        self.wake_calls = []
        self.unpair_calls = 0
        self.unpair_error = None
        self.ver = 1

    def __call__(self):
        return self

    def status(self):
        payload = {
            "paired": True,
            "card_contract": 2,
            "watch_lang": "zht",
            "slot_revisions": {"morning": 0, "bedtime": 0, "day": 0},
            "cards": dict(self.cards),
            "activity_receipts": list(self.activity_receipts),
        }
        if self.morning_wait:
            payload["morning_wait"] = {"waiting": False}
        return payload

    def put_card(self, slot, card):
        self.ver += 1
        stored = dict(card, ver=self.ver)
        self.cards[slot] = stored
        return {"ver": self.ver, "card": stored}

    def check_in(self, slot, for_date, result, reason=None, **kwargs):
        self.checkins.append({"slot": slot, "for_date": for_date, "result": result, "reason": reason, **kwargs})
        return {"ok": True}

    def unpair(self):
        self.unpair_calls += 1
        if self.unpair_error is not None:
            raise self.unpair_error
        return {"unpaired": True}

    def set_wake(self, url, auth):
        self.wake_calls.append((url, auth))
        return {"configured": bool(url)}


class EveningGarmin(morning_fixtures.WaitGarmin):
    def __init__(self, *, activities=None, **kwargs):
        super().__init__(**kwargs)
        self._activities = list(activities or [])

    def activities(self, start_date, end_date, start=0, limit=20):
        return self._count("activities", (start_date, end_date), list(self._activities))


class RunEntrypointTest(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.root = Path(root.name)
        # teardown --all deletes the token file: keep it inside the temporary directory.
        env = patch.dict(os.environ, {"GARMIN_BRIEF_STATE_DIR": root.name,
                                      "WRIST_BRIDGE_TOKEN_FILE": str(self.root / "wrist-bridge-token")}, clear=True)
        env.start()
        self.addCleanup(env.stop)

    def _call(self, argv, *, garmin=None, bridge=None):
        return brief.run(brief.parse_args(argv), garmin_factory=garmin, bridge_factory=bridge)

    def test_setup_capability_tiers_and_wake_inference(self):
        garmin = EveningGarmin(sleep_at="06:30", wake="07:15")
        garmin.now = "09:00"
        # Tier 1: webhook + auto-inferred wake from Garmin 14-day sleep history
        res = self._call(
            ["setup", "--channel", "watch", "--tz", TZ, "--trigger", "webhook", "--now", "2026-01-10T09:00:00+08:00"],
            garmin=garmin,
        )
        self.assertEqual(res["config"]["schedule"]["wake"], "07:15")
        self.assertEqual(res["config"]["schedule"]["wake_source"], "garmin_median_14d")
        self.assertEqual([t["trigger"] for t in res["required_triggers"]], ["schedule", "schedule", "webhook"])
        # Commands carry channel, timezone and wake so a host that starts each run fresh needs no saved file.
        carried = f"--channel watch --trigger webhook --services morning bedtime activity journal --tz {TZ} --wake 07:15"
        self.assertEqual([t["command"] for t in res["required_triggers"]], [
            f"python3 scripts/brief.py run morning {carried}",
            f"python3 scripts/brief.py run evening {carried}",
            f"python3 scripts/brief.py run webhook {carried} --payload -",
        ])

        # Tier 2: timer (2 jobs, dynamic_retry on morning)
        res_timer = self._call(
            ["setup", "--channel", "watch", "--tz", TZ, "--trigger", "timer", "--wake", "07:30"],
        )
        self.assertEqual(len(res_timer["required_triggers"]), 2)
        self.assertTrue(res_timer["required_triggers"][0]["dynamic_retry"])

        # Tier 3: cron (wake+15m, wake+90m, then at most 2 hours apart until 17:45, 18:00, 20:00 evening)
        res_cron = self._call(
            ["setup", "--channel", "watch", "--tz", TZ, "--trigger", "cron", "--wake", "07:30"],
        )
        times = [t["time_local"] for t in res_cron["required_triggers"]]
        self.assertEqual(times, ["07:45", "09:00", "10:45", "12:30", "14:15", "16:00", "17:45", "18:00", "20:00"])

        # Tier 4: none (0 triggers)
        res_none = self._call(
            ["setup", "--channel", "watch", "--tz", TZ, "--trigger", "none", "--wake", "07:30"],
        )
        self.assertEqual(res_none["required_triggers"], [])

    def test_cron_checks_catch_a_sleep_upload_hours_after_waking(self):
        # The morning card window closes 5 minutes before 18:00. Sleep that reaches Garmin at any
        # minute from waking until 17:45 must meet a check within two hours and before the cutoff.
        cutoff = 17 * 60 + 55
        for wake in range(0, 17 * 60 + 45):
            checks = [int(t[:2]) * 60 + int(t[3:]) for t in services.cron_morning_checkpoints(
                services._format_hhmm(wake))]
            self.assertEqual(checks[-1], 18 * 60)
            self.assertEqual(checks, sorted(set(checks)))
            for synced in range(wake, 17 * 60 + 46):
                later = [t for t in checks if synced <= t < cutoff]
                self.assertTrue(later and later[0] - synced <= 120,
                                f"wake {services._format_hhmm(wake)}, sleep synced {services._format_hhmm(synced)}: {checks}")

    def test_a_run_without_a_trigger_tier_or_saved_setup_is_refused(self):
        # Every job that setup prints passes --trigger; anything else predates setup.
        with self.assertRaises(brief.Outcome) as caught:
            self._call(["run", "morning", "--channel", "watch", "--tz", TZ,
                        "--now", "2026-01-10T09:00:00+08:00"], garmin=EveningGarmin(sleep_at="06:30"), bridge=FakeBridge())
        self.assertEqual(caught.exception.code, brief.EXIT_CONFIG)
        self.assertIn("brief.py setup", caught.exception.reason)

    def test_a_saved_selection_without_a_trigger_tier_asks_for_setup(self):
        (self.root / "services.json").write_text(json.dumps(
            {"channel": "watch", "timezone": TZ, "services": ["morning", "journal"]}), encoding="utf-8")
        with self.assertRaises(brief.Outcome) as caught:
            self._call(["services", "status"])
        self.assertEqual(caught.exception.code, brief.EXIT_CONFIG)
        self.assertIn("brief.py setup", caught.exception.reason)
        with self.assertRaises(brief.Outcome) as caught:
            self._call(["teardown", "--service", "journal"], bridge=FakeBridge())
        self.assertEqual(caught.exception.code, brief.EXIT_CONFIG)

    def test_run_evening_reviews_the_activity_when_the_bedtime_card_fails(self):
        self._call(["setup", "--channel", "watch", "--tz", TZ, "--trigger", "webhook", "--wake", "07:00"])
        act = {
            "activityId": 99002,
            "activityName": "Evening Easy Run",
            "activityType": {"typeKey": "running"},
            "startTimeLocal": "2026-01-10 18:30:00",
            "duration": 1800.0,
            "distance": 5000.0,
            "averageHR": 142,
        }
        failure = brief.Outcome(brief.EXIT_CONFIG, "error", "Garmin gave no optimal sleep window")
        garmin = EveningGarmin(sleep_at="06:30", activities=[act])
        garmin.now = "20:00"
        with patch.object(orchestrator, "_run_bedtime_step", side_effect=failure):
            res = self._call(["run", "evening", "--now", "2026-01-10T20:00:00+08:00"],
                             garmin=garmin, bridge=FakeBridge())
        self.assertEqual(res["status"], "needs_agent")
        self.assertEqual(res["actions_taken"][0],
                         {"step": "bedtime", "result": "error", "exit_code": brief.EXIT_CONFIG,
                          "reason": "Garmin gave no optimal sleep window"})
        self.assertEqual(res["tasks"][0]["activity_id"], 99002)

        # With no activity left for the agent, the run exits with the bedtime failure.
        quiet = EveningGarmin(sleep_at="06:30", activities=[])
        quiet.now = "20:00"
        with patch.object(orchestrator, "_run_bedtime_step", side_effect=failure), \
                self.assertRaises(brief.Outcome) as raised:
            self._call(["run", "evening", "--now", "2026-01-10T20:00:00+08:00"], garmin=quiet, bridge=FakeBridge())
        self.assertEqual(raised.exception.code, brief.EXIT_CONFIG)
        self.assertEqual([a["step"] for a in raised.exception.details["actions_taken"]], ["bedtime", "activity"])

    def test_watch_runs_report_a_lost_credential_and_chat_runs_do_not(self):
        # Both runs stop with a reportable failure (no Garmin key, no Bridge token); only watch reports it.
        reported = []
        for channel in ("watch", "chat"):
            reported.clear()
            self._call(["setup", "--channel", channel, "--tz", TZ, "--trigger", "cron", "--wake", "07:00"])
            self.assertEqual(brief.uses_bridge(brief.parse_args(["run", "morning"])), channel == "watch")
            with patch.dict(os.environ, {"WRIST_BRIDGE_TOKEN_FILE": str(self.root / "no-token")}), \
                    patch.object(brief_state, "DEFAULT_KEY_FILE", self.root / "no-key"), \
                    patch.object(cli, "report_failure", lambda args, kind: reported.append(kind)), \
                    patch("sys.stdout", io.StringIO()):
                code = brief.main(["run", "morning", "--now", "2026-01-10T08:00:00+08:00"])
            self.assertEqual(code, brief.EXIT_CONFIG)
            if channel == "watch":
                self.assertEqual(len(reported), 1)
            else:
                self.assertEqual(reported, [])
        self.assertTrue(brief.uses_bridge(brief.parse_args(["run", "morning", "--channel", "watch"])))

    def test_rerunning_setup_keeps_named_bedtime_choices_and_commands_carry_them(self):
        first = self._call(["setup", "--channel", "watch", "--tz", TZ, "--trigger", "cron", "--wake", "06:45",
                            "--buffer", "20", "--lead", "45", "--evening-at", "21:00"])
        self.assertIn("--buffer 20 --lead 45", first["required_triggers"][0]["command"])
        again = self._call(["setup", "--channel", "watch", "--tz", TZ, "--trigger", "cron", "--wake", "07:15"])
        self.assertEqual(again["config"]["schedule"],
                         {"wake": "07:15", "wake_source": "explicit", "buffer_min": 20, "lead_min": 45,
                          "evening_at": "21:00"})
        self.assertEqual(again["required_triggers"][-1]["time_local"], "21:00")

    def test_run_skips_a_stopped_service_that_a_shared_job_still_wakes(self):
        jobs = self._call(["setup", "--channel", "watch", "--tz", TZ, "--trigger", "webhook",
                           "--wake", "07:00"])["required_triggers"]
        self.assertIn("pacepal-webhook", [j["id"] for j in jobs])
        torn = self._call(["teardown", "--service", "morning"], bridge=FakeBridge())
        self.assertEqual([j["id"] for j in torn["required_triggers"]], ["pacepal-evening", "pacepal-webhook"])
        disabled = ("done", [{"step": "morning", "result": "disabled"}])
        res = self._call(["run", "webhook", "--reason", "morning_awaiting_sleep"])
        self.assertEqual((res["status"], res["actions_taken"]), disabled)
        # The kept webhook job gets a command without morning; it holds with or without services.json.
        new = next(j for j in torn["required_triggers"] if j["id"] == "pacepal-webhook")["command"]
        res = self._call(shlex.split(new.replace("--payload -", "--reason morning_awaiting_sleep"))[2:])
        self.assertEqual((res["status"], res["actions_taken"]), disabled)
        self.assertNotIn("morning", new.split("--services")[1].split("--")[0])
        (self.root / "services.json").unlink()
        res = self._call(shlex.split(new.replace("--payload -", "--reason morning_awaiting_sleep"))[2:])
        self.assertEqual((res["status"], res["actions_taken"]), disabled)
        self._call(["setup", "--channel", "watch", "--tz", TZ, "--trigger", "webhook", "--wake", "07:00",
                    "--services", "morning", "bedtime"])
        res = self._call(["run", "webhook", "--reason", "activity_completed"])
        self.assertEqual(res["actions_taken"], [{"step": "activity", "result": "disabled"}])

    def test_a_fresh_host_runs_the_chat_command_without_saved_setup(self):
        # No services.json: the command's --channel chat keeps the run off Wrist Bridge.
        cmd = self._call(["setup", "--channel", "chat", "--tz", TZ, "--trigger", "cron",
                          "--wake", "07:00"])["required_triggers"][0]["command"]
        (self.root / "services.json").unlink()
        argv = cmd.split()[2:] + ["--now", "2026-01-10T08:00:00+08:00"]
        self.assertFalse(brief.uses_bridge(brief.parse_args(argv)))
        garmin = EveningGarmin(sleep_at="06:30")
        garmin.now = "08:00"
        res = self._call(argv, garmin=garmin)
        self.assertEqual(res["tasks"][0]["task_kind"], "morning_chat")

    def test_morning_follow_up_repeats_the_run_choices(self):
        # A host without services.json must still post the waiting bedtime card with the right wake time.
        garmin = EveningGarmin(sleep_at="06:30")
        garmin.now = "09:00"
        res = self._call(["run", "morning", "--channel", "watch", "--trigger", "webhook", "--tz", TZ, "--wake", "06:40",
                          "--lead", "45", "--now", "2026-01-10T09:00:00+08:00"], garmin=garmin, bridge=FakeBridge())
        self.assertEqual(res["tasks"][0]["task_kind"], "morning_card")
        self.assertEqual(res["follow_up"],
                         "python3 scripts/brief.py run morning --channel watch --trigger webhook --services morning bedtime activity "
                         f"journal --tz {TZ} --wake 06:40 --lead 45")

    def test_a_fresh_host_keeps_the_tier_and_services_from_the_command(self):
        timer = self._call(["setup", "--channel", "watch", "--tz", TZ, "--trigger", "timer", "--wake", "07:00",
                            "--services", "morning", "journal"])["required_triggers"]
        self.assertEqual([t["id"] for t in timer], ["pacepal-morning"])
        (self.root / "services.json").unlink()
        argv = timer[0]["command"].split()[2:] + ["--now", "2026-01-10T07:30:00+08:00"]
        garmin = EveningGarmin(sleep_at=None)
        garmin.now = "07:30"
        res = self._call(argv, garmin=garmin, bridge=FakeBridge())
        # Timer tier still gets its retry time, and bedtime stays off as chosen.
        self.assertEqual(res["actions_taken"][0]["result"], "awaiting_sleep")
        self.assertIsNotNone(res["retry_at"])
        garmin = EveningGarmin(sleep_at="06:30")
        garmin.now = "09:00"
        argv = timer[0]["command"].split()[2:] + ["--now", "2026-01-10T09:00:00+08:00"]
        self.assertIsNone(self._call(argv, garmin=garmin, bridge=FakeBridge())["follow_up"])

        chat = self._call(["setup", "--channel", "chat", "--tz", TZ, "--trigger", "cron", "--wake", "07:00",
                           "--services", "morning", "activity", "journal"])["required_triggers"]
        (self.root / "services.json").unlink()
        evening = next(t for t in chat if t["id"] == "pacepal-evening")
        act = {"activityId": 99002, "activityName": "Easy Run", "activityType": {"typeKey": "running"},
               "startTimeLocal": "2026-01-10 18:30:00", "duration": 1800.0, "distance": 5000.0, "averageHR": 142}
        garmin = EveningGarmin(sleep_at="06:30", activities=[act])
        garmin.now = "20:00"
        res = self._call(evening["command"].split()[2:] + ["--now", "2026-01-10T20:00:00+08:00"], garmin=garmin)
        self.assertEqual([task["task_kind"] for task in res["tasks"]], ["activity_chat"])

    def test_setup_commands_carry_the_plan_and_keep_it_on_rerun(self):
        plan = str(self.root / "my plan.json")
        Path(plan).write_text("{}", encoding="utf-8")
        for argv in (["--plan", plan], []):
            jobs = self._call(["setup", "--channel", "watch", "--tz", TZ, "--trigger", "cron",
                               "--wake", "07:00", *argv])["required_triggers"]
            for job in jobs:
                self.assertEqual(brief.parse_args(shlex.split(job["command"])[2:]).plan, plan)

    def test_run_evening_posts_bedtime_even_without_new_activity(self):
        self._call(["setup", "--channel", "watch", "--tz", TZ, "--trigger", "webhook", "--wake", "07:00", "--lead", "60"])
        garmin = EveningGarmin(sleep_at="06:30", activities=[])
        garmin.now = "20:00"
        bridge = FakeBridge()

        res = self._call(
            ["run", "evening", "--now", "2026-01-10T20:00:00+08:00"],
            garmin=garmin,
            bridge=bridge,
        )
        self.assertEqual(res["status"], "done")
        self.assertEqual(res["slot"], "evening")
        steps = {a["step"]: a for a in res["actions_taken"]}
        self.assertEqual(steps["bedtime"]["result"], "set_card")
        self.assertIn("bedtime", bridge.cards)
        self.assertEqual(steps["activity"]["result"], "later")

    def test_run_evening_posts_bedtime_before_returning_activity_for_agent(self):
        self._call(["setup", "--channel", "watch", "--tz", TZ, "--trigger", "webhook", "--wake", "07:00"])
        act = {
            "activityId": 99001,
            "activityName": "Evening Easy Run",
            "activityType": {"typeKey": "running"},
            "startTimeLocal": "2026-01-10 18:30:00",
            "duration": 1800.0,
            "distance": 5000.0,
            "averageHR": 142,
        }
        garmin = EveningGarmin(sleep_at="06:30", activities=[act])
        garmin.now = "20:00"
        bridge = FakeBridge()

        res = self._call(
            ["run", "evening", "--now", "2026-01-10T20:00:00+08:00"],
            garmin=garmin,
            bridge=bridge,
        )
        self.assertEqual(res["status"], "needs_agent")
        self.assertIn("bedtime", bridge.cards)
        self.assertEqual(res["actions_taken"][0]["step"], "bedtime")
        self.assertEqual(res["actions_taken"][0]["result"], "set_card")
        self.assertEqual(len(res["tasks"]), 1)
        self.assertEqual(res["tasks"][0]["task_kind"], "activity_card")
        self.assertEqual(res["tasks"][0]["activity_id"], 99001)
        self.assertIn("--activity-id 99001", res["tasks"][0]["submit_hint"])

    def test_run_morning_returns_retry_at_for_timer_tier_when_sleep_missing(self):
        self._call(["setup", "--channel", "watch", "--tz", TZ, "--trigger", "timer", "--wake", "07:00"])
        garmin = EveningGarmin(sleep_at=None)
        garmin.now = "07:30"
        bridge = FakeBridge()

        res = self._call(
            ["run", "morning", "--now", "2026-01-10T07:30:00+08:00"],
            garmin=garmin,
            bridge=bridge,
        )
        self.assertEqual(res["status"], "done")
        self.assertEqual(res["actions_taken"][0]["result"], "awaiting_sleep")
        self.assertIsNotNone(res["retry_at"])

    def test_run_morning_posts_bedtime_after_sleep_missing_cutoff(self):
        self._call(["setup", "--channel", "watch", "--tz", TZ, "--trigger", "webhook", "--wake", "07:00"])
        garmin = EveningGarmin(sleep_at=None)
        garmin.now = "18:00"
        bridge = FakeBridge()

        res = self._call(
            ["run", "morning", "--now", "2026-01-10T18:00:00+08:00"],
            garmin=garmin,
            bridge=bridge,
        )
        self.assertEqual(res["status"], "done")
        steps = {a["step"]: a for a in res["actions_taken"]}
        self.assertEqual(steps["morning"]["result"], "sleep_missing")
        self.assertEqual(steps["bedtime"]["result"], "set_card")
        self.assertIn("bedtime", bridge.cards)

    def test_run_webhook_ping_and_unknown_reason_do_not_call_garmin(self):
        with patch("sys.stdin", io.StringIO(json.dumps({"reason": "ping", "at": 1700000000}))):
            res = self._call(["run", "webhook", "--payload", "-"])
        self.assertEqual(res["status"], "done")
        self.assertTrue(res["pong"])

        res_unknown = self._call(["run", "webhook", "--reason", "something_else"])
        self.assertEqual(res_unknown["status"], "done")
        self.assertEqual(res_unknown["actions_taken"][0]["result"], "ignored")

    def test_teardown_keeps_shared_webhook_when_morning_still_enabled(self):
        self._call(["setup", "--channel", "watch", "--tz", TZ, "--trigger", "webhook", "--wake", "07:00"])
        bridge = FakeBridge()

        partial = self._call(["teardown", "--service", "activity"], bridge=bridge)
        self.assertTrue(partial["webhook_still_needed"])
        self.assertEqual(partial["webhook_action"], "keep")
        self.assertEqual(bridge.wake_calls, [])
        self.assertIn("morning", partial["remaining_services"])

        self.assertEqual([j["id"] for j in partial["required_triggers"]],
                         ["pacepal-morning", "pacepal-evening", "pacepal-webhook"])
        full = self._call(["teardown", "--all"], bridge=bridge)
        self.assertFalse(full["webhook_still_needed"])
        self.assertEqual(full["webhook_action"], "removed")
        self.assertEqual(bridge.wake_calls, [("", None)])
        self.assertFalse((self.root / "services.json").exists())

    def test_teardown_without_saved_setup_stops_only_everything(self):
        bridge = FakeBridge()
        with self.assertRaises(brief.Outcome) as caught:
            self._call(["teardown", "--service", "morning"], bridge=bridge)
        self.assertEqual(caught.exception.code, brief.EXIT_CONFIG)
        self.assertEqual(bridge.wake_calls, [])
        full = self._call(["teardown", "--all"], bridge=bridge)
        self.assertEqual((full["required_triggers"], full["host_slots_to_remove"]),
                         ([], ["morning", "evening", "webhook"]))

    def _pairing_files(self):
        token = self.root / "wrist-bridge-token"
        files = [token, token.with_name(token.name + ".pending"), token.with_name(token.name + ".setup-card"),
                 self.root / "onboarding.json"]
        for f in files:
            f.write_text("x\n")
        return files

    def test_teardown_all_unpairs_and_clears_local_pairing_state(self):
        self._call(["setup", "--channel", "watch", "--tz", TZ, "--trigger", "webhook", "--wake", "07:00"])
        files = self._pairing_files()
        bridge = FakeBridge()
        full = self._call(["teardown", "--all", "--token-file", str(files[0])], bridge=bridge)
        self.assertEqual(full["pairing"], "removed")
        self.assertEqual(bridge.unpair_calls, 1)
        self.assertEqual(sorted(full["local_files_removed"]), sorted(f.name for f in files))
        self.assertFalse(any(f.exists() for f in files))
        self.assertNotIn("secret_to_remove", full)

    def test_teardown_all_names_the_secret_the_host_must_delete(self):
        os.environ["WRIST_BRIDGE_TOKEN"] = "wb_agt_secret"
        full = self._call(["teardown", "--all"], bridge=FakeBridge())
        self.assertEqual((full["pairing"], full["secret_to_remove"]), ("removed", "WRIST_BRIDGE_TOKEN"))

    def test_teardown_all_keeps_the_token_when_bridge_cannot_be_reached(self):
        files = self._pairing_files()
        bridge = FakeBridge()
        bridge.unpair_error = brief.Outcome(brief.EXIT_NETWORK, "error", "network error reaching Wrist Bridge")
        full = self._call(["teardown", "--all", "--token-file", str(files[0])], bridge=bridge)
        self.assertEqual((full["pairing"], full["local_files_removed"]), ("remove_failed", []))
        self.assertTrue(all(f.exists() for f in files))

    def test_teardown_all_treats_a_rejected_token_as_already_unpaired(self):
        files = self._pairing_files()
        bridge = FakeBridge()
        bridge.unpair_error = brief.Outcome(brief.EXIT_REFUSED, "error", "Wrist Bridge refused token (HTTP 401)")
        full = self._call(["teardown", "--all", "--token-file", str(files[0])], bridge=bridge)
        self.assertEqual(full["pairing"], "already_removed")
        self.assertFalse(any(f.exists() for f in files))

    def test_teardown_all_unpairs_every_local_token(self):
        # Secrets hold a stale token, the file the current one, and a claimed code still sits in .pending.
        os.environ["WRIST_BRIDGE_TOKEN"] = "wb_agt_stale"
        token = self.root / "wrist-bridge-token"
        token.write_text("wb_agt_current\n")
        token.with_name(token.name + ".pending").write_text("wb_agt_claimed\n")
        sent = []

        class Client:
            def __init__(self, url, tok):
                self.tok = tok

            def unpair(self):
                sent.append(self.tok)
                if self.tok == "wb_agt_stale":
                    raise brief.Outcome(brief.EXIT_REFUSED, "error", "Wrist Bridge refused token (HTTP 401)")
                return {"unpaired": True}

        with patch.object(pairing, "BridgeClient", Client):
            full = brief.remove_pairing(brief.parse_args(["teardown", "--all"]))
        self.assertEqual(sent, ["wb_agt_stale", "wb_agt_current", "wb_agt_claimed"])
        self.assertEqual(full["pairing"], "removed")
        self.assertFalse(token.exists())

    def test_teardown_all_keeps_tokens_when_the_bridge_url_is_invalid(self):
        files = self._pairing_files()
        os.environ["WRIST_BRIDGE_URL"] = "not a url"
        full = self._call(["teardown", "--all"], bridge=FakeBridge())
        self.assertEqual(full["pairing"], "remove_failed")
        self.assertTrue(all(f.exists() for f in files))

    def test_teardown_all_keep_pairing_leaves_the_watch_paired(self):
        files = self._pairing_files()
        bridge = FakeBridge()
        full = self._call(["teardown", "--all", "--keep-pairing", "--token-file", str(files[0])], bridge=bridge)
        self.assertNotIn("pairing", full)
        self.assertEqual(bridge.unpair_calls, 0)
        self.assertTrue(all(f.exists() for f in files))

    def test_teardown_of_one_service_keeps_the_pairing(self):
        self._call(["setup", "--channel", "watch", "--tz", TZ, "--trigger", "webhook", "--wake", "07:00"])
        bridge = FakeBridge()
        partial = self._call(["teardown", "--service", "activity"], bridge=bridge)
        self.assertNotIn("pairing", partial)
        self.assertEqual(bridge.unpair_calls, 0)


if __name__ == "__main__":
    unittest.main()
