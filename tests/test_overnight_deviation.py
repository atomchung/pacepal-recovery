"""Last night against the user's own range, and the daily questions each morning run asks.

Every reading here is synthetic.
"""
import unittest

import support
from support import DAY, NIGHTS, NIGHTS_BEFORE_SYNC, READY_HRV, TZ, FakeBridge, FakeGarmin

import evidence as ev
import journal
import state

AT_8 = ("--tz", TZ, "--now", f"{DAY}T08:00")
YESTERDAY = "2026-01-09"
# Resting heart rate 7 above its 7-day average and HRV below Garmin's balanced range.
FEVERISH_RHR = {"restingHeartRate": 55, "lastSevenDaysAvgRestingHeartRate": 48}
LOW_HRV = {"hrvSummary": dict(READY_HRV["hrvSummary"], lastNightAvg=60)}


def readings(minutes=420, rhr=(50, 48), hrv=(70, 65), resp=(14.0, 14.0), usual_sleep=420):
    sleep = {"minutes": minutes}
    rhr = {"today": rhr[0], "avg_7d": rhr[1]}
    hrv = {"last_night": hrv[0], "balanced_low": hrv[1], "balanced_high": 85}
    resp = {"last_night": resp[0], "avg_prev_7": resp[1]}
    return sleep, hrv, rhr, resp, usual_sleep


class DeviationRuleTest(unittest.TestCase):
    def test_an_ordinary_night_is_inside_every_range(self):
        result = ev.overnight_deviation(*readings())
        self.assertEqual(result, {"count": 0, "outside": [], "checked": ["resting_hr", "hrv", "respiration", "sleep"]})

    def test_each_reading_leaves_its_range_at_the_threshold(self):
        cases = {
            "resting_hr": (dict(rhr=(53, 48)), dict(rhr=(52, 48))),
            "hrv": (dict(hrv=(64, 65)), dict(hrv=(65, 65))),
            "respiration": (dict(resp=(15.0, 14.0)), dict(resp=(14.9, 14.0))),
            "sleep": (dict(minutes=330), dict(minutes=331)),
        }
        for reading, (outside, inside) in cases.items():
            with self.subTest(reading=reading):
                result = ev.overnight_deviation(*readings(**outside))
                self.assertEqual([o["reading"] for o in result["outside"]], [reading])
                self.assertEqual(ev.overnight_deviation(*readings(**inside))["count"], 0)

    def test_a_reading_without_a_range_is_not_checked(self):
        result = ev.overnight_deviation(*readings(rhr=(60, None), hrv=(40, None), resp=(18.0, None),
                                                  usual_sleep=None))
        self.assertEqual(result, {"count": 0, "outside": [], "checked": []})

    def test_no_recorded_night_means_no_comparison(self):
        # Without last night's sleep Garmin's resting heart rate comes from the day and reads high.
        self.assertIsNone(ev.overnight_deviation(*readings(minutes=None, rhr=(70, 48))))

    def test_two_readings_are_counted_with_their_usual_values(self):
        result = ev.overnight_deviation(*readings(rhr=(55, 48), hrv=(60, 65)))
        self.assertEqual(result["count"], 2)
        self.assertEqual(result["outside"], [{"reading": "resting_hr", "value": 55, "usual": 48},
                                             {"reading": "hrv", "value": 60, "usual_low": 65, "usual_high": 85}])


class MorningEvidenceTest(support.CliCase):
    def test_the_preview_compares_last_night_with_the_week_before(self):
        preview = self.ok("morning", "--preview", *AT_8, garmin=FakeGarmin(rhr=FEVERISH_RHR, hrv=LOW_HRV))
        deviation = preview["overnight_deviation"]
        self.assertEqual(deviation["count"], 2)
        self.assertEqual(deviation["checked"], ["resting_hr", "hrv", "respiration", "sleep"])

    def test_sleep_compares_with_the_mean_of_the_weeks_recorded_nights(self):
        short = NIGHTS[:-1] + [support.night(DAY, 300, start=f"{DAY}T02:00:00", end=f"{DAY}T07:00:00")]
        preview = self.ok("morning", "--preview", *AT_8, garmin=FakeGarmin(nights=short))
        self.assertEqual(preview["overnight_deviation"]["outside"],
                         [{"reading": "sleep", "value": 300, "usual": 420}])

    def test_no_comparison_before_last_night_reaches_garmin(self):
        preview = self.ok("morning", "--preview", *AT_8,
                          garmin=FakeGarmin(rhr=FEVERISH_RHR, hrv=LOW_HRV, nights=NIGHTS_BEFORE_SYNC))
        self.assertIsNone(preview["overnight_deviation"])


class WatchQuestionsTest(support.CliCase):
    """A watch setup reaches the user only through a chat task: the questions come as journal_chat,
    every morning, and open with the numbers on the first night outside the range."""

    def morning(self, garmin, bridge=None, *extra):
        """The scheduled morning run."""
        services = extra or ("--services", "morning", "bedtime", "activity", "journal")
        bridge = bridge or FakeBridge()
        result = self.ok("run", "morning", *support.JOB, "--channel", "watch", "--trigger", "cron", *AT_8, *services,
                         garmin=garmin, bridge=bridge)
        return self.after_card(result, f"{DAY}T08:01", garmin=garmin, bridge=bridge)

    def test_two_readings_outside_the_range_open_the_daily_questions_with_the_numbers(self):
        result = self.morning(FakeGarmin(rhr=FEVERISH_RHR, hrv=LOW_HRV))
        self.assertEqual([t["kind"] for t in result["tasks"]], ["morning_card", "journal_chat"])
        task = self.task(result, "journal_chat")
        self.assertEqual(task["guide"], "references/journal.md")
        ask = task["evidence"]["journal_ask"]
        self.assertEqual((ask["for_date"], [q["id"] for q in ask["questions"]]),
                         (YESTERDAY, ["symptoms", "feel_today", "alcohol", "caffeine_last", "late_meal"]))
        self.assertEqual({q["observation_date"] for q in ask["questions"]}, {DAY, YESTERDAY})
        self.assertEqual(ask["overnight_deviation"]["count"], 2)
        self.assertIn("personal_training_load", task["evidence"])
        # The card task carries the same comparison.
        self.assertEqual(self.task(result, "morning_card")["evidence"]["overnight_deviation"]["count"], 2)

        result = self.ok("submit", "--task", task["task_id"], "--now", f"{DAY}T08:05", stdin={})
        self.assertEqual(result["actions_taken"][0], {"step": "journal", "result": "delivered"})
        self.assertTrue(state.chat_delivered(DAY, "journal"))
        code, out = self.submit(task, {})
        self.assertEqual(out["status"], "already_submitted")

    def test_a_night_of_the_run_is_kept_when_nothing_is_left_to_ask(self):
        answers = ["symptoms=none", "feel_today=4", "alcohol=none", "caffeine_last=none", "late_meal=normal"]
        self.ok("journal", "record", "--tz", TZ, "--now", f"{DAY}T07:00", "--date", YESTERDAY,
                *[a for pair in answers for a in ("--answer", pair)])
        result = self.morning(FakeGarmin(rhr=FEVERISH_RHR, hrv=LOW_HRV))
        self.assertEqual([t["kind"] for t in result["tasks"]], ["morning_card"])
        self.assertTrue(state.chat_delivered(DAY, "deviation"))

    def test_an_ordinary_night_still_brings_the_questions_without_numbers(self):
        result = self.morning(FakeGarmin(rhr=FEVERISH_RHR))
        task = self.task(result, "journal_chat")
        self.assertNotIn("overnight_deviation", task["evidence"]["journal_ask"])
        self.assertNotIn("personal_training_load", task["evidence"])
        self.assertTrue(task["evidence"]["journal_ask"]["first"])

    def test_only_the_first_night_of_a_run_opens_with_the_numbers(self):
        state.record_chat(YESTERDAY, "deviation")
        result = self.morning(FakeGarmin(rhr=FEVERISH_RHR, hrv=LOW_HRV))
        self.assertNotIn("overnight_deviation", self.task(result, "journal_chat")["evidence"]["journal_ask"])
        # Today joins the run, so a third such night does not open with them either.
        self.assertTrue(state.chat_delivered(DAY, "deviation"))

    def test_an_ordinary_night_ends_the_run(self):
        state.record_chat(YESTERDAY, "deviation")
        self.morning(FakeGarmin(rhr=FEVERISH_RHR))
        self.assertFalse(state.chat_delivered(DAY, "deviation"))

    def test_answered_questions_are_not_asked_again(self):
        self.ok("journal", "record", "--tz", TZ, "--now", f"{DAY}T07:00", "--date", YESTERDAY,
                "--answer", "symptoms=none", "--answer", "feel_today=4", "--answer", "alcohol=none",
                "--answer", "caffeine_last=none", "--answer", "late_meal=normal")
        result = self.morning(FakeGarmin(rhr=FEVERISH_RHR, hrv=LOW_HRV))
        self.assertEqual([t["kind"] for t in result["tasks"]], ["morning_card"])

    def test_only_the_open_questions_are_asked(self):
        self.ok("journal", "record", "--tz", TZ, "--now", f"{DAY}T07:00", "--date", YESTERDAY, "--answer", "symptoms=ill")
        result = self.morning(FakeGarmin(rhr=FEVERISH_RHR, hrv=LOW_HRV))
        ask = self.task(result, "journal_chat")["evidence"]["journal_ask"]
        self.assertEqual([q["id"] for q in ask["questions"]], ["feel_today", "alcohol", "caffeine_last", "late_meal"])
        self.assertTrue(ask["first"])  # an answer from the chat is not a question card

    def test_questions_asked_today_are_not_asked_again(self):
        state.record_chat(DAY, "journal")
        result = self.morning(FakeGarmin())
        self.assertEqual([t["kind"] for t in result["tasks"]], ["morning_card"])

    def test_the_journal_service_turned_off_asks_nothing(self):
        result = self.morning(FakeGarmin(rhr=FEVERISH_RHR, hrv=LOW_HRV), None,
                              "--services", "morning", "bedtime", "activity")
        self.assertEqual([t["kind"] for t in result["tasks"]], ["morning_card"])


class FirstCardFromChatTest(support.CliCase):
    """A card made from the chat before the morning run brings the daily questions as that run would."""

    def refresh(self, garmin):
        bridge = FakeBridge()
        result = self.ok("morning", "--refresh", *AT_8, garmin=garmin, bridge=bridge)
        return self.after_card(result, f"{DAY}T08:01", garmin=garmin, bridge=bridge)

    def test_the_first_card_brings_the_questions(self):
        result = self.refresh(FakeGarmin(rhr=FEVERISH_RHR, hrv=LOW_HRV))
        self.assertEqual([t["kind"] for t in result["tasks"]], ["morning_card", "journal_chat"])
        self.assertIn("overnight_deviation", self.task(result, "journal_chat")["evidence"]["journal_ask"])
        # Recorded when the chat task is submitted, as from the morning run.
        self.assertFalse(state.chat_delivered(DAY, "journal"))

    def test_a_run_of_nights_goes_on_through_today(self):
        state.record_chat(YESTERDAY, "deviation")
        result = self.refresh(FakeGarmin(rhr=FEVERISH_RHR, hrv=LOW_HRV))
        self.assertNotIn("overnight_deviation", self.task(result, "journal_chat")["evidence"]["journal_ask"])
        self.assertTrue(state.chat_delivered(DAY, "deviation"))

    def test_a_night_not_yet_in_garmin_records_nothing(self):
        state.record_chat(YESTERDAY, "deviation")
        result = self.refresh(FakeGarmin(nights=NIGHTS_BEFORE_SYNC))
        self.assertEqual([t["kind"] for t in result["tasks"]], ["morning_card", "journal_chat"])
        self.assertFalse(state.chat_delivered(DAY, "deviation"))


class ChatQuestionsTest(support.CliCase):
    def chat_run(self, garmin):
        return self.ok("run", "morning", *support.JOB, "--channel", "chat", "--trigger", "cron", *AT_8,
                       "--services", "morning", "journal", garmin=garmin)

    def test_a_morning_chat_outside_a_job_run_asks_nothing(self):
        result = self.ok("morning", "--channel", "chat", *AT_8, garmin=FakeGarmin(rhr=FEVERISH_RHR, hrv=LOW_HRV))
        self.assertNotIn("journal_ask", self.task(result, "morning_chat")["evidence"])

    def test_the_morning_chat_carries_the_questions_and_records_them_as_asked(self):
        result = self.chat_run(FakeGarmin(rhr=FEVERISH_RHR, hrv=LOW_HRV))
        task = self.task(result, "morning_chat")
        self.assertEqual(task["evidence"]["journal_ask"]["for_date"], YESTERDAY)
        self.assertEqual(task["evidence"]["journal_ask"]["overnight_deviation"]["count"], 2)
        self.ok("submit", "--task", task["task_id"], "--now", f"{DAY}T08:05", stdin={})
        self.assertTrue(state.chat_delivered(DAY, "journal"))

    def test_an_ordinary_night_brings_the_questions_without_numbers(self):
        result = self.chat_run(FakeGarmin())
        ask = self.task(result, "morning_chat")["evidence"]["journal_ask"]
        self.assertNotIn("overnight_deviation", ask)
        self.ok("submit", "--task", self.task(result)["task_id"], "--now", f"{DAY}T08:05", stdin={})
        self.assertTrue(state.chat_delivered(DAY, "journal"))


class OpenQuestionsTest(unittest.TestCase):
    def test_a_morning_question_describes_the_next_morning(self):
        questions = [{"id": "symptoms", "prompt": "p", "options": [], "period": "morning"},
                     {"id": "alcohol", "prompt": "p", "options": [], "period": "previous_day"}]
        pending = journal.open_questions(questions, {}, YESTERDAY)
        self.assertEqual([(q["id"], q["observation_date"]) for q in pending],
                         [("symptoms", DAY), ("alcohol", YESTERDAY)])


if __name__ == "__main__":
    unittest.main()
