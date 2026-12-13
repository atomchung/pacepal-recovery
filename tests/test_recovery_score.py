"""The program's morning recovery score: same readings, same score; each reading moves it the way
physiology says; missing readings add nothing. Synthetic numbers only."""
import datetime as dt
import unittest

import support  # noqa: F401  (puts scripts/ on the path)

import errors  # noqa: E402
import evidence  # noqa: E402
import recovery_score  # noqa: E402

TYPICAL = {"sleep_score": 75, "sleep_scores_3": [75, 75, 75], "hrv_7_day": 60, "hrv_last_night": 60,
           "hrv_low": 50, "hrv_high": 70, "rhr_today": 50, "rhr_7_day": 50, "stress_3_days": 30,
           "load_yesterday": 0, "load_typical_day": 80, "load_7_days": 300, "load_weekly_28_days": 300}


def score(**changes):
    return recovery_score.compute(dict(TYPICAL, **changes))["score"]


class RecoveryScoreTest(unittest.TestCase):
    def test_a_typical_morning_is_a_push_day_and_the_same_readings_give_the_same_score(self):
        first = recovery_score.compute(dict(TYPICAL))
        self.assertEqual(first, recovery_score.compute(dict(TYPICAL)))
        self.assertEqual((first["score"], first["band"], first["calibrating"], first["capped"]),
                         (round(recovery_score.INTERCEPT), "push", False, False))

    def test_each_reading_moves_the_score_its_own_way(self):
        typical = score()
        worse = {"sleep_score": 55, "sleep_scores_3": [55, 55, 55], "hrv_7_day": 48, "hrv_last_night": 45,
                 "rhr_today": 56, "stress_3_days": 50, "load_yesterday": 160, "load_7_days": 600}
        for key, value in worse.items():
            with self.subTest(reading=key):
                self.assertLess(score(**{key: value}), typical)
        self.assertGreater(score(sleep_score=90, sleep_scores_3=[90, 88, 86]), typical)

    def test_a_hard_day_yesterday_lowers_a_good_morning(self):
        rested = score(sleep_score=85, sleep_scores_3=[85, 82, 80])
        self.assertLess(score(sleep_score=85, sleep_scores_3=[85, 82, 80], load_yesterday=240, load_7_days=600),
                        rested)

    def test_missing_readings_add_nothing_and_no_sleep_score_means_no_score(self):
        bare = recovery_score.compute({"sleep_score": 75})
        self.assertEqual(bare["score"], round(recovery_score.INTERCEPT))
        self.assertEqual(bare["used"], ["sleep_last_night"])
        self.assertIsNone(recovery_score.compute(dict(TYPICAL, sleep_score=None)))

    def test_two_readings_outside_range_hold_the_score_below_push(self):
        result = recovery_score.compute(dict(TYPICAL), deviation_count=2)
        self.assertEqual((result["score"], result["band"], result["capped"]), (66, "easy", True))
        low = recovery_score.compute(dict(TYPICAL, sleep_score=40, sleep_scores_3=[40, 45, 50]), deviation_count=2)
        self.assertFalse(low["capped"])

    def test_the_score_stays_within_1_and_100(self):
        self.assertEqual(score(sleep_score=100, sleep_scores_3=[100, 100, 100], hrv_7_day=90, rhr_today=40), 100)
        self.assertEqual(score(sleep_score=0, sleep_scores_3=[0, 0, 0], hrv_7_day=10, hrv_last_night=10,
                               load_yesterday=400, load_7_days=1200), 1)

    def test_calibrating_until_garmin_sets_the_hrv_range_and_two_nights_are_scored(self):
        building = recovery_score.compute(dict(TYPICAL, hrv_low=None, hrv_high=None))
        self.assertTrue(building["calibrating"])
        self.assertIn("hrv_7_day", building["missing"])
        # A watch without overnight HRV is scored from the rest, not marked as calibrating.
        no_hrv = dict(TYPICAL, hrv_7_day=None, hrv_last_night=None, hrv_low=None, hrv_high=None)
        self.assertFalse(recovery_score.compute(no_hrv)["calibrating"])
        self.assertTrue(recovery_score.compute(dict(TYPICAL, sleep_scores_3=[75, None, None]))["calibrating"])

    def test_bands_match_the_morning_pose_thresholds(self):
        self.assertEqual([recovery_score.band(s) for s in (100, 67, 66, 34, 33, 1)],
                         ["push", "push", "easy", "easy", "rest", "rest"])


class TwoReadingsOutsideRangeTest(support.CliCase):
    """Product spec, today's advice: two or more of last night's readings outside the user's range
    rule out intensity. Good sleep would otherwise make this a push morning."""
    NOW = f"{support.DAY}T09:00"

    def readings(self, hrv_last_night, rhr_today):
        nights = [dict(n, sleepScores={"overall": {"value": 90}}) for n in support.NIGHTS]
        hrv = {"hrvSummary": dict(support.READY_HRV["hrvSummary"], lastNightAvg=hrv_last_night, weeklyAvg=80)}
        return support.FakeGarmin(hrv=hrv, nights=nights,
                                  rhr={"restingHeartRate": rhr_today, "lastSevenDaysAvgRestingHeartRate": 48})

    def morning(self, garmin, bridge):
        return self.task(self.ok("morning", "--channel", "watch", "--tz", support.TZ, "--now", self.NOW,
                                 garmin=garmin, bridge=bridge), "morning_card")

    def test_the_same_good_night_is_a_push_morning_with_readings_in_range(self):
        task = self.morning(self.readings(70, 48), support.FakeBridge())
        self.assertEqual(task["evidence"]["recovery_score"]["band"], "push")

    def test_hrv_low_and_resting_hr_high_rule_out_a_push_card(self):
        garmin, bridge = self.readings(60, 56), support.FakeBridge()
        task = self.morning(garmin, bridge)
        self.assertEqual(task["evidence"]["overnight_deviation"]["count"], 2)
        scored = task["evidence"]["recovery_score"]
        self.assertEqual((scored["score"], scored["band"], scored["capped"]), (66, "easy", True))
        # The coach cannot raise the pose back to push.
        code, out = self.submit(task, {"detail": "Feeling great; tempo today.", "sub": "Tempo 40min",
                                       "state": "push", "headline": "PUSH IT"}, now=self.NOW, bridge=bridge)
        self.assertEqual((code, out["field"], bridge.put_calls), (errors.exit_code(errors.CONFIG), "state", []))
        code, out = self.submit(task, {"detail": "HRV low, resting HR up: easy today.", "sub": "Easy 30min"},
                                now=self.NOW, bridge=bridge)
        self.assertEqual(code, 0, out)
        card = self.sent("morning", bridge)
        self.assertEqual((card["state"], card["headline"]), ("easy", "RECOVERY 66/100"))


class ScoreEvidenceTest(unittest.TestCase):
    TODAY = dt.date(2026, 1, 10)

    def test_stress_history_skips_days_without_enough_data(self):
        class Garmin:
            def __init__(self, values):
                self.values = values

            def summary(self, day):
                value = self.values.get(day)
                if value == "error":
                    raise errors.BriefError(errors.TRANSIENT, "down")
                return {"data": [{"calendarDate": day, "averageStressLevel": value}]}

        days = [(self.TODAY - dt.timedelta(days=k)).isoformat() for k in (1, 2, 3)]
        self.assertEqual(evidence.stress_last_3_days(Garmin(dict(zip(days, (30, 40, -1)))), self.TODAY), 35.0)
        self.assertIsNone(evidence.stress_last_3_days(Garmin(dict(zip(days, (30, "error", -2)))), self.TODAY))

    def test_training_load_sums_the_last_week_and_the_four_week_average(self):
        class Garmin:
            def activities(self, start_date, end_date, start=0, limit=100):
                rows = [{"activityId": i, "startTimeLocal": f"{day} 07:00:00", "activityTrainingLoad": 50}
                        for i, day in enumerate(["2026-01-08", "2026-01-03", "2025-12-20"])]
                return rows if start == 0 else []

        load = evidence.personal_training_load(Garmin(), self.TODAY, [{"training_load": 100}], True)
        self.assertEqual((load["yesterday_load"], load["load_7_days"], load["load_weekly_28_days"]),
                         (100, 200, 62.5))


if __name__ == "__main__":
    unittest.main()
