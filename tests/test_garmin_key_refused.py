"""A refused Garmin key stops the run as an auth error; it never reads as a day without workouts."""
import datetime as dt
import unittest

import support
import errors
import evidence
from support import TZ

DAY = support.DAY


def refused():
    return errors.BriefError(errors.AUTH, "Garmin refused the Personal API key (HTTP 401); check or recreate the key",
                             http_status=401, report="garmin_key_rejected")


class RefusingGarmin(support.FakeGarmin):
    """Every read fails: the key was revoked or recreated."""

    def __init__(self, error):
        super().__init__(activities_error=error)
        self.error = error

    def summary(self, day):
        self.requests += 1
        raise self.error


class EvidenceHelpersTest(unittest.TestCase):
    now = dt.datetime.fromisoformat(f"{DAY}T12:00").replace(tzinfo=dt.timezone(dt.timedelta(hours=8)))

    def test_a_refused_key_is_raised_from_every_activity_and_load_read(self):
        garmin = RefusingGarmin(refused())
        today = self.now.date()
        for name, call in (("fetch_morning_activities", lambda: evidence.fetch_morning_activities(garmin, self.now.tzinfo, self.now)),
                           ("personal_training_load", lambda: evidence.personal_training_load(garmin, today, [], True)),
                           ("read_today_load", lambda: evidence.read_today_load(garmin, today))):
            with self.subTest(name):
                with self.assertRaises(errors.BriefError) as caught:
                    call()
                self.assertEqual((caught.exception.kind, caught.exception.report), (errors.AUTH, "garmin_key_rejected"))

    def test_a_transient_failure_still_reads_as_incomplete_not_as_zero(self):
        garmin = RefusingGarmin(errors.BriefError(errors.TRANSIENT, "Garmin returned HTTP 503"))
        today = self.now.date()
        matched, minutes, complete, done_today = evidence.fetch_morning_activities(garmin, self.now.tzinfo, self.now)
        self.assertEqual((matched, minutes, complete, done_today), ([], None, False, []))
        self.assertFalse(evidence.personal_training_load(garmin, today, [], True)["history_complete"])
        self.assertTrue(all(v is None for v in evidence.read_today_load(garmin, today).values()))


class RefreshWithRefusedKeyTest(support.CliCase):
    def test_refresh_ends_with_the_auth_error_and_writes_nothing(self):
        self.bridge = support.FakeBridge()
        code, out = self.call("morning", "--refresh", "--tz", TZ, "--now", f"{DAY}T12:00",
                              garmin=RefusingGarmin(refused()), bridge=self.bridge)
        self.assertEqual((code, out["error"]["kind"]), (errors.exit_code(errors.AUTH), errors.AUTH))
        self.assertIn("recreate the key", out["error"]["message"])
        self.assertEqual((self.bridge.put_calls, self.bridge.checkin_calls), ([], []))


if __name__ == "__main__":
    unittest.main()
