"""Same-day activity delivery with synthetic Garmin and Bridge state."""
import datetime as dt
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import test_brief as fixtures

brief = fixtures.brief
DAY = "2026-01-10"


def workout(aid, time, kind):
    return {"activityId": aid, "startTimeLocal": f"{DAY} {time}:00", "duration": 1800,
            "activityType": {"typeKey": kind}}


class ActivityDeliveryTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.enter_env = patch.dict(os.environ, {"GARMIN_BRIEF_STATE_DIR": temp.name, "GARMIN_COACH_PLAN": ""})
        self.enter_env.start()
        self.addCleanup(self.enter_env.stop)
        self.root = Path(temp.name)
        self.rows = [workout(101, "08:00", "strength_training"), workout(102, "19:00", "running")]
        self.garmin = fixtures.FullFakeGarmin(acts=self.rows)

    def run_activity(self, time, *args, bridge=None):
        cmd = brief.parse_args(["activity", "--tz", "Asia/Taipei", "--now", f"{DAY}T{time}", *args])
        return brief.run(cmd, garmin_factory=lambda: self.garmin, bridge_factory=lambda: bridge)

    def test_chat_delivers_both_records_without_touching_daily_markers(self):
        first = self.run_activity("09:00")
        self.assertEqual(first["activity"]["id"], 101)
        self.assertEqual([a["id"] for a in first["today_activities"]], [101])
        second = self.run_activity("20:00")
        self.assertEqual((second["activity"]["id"], len(second["today_activities"])), (102, 2))
        self.assertFalse((self.root / "sent.json").exists())
        with self.assertRaises(brief.Outcome) as skipped:
            self.run_activity("20:10")
        self.assertEqual(skipped.exception.code, brief.EXIT_DONE)

    def test_chat_failed_send_can_retry_and_confirm_the_exact_activity(self):
        first = self.run_activity("20:00", "--preview")
        self.assertEqual((first["status"], first["activity"]["id"]), ("preview", 101))
        retry = self.run_activity("20:01", "--preview")
        self.assertEqual(retry["activity"]["id"], 101)
        self.garmin._acts.append(workout(100, "07:00", "walking"))
        confirmed = self.run_activity("20:02", "--activity-id", "101")
        self.assertEqual(confirmed["activity"]["id"], 101)
        with self.assertRaises(brief.Outcome) as duplicate:
            self.run_activity("20:03", "--activity-id", "101")
        self.assertEqual(duplicate.exception.code, brief.EXIT_DONE)
        self.assertEqual(self.run_activity("20:04", "--preview")["activity"]["id"], 100)
        with self.assertRaises(brief.Outcome):
            self.run_activity("20:05", "--activity-id", "102", "--coach-detail", "watch only")

    def test_older_bridge_does_not_forward_workout_next_session_as_morning_plan(self):
        bridge = fixtures.FakeBridge()
        with patch.object(brief, "load_optional_plan", return_value={"sessions": []}), patch.object(
                brief.coach, "build_planned_activity_card", return_value={
                    "state": "payoff", "for_date": DAY, "headline": "STRENGTH LOGGED", "plan": "Next planned run"}):
            facts = self.run_activity("09:00", "--post", bridge=bridge)
        self.assertFalse(facts["bridge"]["per_activity"])
        self.assertNotIn("plan", bridge.put_calls[0][1])

    def test_paginated_and_late_synced_records_keep_each_distinct_id(self):
        self.garmin._acts = [workout(i, "09:00", "running") for i in range(1, 24)]
        ids = set()
        for remaining in reversed(range(23)):
            row = self.run_activity("20:00")
            self.assertTrue(row["activities_complete"])
            self.assertEqual(row["remaining_activities"], remaining)
            ids.add(row["activity"]["id"])
        self.assertEqual(ids, set(range(1, 24)))
        self.garmin._acts.append(workout(200, "07:00", "walking"))
        self.assertEqual(self.run_activity("21:00")["activity"]["id"], 200)

    def test_upgrade_preserves_legacy_receipt_while_accepting_later_workout(self):
        marker = self.root / "sent.json"
        marker.write_text('{"activity":"2026-01-10"}')
        stamp = dt.datetime.fromisoformat(f"{DAY}T10:00:00+08:00").timestamp()
        os.utime(marker, (stamp, stamp))
        with self.assertRaises(brief.Outcome) as skipped:
            self.run_activity("10:30")
        self.assertEqual(skipped.exception.code, brief.EXIT_DONE)
        marker.touch()  # unrelated scheduled slots may update the shared legacy file later
        self.assertEqual(self.run_activity("20:00")["activity"]["id"], 102)

    def test_preview_is_read_only_and_coach_text_stays_bound_to_the_selected_id(self):
        class ReviewBridge(fixtures.FakeBridge):
            token = "synthetic-only"
            def status(self):
                return dict(super().status(), activity_receipts=[])

        bridge = ReviewBridge(cards={"morning": {"for_date": DAY, "state": "rest", "tone": "alert",
                                                   "detail": "An earlier recovery summary", "views": 9}})
        flags = ("--post", "--preview")
        first = self.run_activity("20:00", *flags, bridge=bridge)
        self.assertEqual((first["status"], first["activity"]["id"]), ("preview", 101))
        self.assertEqual(first["morning_context"], {"state": "rest", "tone": "alert",
                                                     "detail": "An earlier recovery summary"})
        self.assertEqual(bridge.checkin_calls, [])
        self.assertEqual(bridge.put_calls, [])
        self.assertFalse(list(self.root.iterdir()))
        self.garmin._acts.append(workout(100, "07:00", "walking"))
        message = "You logged 30 minutes of strength this morning."
        posted = self.run_activity("20:00", "--post", "--activity-id", "101", "--coach-detail", message, bridge=bridge)
        self.assertEqual(posted["activity"]["id"], 101)
        self.assertEqual(bridge.put_calls[0][1]["detail"], message)
        self.assertEqual(posted["remaining_activities"], 2)
        with self.assertRaises(brief.Outcome) as missing:
            self.run_activity("20:00", "--post", "--activity-id", "444", "--coach-detail", message, bridge=bridge)
        self.assertEqual(missing.exception.code, brief.EXIT_LATER)
        self.assertEqual(len(bridge.put_calls), 1)
        self.assertEqual(bridge.checkin_calls, [])

    def test_preview_empty_and_invalid_feedback_never_write(self):
        bridge = fixtures.FakeBridge()
        self.garmin._acts = []
        with self.assertRaises(brief.Outcome) as empty:
            self.run_activity("20:00", "--post", "--preview", bridge=bridge)
        self.assertEqual(empty.exception.code, brief.EXIT_LATER)
        for suffix in [("--coach-detail", "an unbound note"), ("--activity-id", "bad"),
                       ("--activity-id", "1", "--coach-detail", "x" * 121),
                       ("--activity-id", "1", "--coach-detail", "invalid\nline"),
                       ("--activity-id", "1", "--coach-detail", "🥾")]:
            with self.subTest(flags=suffix), self.assertRaises(brief.Outcome) as invalid:
                self.run_activity("20:00", "--post", *suffix, bridge=bridge)
            self.assertEqual(invalid.exception.code, brief.EXIT_CONFIG)
        self.assertFalse(bridge.put_calls or bridge.checkin_calls)

    def test_post_retries_failed_delivery_and_drains_backlog_without_local_markers(self):
        class ReceiptsBridge(fixtures.FakeBridge):
            token = "synthetic-pair-only"
            receipts = []
            fail = True

            def status(self):
                return dict(super().status(), activity_receipts=self.receipts)

            def put_card(self, slot, payload):
                if self.fail:
                    self.fail = False
                    raise brief.Outcome(brief.EXIT_NETWORK, "error", "synthetic failure")
                self.receipts.append({"for_date": DAY, "delivery_key": payload["activity_key"]})
                return super().put_card(slot, payload)

        bridge = ReceiptsBridge()
        with self.assertRaises(brief.Outcome):
            self.run_activity("20:00", "--post", bridge=bridge)
        for aid, remaining in [(101, 1), (102, 0)]:
            facts = self.run_activity("20:00", "--post", bridge=bridge)
            self.assertEqual((facts["activity"]["id"], facts["remaining_activities"]), (aid, remaining))
            self.assertTrue(facts["bridge"]["per_activity"])
        with self.assertRaises(brief.Outcome) as skipped:
            self.run_activity("20:10", "--post", bridge=bridge)
        self.assertEqual(skipped.exception.code, brief.EXIT_DONE)
        self.assertFalse(list(self.root.iterdir()))
