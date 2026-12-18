"""A scheduled run that only the user can unblock tells them once in chat, then stays quiet."""
import unittest

import support
import errors
from support import TZ

MORNING = "2026-01-10T08:00:00+08:00"
LATER = "2026-01-10T09:00:00+08:00"
NEXT_DAY = "2026-01-11T08:00:00+08:00"


def key_refused():
    return errors.BriefError(errors.AUTH, "Garmin refused the Personal API key (HTTP 401); check or recreate the key",
                             http_status=401, report="garmin_key_rejected")


class RefusingGarmin(support.FakeGarmin):
    """Every Garmin read fails with the same error."""

    def __init__(self, error):
        super().__init__(activities_error=error)
        self.error = error

    def _fail(self, *args, **kwargs):
        self.requests += 1
        raise self.error

    hrv = sleep_nights = heart_rate = spo2 = summary = _fail


def no_token():
    raise errors.BriefError(errors.CONFIG, "no Wrist Bridge token", report="token_missing")


def rejected_token():
    raise errors.BriefError(errors.AUTH, "Wrist Bridge refused the token (HTTP 401)", http_status=401,
                            report="token_rejected")


class BlockedRunNoticeTest(support.CliCase):
    def run_job(self, now, slot="morning", services=("morning",), garmin=None, bridge=None):
        return self.call("run", slot, *support.JOB, "--channel", "watch", "--trigger", "cron", "--tz", TZ,
                         "--services", *services, "--now", now, garmin=garmin, bridge=bridge)

    def test_a_refused_garmin_key_hands_out_one_chat_task_naming_the_reason(self):
        garmin = RefusingGarmin(key_refused())
        # A run that was not answered hands the notice out again.
        for _ in range(2):
            code, out = self.run_job(MORNING, garmin=garmin)
            self.assertEqual(code, 0, out)
            task = self.task(out, "job_blocked")
        self.assertEqual((task["guide"], task["evidence"]["reason"], task["evidence"]["job"]),
                         ("references/chat.md", "garmin_key_rejected", "morning"))
        self.assertEqual(list(task["input"]["decisions"]), ["delivered"])
        self.assertEqual(self.bridge.put_calls, [])

    def test_once_the_user_was_told_later_runs_stay_quiet_until_a_run_completes(self):
        garmin = RefusingGarmin(key_refused())
        code, out = self.run_job(MORNING, garmin=garmin)
        self.assertEqual(self.submit(self.task(out, "job_blocked"), {"decision": "delivered"})[0], 0)
        for now in (LATER, NEXT_DAY):
            code, quiet = self.run_job(now, garmin=garmin)
            self.assertEqual((code, quiet["tasks"], quiet["actions_taken"][0]["result"]),
                             (0, [], "already_sent"), quiet)
        # The user saved a new key: the next run completes, and a later refusal is news again.
        self.ok("run", "morning", *support.JOB, "--channel", "watch", "--trigger", "cron", "--tz", TZ,
                "--services", "morning", "--now", NEXT_DAY)
        code, again = self.run_job("2026-01-12T08:00:00+08:00", garmin=garmin)
        self.assertEqual(self.task(again, "job_blocked")["evidence"]["reason"], "garmin_key_rejected")

    def test_a_lost_watch_token_tells_the_user_to_pair_again(self):
        code, out = self.run_job(MORNING, bridge=no_token)
        self.assertEqual(code, 0, out)
        self.assertEqual(self.task(out, "job_blocked")["evidence"]["reason"], "token_missing")

    def test_a_rejected_watch_token_tells_the_user_once_to_pair_again(self):
        code, out = self.run_job(MORNING, bridge=rejected_token)
        self.assertEqual(code, 0, out)
        task = self.task(out, "job_blocked")
        self.assertEqual(task["evidence"]["reason"], "token_rejected")
        self.assertEqual(self.submit(task, {"decision": "delivered"})[0], 0)
        code, quiet = self.run_job(LATER, bridge=rejected_token)
        self.assertEqual((code, quiet["tasks"], quiet["actions_taken"][0]["result"]),
                         (0, [], "already_sent"), quiet)

    def test_the_evening_job_hands_out_the_same_notice(self):
        code, out = self.run_job("2026-01-10T20:00:00+08:00", slot="evening", services=("bedtime", "activity"),
                                 garmin=RefusingGarmin(key_refused()))
        self.assertEqual(code, 0, out)
        self.assertEqual(self.task(out, "job_blocked")["evidence"]["job"], "evening")

    def test_a_failure_the_next_run_may_not_have_still_ends_the_run(self):
        code, out = self.run_job(MORNING, garmin=RefusingGarmin(errors.BriefError(errors.TRANSIENT, "HTTP 503")))
        self.assertEqual((code, out["error"]["kind"]), (errors.exit_code(errors.TRANSIENT), errors.TRANSIENT))

    def test_a_conversation_command_still_ends_with_the_auth_error(self):
        code, out = self.call("morning", "--preview", "--tz", TZ, "--now", MORNING,
                              garmin=RefusingGarmin(key_refused()))
        self.assertEqual((code, out["error"]["kind"]), (errors.exit_code(errors.AUTH), errors.AUTH))


if __name__ == "__main__":
    unittest.main()
