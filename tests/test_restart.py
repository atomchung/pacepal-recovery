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


class RestartTest(support.CliCase):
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

    def test_without_a_job_listing_or_saved_setup_the_jobs_are_unknown(self):
        out = self.ok("restart", "--tz", TZ, "--now", NOW)
        self.assertIsNone(self.check(out, "jobs")["ok"])
        self.assertEqual(self.check(out, "jobs")["expected"], None)
        self.assertEqual(services.saved_setup(), None)


if __name__ == "__main__":
    unittest.main()
