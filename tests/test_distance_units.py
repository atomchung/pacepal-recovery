"""Miles in results and plan text when the watch is set to them (synthetic data only)."""
import json
import unittest

import support
from support import DAY, FakeBridge, FakeGarmin

import coach  # noqa: E402
import distance_units  # noqa: E402
import face_update  # noqa: E402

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
            self.assertIs(distance_units.localize(result, units), result)

    def test_miles_stand_next_to_the_metric_fields(self):
        result = {"weeks": [{"run_km": 16.09}], "distance_km": None, "avg_pace_sec_per_km": 298.3,
                  "steps": [{"distance_m": 1000}, {"distance_m": 8047}]}
        out = distance_units.localize(result, "statute")
        self.assertEqual(out["units"], distance_units.NOTE)
        self.assertEqual(out["weeks"], [{"run_km": 16.09, "run_mi": 10.0}])
        self.assertEqual((out["avg_pace_sec_per_km"], out["avg_pace_per_mi"]), (298.3, "8:00"))
        self.assertNotIn("distance_mi", out)
        self.assertEqual(out["steps"], [{"distance_m": 1000}, {"distance_m": 8047, "distance_mi": 5.0}])
        self.assertEqual(result["weeks"], [{"run_km": 16.09}])

    def test_a_result_without_distances_gets_no_note(self):
        result = {"kind": "check", "status": "ok"}
        self.assertEqual(distance_units.localize(result, "statute"), result)

    def test_plan_text_in_miles(self):
        session = PLAN["sessions"][0]
        self.assertEqual(coach.render_session_watch_plan(session, miles=True),
                         "2mi WU + 4x1000m @ 7:31-7:47/mi (2min jog)")
        self.assertEqual(coach.render_session_watch_plan(session, lang="zht", miles=True),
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
        self.assertEqual(evidence["units"], distance_units.NOTE)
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
        self.assertEqual(face_update.watch_units(), "statute")
        face_update.remember({"app_version": "1.1.17", "watch_units": "metric"})
        self.assertEqual(face_update.watch_units(), "metric")


if __name__ == "__main__":
    unittest.main()
