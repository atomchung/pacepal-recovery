"""Scheduled morning checks and webhook wakes also pick up other enabled services (#102)."""
import json
import unittest

import support
from support import DAY, NIGHTS, NIGHTS_BEFORE_SYNC, TZ, FakeBridge, FakeGarmin

import services


def _run_flags(slot, *extra):
    return ("run", slot, "--jobs-version", str(services.JOBS_VERSION), "--channel", "watch",
            "--trigger", "cron", "--tz", TZ, "--services", "morning", "bedtime", "activity", "journal", *extra)


def _midday_workout():
    return {
        "activityId": 25378837104,
        "activityName": "Back Strength",
        "startTimeLocal": f"{DAY} 12:32:00",
        "startTimeGMT": f"{DAY} 04:32:00",
        "elapsedDuration": 3720,
        "duration": 3720,
        "averageHR": 84,
        "activityType": {"typeKey": "strength_training"},
    }


class MorningActivitySweepTest(support.CliCase):
    def test_midday_workout_is_reviewed_on_next_morning_check_even_while_sleep_missing(self):
        garmin = FakeGarmin(nights=NIGHTS_BEFORE_SYNC, acts=[_midday_workout()])
        bridge = FakeBridge()
        # 14:40 morning check: sleep is still missing, but the 13:34 workout is already in Garmin.
        res = self.ok(*_run_flags("morning", "--now", f"{DAY}T14:40"), garmin=garmin, bridge=bridge)
        self.assertEqual([t["kind"] for t in res["tasks"]], ["activity_card"])
        # Morning still checked in awaiting_sleep and did NOT force a morning card.
        self.assertEqual(bridge.checkins["morning"]["result"], "awaiting_sleep")

        # Submit the workout review; the 20:00 evening run must NOT review it again.
        task = self.task(res, "activity_card")
        code, _ = self.submit(task, {"detail": "Solid 62 min back session."}, now=f"{DAY}T14:41", bridge=bridge)
        self.assertEqual(code, 0)
        evening = self.ok(*_run_flags("evening", "--now", f"{DAY}T20:00"), garmin=garmin, bridge=bridge)
        self.assertNotIn("activity_card", [t["kind"] for t in evening["tasks"]])

    def test_morning_check_with_no_workout_keeps_awaiting_sleep_unchanged(self):
        garmin = FakeGarmin(nights=NIGHTS_BEFORE_SYNC, acts=[])
        bridge = FakeBridge()
        res = self.ok(*_run_flags("morning", "--now", f"{DAY}T09:00"), garmin=garmin, bridge=bridge)
        self.assertEqual(res["status"], "done")
        self.assertEqual(res["tasks"], [])
        self.assertEqual(bridge.checkins["morning"]["result"], "awaiting_sleep")

    def test_activity_webhook_wake_also_picks_up_ready_morning_card(self):
        garmin = FakeGarmin(nights=NIGHTS, acts=[_midday_workout()])
        bridge = FakeBridge()
        event = json.dumps({"reason": "activity_completed", "at": 1768020000})
        res = self.ok("run", "webhook", "--jobs-version", str(services.JOBS_VERSION), "--channel", "watch",
                      "--trigger", "webhook", "--tz", TZ, "--services", "morning", "bedtime", "activity",
                      "--now", f"{DAY}T14:00", stdin=event, garmin=garmin, bridge=bridge)
        kinds = [t["kind"] for t in res["tasks"]]
        self.assertIn("activity_card", kinds)
        self.assertIn("morning_card", kinds)

    def test_activity_webhook_wake_does_not_force_morning_when_sleep_missing(self):
        garmin = FakeGarmin(nights=NIGHTS_BEFORE_SYNC, acts=[_midday_workout()])
        bridge = FakeBridge()
        event = json.dumps({"reason": "activity_completed", "at": 1768020000})
        res = self.ok("run", "webhook", "--jobs-version", str(services.JOBS_VERSION), "--channel", "watch",
                      "--trigger", "webhook", "--tz", TZ, "--services", "morning", "bedtime", "activity",
                      "--now", f"{DAY}T14:00", stdin=event, garmin=garmin, bridge=bridge)
        self.assertEqual([t["kind"] for t in res["tasks"]], ["activity_card"])
        self.assertIsNone(bridge.checkins["morning"])

    def activity_wake(self, now, garmin, bridge):
        event = json.dumps({"reason": "activity_completed", "at": 1768020000})
        res = self.ok("run", "webhook", "--jobs-version", str(services.JOBS_VERSION), "--channel", "watch",
                      "--trigger", "webhook", "--tz", TZ, "--services", "morning", "bedtime", "activity",
                      "--now", f"{DAY}T{now}", stdin=event, garmin=garmin, bridge=bridge)
        return [t["kind"] for t in res["tasks"]]

    def test_activity_wake_leaves_a_published_morning_card_alone(self):
        bridge = FakeBridge(cards={"morning": {"for_date": DAY, "ver": 5}})
        kinds = self.activity_wake("14:00", FakeGarmin(nights=NIGHTS, acts=[_midday_workout()]), bridge)
        self.assertEqual(kinds, ["activity_card"])
        self.assertEqual(bridge.checkin_calls, [])

    def test_activity_wake_after_the_morning_window_closed_hands_out_no_morning_card(self):
        bridge = FakeBridge()
        kinds = self.activity_wake("17:58", FakeGarmin(nights=NIGHTS, acts=[_midday_workout()]), bridge)
        self.assertEqual(kinds, ["activity_card"])
        self.assertIsNone(bridge.checkins["morning"])

    def test_someone_who_rarely_records_sleep_gets_the_card_from_the_morning_job(self):
        # Without last night's sleep the wake hands out no morning card; their morning job does,
        # since it does not wait for sleep for someone who rarely records it.
        bridge = FakeBridge()
        kinds = self.activity_wake("14:00", FakeGarmin(nights=[], acts=[_midday_workout()]), bridge)
        self.assertEqual(kinds, ["activity_card"])
        self.assertIsNone(bridge.checkins["morning"])

    def test_a_workout_just_after_midnight_hands_out_no_morning_card(self):
        bridge = FakeBridge()
        kinds = self.activity_wake("00:30", FakeGarmin(nights=[], acts=[_midday_workout()]), bridge)
        self.assertNotIn("morning_card", kinds)
        self.assertIsNone(bridge.checkins["morning"])
        self.assertEqual(bridge.cards.get("morning"), None)

    def test_step_goal_webhook_wake_also_picks_up_unreviewed_workout(self):
        garmin = FakeGarmin(nights=NIGHTS, acts=[_midday_workout()])
        bridge = FakeBridge()
        event = json.dumps({"reason": "step_goal", "at": 1768023600})
        res = self.ok("run", "webhook", "--jobs-version", str(services.JOBS_VERSION), "--channel", "watch",
                      "--trigger", "webhook", "--tz", TZ, "--services", "morning", "bedtime", "activity",
                      "--now", f"{DAY}T15:00", stdin=event, garmin=garmin, bridge=bridge)
        self.assertIn("activity_card", [t["kind"] for t in res["tasks"]])

    def test_step_goal_webhook_wake_with_no_workout_returns_no_activity_card(self):
        garmin = FakeGarmin(nights=NIGHTS, acts=[])
        bridge = FakeBridge()
        event = json.dumps({"reason": "step_goal", "at": 1768023600})
        res = self.ok("run", "webhook", "--jobs-version", str(services.JOBS_VERSION), "--channel", "watch",
                      "--trigger", "webhook", "--tz", TZ, "--services", "morning", "bedtime", "activity",
                      "--now", f"{DAY}T15:00", stdin=event, garmin=garmin, bridge=bridge)
        self.assertNotIn("activity_card", [t["kind"] for t in res["tasks"]])

    def step_goal_wake(self, argv_tail=(), now="15:00"):
        garmin = FakeGarmin(nights=NIGHTS, acts=[_midday_workout()])
        bridge = FakeBridge()
        event = json.dumps({"reason": "step_goal", "at": 1768023600})
        res = self.ok("run", "webhook", *argv_tail, "--channel", "watch", "--trigger", "webhook", "--tz", TZ,
                      "--services", "morning", "bedtime", "activity", "--now", f"{DAY}T{now}", stdin=event,
                      garmin=garmin, bridge=bridge)
        return res, bridge

    def test_a_step_goal_wake_adds_no_message_besides_the_swept_workout_review_copy(self):
        res, bridge = self.step_goal_wake(("--jobs-version", "1"))  # an old job: its notice waits for the morning
        self.assertNotIn("chat_mirror", res)  # the wake itself copies nothing and delivers no notice
        self.assertEqual([t["kind"] for t in res["tasks"]], ["activity_card"])
        task = self.task(res, "activity_card")
        code, out = self.submit(task, {"detail": "Solid 62 min back session."}, now=f"{DAY}T15:01", bridge=bridge)
        self.assertEqual(code, 0)
        # The review is a workout review reaching the watch: its copy is the one message, nothing after it.
        self.assertTrue(out["chat_mirror"].startswith("Workout review | "), out["chat_mirror"])
        self.assertEqual(out["chat_mirror"].count("\n\n"), 0)
        self.assertEqual(out["tasks"], [])

    def test_the_update_notice_waits_for_the_morning_chat(self):
        old = ("--jobs-version", "1")
        for reason in ("step_goal", "activity_completed"):
            with self.subTest(reason=reason):
                event = json.dumps({"reason": reason, "at": 1768023600})
                res = self.ok("run", "webhook", *old, "--channel", "watch", "--trigger", "webhook", "--tz", TZ,
                              "--services", "morning", "bedtime", "activity", "--now", f"{DAY}T15:00", stdin=event,
                              garmin=FakeGarmin(nights=NIGHTS, acts=[_midday_workout()]), bridge=FakeBridge())
                self.assertNotIn("setup_outdated", [t["kind"] for t in res["tasks"]])
        res = self.ok("run", "morning", *old, "--channel", "watch", "--trigger", "cron", "--tz", TZ,
                      "--services", "morning", "bedtime", "activity", "--now", f"{DAY}T09:00",
                      garmin=FakeGarmin(nights=NIGHTS), bridge=FakeBridge())
        self.assertIn("setup_outdated", [t["kind"] for t in res["tasks"]])


if __name__ == "__main__":
    unittest.main()
