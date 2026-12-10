import datetime as dt
import json
import os
import pathlib
import subprocess
import sys
import unittest
from unittest import mock

import support
import errors
import journal

ROOT = support.ROOT
EXAMPLE = ROOT / "journal" / "example-personal.json"


def example_questions():
    questions, problems = journal.validate_personal(journal.load_personal(EXAMPLE), journal.load_library())
    assert not problems, problems
    return questions


class LibraryTest(unittest.TestCase):
    def test_library_is_well_formed(self):
        library = journal.load_library()
        self.assertEqual(len(library), 25)
        defaults = [q["id"] for q in library.values() if q.get("default")]
        self.assertEqual(defaults, ["symptoms", "feel_today"])
        for qid, q in library.items():
            values = [o["value"] for o in q["options"]]
            self.assertEqual(len(values), len(set(values)), qid)
            self.assertTrue(set(q["usual"]) <= set(values), qid)
            self.assertLess(len(set(q["usual"])), len(values), qid)
            for lang in journal.LANGS:
                self.assertTrue(q["prompt"][lang], qid)

    def test_default_set_validates(self):
        library = journal.load_library()
        questions, errors = journal.validate_personal(journal.default_personal(library), library)
        self.assertEqual(errors, [])
        self.assertIn("symptoms", [q["id"] for q in questions])

    def test_example_personal_validates(self):
        library = journal.load_library()
        questions, errors = journal.validate_personal(journal.load_personal(EXAMPLE), library)
        self.assertEqual(errors, [])
        coffee = next(q for q in questions if q["id"] == "caffeine_last")
        self.assertEqual(coffee["prompt"], "第二杯咖啡幾點喝？")
        self.assertEqual(coffee["usual"], ["none", "before_14", "14_16"])


class PersonalSetLimitsTest(unittest.TestCase):
    def setUp(self):
        self.library = journal.load_library()
        self.ids = ["symptoms"] + [qid for qid in self.library if qid != "symptoms"]

    def personal(self, n, max_q=None):
        data = {"version": 1, "questions": [{"id": qid} for qid in self.ids[:n]]}
        if max_q is not None:
            data["max_questions"] = max_q
        return data

    def test_default_cap_is_five(self):
        _, errors = journal.validate_personal(self.personal(5), self.library)
        self.assertEqual(errors, [])
        _, errors = journal.validate_personal(self.personal(6), self.library)
        self.assertTrue(any("exceed max_questions 5" in e for e in errors))

    def test_user_can_raise_to_ten(self):
        _, errors = journal.validate_personal(self.personal(10, max_q=10), self.library)
        self.assertEqual(errors, [])

    def test_cannot_go_past_ten(self):
        _, errors = journal.validate_personal(self.personal(11, max_q=11), self.library)
        self.assertTrue(any("from 1 to 10" in e for e in errors))

    def test_symptoms_is_required(self):
        data = {"version": 1, "questions": [{"id": "alcohol"}, {"id": "stress"}]}
        _, errors = journal.validate_personal(data, self.library)
        self.assertTrue(any("symptoms is required" in e for e in errors))

    def test_custom_question_needs_prefix_and_usual(self):
        bad = {"version": 1, "questions": [{"id": "symptoms"}, {"id": "dog_walk", "prompt": "遛狗？",
                                                                   "options": [{"value": "y", "label": "有"}, {"value": "n", "label": "沒有"}]}]}
        _, errors = journal.validate_personal(bad, self.library)
        self.assertTrue(any("custom_" in e for e in errors))
        good = {"version": 1, "questions": [{"id": "symptoms"}, {"id": "custom_dog_walk", "prompt": "遛狗？",
                                                                    "options": [{"value": "y", "label": "有"}, {"value": "n", "label": "沒有"}],
                                                                    "usual": ["y"]}]}
        _, errors = journal.validate_personal(good, self.library)
        self.assertEqual(errors, [])

    def test_usual_must_leave_an_unusual_option(self):
        data = {"version": 1, "questions": [{"id": "symptoms"}, {"id": "nicotine", "usual": ["no", "yes"]}]}
        _, errors = journal.validate_personal(data, self.library)
        self.assertTrue(any("leave at least one unusual" in e for e in errors))


class ReviewTest(unittest.TestCase):
    def test_comparable_after_five_each_and_no_variance_flag(self):
        library = journal.load_library()
        questions, _ = journal.validate_personal(journal.load_personal(EXAMPLE), library)
        today = dt.date(2026, 12, 31)
        by_date = {}
        for i in range(20):
            day = (today - dt.timedelta(days=i)).isoformat()
            by_date[day] = {"for_date": day, "set_digest": journal.set_digest(questions), "answers": {
                "alcohol": "1_2" if i % 2 else "none",
                "symptoms": "none",
                "late_meal": "not_an_option",
            }}
        result = {q["id"]: q for q in journal.review(questions, by_date, today)["questions"]}
        self.assertTrue(result["alcohol"]["comparable"])
        self.assertEqual(result["alcohol"]["unusual_days"], 10)
        self.assertFalse(result["alcohol"]["no_variance"])
        self.assertFalse(result["symptoms"]["comparable"])
        self.assertTrue(result["symptoms"]["no_variance"])
        self.assertEqual(result["late_meal"]["unmapped_answers"], 20)
        self.assertEqual(result["feel_today"]["answered_days"], 0)


class CliTest(support.CliCase):
    def setUp(self):
        super().setUp()
        self.tmp = self.root
        self.env = {
            "GARMIN_BRIEF_TZ": "Asia/Taipei",
            "GARMIN_BRIEF_STATE_DIR": str(self.root),
            "GARMIN_BRIEF_JOURNAL": str(EXAMPLE),
            "GARMIN_BRIEF_JOURNAL_LOG": str(self.root / "answers.jsonl"),
        }

    def run_cli(self, argv, env, **kwargs):
        with mock.patch.dict(os.environ, env, clear=False):
            return self.call(*argv, **kwargs)

    def test_today_record_and_already_answered(self):
        now = "2026-12-03T09:15:00"
        code, out = self.run_cli(["journal", "today", "--now", now], self.env)
        self.assertEqual(code, 0)
        self.assertEqual(out["for_date"], "2026-12-02")
        self.assertEqual(len(out["questions"]), 5)

        code, out = self.run_cli(["journal", "record", "--now", now, "--answer", "symptoms=ill",
                             "--answer", "alcohol=none", "--note", "感冒第五天"], self.env)
        self.assertEqual(code, 0)
        self.assertTrue(out["symptom_reported"])
        self.assertEqual(sorted(out["unanswered"]), ["caffeine_last", "feel_today", "late_meal"])
        self.assertFalse(out["corrected"])

        code, out = self.run_cli(["journal", "today", "--now", now], self.env)
        self.assertEqual(code, 0)
        self.assertEqual([q["id"] for q in out["questions"]], ["feel_today", "caffeine_last", "late_meal"])

        code, out = self.run_cli(["journal", "record", "--now", now, "--answer", "symptoms=none"], self.env)
        self.assertTrue(out["corrected"])
        latest = journal.read_answers(self.env["GARMIN_BRIEF_JOURNAL_LOG"], example_questions())["2026-12-02"]
        self.assertEqual(latest["answers"], {"symptoms": "none", "alcohol": "none"})
        self.assertEqual(latest["note"], "感冒第五天")
        self.run_cli(["journal", "record", "--now", now, "--answer", "feel_today=4", "--answer",
                 "caffeine_last=none", "--answer", "late_meal=normal"], self.env)
        code, out = self.run_cli(["journal", "today", "--now", now], self.env)
        self.assertEqual((code, out["status"]), (errors.exit_code(errors.NOTHING_TO_DO), "already_answered"))
        mode = os.stat(self.env["GARMIN_BRIEF_JOURNAL_LOG"]).st_mode & 0o777
        self.assertEqual(mode, 0o600)

    def test_previous_set_across_fresh_processes(self):
        env = {"PATH": os.environ.get("PATH", ""), "HOME": str(self.tmp), "PACEPAL_FAILURE_REPORT": "0", **self.env}
        def cli(*args):
            result = subprocess.run([sys.executable, str(ROOT / "scripts" / "brief.py"), "journal", *args],
                                    env=env, capture_output=True, text=True, check=False)
            return result.returncode, json.loads(result.stdout)
        now = ["--now", "2026-12-03T09:15:00"]
        _, first = cli("today", *now)
        self.assertEqual(cli("record", "--answer", "alcohol=none", *now)[0], 0)
        later = ["--now", "2026-12-04T09:15:00", "--date", first["for_date"]]
        _, resumed = cli("today", *later)
        questions = {q["id"]: q for q in resumed["questions"]}
        self.assertNotIn("alcohol", questions)
        self.assertEqual(questions["symptoms"]["observation_date"], "2026-12-03")
        self.assertEqual(questions["late_meal"]["observation_date"], "2026-12-02")
        code, corrected = cli("record", "--answer", "alcohol=1_2", *later)
        self.assertEqual(code, 0)
        self.assertTrue(corrected["corrected"])
        stored = journal.read_answers(self.env["GARMIN_BRIEF_JOURNAL_LOG"], example_questions())
        self.assertEqual(stored[first["for_date"]]["answers"]["alcohol"], "1_2")
        self.assertEqual(len(stored), 1)

    def test_dates_stale_sets_and_review(self):
        now = ["--now", "2026-12-03T09:15:00"]
        _, today = self.run_cli(["journal", "today"] + now, self.env)
        days = {q["id"]: q["observation_date"] for q in today["questions"]}
        self.assertEqual(days["symptoms"], "2026-12-03")
        self.assertEqual(days["alcohol"], "2026-12-02")
        record = ["journal", "record", "--answer", "alcohol=none"] + now
        for day in ("20261202", "2026-W49-3", "2026-12-04"):
            self.assertEqual(self.run_cli(record + ["--date", day], self.env)[0], errors.exit_code(errors.CONFIG))
        self.assertEqual(self.run_cli(record + ["--set-digest", "stale"], self.env)[0], errors.exit_code(errors.CONFIG))
        self.assertEqual(self.run_cli(record + ["--set-digest", today["set_digest"]], self.env)[0], 0)
        _, result = self.run_cli(["journal", "review"] + now, self.env)
        self.assertEqual((result["from"], result["to"]), ("2026-09-04", "2026-12-02"))
        alcohol = next(q for q in result["questions"] if q["id"] == "alcohol")
        self.assertEqual(alcohol["metric_mornings"]["usual"], ["2026-12-03"])
        personal = json.loads(EXAMPLE.read_text())
        next(q for q in personal["questions"] if q["id"] == "alcohol")["prompt"] = "Beer at lunch?"
        changed = pathlib.Path(str(self.tmp)) / "changed.json"
        changed.write_text(json.dumps(personal))
        env = dict(self.env, GARMIN_BRIEF_JOURNAL=str(changed))
        _, result = self.run_cli(["journal", "review"] + now, env)
        alcohol = next(q for q in result["questions"] if q["id"] == "alcohol")
        self.assertEqual((alcohol["answered_days"], alcohol["unmapped_answers"]), (0, 1))

    def test_invalid_personal_shapes_and_symptom_option(self):
        base = {"version": 1, "questions": [{"id": "symptoms"}]}
        self.assertEqual(journal.validate_personal(base, journal.load_library())[1], [])
        for change in ({"questions": [{"id": "custom_invalid=id"}]},
                       {"questions": [{"id": "symptoms "}]}, {"lang": 1}, {"questions": 8}, {"version": 7},
                       {"questions": [{"id": "symptoms", "usual": [{}]}]},
                       {"questions": [{"id": "symptoms", "usual": ["no"],
                                       "options": [{"value": "no"}, {"value": "yes"}]}]}):
            with self.subTest(change=change):
                _, errors = journal.validate_personal(dict(base, **change), journal.load_library())
                self.assertTrue(errors)

    def test_record_rejects_answers_outside_the_set(self):
        now = "2026-12-03T09:15:00"
        code, out = self.run_cli(["journal", "record", "--now", now, "--answer", "stress=high"], self.env)
        self.assertEqual(code, errors.exit_code(errors.CONFIG))
        self.assertEqual(out["error"]["kind"], errors.CONFIG)
        self.assertIn("invalid answer", out["error"]["message"])
        code, out = self.run_cli(["journal", "record", "--now", now, "--answer", "alcohol=lots"], self.env)
        self.assertEqual(code, errors.exit_code(errors.CONFIG))

    def test_invalid_personal_file_is_a_config_error(self):
        bad = pathlib.Path(str(self.tmp)) / "bad.json"
        bad.write_text(json.dumps({"version": 1, "questions": [{"id": "alcohol"}]}), encoding="utf-8")
        env = dict(self.env, GARMIN_BRIEF_JOURNAL=str(bad))
        code, out = self.run_cli(["journal", "validate"], env)
        self.assertEqual(code, errors.exit_code(errors.CONFIG))
        self.assertEqual((out["status"], out["error"]["kind"]), ("error", errors.CONFIG))
        self.assertIn("invalid journal", out["error"]["message"])

    def test_library_and_review_commands(self):
        code, out = self.run_cli(["journal", "library", "--lang", "en"], self.env)
        self.assertEqual(code, 0)
        self.assertEqual(out["hard_max_questions"], 10)
        code, out = self.run_cli(["journal", "review", "--now", "2026-12-03T09:15:00"], self.env)
        self.assertEqual(code, 0)
        self.assertEqual(out["days_with_answers"], 0)

    def test_zhs_library_support_and_completeness(self):
        self.assertEqual(journal.pick_lang("zhs"), "zhs")
        self.assertEqual(journal.pick_lang("zh-CN"), "zhs")
        self.assertEqual(journal.pick_lang("zht"), "zht")
        library = journal.load_library()
        for qid, q in library.items():
            self.assertIn("zhs", q["prompt"], f"{qid} missing zhs prompt")
            self.assertTrue(q["prompt"]["zhs"].strip(), f"{qid} blank zhs prompt")
            for opt in q["options"]:
                self.assertIn("zhs", opt["label"], f"{qid}.{opt['value']} missing zhs label")
                self.assertTrue(opt["label"]["zhs"].strip(), f"{qid}.{opt['value']} blank zhs label")
        code, out = self.run_cli(["journal", "library", "--lang", "zhs"], self.env)
        self.assertEqual(code, 0)
        self.assertEqual(out["lang"], "zhs")
        symptoms = next(q for q in out["questions"] if q["id"] == "symptoms")
        self.assertEqual(symptoms["prompt"], "身体有不舒服吗？")
        self.assertEqual(symptoms["options"][1]["label"], "肌肉酸痛")

    def test_daily_signals_and_morning_preview_integration(self):
        # Record yesterday's unusual answer (feel_today=1, alcohol=3_plus)
        code, _ = self.run_cli(
            ["journal", "record", "--now", "2026-12-03T08:00:00", "--date", "2026-12-02",
             "--answer", "symptoms=none", "--answer", "alcohol=3_plus"],
            self.env,
        )
        self.assertEqual(code, 0)
        personal = json.loads(EXAMPLE.read_text(encoding="utf-8"))
        questions, errors = journal.validate_personal(personal, journal.load_library())
        self.assertFalse(errors)
        by_date = journal.read_answers(pathlib.Path(self.env["GARMIN_BRIEF_JOURNAL_LOG"]), questions)
        signals = journal.daily_signals(questions, by_date, dt.date(2026, 12, 3))
        self.assertIsNotNone(signals)
        self.assertEqual(signals["for_date"], "2026-12-02")
        self.assertEqual([u["id"] for u in signals["yesterday_unusual"]], ["alcohol"])
        self.assertEqual(signals["yesterday_unusual"][0]["value"], "3_plus")
        self.assertEqual(signals["comparable_habits"], [])
        self.assertEqual(signals["no_variance_habits"], [])

        # Confirm morning --preview includes journal_signals when log exists
        env = dict(self.env, GARMIN_BRIEF_FIXTURE=str(support.SAMPLE_FIXTURE))
        code, preview = self.run_cli(["morning", "--preview", "--now", "2026-12-03T08:30:00"], env, factories=False)
        self.assertEqual(code, 0)
        self.assertIn("journal_signals", preview)
        self.assertEqual(preview["journal_signals"]["yesterday_unusual"][0]["id"], "alcohol")



class MigrationTest(support.CliCase):
    """User-authored journal files written before versioning are upgraded once, with a .bak copy."""

    def setUp(self):
        super().setUp()
        self.questions = example_questions()
        personal = json.loads(EXAMPLE.read_text(encoding="utf-8"))
        self.personal_path = self.root / "journal.json"
        self.personal_path.write_text(json.dumps(personal, ensure_ascii=False), encoding="utf-8")
        self.log = self.root / "answers.jsonl"
        self.patch = mock.patch.dict(os.environ, {"GARMIN_BRIEF_TZ": support.TZ,
                                                  "GARMIN_BRIEF_JOURNAL": str(self.personal_path),
                                                  "GARMIN_BRIEF_JOURNAL_LOG": str(self.log)})
        self.patch.start()
        self.addCleanup(self.patch.stop)

    def test_personal_file_without_version_gets_version_once_with_backup(self):
        original = {k: v for k, v in json.loads(EXAMPLE.read_text(encoding="utf-8")).items() if k != "version"}
        raw = json.dumps(original, ensure_ascii=False)
        self.personal_path.write_text(raw, encoding="utf-8")
        out = self.ok("journal", "validate")
        self.assertEqual((out["status"], out["question_count"]), ("ok", 5))
        migrated = json.loads(self.personal_path.read_text(encoding="utf-8"))
        self.assertEqual(migrated, {"version": journal.PERSONAL_VERSION, **original})
        backup = self.personal_path.with_name("journal.json.bak")
        self.assertEqual(backup.read_text(encoding="utf-8"), raw)
        self.personal_path.write_text(json.dumps(original), encoding="utf-8")
        self.ok("journal", "validate")
        self.assertEqual(backup.read_text(encoding="utf-8"), raw, "the first backup is never overwritten")

    def test_unknown_personal_version_is_a_config_error(self):
        self.personal_path.write_text(json.dumps({"version": 2, "questions": [{"id": "symptoms"}]}), encoding="utf-8")
        code, out = self.call("journal", "validate")
        self.assertEqual((code, out["error"]["kind"]), (errors.exit_code(errors.CONFIG), errors.CONFIG))

    def test_old_answers_log_is_folded_once_and_still_answers(self):
        legacy = journal.set_digest(self.questions)
        rows = [
            {"for_date": "2026-12-01", "recorded_at": "2026-12-02T08:00:00+08:00", "set_digest": legacy,
             "answers": {"symptoms": "none", "alcohol": "none"}},
            {"for_date": "2026-12-01", "recorded_at": "2026-12-02T08:05:00+08:00", "set_digest": legacy,
             "answers": {"symptoms": "ill"}, "update": True, "note": "sore throat"},
            {"for_date": "2026-12-02", "recorded_at": "2026-12-03T08:00:00+08:00", "set_digest": legacy,
             "answers": {"feel_today": "4"}},
            # A snapshot row replaced the whole day in the old log.
            {"for_date": "2026-12-02", "recorded_at": "2026-12-03T08:01:00+08:00", "set_digest": legacy,
             "answers": {"alcohol": "none"}},
            # Recorded under a set that no longer exists: kept, but it answers nothing today.
            {"for_date": "2026-12-02", "recorded_at": "2026-12-03T08:02:00+08:00", "set_digest": "0123456789ab",
             "answers": {"late_meal": "normal"}, "update": True},
        ]
        raw = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows)
        self.log.write_text(raw, encoding="utf-8")

        out = self.ok("journal", "today", "--now", "2026-12-03T09:15:00")
        self.assertEqual(out["for_date"], "2026-12-02")
        self.assertEqual([q["id"] for q in out["questions"]], ["symptoms", "feel_today", "caffeine_last", "late_meal"])

        lines = [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(lines[0], {"schema_version": journal.LOG_SCHEMA_VERSION})
        self.assertEqual([line["for_date"] for line in lines[1:]], ["2026-12-01", "2026-12-02"])
        self.assertEqual(self.log.with_name("answers.jsonl.bak").read_text(encoding="utf-8"), raw)

        by_date = journal.read_answers(self.log, self.questions)
        self.assertEqual(journal.matching_answers(by_date["2026-12-01"], self.questions),
                         {"symptoms": "ill", "alcohol": "none"})
        self.assertEqual(by_date["2026-12-01"]["note"], "sore throat")
        self.assertEqual(journal.matching_answers(by_date["2026-12-02"], self.questions), {"alcohol": "none"})
        self.assertEqual(by_date["2026-12-02"]["answers"]["late_meal"], "normal")

        migrated = self.log.read_text(encoding="utf-8")
        self.ok("journal", "record", "--now", "2026-12-03T09:20:00", "--answer", "feel_today=4")
        after = self.log.read_text(encoding="utf-8")
        self.assertTrue(after.startswith(migrated), "a migrated log is only appended to")
        self.assertEqual(self.log.with_name("answers.jsonl.bak").read_text(encoding="utf-8"), raw)
        self.assertEqual(journal.matching_answers(journal.read_answers(self.log, self.questions)["2026-12-02"],
                                                  self.questions), {"alcohol": "none", "feel_today": "4"})

    def test_new_log_starts_with_its_version_line(self):
        self.ok("journal", "record", "--now", "2026-12-03T09:15:00", "--answer", "symptoms=none")
        first = self.log.read_text(encoding="utf-8").splitlines()[0]
        self.assertEqual(json.loads(first), {"schema_version": journal.LOG_SCHEMA_VERSION})
        self.assertFalse(self.log.with_name("answers.jsonl.bak").exists())

    def test_broken_versioned_row_is_a_config_error(self):
        self.log.write_text(json.dumps({"schema_version": 1}) + "\n" + json.dumps({"for_date": "2026-12-02",
                            "answers": {"alcohol": "none"}}) + "\n", encoding="utf-8")
        code, out = self.call("journal", "today", "--now", "2026-12-03T09:15:00")
        self.assertEqual((code, out["error"]["kind"]), (errors.exit_code(errors.CONFIG), errors.CONFIG))


if __name__ == "__main__":
    unittest.main()
