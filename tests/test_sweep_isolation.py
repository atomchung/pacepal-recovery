"""An extra check a job runs after its own step (a sweep) never costs the job its own card.

A transient Garmin failure in the sweep is recorded and dropped; a refused Garmin key still stops
the run and hands out the one job_blocked notice."""
import json
import unittest

import support
import errors
import services
from support import DAY, NIGHTS, TZ, FakeBridge, FakeGarmin


def bad_gateway():
    return errors.BriefError(errors.TRANSIENT, "Garmin returned HTTP 502")


def key_refused():
    return errors.BriefError(errors.AUTH, "Garmin refused the Personal API key (HTTP 401); check or recreate the key",
                             http_status=401, report="garmin_key_rejected")


def midday_workout():
    return {"activityId": 25378837104, "activityName": "Back Strength", "startTimeLocal": f"{DAY} 12:32:00",
            "startTimeGMT": f"{DAY} 04:32:00", "elapsedDuration": 3720, "duration": 3720, "averageHR": 84,
            "activityType": {"typeKey": "strength_training"}}


class SleepFailsGarmin(FakeGarmin):
    """Sleep reads fail; everything else answers."""

    def __init__(self, error, **kwargs):
        super().__init__(**kwargs)
        self.error = error

    def sleep_nights(self, start, end):
        self.requests += 1
        raise self.error


class SweepIsolationTest(support.CliCase):
    def run_job(self, slot, channel="watch", services_=("morning", "bedtime", "activity"), now="08:00",
                stdin=None, trigger="cron", **kwargs):
        return self.call("run", slot, "--jobs-version", str(services.JOBS_VERSION), "--channel", channel,
                         "--trigger", trigger, "--tz", TZ, "--services", *services_, "--now", f"{DAY}T{now}",
                         stdin=stdin, **kwargs)

    def wake(self, reason, now, garmin, bridge=None):
        event = json.dumps({"reason": reason, "at": 1768020000})
        return self.run_job("webhook", now=now, stdin=event, trigger="webhook", garmin=garmin,
                            bridge=bridge or FakeBridge())

    @staticmethod
    def kinds(out):
        return [t["kind"] for t in out["tasks"]]

    def assert_dropped(self, out, slot, kind=errors.TRANSIENT):
        errors_seen = [a for a in out["actions_taken"] if a.get("result") == "error"]
        self.assertEqual([(a["step"], a["kind"]) for a in errors_seen], [(slot, kind)], out["actions_taken"])

    def test_watch_morning_card_survives_a_failed_workout_sweep(self):
        code, out = self.run_job("morning", garmin=FakeGarmin(nights=NIGHTS, activities_error=bad_gateway()))
        self.assertEqual(code, 0, out)
        self.assertEqual(self.kinds(out), ["morning_card"])
        self.assert_dropped(out, "activity")

    def test_chat_morning_summary_survives_a_failed_workout_sweep(self):
        code, out = self.run_job("morning", channel="chat", services_=("morning", "activity"),
                                 garmin=FakeGarmin(nights=NIGHTS, activities_error=bad_gateway()))
        self.assertEqual(code, 0, out)
        self.assertEqual(self.kinds(out), ["morning_chat"])
        self.assert_dropped(out, "activity")

    def test_chat_morning_sweep_hands_out_a_finished_workout(self):
        out = self.ok("run", "morning", "--jobs-version", str(services.JOBS_VERSION), "--channel", "chat",
                      "--trigger", "cron", "--tz", TZ, "--services", "morning", "activity", "--now", f"{DAY}T14:40",
                      garmin=FakeGarmin(nights=NIGHTS, acts=[midday_workout()]))
        self.assertEqual(self.kinds(out), ["morning_chat", "activity_chat"])

    def test_step_goal_refresh_survives_a_failed_workout_sweep(self):
        bridge = FakeBridge(cards={"morning": {"for_date": DAY, "ver": 5, "headline": "Easy day"}})
        code, out = self.wake("step_goal", "15:00", FakeGarmin(nights=NIGHTS, activities_error=bad_gateway()), bridge)
        self.assertEqual(code, 0, out)
        self.assertEqual(self.kinds(out), ["morning_refresh"])
        self.assert_dropped(out, "activity")

    def test_workout_review_survives_a_failed_morning_catchup(self):
        garmin = SleepFailsGarmin(bad_gateway(), nights=NIGHTS, acts=[midday_workout()])
        code, out = self.wake("activity_completed", "14:00", garmin)
        self.assertEqual(code, 0, out)
        self.assertEqual(self.kinds(out), ["activity_card"])
        self.assert_dropped(out, "morning")

    def test_a_refused_garmin_key_in_the_sweep_still_stops_the_run(self):
        code, out = self.run_job("morning", garmin=FakeGarmin(nights=NIGHTS, activities_error=key_refused()))
        self.assertEqual(code, 0, out)
        self.assertEqual(self.kinds(out), ["job_blocked"])
        self.assertEqual(self.task(out, "job_blocked")["evidence"]["reason"], "garmin_key_rejected")

    def test_a_refused_garmin_key_in_the_morning_catchup_still_stops_the_run(self):
        garmin = SleepFailsGarmin(key_refused(), nights=NIGHTS, acts=[midday_workout()])
        code, out = self.wake("activity_completed", "14:00", garmin)
        self.assertEqual(code, 0, out)
        self.assertEqual(self.kinds(out), ["job_blocked"])


if __name__ == "__main__":
    unittest.main()
