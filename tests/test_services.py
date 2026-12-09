"""Check both onboarding entries, private selection and current host evidence."""
import io
import json
import os
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import patch

import test_brief as fixtures

brief = fixtures.brief


class ServiceTest(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.root = Path(root.name)
        env = patch.dict(os.environ, {"GARMIN_BRIEF_STATE_DIR": root.name}, clear=True)
        env.start()
        self.addCleanup(env.stop)

    def services(self, *args):
        return brief.run(brief.parse_args(["services", *args]))

    def test_existing_jobs_without_local_preferences_and_missing_observations(self):
        self.assertEqual(self.services("status"),
                         {"kind": "service_status", "selection": None, "host_jobs": None, "gaps": None})
        with patch("sys.stdin", io.StringIO("[]")):
            self.assertEqual(self.services("status", "--jobs", "-")["host_jobs"], [])
        self.assertFalse(list(self.root.iterdir()))

    def setup(self, channel, *names, trigger="webhook"):
        return brief.run(brief.parse_args(["setup", "--channel", channel, "--trigger", trigger, "--tz", "Asia/Taipei",
                                           "--wake", "07:00", "--services", *names]))

    def test_both_entries_resume_same_selection_without_pairing_or_enabling(self):
        for channel in ("chat", "watch"):
            config = self.setup(channel, "morning", "bedtime", "activity")["config"]
            selection = self.services("status")["selection"]
            self.assertEqual(selection["services"], ["morning", "bedtime", "activity"])
            self.assertEqual((selection["channel"], selection["trigger_tier"]), (channel, config["trigger_tier"]))
            self.assertIsNone(self.services("status")["host_jobs"])
            path = self.root / "services.json"
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            # Besides the selection, only setup progress evidence (no credentials or readings) is kept.
            self.assertEqual(sorted(self.root.iterdir()), [self.root / "onboarding.json", path])

    def test_actual_scheduler_rows_only_and_private_fields_removed(self):
        job = {"id": "test-1", "service": "activity", "channel": "watch", "trigger": "webhook",
               "enabled": True, "prompt": "private"}
        schedule = dict(job, id="test-2", service="bedtime", trigger="schedule",
                        next_run="2030-01-02T19:00:00+08:00")
        path = self.root / "jobs.json"
        path.write_text(json.dumps([job, schedule, dict(schedule, id="paused", enabled=False, next_run=None)]))
        rows = self.services("status", "--jobs", str(path))["host_jobs"]
        self.assertEqual([r["enabled"] for r in rows], [True, True, False])
        self.assertNotIn("private", str(rows))
        for bad in ({}, dict(schedule, enabled="false"), dict(schedule, next_run="08:00"),
                    dict(job, id="https://private.invalid/secret")):
            path.write_text(json.dumps([bad]))
            with self.assertRaises(brief.Outcome) as err:
                self.services("status", "--jobs", str(path))
            self.assertEqual(err.exception.code, 2)

    def test_watch_morning_without_a_webhook_job_or_a_scheduled_run_is_a_gap(self):
        self.setup("watch", "morning", "activity")
        hourly = {"id": "morning-07", "service": "morning", "channel": "watch", "trigger": "schedule",
                  "enabled": True, "next_run": "2030-01-02T07:00:00+08:00"}
        webhook = {"id": "pacepal-wake", "service": "morning", "channel": "watch", "trigger": "webhook", "enabled": True}
        no_webhook = [{"service": "morning", "channel": "watch", "missing": "webhook"}]
        no_schedule = [{"service": "morning", "channel": "watch", "missing": "schedule"}]
        for rows, expected in (([], no_webhook + no_schedule), ([hourly], no_webhook),
                               ([hourly, dict(webhook, enabled=False)], no_webhook),
                               ([webhook], no_schedule), ([webhook, dict(hourly, enabled=False)], no_schedule),
                               ([hourly, webhook], [])):
            with self.subTest(rows=[r["id"] + str(r["enabled"]) for r in rows]), patch("sys.stdin", io.StringIO(json.dumps(rows))):
                self.assertEqual(self.services("status", "--jobs", "-")["gaps"], expected)
        self.assertIsNone(self.services("status")["gaps"])
        # Timer and cron hosts need only a scheduled morning run.
        for tier in ("timer", "cron"):
            self.setup("watch", "morning", "activity", trigger=tier)
            with self.subTest(tier=tier), patch("sys.stdin", io.StringIO("[]")):
                self.assertEqual(self.services("status", "--jobs", "-")["gaps"], no_schedule)
        # Chat delivery has no watch card to wait for, and a host without a saved setup has nothing
        # to compare: run setup first.
        self.setup("chat", "morning")
        with patch("sys.stdin", io.StringIO("[]")):
            self.assertEqual(self.services("status", "--jobs", "-")["gaps"], [])
        (self.root / "services.json").unlink()
        with patch("sys.stdin", io.StringIO(json.dumps([hourly]))):
            self.assertEqual(self.services("status", "--jobs", "-")["gaps"], [])

    def test_watch_evidence_hides_card_copy_and_distinguishes_old_bridge(self):
        status = {"cards": {"day": {"ver": 3, "for_date": "2030-01-02", "views": 0, "detail": "private"}},
                  "activity_receipts": [{"for_date": "2030-01-02", "delivery_key": k} for k in ("a", "b")]}
        result = brief.watch_receipts(status)
        self.assertEqual(result["activity_receipts_by_date"], {"2030-01-02": 2})
        self.assertEqual(result["card_receipts"]["day"]["views"], 0)
        self.assertNotIn("private", str(result))
        self.assertIsNone(brief.watch_receipts({})["activity_receipts_by_date"])
