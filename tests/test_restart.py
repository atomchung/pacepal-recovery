"""`restart`: what the assistant checks when the user asks it to restart (the watch says it stopped)."""
import unittest

import support
import errors
import services

TZ = support.TZ
NOW = "2026-01-10T10:00:00+08:00"


class RejectedKeyGarmin(support.FakeGarmin):
    def heart_rate(self, day):
        raise errors.BriefError(errors.AUTH, "Garmin rejected the key")


class StatusFails(support.FakeBridge):
    def __init__(self, error):
        super().__init__(paired_at=1767000000)
        self.error = error

    def status(self):
        raise self.error


def no_token():
    raise errors.BriefError(errors.CONFIG, "no Wrist Bridge token", report="token_missing")


class RestartTest(support.CliCase):
    def setUp(self):
        super().setUp()
        self.bridge = support.FakeBridge(paired_at=1767000000)  # the watch synced after this pairing

    def setup_jobs(self, channel, trigger="cron"):
        return self.ok("setup", "--channel", channel, "--tz", TZ, "--trigger", trigger, "--wake", "07:00",
                       "--now", NOW)["required_triggers"]

    @staticmethod
    def rows(jobs, channel):
        """The host's listing: the evening job gives a row for bedtime and activity, a wake job for morning
        and activity (references/setup.md, Status)."""
        per_job = {"evening": ("bedtime", "activity"), "webhook": ("morning", "activity")}
        return [{"id": j["id"], "service": service, "channel": channel, "trigger": j["trigger"], "enabled": True,
                 **({"next_run": "2026-01-11T07:15:00+08:00"} if j["trigger"] == "schedule" else {})}
                for j in jobs for service in per_job.get(j["service"], (j["service"],))]

    def restart(self, rows, **kwargs):
        return self.ok("restart", "--jobs", "-", "--tz", TZ, "--now", NOW, stdin=rows, **kwargs)

    def check(self, out, name):
        return next(c for c in out["checks"] if c["check"] == name)

    def test_everything_in_place_reports_running(self):
        jobs = self.setup_jobs("watch", "webhook")
        out = self.restart(self.rows(jobs, "watch"))
        self.assertEqual(out["kind"], "restart_check")
        self.assertEqual([c["check"] for c in out["checks"]], ["jobs", "garmin", "bridge"])
        self.assertTrue(all(c["ok"] for c in out["checks"]), out["checks"])
        self.assertEqual(out["problems"], [])
        self.assertIn("next_steps", out)

    def test_missing_jobs_are_named_with_the_fix(self):
        jobs = self.setup_jobs("chat")
        out = self.restart([r for r in self.rows(jobs, "chat") if r["id"] != jobs[0]["id"]])
        jobs_check = self.check(out, "jobs")
        self.assertFalse(jobs_check["ok"])
        self.assertEqual(jobs_check["missing"], [jobs[0]["id"]])
        self.assertEqual(out["problems"], ["jobs"])
        self.assertTrue(any("setup" in step for step in out["next_steps"]))
        # A chat setup has no watch: no Bridge check.
        self.assertNotIn("bridge", [c["check"] for c in out["checks"]])

    def test_a_rejected_garmin_key_is_a_problem_and_the_rest_is_still_checked(self):
        jobs = self.setup_jobs("watch", "webhook")
        out = self.restart(self.rows(jobs, "watch"), garmin=RejectedKeyGarmin())
        garmin = self.check(out, "garmin")
        self.assertEqual((garmin["ok"], garmin["error"]), (False, errors.AUTH))
        self.assertTrue(self.check(out, "bridge")["ok"])
        self.assertEqual(out["problems"], ["garmin"])

    def test_a_watch_that_never_synced_since_pairing_is_a_problem(self):
        jobs = self.setup_jobs("watch", "webhook")
        for bridge in (support.FakeBridge(paired_at=1767000000, last_sync_at=None),
                       support.FakeBridge(paired_at=1767000000, last_sync_at=1766000000)):
            with self.subTest(last_sync_at=bridge.last_sync_at):
                out = self.restart(self.rows(jobs, "watch"), bridge=bridge)
                bridge_check = self.check(out, "bridge")
                self.assertEqual((bridge_check["ok"], bridge_check["watch_linked"]), (False, False))
                self.assertEqual(out["problems"], ["bridge"])
                self.assertTrue(any("Garmin Connect app" in step and "`pair`" in step for step in out["next_steps"]))

    def test_an_old_sync_leaves_the_link_unconfirmed_without_asking_to_pair_again(self):
        jobs = self.setup_jobs("watch", "webhook")
        now = support.epoch("2026-01-10T10:00:00")
        for minutes, state in ((5, "recent"), (35, "recent"), (60, "recent"), (61, "unconfirmed"), (60 * 30, "unconfirmed")):
            with self.subTest(minutes=minutes):
                bridge = support.FakeBridge(paired_at=1767000000, last_sync_at=now - minutes * 60)
                out = self.restart(self.rows(jobs, "watch"), bridge=bridge)
                found = self.check(out, "bridge")
                self.assertEqual(found["connection"]["state"], state)
                self.assertEqual(found["ok"], True if state == "recent" else None)
                steps = " ".join(out["next_steps"])
                self.assertIn("not confirmed", steps)
                # A recent sync says nothing about an installation made after it.
                self.assertEqual("If the user reinstalled PacePal or changed watches after" in steps, state == "recent")
                self.assertNotIn("`pair`", steps)
                self.assertEqual("say PacePal is running" in steps, state == "recent")

    def test_each_bridge_failure_names_its_own_fix(self):
        jobs = self.setup_jobs("watch", "webhook")
        cases = {
            "token_missing": (no_token, "Pair the watch again"),
            "auth": (StatusFails(errors.BriefError(errors.AUTH, "token refused")), "Pair the watch again"),
            "old_contract": (StatusFails(errors.BriefError(errors.CONFIG, "contract version 1")), "Run `update`"),
            "transient": (StatusFails(errors.BriefError(errors.TRANSIENT, "HTTP 503")), "could not be reached"),
        }
        for name, (bridge, fix) in cases.items():
            with self.subTest(name):
                out = self.restart(self.rows(jobs, "watch"), bridge=bridge)
                self.assertEqual(out["problems"], ["bridge"])
                self.assertFalse(self.check(out, "bridge")["ok"])
                self.assertIn(fix, out["next_steps"][0])

    def test_a_leftover_job_is_a_problem_with_its_fix(self):
        jobs = self.setup_jobs("watch", "webhook")
        rows = self.rows(jobs, "watch") + [{"id": "old-pacepal-morning", "service": "morning", "channel": "watch",
                                            "trigger": "schedule", "enabled": True,
                                            "next_run": "2026-01-11T07:15:00+08:00"}]
        out = self.restart(rows)
        jobs_check = self.check(out, "jobs")
        self.assertEqual((jobs_check["ok"], jobs_check["unexpected"]), (False, ["old-pacepal-morning"]))
        self.assertEqual(out["problems"], ["jobs"])
        self.assertTrue(any("`unexpected`" in step and "Delete" in step for step in out["next_steps"]))

    def test_a_job_on_an_older_jobs_version_is_a_problem_with_its_fix(self):
        jobs = self.setup_jobs("watch", "webhook")
        rows = self.rows(jobs, "watch")
        rows = [dict(r, jobs_version=services.JOBS_VERSION - 1 if r["id"] == jobs[0]["id"] else services.JOBS_VERSION)
                for r in rows]
        out = self.restart(rows)
        jobs_check = self.check(out, "jobs")
        self.assertEqual((jobs_check["ok"], jobs_check["outdated"]), (False, [jobs[0]["id"]]))
        self.assertTrue(any("`outdated`" in step and "Set up again after an update" in step
                            for step in out["next_steps"]))
        # A listing that leaves the version out is not judged; a version that is not a count is refused.
        self.assertEqual(self.check(self.restart(self.rows(jobs, "watch")), "jobs")["outdated"], [])
        code, refused = self.call("restart", "--jobs", "-", "--tz", TZ, "--now", NOW,
                                  stdin=[dict(rows[0], jobs_version="3")])
        self.assertEqual((code, refused["error"]["kind"]), (errors.exit_code(errors.CONFIG), errors.CONFIG))

    def test_without_a_job_listing_or_saved_setup_the_jobs_are_unknown(self):
        out = self.ok("restart", "--tz", TZ, "--now", NOW)
        self.assertIsNone(self.check(out, "jobs")["ok"])
        self.assertEqual(self.check(out, "jobs")["expected"], None)
        self.assertEqual(services.saved_setup(), None)


if __name__ == "__main__":
    unittest.main()
