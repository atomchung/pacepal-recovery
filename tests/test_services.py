"""Saved setup, host job listings and the gaps between them."""
import datetime as dt
import json
import stat
import unittest

import support
import commands
import errors
import services

TZ = support.TZ


class ServiceTest(support.CliCase):
    def services(self, *args, jobs=None):
        if jobs is None:
            return self.ok("services", *args)
        return self.ok("services", *args, "--jobs", "-", stdin=jobs)

    def setup_services(self, channel, *names, trigger="webhook"):
        return self.ok("setup", "--channel", channel, "--trigger", trigger, "--tz", TZ, "--wake", "07:00",
                       "--services", *names)

    def test_setup_distinguishes_wake_from_first_check_and_shared_journal(self):
        for tier, first in [("cron", "07:10"), ("timer", "06:55"), ("none", None)]:
            result = self.ok("setup", "--channel", "chat", "--trigger", tier, "--tz", TZ, "--wake", "06:55")
            timing = {"wake_reference": "06:55", "first_planned_check": first, "journal_with_morning": bool(first)}
            self.assertEqual(result["morning_timing"], timing)
            status = self.services("status")
            self.assertEqual(status["morning_timing"], timing)
            self.assertEqual("journal_schedule" in status, bool(first))

    def test_existing_jobs_without_local_preferences_and_missing_observations(self):
        self.assertEqual(self.services("status"),
                         {"kind": "service_status", "selection": None, "host_jobs": None, "gaps": None})
        self.assertEqual(self.services("status", jobs=[])["host_jobs"], [])
        self.assertFalse(list(self.root.iterdir()))

    def test_both_entries_resume_same_selection_without_pairing_or_enabling(self):
        for channel in ("chat", "watch"):
            config = self.setup_services(channel, "morning", "bedtime", "activity")["config"]
            self.assertEqual(config["schema_version"], services.SCHEMA_VERSION)
            selection = self.services("status")["selection"]
            self.assertEqual(selection["services"], ["morning", "bedtime", "activity"])
            self.assertEqual((selection["channel"], selection["trigger_tier"]), (channel, config["trigger_tier"]))
            self.assertIsNone(self.services("status")["host_jobs"])
            path = self.root / "services.json"
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            # Besides the selection, only setup progress evidence (no credentials or readings) is kept.
            saved = sorted(p for p in self.root.iterdir() if not p.name.endswith(".lock"))
            self.assertEqual(saved, [self.root / "onboarding.json", path])

    def test_a_setup_saved_without_a_schema_version_counts_as_no_saved_setup(self):
        (self.root / "services.json").write_text(json.dumps(
            {"channel": "watch", "timezone": TZ, "services": ["morning", "journal"], "trigger_tier": "cron"}),
            encoding="utf-8")
        self.assertIsNone(self.services("status")["selection"])
        self.assertEqual(self.services("status", jobs=[])["gaps"], [])
        # Without a saved selection, stopping one service would have to guess the others.
        code, out = self.call("teardown", "--service", "journal")
        self.assertEqual((code, out["error"]["kind"]), (errors.exit_code(errors.CONFIG), errors.CONFIG))
        self.assertIn("setup", out["error"]["message"])

    def test_a_broken_saved_setup_counts_as_none_except_in_services_status(self):
        for broken in ("{not json", json.dumps({"schema_version": services.SCHEMA_VERSION, "channel": "fax"})):
            with self.subTest(broken=broken[:12]):
                (self.root / "services.json").write_text(broken, encoding="utf-8")
                # A withdraw without the Bridge token fails with the token error, not a crash.
                code, out = self.call("morning", "--withdraw", "--tz", TZ, factories=False)
                self.assertEqual((code, out["error"]["kind"]), (errors.exit_code(errors.CONFIG), errors.CONFIG))
                self.assertIn("Wrist Bridge token", out["error"]["message"])
                code, out = self.call("services", "status")
                self.assertEqual((code, out["error"]["kind"]), (errors.exit_code(errors.CONFIG), errors.CONFIG))
                self.assertIn("setup", out["error"]["message"])
                code, out = self.call("teardown", "--service", "journal")
                self.assertEqual((code, out["error"]["kind"]), (errors.exit_code(errors.CONFIG), errors.CONFIG))
                # setup replaces it.
                self.setup_services("chat", "morning")
                self.assertEqual(self.services("status")["selection"]["channel"], "chat")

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
            code, out = self.call("services", "status", "--jobs", str(path))
            self.assertEqual((code, out["status"]), (errors.exit_code(errors.CONFIG), "error"))
            self.assertNotIn("private.invalid", json.dumps(out))

    def test_watch_morning_without_a_webhook_job_or_a_scheduled_run_is_a_gap(self):
        self.setup_services("watch", "morning", "activity")
        hourly = {"id": "morning-07", "service": "morning", "channel": "watch", "trigger": "schedule",
                  "enabled": True, "next_run": "2030-01-02T07:00:00+08:00"}
        webhook = {"id": "pacepal-wake", "service": "morning", "channel": "watch", "trigger": "webhook", "enabled": True}
        no_webhook = [{"service": "morning", "channel": "watch", "missing": "webhook"}]
        no_schedule = [{"service": "morning", "channel": "watch", "missing": "schedule"}]
        for rows, expected in (([], no_webhook + no_schedule), ([hourly], no_webhook),
                               ([hourly, dict(webhook, enabled=False)], no_webhook),
                               ([webhook], no_schedule), ([webhook, dict(hourly, enabled=False)], no_schedule),
                               ([hourly, webhook], [])):
            with self.subTest(rows=[r["id"] + str(r["enabled"]) for r in rows]):
                self.assertEqual(self.services("status", jobs=rows)["gaps"], expected)
        self.assertIsNone(self.services("status")["gaps"])
        # Timer and cron hosts need only a scheduled morning run.
        for tier in ("timer", "cron"):
            self.setup_services("watch", "morning", "activity", trigger=tier)
            with self.subTest(tier=tier):
                self.assertEqual(self.services("status", jobs=[])["gaps"], no_schedule)
        # Chat delivery has no watch card to wait for, and a host without a saved setup has nothing
        # to compare: run setup first.
        self.setup_services("chat", "morning")
        self.assertEqual(self.services("status", jobs=[])["gaps"], [])
        (self.root / "services.json").unlink()
        self.assertEqual(self.services("status", jobs=[hourly])["gaps"], [])

    def test_status_uses_only_future_enabled_schedules_in_the_selected_channel(self):
        selected = {"channel": "watch", "services": ["morning", "bedtime", "journal"], "timezone": TZ}
        now = dt.datetime.fromisoformat("2030-01-01T05:32:00+00:00")
        row = {"service": "morning", "channel": "watch", "trigger": "schedule", "enabled": True,
               "next_run": "2030-01-01T06:05:00Z"}
        jobs = [dict(row, next_run="2030-01-01T10:00:00Z"), row,
                dict(row, next_run="2030-01-01T13:32:00+08:00"),
                dict(row, next_run="2030-01-01T13:30:00+08:00"),
                dict(row, next_run="2030-01-01T13:33:00+08:00", enabled=False),
                dict(row, next_run="2030-01-01T13:34:00+08:00", channel="chat"),
                dict(row, next_run="2030-01-01T13:35:00+08:00", trigger="hook"),
                dict(row, trigger="webhook", next_run=None),
                dict(row, service="activity"), dict(row, service="bedtime", enabled=False)]
        self.assertEqual(services.next_runs_local(jobs, selected, now),
                         {"morning": "2030-01-01T14:05:00+08:00"})

    def test_status_reports_actual_checks_per_service_and_journal_only_in_chat(self):
        self.setup_services("watch", "morning", "bedtime", "activity", "journal", trigger="cron")
        row = {"id": "pacepal-evening", "channel": "watch", "trigger": "schedule",
               "enabled": True, "next_run": "2099-01-01T16:05:00Z"}
        status = self.services("status", jobs=[dict(row, service=s) for s in ("bedtime", "activity")])
        self.assertEqual(status["next_run_local"], {"bedtime": "2099-01-02T00:05:00+08:00",
                                                    "activity": "2099-01-02T00:05:00+08:00"})
        self.assertEqual(status["journal_delivery"], "chat_only")
        self.assertEqual(self.services("status", jobs=[])["next_run_local"], {})
        self.assertNotIn("next_run_local", self.services("status"))
        self.setup_services("watch", "morning", trigger="cron")
        self.assertNotIn("journal_delivery", self.services("status", jobs=[]))

    def test_morning_coverage_is_independent_of_the_evening_job(self):
        self.setup_services("watch", "morning", "bedtime", "activity", "journal", trigger="cron")
        status = self.services("status", jobs=[])
        self.assertEqual(status["selected_service_count"], 4)
        purpose = status["expected_jobs"][0]["purpose"]
        for phrase in ("bedtime card", "completed workouts", "journal questions in chat"):
            self.assertIn(phrase, purpose)
        self.setup_services("chat", "morning", "bedtime", trigger="cron")
        chat = self.services("status", jobs=[])["expected_jobs"][0]["purpose"]
        for phrase in ("bedtime card", "completed workouts", "journal questions"):
            self.assertNotIn(phrase, chat)

    def test_status_compares_host_jobs_with_the_jobs_the_setup_expects(self):
        self.setup_services("watch", "morning", "bedtime", trigger="cron")
        expected = self.services("status")["expected_jobs"]
        ids = [job["id"] for job in expected]
        self.assertEqual(ids[-1], "pacepal-evening")
        self.assertGreater(len(ids), 3)  # several fixed morning checks on a cron host
        self.assertTrue(all(job["purpose"] for job in expected))
        row = {"service": "morning", "channel": "watch", "trigger": "schedule", "enabled": True,
               "next_run": "2030-01-02T07:15:00+08:00"}
        rows = [dict(row, id=i) for i in ids[:-1]]
        rows += [dict(row, id="pacepal-evening", service="bedtime", enabled=False), dict(row, id="old-job")]
        status = self.services("status", jobs=rows)
        self.assertEqual(status["expected_morning_schedule"], {"checks_per_day": len(ids) - 1,
                                                               "daily_reading_limit": 1})
        self.assertEqual(status["job_check"],
                         {"missing": [], "disabled": ["pacepal-evening"], "unexpected": ["old-job"],
                          "outdated": []})
        self.assertEqual(self.services("status", jobs=rows[1:2])["job_check"]["missing"],
                         [i for i in ids if i != ids[1]])
        self.assertNotIn("job_check", self.services("status"))

    def test_expected_check_count_is_independent_of_actual_jobs(self):
        self.setup_services("watch", "morning", trigger="cron")
        saved = self.services("status")
        row = {"id": saved["expected_jobs"][0]["id"], "service": "activity", "channel": "chat",
               "trigger": "schedule", "enabled": True, "next_run": "2030-01-02T07:15:00+08:00"}
        status = self.services("status", jobs=[row, dict(row, service="morning", channel="watch", enabled=False)])
        self.assertEqual(status["expected_morning_schedule"], saved["expected_morning_schedule"])
        self.assertTrue(status["gaps"])
        self.setup_services("watch", "morning", trigger="timer")
        self.assertNotIn("expected_morning_schedule", self.services("status", jobs=[]))

    def test_watch_evidence_hides_card_copy(self):
        status = {"cards": {"day": {"ver": 3, "for_date": "2030-01-02", "views": 0, "detail": "private"}},
                  "activity_receipts": [{"for_date": "2030-01-02", "delivery_key": k} for k in ("a", "b")]}
        result = commands.watch_receipts(status)
        self.assertEqual(result["activity_receipts_by_date"], {"2030-01-02": 2})
        self.assertEqual(result["card_receipts"]["day"]["views"], 0)
        self.assertNotIn("private", str(result))
        self.assertEqual(result["card_receipts"]["day"]["watch_receipt"], "unconfirmed")
        status["last_sync_at"] = 1893542400
        self.assertEqual(commands.watch_receipts(status)["card_receipts"]["day"]["watch_receipt"], "unconfirmed")
        status["cards"]["day"]["views"] = 1
        self.assertEqual(commands.watch_receipts(status)["card_receipts"]["day"]["watch_receipt"], "view_reported")


if __name__ == "__main__":
    unittest.main()
