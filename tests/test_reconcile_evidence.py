"""A Garmin record can count as evidence for at most one planned session."""
import datetime as dt
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "scripts"))
import coach


TODAY = dt.date(2026, 12, 4)


def plan(*sports):
    return {"sessions": [
        {"date": TODAY.isoformat(), "sport": sport, "intensity": "easy", "title": sport, "duration_min": 30}
        for sport in sports
    ]}


def activity(activity_id, kind, hour):
    return {"activityId": activity_id, "activityType": {"typeKey": kind},
            "startTimeLocal": f"{TODAY} {hour}:00:00", "duration": 1800}


class ReconcileEvidenceTest(unittest.TestCase):
    def test_strength_cannot_complete_evening_run(self):
        for as_of, outstanding in ((TODAY, "pending_today"), (TODAY + dt.timedelta(days=1), "missed")):
            with self.subTest(as_of=as_of):
                result = coach.reconcile_plan(plan("run", "strength"), [activity(1, "strength_training", "08")], as_of)
                run, strength = result["sessions"]
                self.assertEqual((strength["status"], strength["actual_minutes"]), ("completed", 30))
                self.assertEqual((run["status"], run["matched_activities"], run["duration_ratio"]), (outstanding, [], None))
                self.assertEqual(result["summary"]["completed"], 1)
                self.assertEqual(result["unplanned"], [])

    def test_unmatched_activity_on_planned_date_is_retained(self):
        acts = [activity(10, "running", "19"), activity(20, "walking", "12"), activity(30, "strength_training", "08")]
        result = coach.reconcile_plan(plan("run", "strength"), acts, TODAY)
        self.assertEqual([s["matched_activities"][0]["id"] for s in result["sessions"]], [10, 30])
        self.assertEqual([a["id"] for a in result["unplanned"][0]["activities"]], [20])

    def test_multiple_same_sport_records_remain_available_for_review(self):
        acts = [activity(1, "running", "08"), activity(2, "running", "19")]
        result = coach.reconcile_plan(plan("run"), acts, TODAY)
        session = result["sessions"][0]
        self.assertEqual((session["status"], session["actual_minutes"]), ("needs_review", None))
        self.assertEqual(result["summary"]["completed"], 0)
        self.assertEqual([a["id"] for a in result["unplanned"][0]["activities"]], [1, 2])

    def test_generic_cross_training_retains_an_unconfirmed_record(self):
        result = coach.reconcile_plan(plan("cross"), [activity(9, "cycling", "09")], TODAY)
        self.assertEqual(result["sessions"][0]["status"], "pending_today")
        self.assertEqual(result["sessions"][0]["matched_activities"], [])
        self.assertEqual(result["unplanned"][0]["activities"][0]["id"], 9)

    def test_activity_on_rest_day_is_not_assigned_to_a_workout(self):
        result = coach.reconcile_plan(plan("rest"), [activity(4, "running", "09")], TODAY)
        self.assertEqual(result["sessions"][0]["status"], "trained_on_rest")
        self.assertEqual(result["sessions"][0]["matched_activities"], [])
        self.assertEqual(result["unplanned"][0]["activities"][0]["id"], 4)
