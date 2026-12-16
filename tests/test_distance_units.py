"""Miles in results and plan text when the watch is set to them (synthetic data only)."""
import json
import unittest

import support
from support import DAY, FakeBridge, FakeGarmin

import coach  # noqa: E402
import distance_units  # noqa: E402
import face_update  # noqa: E402

MILES = distance_units.Units(distance=True, pace=True)
PLAN = {"sessions": [{"date": DAY, "sport": "run", "intensity": "quality", "title": "Tempo", "duration_min": 40,
                      "steps": [{"kind": "work", "name": "wu", "distance_m": 3219},
                                {"kind": "repeat", "repetitions": 4, "steps": [
                                    {"kind": "work", "distance_m": 1000,
                                     "target": {"kind": "pace", "low_sec_per_km": 280, "high_sec_per_km": 290}},
                                    {"kind": "work", "name": "jog", "duration_min": 2}]}]}]}


class DistanceUnitsTests(unittest.TestCase):
    def test_metric_and_unknown_watches_change_nothing(self):
        result = {"kind": "coach_history", "run_km": 10.0}
        for units in ("metric", None, "other"):
            self.assertIs(distance_units.localize(result, distance_units.from_watch(units)), result)

    def test_miles_stand_next_to_the_metric_fields(self):
        result = {"weeks": [{"run_km": 16.09}], "distance_km": None, "avg_pace_sec_per_km": 298.3,
                  "steps": [{"distance_m": 1000}, {"distance_m": 8047}]}
        out = distance_units.localize(result, MILES)
        self.assertEqual(out["units"], distance_units.note(MILES))
        self.assertEqual(out["weeks"], [{"run_km": 16.09, "run_mi": 10.0}])
        self.assertEqual((out["avg_pace_sec_per_km"], out["avg_pace_per_mi"]), (298.3, "8:00"))
        self.assertNotIn("distance_mi", out)
        self.assertEqual(out["steps"], [{"distance_m": 1000}, {"distance_m": 8047, "distance_mi": 5.0}])
        self.assertEqual(result["weeks"], [{"run_km": 16.09}])

    def test_a_result_without_distances_gets_no_note(self):
        result = {"kind": "check", "status": "ok"}
        self.assertEqual(distance_units.localize(result, MILES), result)

    def test_distance_and_pace_follow_their_own_setting(self):
        result = {"distance_km": 16.09, "avg_pace_sec_per_km": 298.3}
        session = PLAN["sessions"][0]
        pace_only = distance_units.from_watch("metric", "statute")
        self.assertEqual(distance_units.localize(result, pace_only),
                         dict(result, avg_pace_per_mi="8:00", units=distance_units.note(pace_only)))
        self.assertEqual(coach.render_session_watch_plan(session, units=pace_only),
                         "3219m WU + 4x1k @ 7:31-7:47/mi (2min jog)")
        distance_only = distance_units.from_watch("statute", "metric")
        self.assertEqual(distance_units.localize(result, distance_only),
                         dict(result, distance_mi=10.0, units=distance_units.note(distance_only)))
        self.assertEqual(coach.render_session_watch_plan(session, units=distance_only),
                         "2mi WU + 4x1000m @ 4:40-4:50 (2min jog)")

    def test_a_recorded_distance_converts_at_any_length(self):
        out = distance_units.localize({"workouts": [{"distance_m": 1000}]}, MILES)
        self.assertEqual(out["workouts"], [{"distance_m": 1000, "distance_mi": 0.62}])

    def test_the_steps_come_before_the_plans_own_metric_text(self):
        step = {"kind": "work", "distance_m": 5000,
                "target": {"kind": "pace", "low_sec_per_km": 279.6, "high_sec_per_km": 280.0}}
        session = {"title": "Tempo", "watch_plan": "5k @ 4:40/km", "steps": [step]}
        self.assertEqual(coach.render_session_watch_plan(session), "5k @ 4:40/km")
        self.assertEqual(coach.render_session_watch_plan(session, units=MILES), "3.1mi @ 7:30-7:31/mi")
        self.assertEqual(coach.render_session_watch_plan(dict(session, steps=None), units=MILES), "5k @ 4:40/km")

    def test_a_plan_valid_in_metric_stays_valid_in_miles(self):
        step = {"kind": "work", "distance_m": 1000,
                "target": {"kind": "pace", "low_sec_per_km": 270, "high_sec_per_km": 270}}
        plan = {"version": 1, "sessions": [{"date": DAY, "sport": "run", "intensity": "quality", "title": "Reps",
                                            "duration_min": 30, "steps": [step] * 3}]}
        metric, in_miles = coach.validate_plan(plan), coach.validate_plan(plan, units=MILES)
        self.assertEqual((in_miles["valid"], in_miles["errors"]), (metric["valid"], metric["errors"]))
        self.assertFalse([e for e in in_miles["errors"] if "rendered watch_plan" in e])

    def test_a_long_plan_in_miles_keeps_whole_steps(self):
        def step(meters, pace):
            return {"kind": "work", "distance_m": meters,
                    "target": {"kind": "pace", "low_sec_per_km": pace, "high_sec_per_km": pace}}
        self.assertEqual(coach.render_steps_watch_plan([step(1600, 280)] * 4, units=MILES), "4x1mi @ 7:31/mi")
        ladder = [step(1000 + 10 * n, 270 + n) for n in range(6)]
        text = coach.render_steps_watch_plan(ladder, units=MILES)
        self.assertLessEqual(len(text), coach.MAX_PLAN)
        self.assertTrue(all(part.endswith("/mi") for part in text.split(" + ")), text)

    def test_plan_text_in_miles(self):
        session = PLAN["sessions"][0]
        self.assertEqual(coach.render_session_watch_plan(session, units=MILES),
                         "2mi WU + 4x1000m @ 7:31-7:47/mi (2min jog)")
        self.assertEqual(coach.render_session_watch_plan(session, lang="zht", units=MILES),
                         "暖身 2mi + 4x1000m 配速 7:31-7:47/mi（慢跑 2分鐘）")
        self.assertEqual(coach.render_session_watch_plan(session), "3219m WU + 4x1k @ 4:40-4:50 (2min jog)")

    def test_chinese_miles_join_their_number(self):
        self.assertEqual(coach.clean_watch_text("今天跑 5.1 英里收工", 120), "今天跑 5.1英里收工")


class WatchUnitsTests(support.CliCase):
    def run_morning(self, units):
        bridge = FakeBridge()
        bridge.watch_units = units
        _, out = self.call("morning", "--channel", "watch", "--tz", "Asia/Taipei", "--now", f"{DAY}T09:00",
                           "--plan", str(self.write_plan()), garmin=FakeGarmin(), bridge=bridge)
        return out["tasks"][0]["evidence"]

    def write_plan(self):
        path = self.root / "plan.json"
        path.write_text(json.dumps(PLAN), encoding="utf-8")
        return path

    def test_the_task_follows_the_unit_the_watch_reported(self):
        evidence = self.run_morning("statute")
        self.assertEqual(evidence["units"], distance_units.note(MILES))
        target = evidence["planned_sessions"][0]["steps"][1]["steps"][0]["target"]
        self.assertEqual((target["low_per_mi"], target["high_per_mi"]), ("7:31", "7:47"))

    def test_a_metric_watch_or_an_older_bridge_adds_nothing(self):
        for units in ("metric", None):
            with self.subTest(units=units):
                evidence = self.run_morning(units)
                self.assertNotIn("units", evidence)
                self.assertNotIn("_per_mi", str(evidence))

    def test_the_last_reported_unit_is_kept_and_can_change_back(self):
        face_update.remember({"app_version": "1.1.17", "watch_units": "statute"})
        self.assertEqual(face_update.watch_units(), MILES)
        face_update.remember({"app_version": "1.1.17", "watch_units": "metric"})
        self.assertEqual(face_update.watch_units(), distance_units.METRIC)


if __name__ == "__main__":
    unittest.main()
