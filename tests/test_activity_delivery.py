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
    return {"activityId": aid, "startTimeLocal": f"{DAY} {time}:00", "duration": 1800, "elapsedDuration": 1800,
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

    def test_missing_per_activity_receipts_blocks_final_write(self):
        bridge = fixtures.FakeBridge()
        with patch.object(bridge, "status", return_value={"card_contract": 2}):
            with self.assertRaises(brief.Outcome) as missing:
                self.run_activity("09:00", "--post", "--activity-id", "101", "--coach-detail", "Walk.", bridge=bridge)
            self.assertEqual(missing.exception.code, brief.EXIT_NETWORK)
            self.assertFalse(bridge.put_calls)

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

    def test_bedtime_preview_checks_night_and_exact_expiry_even_if_bridge_retains_card(self):
        self.garmin = fixtures.FullFakeGarmin(acts=[dict(workout(101, "00:00", "running"),
                                                        duration=600, elapsedDuration=600)])
        prior = (dt.date.fromisoformat(DAY) - dt.timedelta(days=1)).isoformat()
        expiry = int(dt.datetime.fromisoformat(DAY + "T00:45+08:00").timestamp())
        target = {"ver": 7, "headline": "IN BED BY 00:45", "detail": "Lights out by 00:45."}
        night = dict(target, state="bedtime", for_date=prior, expires_at=expiry)
        for clock, card, expected in (
            ("00:20", night, target), ("00:45", night, None),
            ("00:20", dict(night, for_date=DAY), None),
            ("00:20", dict(night, state="easy"), None),
            ("00:20", None, None),
        ):
            with self.subTest(clock=clock, card=card):
                bridge = fixtures.FakeBridge(cards={"bedtime": card})
                out = self.run_activity(clock, "--post", "--preview", bridge=bridge)
                self.assertEqual(out["bedtime_context"], expected)
                self.assertEqual(bridge.put_calls, [])
                self.assertEqual(bridge.checkin_calls, [])

    def test_remaining_session_requires_a_valid_final_review(self):
        final = ("--post", "--activity-id", "101", "--coach-detail", "Walk tonight.")
        for args in (("--post",), ("--preview",), (*final, "--preview"), (*final, "--withdraw")):
            with self.subTest(args=args), self.assertRaises(brief.Outcome) as err:
                self.run_activity("09:00", *args, "--coach-plan", "Walk")
            self.assertEqual(err.exception.code, brief.EXIT_CONFIG)
        for title in (" ", "a" * 73, "Walk\nRun"):
            with self.subTest(title=title), self.assertRaises(brief.Outcome) as err:
                self.run_activity("09:00", *final, "--coach-plan", title)
            self.assertEqual(err.exception.code, brief.EXIT_CONFIG)

    def next_session_post(self, plan_text):
        """Post a review of the 08:00 strength session with the 19:00 run confirmed as the next plan."""
        plan = {"version": 1, "sessions": [
            {"date": DAY, "sport": "strength", "intensity": "moderate", "title": "Lift", "watch_plan": "Lift"},
            {"date": DAY, "sport": "run", "intensity": "easy", "title": "Easy run", "watch_plan": "Easy run",
             "start_time": "19:00"}]}
        plan_path = self.root / "plan.json"
        plan_path.write_text(__import__("json").dumps(plan), encoding="utf-8")
        expires = int(dt.datetime.fromisoformat(DAY + "T23:59+08:00").timestamp())
        bridge = fixtures.FakeBridge(cards={"morning": {"for_date": DAY, "expires_at": expires, "state": "easy",
                                                         "tone": "good", "detail": "Keep it easy."}})
        with patch.dict(os.environ, {"GARMIN_COACH_PLAN": str(plan_path)}):
            return bridge, self.run_activity("09:00", "--post", "--activity-id", "101", "--coach-detail", "Nice work.",
                                             "--coach-plan", plan_text, bridge=bridge)

    def test_activity_plan_limit_counts_the_label_and_time(self):
        # "Next: 19:00 " adds 12 characters, so 68 plain characters fill the 80-character English page.
        bridge, _ = self.next_session_post("a" * 68)
        self.assertEqual(bridge.put_calls[0][1]["plan"], "Next: 19:00 " + "a" * 68)
        with self.assertRaises(brief.Outcome) as err:
            self.next_session_post("a" * 69)
        self.assertEqual(err.exception.code, brief.EXIT_CONFIG)
        self.assertIn("--coach-plan has 81 characters; text without Chinese fits one watch page at 80 characters",
                      err.exception.reason)

    def test_preview_is_read_only_and_coach_text_stays_bound_to_the_selected_id(self):
        class ReviewBridge(fixtures.FakeBridge):
            token = "synthetic-only"
            def status(self):
                return dict(super().status(), activity_receipts=[])

        expires = int(dt.datetime.fromisoformat(DAY + "T23:59+08:00").timestamp())
        bridge = ReviewBridge(cards={"morning": {"for_date": DAY, "expires_at": expires, "state": "rest", "tone": "alert",
                                                   "detail": "An earlier recovery summary", "views": 9}})
        flags = ("--post", "--preview")
        first = self.run_activity("20:00", *flags, bridge=bridge)
        self.assertEqual((first["status"], first["activity"]["id"]), ("preview", 101))
        self.assertEqual(first["morning_context"], {"state": "rest", "tone": "alert",
                                                     "detail": "An earlier recovery summary"})
        self.assertEqual(bridge.checkin_calls, [])
        self.assertEqual(bridge.put_calls, [])
        self.assertFalse(list(self.root.iterdir()))
        stale_routine = self.run_activity("09:00", "--post", "--force", bridge=bridge)
        self.assertEqual((stale_routine["status"], stale_routine["activity"]["id"]), ("awaiting_agent", 101))
        self.assertEqual((bridge.put_calls, bridge.checkin_calls), ([], []))
        self.garmin._acts.append(workout(100, "07:00", "walking"))
        message = "You logged 30 minutes of strength this morning."
        posted = self.run_activity("09:00", "--post", "--activity-id", "101", "--coach-detail", message, bridge=bridge)
        self.assertEqual(posted["activity"]["id"], 101)
        self.assertEqual(bridge.put_calls[0][1]["detail"], message)
        self.assertEqual(posted["remaining_activities"], 1)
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
        awaiting = [("day", "awaiting_activity")]
        self.assertEqual([(c["slot"], c["result"]) for c in bridge.checkin_calls], awaiting)
        for suffix in [("--coach-detail", "an unbound note"), ("--activity-id", "bad"),
                       ("--activity-id", "1", "--coach-detail", "x" * 121),
                       ("--activity-id", "1", "--coach-detail", "invalid\nline"),
                       ("--activity-id", "1", "--coach-detail", "🥾")]:
            with self.subTest(flags=suffix), self.assertRaises(brief.Outcome) as invalid:
                self.run_activity("20:00", "--post", *suffix, bridge=bridge)
            self.assertEqual(invalid.exception.code, brief.EXIT_CONFIG)
        self.assertFalse(bridge.put_calls)
        self.assertEqual([(c["slot"], c["result"]) for c in bridge.checkin_calls], awaiting)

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
                if payload.get("record_only"):
                    return {"disposition": "recorded", "duplicate": False}
                return super().put_card(slot, payload)

        bridge = ReceiptsBridge()
        with self.assertRaises(brief.Outcome):
            self.run_activity("20:00", "--post", "--activity-id", "101", "--record-only", bridge=bridge)
        for aid, remaining in [(101, 1), (102, 0)]:
            facts = self.run_activity("20:00", "--post", "--activity-id", str(aid), "--record-only", bridge=bridge)
            self.assertEqual((facts["activity"]["id"], facts["remaining_activities"]), (aid, remaining))
            self.assertTrue(facts["bridge"]["per_activity"])
        # Every synced workout is handled: a later wake (a second workout not yet in Garmin) reports
        # awaiting_activity so Bridge can keep the post-workout wait open.
        with self.assertRaises(brief.Outcome) as skipped:
            self.run_activity("20:10", "--post", bridge=bridge)
        self.assertEqual(skipped.exception.code, brief.EXIT_LATER)
        self.assertEqual(bridge.checkin_calls[-1]["result"], "awaiting_activity")
        self.assertFalse(list(self.root.iterdir()))

    def test_completion_time_uses_actual_elapsed_or_explicit_utc_end(self):
        now = dt.datetime.fromisoformat(f"{DAY}T10:00:00+08:00")
        start = now.replace(hour=8)
        expected = int(start.timestamp()) + 3600
        self.assertEqual(brief.activity_end_epoch({"elapsedDuration": 3600, "duration": 500}, start, now), expected)
        self.assertEqual(brief.activity_end_epoch({"endTimeGMT": DAY + "T01:00:00Z"}, start, now), expected)
        for item in ({"duration": 3600}, {"movingDuration": 3600}, {"elapsedDuration": -1},
                     {"elapsedDuration": 999999}, {"endTimeGMT": "invalid"}, {"elapsedDuration": float("nan")}):
            with self.subTest(item=item):
                self.assertIsNone(brief.activity_end_epoch(item, start, now))

    def test_previous_night_activity_uses_completion_date_without_replaying_older_records(self):
        self.garmin._acts = [dict(workout(103, "23:45", "running"), startTimeLocal="2026-01-09 23:45:00"),
                             dict(workout(104, "19:00", "running"), startTimeLocal="2026-01-09 19:00:00")]
        facts = self.run_activity("00:20", "--preview")
        self.assertEqual((facts["activity"]["id"], facts["date"], facts["remaining_activities"]), (103, DAY, 0))

    def test_old_bridge_can_preview_but_cannot_silently_drop_ordering(self):
        bridge = fixtures.FakeBridge()
        with patch.object(bridge, "status", return_value={"activity_receipts": []}):
            bridge.token = "synthetic"
            self.assertEqual(self.run_activity("09:00", "--post", "--preview", bridge=bridge)["status"], "preview")
            with self.assertRaises(brief.Outcome) as outdated:
                self.run_activity("09:00", "--post", "--activity-id", "101", "--coach-detail", "Walk.", bridge=bridge)
            self.assertEqual(outdated.exception.code, brief.EXIT_CONFIG)
        self.assertEqual(bridge.put_calls, [])

    def test_no_action_undated_and_expired_are_recorded_without_display(self):
        class RecordingBridge(fixtures.FakeBridge):
            token = "synthetic"
            def status(self):
                return dict(super().status(), activity_receipts=[])

            def put_card(self, slot, payload):
                self.put_calls.append((slot, payload))
                return {"disposition": "recorded", "duplicate": False}

        for at, extra, elapsed in (("09:00", ("--record-only",), 1800), ("09:00", ("--coach-detail", "Walk."), None),
                                   ("12:00", ("--coach-detail", "Walk."), 1800)):
            with self.subTest(at=at, elapsed=elapsed):
                bridge = RecordingBridge()
                self.rows[0]["elapsedDuration"] = elapsed
                result = self.run_activity(at, "--post", "--activity-id", "101", *extra, bridge=bridge)
                self.assertEqual((result["status"], result["bridge"]["action"]), ("record_only", "record_only"))
                payload = bridge.put_calls[0][1]
                self.assertTrue(payload["record_only"])
                self.assertNotIn("detail", payload)
                self.assertEqual("activity_end_at" in payload, elapsed is not None)
                self.assertNotIn("ver", result["bridge"])

    def test_only_explicit_night_action_gets_short_end_bound(self):
        bridge = fixtures.FakeBridge()
        bridge.token = "synthetic"
        status = dict(bridge.status(), activity_receipts=[])
        with patch.object(bridge, "status", return_value=status):
            flags = ["--post", "--activity-id", "102", "--coach-detail", "Cool down now."]
            normal = self.run_activity("19:40", *flags, bridge=bridge)["bridge"]["card"]
            self.assertNotIn("night_action", normal)
            urgent = self.run_activity("19:40", *flags, "--night-action", bridge=bridge)["bridge"]["card"]
            self.assertTrue(urgent["night_action"])
            self.assertEqual(urgent["expires_at"] - urgent["activity_end_at"], 30 * 60)
            for reason in ("held", "superseded"):
                with patch.object(bridge, "put_card", return_value={"disposition": reason, "duplicate": False}):
                    result = self.run_activity("19:40", *flags, bridge=bridge)
                    self.assertEqual(result["bridge"]["disposition"], reason)
                    self.assertNotIn("ver", result["bridge"])
