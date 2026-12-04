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
        self.assertEqual(self.services("status"), {"kind": "service_status", "selection": None, "host_jobs": None})
        with patch("sys.stdin", io.StringIO("[]")):
            self.assertEqual(self.services("status", "--jobs", "-")["host_jobs"], [])
        self.assertFalse(list(self.root.iterdir()))

    def test_both_entries_resume_same_selection_without_pairing_or_enabling(self):
        for channel in ("chat", "watch"):
            selected = self.services("select", "morning", "bedtime", "activity", "--channel", channel, "--tz", "Asia/Taipei")
            self.assertEqual(selected["selection"]["services"], ["morning", "bedtime", "activity"])
            self.assertEqual(self.services("status")["selection"], selected["selection"])
            self.assertIsNone(self.services("status")["host_jobs"])
            path = self.root / "services.json"
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            self.assertEqual(list(self.root.iterdir()), [path])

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

    def test_watch_evidence_hides_card_copy_and_distinguishes_old_bridge(self):
        status = {"cards": {"day": {"ver": 3, "for_date": "2030-01-02", "views": 0, "detail": "private"}},
                  "activity_receipts": [{"for_date": "2030-01-02", "delivery_key": k} for k in ("a", "b")]}
        result = brief.watch_receipts(status)
        self.assertEqual(result["activity_receipts_by_date"], {"2030-01-02": 2})
        self.assertEqual(result["card_receipts"]["day"]["views"], 0)
        self.assertNotIn("private", str(result))
        self.assertIsNone(brief.watch_receipts({})["activity_receipts_by_date"])
