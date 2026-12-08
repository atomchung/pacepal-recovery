"""Tests for deterministic `brief.py setup`, `run`, and `teardown` entrypoints (#89, #88, #84)."""
import datetime as dt
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo

import test_brief as fixtures
import test_morning_sleep as morning_fixtures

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
        env = patch.dict(os.environ, {"GARMIN_BRIEF_STATE_DIR": root.name}, clear=True)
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
        self.assertEqual([t["command"] for t in res["required_triggers"]], [
            "python3 scripts/brief.py run morning",
            "python3 scripts/brief.py run evening",
            "python3 scripts/brief.py run webhook --payload -",
        ])

        # Tier 2: timer (2 jobs, dynamic_retry on morning)
        res_timer = self._call(
            ["setup", "--channel", "watch", "--tz", TZ, "--trigger", "timer", "--wake", "07:30"],
        )
        self.assertEqual(len(res_timer["required_triggers"]), 2)
        self.assertTrue(res_timer["required_triggers"][0]["dynamic_retry"])

        # Tier 3: cron (smart checkpoints: 07:45, 09:00, 18:00 + 20:00 evening = 4 jobs, not 13)
        res_cron = self._call(
            ["setup", "--channel", "watch", "--tz", TZ, "--trigger", "cron", "--wake", "07:30"],
        )
        times = [t["time_local"] for t in res_cron["required_triggers"]]
        self.assertEqual(times, ["07:45", "09:00", "18:00", "20:00"])

        # Tier 4: none (0 triggers)
        res_none = self._call(
            ["setup", "--channel", "watch", "--tz", TZ, "--trigger", "none", "--wake", "07:30"],
        )
        self.assertEqual(res_none["required_triggers"], [])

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

        full = self._call(["teardown", "--all"], bridge=bridge)
        self.assertFalse(full["webhook_still_needed"])
        self.assertEqual(full["webhook_action"], "removed")
        self.assertEqual(bridge.wake_calls, [("", None)])
        self.assertFalse((self.root / "services.json").exists())


if __name__ == "__main__":
    unittest.main()
