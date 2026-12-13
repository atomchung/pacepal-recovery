import datetime as dt
import os
import pathlib
import tempfile
import unittest

import support  # noqa: F401  (puts scripts/ on sys.path)
import readings


class ReadingsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = readings.path_for(pathlib.Path(self.tmp.name) / "journal-answers.jsonl")

    def test_record_and_read_back_private(self):
        self.assertEqual(self.path.name, "readings.jsonl")
        self.assertTrue(readings.record(self.path, "2026-12-13", {"hrv": 58, "resting_hr": 51, "sleep_minutes": 412}))
        self.assertTrue(readings.record(self.path, dt.date(2026, 12, 14), {"hrv": 61.5, "sleep_minutes": None}))
        self.assertEqual(readings.read(self.path), {"2026-12-13": {"hrv": 58, "resting_hr": 51, "sleep_minutes": 412},
                                                    "2026-12-14": {"hrv": 61.5}})
        self.assertEqual(os.stat(self.path).st_mode & 0o777, 0o600)
        self.assertEqual(self.path.read_text().splitlines()[0], '{"schema_version": 1}')

    def test_a_later_read_of_the_same_morning_fills_in(self):
        readings.record(self.path, "2026-12-14", {"sleep_minutes": 400})
        readings.record(self.path, "2026-12-14", {"hrv": 60, "sleep_minutes": 405})
        self.assertEqual(readings.read(self.path), {"2026-12-14": {"sleep_minutes": 405, "hrv": 60}})

    def test_nothing_to_record_and_old_mornings_drop(self):
        self.assertFalse(readings.record(self.path, "2026-12-14", {"hrv": None}))
        self.assertFalse(self.path.exists())
        start = dt.date(2026, 1, 1)
        for i in range(readings.KEEP_DAYS + 10):
            readings.record(self.path, start + dt.timedelta(days=i), {"hrv": 50 + i % 5})
        stored = readings.read(self.path)
        self.assertEqual(len(stored), readings.KEEP_DAYS)
        self.assertEqual(min(stored), (start + dt.timedelta(days=10)).isoformat())
        window = readings.read(self.path, dt.date(2026, 4, 1), dt.date(2026, 4, 3))
        self.assertEqual(list(window), ["2026-04-01", "2026-04-02", "2026-04-03"])

    def test_the_score_keeps_its_version_and_flag_and_null_is_no_score(self):
        readings.record(self.path, "2026-12-14", {"hrv": 60, "recovery_score": 72, "score_version": 1,
                                                  "calibrating": True})
        readings.record(self.path, "2026-12-14", {"recovery_score": 58, "score_version": 2})
        self.assertEqual(readings.read(self.path)["2026-12-14"],
                         {"hrv": 60, "recovery_score": 58, "score_version": 2})
        readings.record(self.path, "2026-12-15", {"sleep_minutes": 400, "recovery_score": None, "score_version": 2,
                                                  "calibrating": "yes"})
        self.assertEqual(readings.read(self.path)["2026-12-15"], {"sleep_minutes": 400})
        self.assertFalse(readings.record(self.path, "2026-12-16", {"score_version": 2, "calibrating": False}))

    def test_from_morning(self):
        facts = {"overnight_upload_pending": False, "hrv": {"last_night": 58}, "resting_hr": {"today": 51},
                 "sleep": {"minutes": 412}}
        self.assertEqual(readings.from_morning(facts), {"hrv": 58, "resting_hr": 51, "sleep_minutes": 412})
        self.assertIsNone(readings.from_morning({**facts, "overnight_upload_pending": True}))
        self.assertIsNone(readings.from_morning({**facts, "no_overnight_data": True}))
        self.assertIsNone(readings.from_morning({"hrv": {}, "resting_hr": {}, "sleep": {}}))

    def test_a_broken_line_costs_only_that_morning(self):
        self.path.write_text('{"schema_version": 1}\n{"date": "2026-01-01", "hrv": 60}\nnot json\n'
                             '["no date"]\n{"date": "2026-01-03", "hrv": 62}\n')
        self.assertEqual(readings.read(self.path), {"2026-01-01": {"hrv": 60}, "2026-01-03": {"hrv": 62}})
        self.assertTrue(readings.record(self.path, "2026-01-04", {"hrv": 64}))
        self.assertEqual(list(readings.read(self.path)), ["2026-01-01", "2026-01-03", "2026-01-04"])

    def test_another_version_is_an_error(self):
        self.path.write_text('{"schema_version": 2}\n')
        with self.assertRaisesRegex(readings.ReadingsError, "version"):
            readings.read(self.path)
        # A blank line first changes nothing, and a record leaves the file as it was.
        content = '\n{"schema_version": 2}\n{"date": "2026-01-01", "hrv": 60, "new_field": 1}\n'
        self.path.write_text(content)
        with self.assertRaisesRegex(readings.ReadingsError, "version"):
            readings.record(self.path, "2026-01-02", {"hrv": 61})
        self.assertEqual(self.path.read_text(), content)


if __name__ == "__main__":
    unittest.main()
