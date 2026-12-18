import datetime as dt
import os
import unittest

import support  # noqa: F401  (puts scripts/ on sys.path)
import journal
import weekly_review as wr

MONDAY = dt.date(2026, 12, 14)
LAST_WEEK = [(MONDAY - dt.timedelta(days=7 - i)).isoformat() for i in range(7)]  # 12-07 .. 12-13


def nights(days_back, sleep=420, hrv=60, rhr=50, skip=()):
    """Synthetic nights for the `days_back` calendar dates before MONDAY; `skip` leaves dates out."""
    out = {}
    for back in range(1, days_back + 1):
        day = (MONDAY - dt.timedelta(days=back)).isoformat()
        if day in skip:
            continue
        wobble = back % 3 - 1
        out[day] = {"sleep_minutes": sleep + 10 * wobble, "hrv": hrv + wobble, "resting_hr": rhr + wobble}
    return out


def questions():
    found, problems = journal.validate_personal(journal.first_set("zht"), journal.load_library())
    assert not problems, problems
    return found


def log(qs, answers_by_day):
    return {day: {"for_date": day, "answers": dict(a),
                  "question_digests": {q["id"]: journal.question_digest(q) for q in qs if q["id"] in a}}
            for day, a in answers_by_day.items()}


class WeekTest(unittest.TestCase):
    def test_last_week_is_monday_to_sunday(self):
        self.assertTrue(wr.is_review_day(MONDAY))
        self.assertFalse(wr.is_review_day(MONDAY + dt.timedelta(days=1)))
        self.assertEqual(wr.last_week(MONDAY), LAST_WEEK)
        self.assertEqual(wr.last_week(MONDAY + dt.timedelta(days=3)), LAST_WEEK)

    def test_the_eval_harness_can_move_the_review_day(self):
        thursday = MONDAY + dt.timedelta(days=3)
        os.environ["GARMIN_BRIEF_REVIEW_WEEKDAY"] = "3"
        self.addCleanup(os.environ.pop, "GARMIN_BRIEF_REVIEW_WEEKDAY", None)
        self.assertTrue(wr.is_review_day(thursday))
        self.assertFalse(wr.is_review_day(MONDAY))
        self.assertEqual(wr.last_week(thursday), [(thursday - dt.timedelta(days=7 - i)).isoformat() for i in range(7)])


class SleepCoverageTest(unittest.TestCase):
    def test_partial_sleep_still_sends(self):
        data = nights(35, skip=LAST_WEEK[:4])
        self.assertEqual(wr.review(MONDAY, data)["sleep_nights"], 3)

    def test_four_nights_send_it(self):
        data = nights(35, skip=LAST_WEEK[:3])
        result = wr.review(MONDAY, data)
        self.assertEqual(result["sleep_nights"], 4)
        self.assertEqual(result["week"], {"from": "2026-12-07", "to": "2026-12-13"})

    def test_monday_morning_counts_as_sunday_night(self):
        data = nights(35, skip=LAST_WEEK[:4])
        data[MONDAY.isoformat()] = {"sleep_minutes": 400}
        self.assertEqual(wr.review(MONDAY, data)["sleep_nights"], 4)


class SectionsTest(unittest.TestCase):
    def test_order_and_sections_without_data_are_left_out(self):
        result = wr.review(MONDAY, nights(14))
        self.assertEqual([s["name"] for s in result["sections"]], ["conclusion", "body", "next_week"])
        body = result["sections"][1]
        self.assertNotIn("recovery", body)
        self.assertNotIn("plan", result["sections"][-1])

    def test_all_four_sections(self):
        qs = questions()
        answers = {day: {"symptoms": "none", "alcohol": "none"} for day in LAST_WEEK}
        result = wr.review(MONDAY, nights(35), qs, log(qs, answers),
                           plan_sessions=[{"date": LAST_WEEK[1], "sport": "run", "title": "Easy run", "status": "completed"}])
        self.assertEqual([s["name"] for s in result["sections"]], ["conclusion", "body", "journal", "next_week"])

    def test_body_against_range_and_the_week_before(self):
        data = nights(35)
        for day in LAST_WEEK:
            data[day].update(sleep_minutes=360, hrv=50, resting_hr=50)
        data[MONDAY.isoformat()] = {"sleep_minutes": 360}
        data[LAST_WEEK[0]]["sleep_minutes"] = 420
        body = wr.review(MONDAY, data)["sections"][1]
        sleep = body["sleep_minutes"]
        self.assertEqual((sleep["week_avg"], sleep["nights"]), (360, 7))
        self.assertAlmostEqual(sleep["previous_week_avg"], 420, delta=2)
        self.assertAlmostEqual(sleep["change"], -60, delta=2)
        self.assertEqual(sleep["position"], "below")
        low, high = sleep["range"]
        self.assertLess(low, 420)
        self.assertGreater(high, 420)
        self.assertEqual(body["hrv"]["position"], "below")
        self.assertEqual((body["hrv"]["nights_below"], body["hrv"]["nights_above"]), (7, 0))
        self.assertEqual(body["resting_hr"]["position"], "within")

    def test_garmins_hrv_range_wins_and_a_short_history_has_no_range(self):
        body = wr.review(MONDAY, nights(35), hrv_range=(40, 55))["sections"][1]
        self.assertEqual(body["hrv"]["range"], [40, 55])
        self.assertEqual(body["hrv"]["position"], "above")
        body = wr.review(MONDAY, nights(14))["sections"][1]
        self.assertIsNone(body["sleep_minutes"]["range"])
        self.assertIsNone(body["sleep_minutes"]["position"])
        self.assertNotIn("nights_below", body["sleep_minutes"])
        self.assertIsNotNone(body["sleep_minutes"]["previous_week_avg"])

    def test_hard_training_on_low_recovery_days(self):
        data = nights(14)
        for day, score in zip(LAST_WEEK, (25, 30, 70, 33, None)):
            data[day].update(recovery_score=score, score_version=1, calibrating=False)
        data[LAST_WEEK[1]]["calibrating"] = True
        loads = {LAST_WEEK[0]: 120, LAST_WEEK[1]: 20, LAST_WEEK[2]: 150, LAST_WEEK[3]: 80, LAST_WEEK[4]: 200}
        body = wr.review(MONDAY, data, loads=loads, typical_load=80)["sections"][1]
        # The day without a score (LAST_WEEK[4]) is not a low day, whatever its load.
        self.assertEqual(body["recovery"], {"scored_days": 4, "low_recovery_days": [LAST_WEEK[0], LAST_WEEK[1], LAST_WEEK[3]],
                                            "trained_hard_on": [LAST_WEEK[0], LAST_WEEK[3]],
                                            "calibrating": True, "score_versions": [1]})
        data[LAST_WEEK[2]]["score_version"] = 2
        body = wr.review(MONDAY, data, loads=loads, typical_load=80)["sections"][1]
        self.assertEqual(body["recovery"]["score_versions"], [1, 2])

    def test_a_symptom_set_as_usual_is_still_listed(self):
        personal = journal.first_set("zht")
        personal["questions"][0] = {"id": "symptoms", "usual": ["none", "sore"]}
        qs, problems = journal.validate_personal(personal, journal.load_library())
        self.assertFalse(problems)
        part = wr.review(MONDAY, nights(14), qs, log(qs, {"2026-12-08": {"symptoms": "sore"}}))["sections"][2]
        sore = next(o["label"] for o in qs[0]["options"] if o["value"] == "sore")
        self.assertEqual(part["symptom_days"], [{"date": "2026-12-09", "label": sore}])

    def test_journal_symptom_days_and_comparisons(self):
        qs = questions()
        # symptoms describes the morning after its day: 12-06 answers describe the 12-07 morning.
        answers = {"2026-12-06": {"symptoms": "ill"}, "2026-12-07": {"symptoms": "ill"},
                   "2026-12-08": {"symptoms": "none"}, "2026-12-13": {"symptoms": "sore"}}
        link = {"id": "alcohol", "comparable": True, "visible": True,
                "measures": {"hrv": {"usual_mornings": 9, "unusual_mornings": 6, "usual_mean": 61.0,
                                     "unusual_mean": 54.5, "difference": -6.5, "effect": -1.4, "visible": True},
                             "resting_hr": {"usual_mornings": 3, "unusual_mornings": 2}}}
        not_comparable = {"id": "late_meal", "comparable": False, "visible": False, "measures": {}}
        result = wr.review(MONDAY, nights(14), qs, log(qs, answers), link_entries=[link, not_comparable])
        part = result["sections"][2]
        ill = next(o["label"] for o in qs[0]["options"] if o["value"] == "ill")
        self.assertEqual(part["symptom_days"], [{"date": "2026-12-07", "label": ill},
                                                {"date": "2026-12-08", "label": ill}])
        self.assertEqual(part["answered_days"], 3)
        self.assertEqual([c["id"] for c in part["comparisons"]], ["alcohol"])
        self.assertEqual(part["comparisons"][0]["unusual"], ["1–2 杯", "3 杯以上"])
        self.assertEqual(list(part["comparisons"][0]["measures"]), ["hrv"])

    def scored(self, scores, calibrating=()):
        data = nights(14)
        for day, score in scores.items():
            data[day].update(recovery_score=score, score_version=2, calibrating=day in calibrating)
        return data

    def test_score_against_the_users_feel(self):
        qs = questions()
        # feel_today describes the morning after its day: the 12-06 answer is the 12-07 morning.
        scores = {"2026-12-07": 82, "2026-12-08": 80, "2026-12-09": 50, "2026-12-10": 20, "2026-12-11": 75,
                  "2026-12-12": 30}
        feels = {"2026-12-06": "1", "2026-12-07": "5", "2026-12-08": "3", "2026-12-09": "2", "2026-12-10": "3",
                 "2026-12-11": "5", "2026-12-13": "4"}  # 12-13's answer is this morning, not last week
        answers = {day: {"feel_today": value} for day, value in feels.items()}
        result = wr.review(MONDAY, self.scored(scores, calibrating={"2026-12-07"}), qs, log(qs, answers))
        feel = result["sections"][2]["score_vs_feel"]
        # Pairs: 12-07 push/1, 12-08 push/5, 12-09 easy/3, 12-10 rest/2, 12-11 push/3, 12-12 rest/5.
        self.assertEqual((feel["days"], feel["agreed"], feel["calibrating_days"]), (6, 4, 1))
        self.assertEqual([(d["date"], d["recovery_score"], d["feel"], d["calibrating"]) for d in feel["opposite"]],
                         [("2026-12-07", 82, "1", True), ("2026-12-12", 30, "5", False)])
        self.assertEqual(feel["opposite"][0]["feel_label"], "1 很差")

    def test_too_few_days_leave_the_comparison_out(self):
        qs = questions()
        answers = {"2026-12-06": {"feel_today": "4"}, "2026-12-07": {"feel_today": "4"},
                   "2026-12-08": {"feel_today": "4"}}
        data = self.scored({"2026-12-07": 80, "2026-12-08": 80, "2026-12-09": 80, "2026-12-10": 80})
        result = wr.review(MONDAY, data, qs, log(qs, answers))
        self.assertNotIn("score_vs_feel", result["sections"][2])

    def test_feel_out_of_the_set_still_counts_its_earlier_answers(self):
        qs = [q for q in questions() if q["id"] != "feel_today"]
        answers = {day: {"feel_today": "4"} for day in ("2026-12-06", "2026-12-07", "2026-12-08", "2026-12-09")}
        data = self.scored({d: 80 for d in LAST_WEEK})
        days = wr.score_and_feel(LAST_WEEK, data, qs, log(questions(), answers))
        self.assertEqual([(d["date"], d["feel"]) for d in days if d["feel"]],
                         [("2026-12-07", "4"), ("2026-12-08", "4"), ("2026-12-09", "4"), ("2026-12-10", "4")])

    def test_plan_reports_recorded_sport_without_claiming_prescribed_work(self):
        sessions = [{"date": LAST_WEEK[0], "sport": "run", "title": "Tempo 20 min", "actual_minutes": 42, "status": "completed"},
                    {"date": LAST_WEEK[2], "sport": "run", "title": "Tempo", "status": "missed"},
                    {"date": LAST_WEEK[3], "sport": "rest", "status": "rest_honored"},
                    {"date": MONDAY.isoformat(), "sport": "run", "title": "Next", "status": "pending_today"}]
        plan = wr.review(MONDAY, nights(14), plan_sessions=sessions)["sections"][-1]["plan"]
        self.assertEqual(plan, {"recorded": [{"date": LAST_WEEK[0], "sport": "run", "actual_minutes": 42}],
                                "different_sport": [],
                                "missed": [{"date": LAST_WEEK[2], "title": "Tempo"}]})

    def test_nothing_is_stored(self):
        data = nights(14)
        snapshot = repr(data)
        wr.review(MONDAY, data)
        self.assertEqual(repr(data), snapshot)


if __name__ == "__main__":
    unittest.main()
