"""Day-advice refresh: today_load facts, quiet `morning --refresh`, the step_goal wake and the
post-workout hand-off. Synthetic Garmin data and an in-memory Bridge; no network."""
import datetime as dt
import io
import json
import os
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

import test_brief as fixtures
import services  # noqa: E402  (test_brief puts scripts/ on the path)

brief = fixtures.brief
TZ = fixtures.TZ
DAY = "2026-01-10"
EXPIRES = int(dt.datetime.fromisoformat(DAY + "T23:59+08:00").timestamp())
LOAD_ROW = {"bodyBattery": {"latestValue": 60, "chargedValue": 40}, "totalSteps": 10234, "dailyStepGoal": 8000,
            "moderateIntensityMinutes": 20, "vigorousIntensityMinutes": 15, "averageStressLevel": 31,
            "maxStressLevel": 88}
EXPECTED_LOAD = {"steps": 10234, "step_goal": 8000, "intensity_minutes": 50, "stress_avg": 31, "stress_max": 88}
NULL_LOAD = dict.fromkeys(EXPECTED_LOAD)


class LoadGarmin(fixtures.FullFakeGarmin):
    """Garmin with today's steps, intensity minutes and stress in its dailysummaries row."""

    def __init__(self, row=LOAD_ROW, **kwargs):
        super().__init__(**kwargs)
        self.row = row
        self.summary_calls = 0

    def summary(self, day):
        self.summary_calls += 1
        return self._count({"data": [self.row]})


class RefreshBridge(fixtures.FakeBridge):
    """FakeBridge that answers a quiet replace the way the contract describes."""

    def __init__(self, *, held=False, reject_quiet=False, **kwargs):
        super().__init__(**kwargs)
        self.held = held
        self.reject_quiet = reject_quiet
        self.outcome_maps = []

    def put_card(self, slot, card, status_outcomes=None):
        self.outcome_maps.append(status_outcomes)
        if self.held:
            self.put_calls.append((slot, card))
            return {"disposition": "held", "duplicate": False}
        if self.reject_quiet:
            raise status_outcomes[422]("publish the morning card first [field=quiet]")
        return super().put_card(slot, card)


def morning_card(**fields):
    return {"slot": "morning", "ver": 5, "for_date": DAY, "state": "push", "tone": "good",
            "headline": "恢復 72/100", "sub": "輕鬆跑 30-45分鐘", "detail": "睡眠充足，今天可以輕鬆跑四十分鐘。",
            "show_at": EXPIRES - 50000, "expires_at": EXPIRES, **fields}


def run_workout(aid, clock):
    return {"activityId": aid, "startTimeLocal": f"{DAY} {clock}:00", "duration": 2400, "elapsedDuration": 2400,
            "activityType": {"typeKey": "running"}}


class DayRefreshTest(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.root = Path(root.name)
        env = patch.dict(os.environ, {"GARMIN_BRIEF_STATE_DIR": root.name, "GARMIN_COACH_PLAN": "",
                                      "WRIST_BRIDGE_TOKEN_FILE": str(self.root / "no-token")}, clear=True)
        env.start()
        self.addCleanup(env.stop)

    def call(self, *argv, garmin=None, bridge=None):
        args = brief.parse_args(list(argv))
        return brief.run(args, garmin_factory=lambda: garmin or LoadGarmin(),
                         bridge_factory=(lambda: bridge) if bridge is not None else None)

    def refresh(self, clock, *extra, garmin=None, bridge=None):
        return self.call("morning", "--refresh", *extra, "--tz", TZ, "--now", f"{DAY}T{clock}",
                         garmin=garmin, bridge=bridge)

    # --- today_load ---

    def test_today_load_counts_vigorous_minutes_twice_and_nulls_missing_fields(self):
        self.assertEqual(brief.today_load(LOAD_ROW), EXPECTED_LOAD)
        self.assertEqual(brief.today_load({}), NULL_LOAD)
        self.assertEqual(brief.today_load({"vigorousIntensityMinutes": 10})["intensity_minutes"], 20)
        self.assertEqual(brief.today_load({"totalSteps": "many"})["steps"], None)

    def test_morning_facts_read_today_load_from_the_same_dailysummaries_call(self):
        garmin = LoadGarmin()
        facts = self.call("morning", "--preview", "--tz", TZ, "--now", f"{DAY}T09:00", garmin=garmin)
        self.assertEqual(facts["today_load"], EXPECTED_LOAD)
        self.assertEqual(facts["body_battery"]["now"], 60)
        self.assertEqual(garmin.summary_calls, 1)
        facts = self.call("morning", "--preview", "--tz", TZ, "--now", f"{DAY}T09:00",
                          garmin=LoadGarmin(row={"bodyBattery": {}}))
        self.assertEqual(facts["today_load"], NULL_LOAD)

    def test_activity_review_facts_carry_today_load(self):
        garmin = LoadGarmin(acts=[run_workout(101, "07:00")])
        bridge = fixtures.FakeBridge(cards={"morning": morning_card()})
        preview = self.call("activity", "--post", "--preview", "--tz", TZ, "--now", f"{DAY}T09:00",
                            garmin=garmin, bridge=bridge)
        self.assertEqual(preview["today_load"], EXPECTED_LOAD)
        chat = self.call("activity", "--preview", "--tz", TZ, "--now", f"{DAY}T09:00", garmin=garmin)
        self.assertEqual(chat["today_load"], EXPECTED_LOAD)

    # --- morning --refresh (read-only) ---

    def test_refresh_reads_the_current_card_finished_workouts_and_load_without_writing(self):
        garmin = LoadGarmin(acts=[run_workout(101, "07:00"), run_workout(102, "18:00")])
        bridge = fixtures.FakeBridge(cards={"morning": morning_card()})
        facts = self.refresh("12:00", garmin=garmin, bridge=bridge)
        self.assertEqual((facts["kind"], facts["status"], facts["date"]), ("morning_refresh", "awaiting_agent", DAY))
        self.assertEqual(facts["current_card"]["detail"], morning_card()["detail"])
        self.assertEqual(facts["current_card"]["ver"], 5)
        self.assertEqual([a["id"] for a in facts["today_activities"]], [101])  # 18:00 has not happened yet
        self.assertEqual(facts["today_load"], EXPECTED_LOAD)
        self.assertEqual(facts["planned_sessions"], [])
        self.assertIn("morning --refresh --post --coach-detail", facts["next_step"])
        self.assertIn("steps alone never cancel training", facts["next_step"])
        self.assertEqual(facts["bridge"]["action"], "none")
        self.assertEqual((bridge.put_calls, bridge.checkin_calls), ([], []))

    def test_refresh_without_todays_morning_card_ends_quietly_before_reading_garmin(self):
        def no_garmin():
            raise AssertionError("Garmin must not be read without a morning card")
        for cards in ({}, {"morning": morning_card(for_date="2026-01-09")}):
            with self.subTest(cards=cards):
                bridge = fixtures.FakeBridge(cards=cards)
                for extra in ((), ("--post", "--coach-detail", "Walk 20 min tonight.", "--sub", "Walk 20min")):
                    with self.assertRaises(brief.Outcome) as err:
                        brief.run(brief.parse_args(["morning", "--refresh", *extra, "--tz", TZ,
                                                    "--now", f"{DAY}T12:00"]),
                                  garmin_factory=no_garmin, bridge_factory=lambda: bridge)
                    self.assertEqual((err.exception.code, err.exception.status), (brief.EXIT_DONE, "no_morning_card"))
                    self.assertIn("no morning card", err.exception.reason)
                self.assertEqual(bridge.put_calls, [])

    def test_refresh_on_a_hold_day_reports_held(self):
        bridge = fixtures.FakeBridge(cards={"morning": morning_card()})
        with patch.object(bridge, "status", return_value=dict(bridge.status(), hold_date=DAY)):
            with self.assertRaises(brief.Outcome) as err:
                self.refresh("12:00", bridge=bridge)
        self.assertEqual((err.exception.code, err.exception.status), (brief.EXIT_DONE, "held"))

    def test_refresh_rejects_conflicting_flags(self):
        for extra in (("--post",), ("--force",), ("--preview",), ("--text",), ("--hold", "--post"),
                      ("--coach-detail", "Walk.")):
            with self.subTest(extra=extra), self.assertRaises(brief.Outcome) as err:
                self.refresh("12:00", *extra, bridge=fixtures.FakeBridge(cards={"morning": morning_card()}))
            self.assertEqual(err.exception.code, brief.EXIT_CONFIG)

    # --- morning --refresh --post ---

    def test_refresh_post_replaces_quietly_and_keeps_the_mornings_pose(self):
        bridge = RefreshBridge(cards={"morning": morning_card()})
        out = self.refresh("12:00", "--post", "--coach-detail", "已跑完四十分鐘，今天剩下伸展與早睡。",
                           "--sub", "晚上伸展早睡", bridge=bridge, garmin=LoadGarmin())
        slot, payload = bridge.put_calls[0]
        self.assertEqual(slot, "morning")
        self.assertEqual((payload["replace"], payload["quiet"], payload["expected_slot_ver"]), (True, True, 0))
        self.assertEqual((payload["state"], payload["tone"], payload["headline"]), ("push", "good", "恢復 72/100"))
        self.assertEqual(payload["detail"], "已跑完四十分鐘，今天剩下伸展與早睡。")
        self.assertNotIn("decay", payload)
        self.assertEqual((out["status"], out["bridge"]["action"], out["bridge"]["quiet"]), ("published", "set_card", True))
        self.assertGreater(out["bridge"]["ver"], 1)
        self.assertEqual(out["previous_card"]["ver"], 5)
        fixtures.assert_card_valid(self, "morning", {k: v for k, v in payload.items()
                                                     if k not in ("replace", "quiet", "expected_slot_ver")})

    def test_refresh_post_replaces_a_headline_that_only_names_the_day(self):
        bridge = RefreshBridge(cards={"morning": morning_card(state="easy", tone="easy", headline="今日")})
        self.refresh("18:00", "--post", "--coach-detail", "肌力課練完了，今晚 23:00 前睡。", "--sub", "23:00 前睡", "--lang", "zht",
                     bridge=bridge, garmin=LoadGarmin())
        _, payload = bridge.put_calls[0]
        self.assertEqual(payload["headline"], "今天輕鬆練")
        self.assertLessEqual(len(payload["sub"]), brief.coach.FACE_SUB_CHINESE)

    def test_refresh_post_accepts_the_morning_style_options(self):
        bridge = RefreshBridge(cards={"morning": morning_card()})
        self.refresh("15:00", "--post", "--coach-detail", "Legs are heavy; walk 20 min instead.", "--state", "rest",
                     "--suggest", "Walk", "20", "--lang", "en", bridge=bridge)
        payload = bridge.put_calls[0][1]
        self.assertEqual((payload["state"], payload["tone"], payload["headline"], payload["sub"]),
                         ("rest", "alert", "恢復 72/100", "Walk 20min"))
        bridge = RefreshBridge(cards={"morning": morning_card()})
        self.refresh("15:00", "--post", "--coach-detail", "Rest the rest of today.", "--recovery-score", "30",
                     "--headline", "Easy now", "--sub", "Stretch only", "--lang", "en", bridge=bridge)
        payload = bridge.put_calls[0][1]
        self.assertEqual((payload["state"], payload["headline"], payload["sub"]), ("rest", "EASY NOW", "Stretch only"))
        with self.assertRaises(brief.Outcome) as err:
            self.refresh("15:00", "--post", "--coach-detail", "x" * 81, "--sub", "Walk 20min", bridge=RefreshBridge(cards={"morning": morning_card()}))
        self.assertEqual(err.exception.code, brief.EXIT_CONFIG)

    def test_refresh_post_keeps_the_mornings_numbers_and_takes_a_new_score(self):
        numbers = {"score": 72, "hrv_ms": 61, "rhr_bpm": 52, "sleep_min": 455}
        bridge = RefreshBridge(cards={"morning": morning_card(recovery_data=numbers)})
        self.refresh("12:00", "--post", "--coach-detail", "Run done; stretch tonight.", "--sub", "Stretch tonight", bridge=bridge)
        self.assertEqual(bridge.put_calls[0][1]["recovery_data"], numbers)
        bridge = RefreshBridge(cards={"morning": morning_card(recovery_data=numbers)})
        self.refresh("12:00", "--post", "--coach-detail", "Legs heavy; rest.", "--recovery-score", "40", "--sub", "Rest today",
                     bridge=bridge)
        self.assertEqual(bridge.put_calls[0][1]["recovery_data"], dict(numbers, score=40))
        bridge = RefreshBridge(cards={"morning": morning_card()})
        self.refresh("12:00", "--post", "--coach-detail", "Run done; stretch tonight.", "--sub", "Stretch tonight", bridge=bridge)
        self.assertNotIn("recovery_data", bridge.put_calls[0][1])

    def test_refresh_post_sizes_the_card_with_the_recall_decay(self):
        card = fixtures.CloudAndMetricsTest.zh_card(fixtures.CloudAndMetricsTest, plan="今日另排：輕鬆跑三十分鐘")
        self.assertEqual(brief.sync_response_bytes("morning", card, quiet=True),
                         brief.sync_response_bytes("morning", card) + len("recall") - len("seen"))
        long_plan = fixtures.CloudAndMetricsTest.ZH_PLAN
        quiet_card = dict(card, plan=long_plan)
        loud_card = dict(card, plan=long_plan)
        brief.fit_plan_to_watch("morning", quiet_card, quiet=True)
        brief.fit_plan_to_watch("morning", loud_card)
        self.assertLess(len(quiet_card["plan"]), len(loud_card["plan"]))
        limit = fixtures.load_limits()["max_sync_response_bytes"]
        self.assertLessEqual(brief.sync_response_bytes("morning", quiet_card, quiet=True), limit)

    def test_refresh_post_on_a_held_day_or_without_a_card_on_bridge_ends_quietly(self):
        bridge = RefreshBridge(held=True, cards={"morning": morning_card()})
        with self.assertRaises(brief.Outcome) as err:
            self.refresh("12:00", "--post", "--coach-detail", "Walk.", "--sub", "Walk 20min", bridge=bridge)
        self.assertEqual((err.exception.code, err.exception.status), (brief.EXIT_DONE, "held"))
        bridge = RefreshBridge(reject_quiet=True, cards={"morning": morning_card()})
        with self.assertRaises(brief.Outcome) as err:
            self.refresh("12:00", "--post", "--coach-detail", "Walk.", "--sub", "Walk 20min", bridge=bridge)
        self.assertEqual((err.exception.code, err.exception.status), (brief.EXIT_DONE, "no_morning_card"))
        other = bridge.outcome_maps[0][422]("text is too long [field=detail]")
        self.assertEqual(other.code, brief.EXIT_CONFIG)

    def test_bridge_client_names_the_rejected_field(self):
        body = json.dumps({"error": "validation_error", "message": "publish the morning card first",
                           "field": "quiet"}).encode()

        def opener(request, timeout):
            raise urllib.error.HTTPError(request.full_url, 422, "x", {}, io.BytesIO(body))

        client = brief.BridgeClient("https://bridge.invalid", "t", opener=opener)
        with self.assertRaises(brief.Outcome) as err:
            brief.publish_daily_card(client, {"slot_revisions": {"morning": 3}}, "morning",
                                     morning_card(), True, quiet=True)
        self.assertEqual((err.exception.code, err.exception.status), (brief.EXIT_DONE, "no_morning_card"))

    # --- step_goal wake and post-workout hand-off ---

    def run_webhook(self, *extra, bridge, garmin=None):
        return self.call("run", "webhook", "--reason", "step_goal", "--channel", "watch", "--trigger", "webhook",
                         "--tz", TZ, "--now", f"{DAY}T16:00:00+08:00", *extra, garmin=garmin, bridge=bridge)

    def test_step_goal_wake_returns_a_refresh_task(self):
        bridge = fixtures.FakeBridge(cards={"morning": morning_card()})
        res = self.run_webhook(bridge=bridge, garmin=LoadGarmin(acts=[run_workout(101, "07:00")]))
        self.assertEqual((res["status"], res["reason"]), ("needs_agent", "step_goal"))
        task = res["tasks"][0]
        self.assertEqual((task["task_kind"], task["command"]), ("morning_refresh", "python3 scripts/brief.py morning --refresh"))
        self.assertTrue(task["submit_hint"].startswith("python3 scripts/brief.py morning --refresh --post --coach-detail"))
        self.assertEqual(task["evidence"]["today_load"], EXPECTED_LOAD)
        self.assertEqual(bridge.put_calls, [])

    def test_step_goal_wake_ends_quietly_without_a_card_or_morning_service(self):
        res = self.run_webhook(bridge=fixtures.FakeBridge())
        self.assertEqual((res["status"], res["actions_taken"][0]["result"]), ("done", "no_morning_card"))
        res = self.run_webhook("--services", "bedtime", "activity",
                               bridge=fixtures.FakeBridge(cards={"morning": morning_card()}))
        self.assertEqual((res["status"], res["actions_taken"]), ("done", [{"step": "morning", "result": "disabled"}]))
        with patch("sys.stdin", io.StringIO(json.dumps({"reason": "step_goal", "at": 1}))):
            args = brief.parse_args(["run", "webhook", "--payload", "-", "--channel", "chat", "--trigger", "webhook",
                                     "--tz", TZ, "--now", f"{DAY}T16:00:00+08:00"])
            res = brief.run(args)
        self.assertEqual((res["status"], res["actions_taken"][0]["result"]), ("done", "ignored"))

    def test_webhook_job_lists_step_goal_with_the_morning_service(self):
        jobs = services.build_trigger_plan("watch", ["morning", "activity"], "webhook", wake="07:00",
                                           evening_at="21:00", timezone=TZ)
        events = next(j for j in jobs if j["id"] == "pacepal-webhook")["events"]
        self.assertEqual(events, ["morning_awaiting_sleep", "step_goal", "activity_completed", "ping"])
        jobs = services.build_trigger_plan("watch", ["activity"], "webhook", wake="07:00",
                                           evening_at="21:00", timezone=TZ)
        self.assertNotIn("step_goal", next(j for j in jobs if j["id"] == "pacepal-webhook")["events"])

    def test_a_published_review_points_the_agent_at_morning_refresh(self):
        garmin = LoadGarmin(acts=[run_workout(101, "07:00")])
        bridge = fixtures.FakeBridge(cards={"morning": morning_card()})
        out = self.call("activity", "--post", "--activity-id", "101", "--coach-detail", "Nice easy run.",
                        "--tz", TZ, "--now", f"{DAY}T08:00", garmin=garmin, bridge=bridge)
        self.assertEqual(out["bridge"]["action"], "set_card")
        self.assertIn("morning --refresh", out["next_step"])
        bridge = fixtures.FakeBridge(cards={"morning": morning_card()})
        with patch.object(bridge, "put_card", return_value={"disposition": "recorded", "duplicate": False}):
            record = self.call("activity", "--post", "--activity-id", "101", "--record-only", "--tz", TZ,
                               "--now", f"{DAY}T08:00", garmin=LoadGarmin(acts=[run_workout(101, "07:00")]),
                               bridge=bridge)
        self.assertEqual(record["status"], "record_only")
        self.assertNotIn("next_step", record)

    def test_contract_lists_the_recall_decay_and_step_goal_event(self):
        limits = fixtures.load_limits()
        self.assertEqual(limits["decays"], ["seen", "window", "recall"])
        self.assertIn("step_goal", limits["sync_events"])


if __name__ == "__main__":
    unittest.main()
