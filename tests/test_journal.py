import datetime as dt
import json
import os
import pathlib
import subprocess
import tempfile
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
        self.assertFalse([q["id"] for q in library.values() if "default" in q])
        named = journal.FIRST_SET + journal.FIRST_SET_FILL + journal.ONBOARDING_CHOICES
        self.assertTrue(set(named) <= set(library))
        self.assertEqual(list(library)[:5], list(journal.FIRST_SET + journal.FIRST_SET_FILL))
        self.assertEqual([qid for qid, q in library.items() if q.get("only_if_mentioned")],
                         ["nicotine", "medication", "menstrual"])
        for qid, q in library.items():
            values = [o["value"] for o in q["options"]]
            self.assertEqual(len(values), len(set(values)), qid)
            self.assertTrue(set(q["usual"]) <= set(values), qid)
            self.assertLess(len(set(q["usual"])), len(values), qid)
            for lang in journal.LANGS:
                self.assertTrue(q["prompt"][lang], qid)

    def test_localized_duration_boundaries(self):
        library = journal.load_library()
        for key, short_fr, long_fr, short_ja, long_ja in (
            ("screen_before_bed", "1 h ou moins", "Plus de 1 h", "1時間以内", "1時間超"),
            ("nap", "30 min ou moins", "Plus de 30 min", "30分以内", "30分超"),
        ):
            short, long = library[key]["options"][-2:]
            self.assertIn(short["value"], library[key]["usual"])
            self.assertNotIn(long["value"], library[key]["usual"])
            self.assertEqual([short["label"]["fr"], long["label"]["fr"]], [short_fr, long_fr])
            self.assertEqual([short["label"]["ja"], long["label"]["ja"]], [short_ja, long_ja])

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

    def test_cap_is_five(self):
        _, errors = journal.validate_personal(self.personal(5), self.library)
        self.assertEqual(errors, [])
        _, errors = journal.validate_personal(self.personal(6), self.library)
        self.assertTrue(any("exceed max_questions 5" in e for e in errors))

    def test_cap_cannot_be_raised(self):
        _, errors = journal.validate_personal(self.personal(6, max_q=10), self.library)
        self.assertTrue(any("from 1 to 5" in e for e in errors))
        _, errors = journal.validate_personal(self.personal(3, max_q=3), self.library)
        self.assertEqual(errors, [])

    def test_symptoms_is_asked_first(self):
        data = {"version": 1, "questions": [{"id": "alcohol"}, {"id": "symptoms"}, {"id": "stress"}]}
        questions, errors = journal.validate_personal(data, self.library)
        self.assertEqual(errors, [])
        self.assertEqual([q["id"] for q in questions], ["symptoms", "alcohol", "stress"])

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


class JournalCliCase(support.CliCase):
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


class CliTest(JournalCliCase):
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

    def test_open_legacy_question_keeps_its_anchor_and_wording(self):
        q = {"id": "custom", "prompt": "Yesterday?", "options": []}
        item, = journal.open_questions([q], {}, "2026-12-02")
        self.assertEqual((item["period"], item["observation_date"], item["prompt"]),
                         ("previous_day", "2026-12-02", "Yesterday?"))

    def test_partially_answered_legacy_card_retains_original_key(self):
        old = [{"id": name, "prompt": name, "options": [{"value": "a", "label": "A"}]}
               for name in ("left", "right")]
        kept = journal._asked_day({"sets": {"old": {"questions": old}}, "latest": "old"})
        questions = kept["sets"]["old"]["questions"]
        entry = {"answers": {"left": "a"}, "question_digests": {"left": journal.question_digest(questions[0])}}
        pending = journal.open_questions(questions, {"2026-12-02": entry}, "2026-12-02")
        self.assertEqual([q["id"] for q in pending], ["right"])
        self.assertEqual(kept["latest"], "old")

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
        current = next(q for q in first["questions"] if q["id"] == "symptoms")
        self.assertNotIn("今早", questions["symptoms"]["prompt"])
        self.assertTrue(current["prompt"].startswith("今早"), current)
        self.assertEqual(first["set_digest"], resumed["set_digest"])
        self.assertEqual(questions["symptoms"]["period"], "morning")
        self.assertEqual(questions["late_meal"]["period"], "previous_day")
        self.assertEqual(questions["symptoms"]["options"][0]["tap"], "2026-12-02:symptoms=none")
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
        self.assertEqual(out["max_questions"], 5)
        self.assertEqual(out["first_set"], ["symptoms", "feel_today", "alcohol", "caffeine_last", "late_meal"])
        self.assertEqual(out["onboarding_choices"], list(journal.ONBOARDING_CHOICES))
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



def answered(questions, day, answers):
    """One answers-log day as read_answers returns it, matched to the questions' current wording."""
    return {"for_date": day, "answers": dict(answers),
            "question_digests": {q["id"]: journal.question_digest(q) for q in questions if q["id"] in answers}}


class FirstSetTest(unittest.TestCase):
    def setUp(self):
        self.library = journal.load_library()

    def ids(self, personal):
        questions, problems = journal.validate_personal(personal, self.library)
        self.assertEqual(problems, [])
        return [q["id"] for q in questions]

    def test_without_a_named_item(self):
        self.assertEqual(self.ids(journal.first_set("zhs")),
                         ["symptoms", "feel_today", "alcohol", "caffeine_last", "late_meal"])
        self.assertEqual(journal.default_personal(self.library, "en"), journal.first_set("en"))

    def test_named_item_comes_third_and_the_fill_stops_at_five(self):
        self.assertEqual(self.ids(journal.first_set("zht", "stress")),
                         ["symptoms", "feel_today", "stress", "alcohol", "caffeine_last"])
        self.assertEqual(self.ids(journal.first_set("zht", "caffeine_last")),
                         ["symptoms", "feel_today", "caffeine_last", "alcohol", "late_meal"])
        custom = {"id": "custom_overtime", "prompt": "昨天加班到幾點？", "usual": ["none"],
                  "options": [{"value": "none", "label": "沒加班"}, {"value": "after_21", "label": "21 點後"}]}
        self.assertEqual(self.ids(journal.first_set("zht", custom)),
                         ["symptoms", "feel_today", "custom_overtime", "alcohol", "caffeine_last"])

    def test_every_onboarding_choice_makes_a_valid_set(self):
        for choice in journal.ONBOARDING_CHOICES:
            with self.subTest(choice=choice):
                ids = self.ids(journal.first_set("en", choice))
                self.assertEqual(len(ids), 5)
                self.assertEqual(ids[:3], ["symptoms", "feel_today", choice])


class CapMigrationTest(unittest.TestCase):
    def test_a_set_of_more_than_five_keeps_five_once_with_a_backup(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp) / "journal.json"
            ids = ["alcohol", "symptoms", "feel_today", "stress", "nap", "mood", "travel"]
            path.write_text(json.dumps({"version": 1, "max_questions": 8, "questions": [{"id": i} for i in ids]}))
            data = journal.load_personal(path)
            self.assertEqual([q["id"] for q in data["questions"]], ["symptoms", "alcohol", "feel_today", "stress", "nap"])
            self.assertEqual(data["max_questions"], 5)
            self.assertEqual([r["item"]["id"] for r in data["retired"]], ["mood", "travel"])
            self.assertEqual(data["changes"][-1]["kind"], "cap")
            self.assertFalse(data["changes"][-1]["announced"])
            self.assertTrue(path.with_name("journal.json.bak").exists())
            self.assertEqual(json.loads(path.read_text()), data)
            self.assertEqual(journal.validate_personal(data, journal.load_library())[1], [])
            self.assertEqual(journal.load_personal(path), data)


class ReplyTest(unittest.TestCase):
    def setUp(self):
        self.questions = example_questions()
        self.by_id = {q["id"]: q for q in self.questions}

    def test_open_questions_carry_tap_values_with_the_day(self):
        asked = journal.open_questions(self.questions, {}, "2026-12-06")
        alcohol = next(q for q in asked if q["id"] == "alcohol")
        self.assertEqual([o["tap"] for o in alcohol["options"]],
                         ["2026-12-06:alcohol=none", "2026-12-06:alcohol=1_2", "2026-12-06:alcohol=3_plus"])
        self.assertNotIn("tap", self.questions[2]["options"][0])

    def test_taps_name_their_day_and_question(self):
        reply = journal.parse_reply("2026-12-06:symptoms=none\n2026-12-06:alcohol=1_2, 2026-12-06:feel_today=4",
                                    self.questions)
        self.assertEqual(reply, {"for_date": "2026-12-06",
                                 "answers": {"symptoms": "none", "alcohol": "1_2", "feel_today": "4"}})
        # A value that is a prefix of another stays apart from it.
        reply = journal.parse_reply("2026-12-06:caffeine_last=14_16", self.questions)
        self.assertEqual(reply["answers"], {"caffeine_last": "14_16"})
        with self.assertRaisesRegex(journal.JournalError, "different days"):
            journal.parse_reply("2026-12-06:alcohol=none 2026-12-07:symptoms=none", self.questions)
        with self.assertRaisesRegex(journal.JournalError, "names no option"):
            journal.parse_reply("2026-12-06:alcohol=lots", self.questions)

    def test_one_line_of_numbers_follows_the_listed_order(self):
        for text in ("1 4 1 2 1", "14121", "1,4,1,2,1", "1、4、1、2、1", " 1 4 1 2 1 "):
            with self.subTest(text=text):
                reply = journal.parse_reply(text, self.questions)
                self.assertIsNone(reply["for_date"])
                self.assertEqual(reply["answers"], {"symptoms": "none", "feel_today": "4", "alcohol": "none",
                                                    "caffeine_last": "before_14", "late_meal": "normal"})
        self.assertEqual(journal.parse_reply("1 - 3 x 1", self.questions)["answers"],
                         {"symptoms": "none", "alcohol": "3_plus", "late_meal": "normal"})
        with self.assertRaisesRegex(journal.JournalError, "4 numbers for 5 questions"):
            journal.parse_reply("1 4 1 2", self.questions)
        with self.assertRaisesRegex(journal.JournalError, "not one of its 3 options"):
            journal.parse_reply("1 4 5 2 1", self.questions)

    def test_one_question_takes_its_number_value_or_label(self):
        feel = [self.by_id["feel_today"]]
        self.assertEqual(journal.parse_reply("3", feel)["answers"], {"feel_today": "3"})
        symptoms = [self.by_id["symptoms"]]
        for text in ("沒有", "沒有。", "1", "none"):
            with self.subTest(text=text):
                self.assertEqual(journal.parse_reply(text, symptoms)["answers"], {"symptoms": "none"})
        self.assertEqual(journal.parse_reply("肌肉痠痛", symptoms)["answers"], {"symptoms": "sore"})
        with self.assertRaisesRegex(journal.JournalError, "id=value"):
            journal.parse_reply("昨天跑完腿很痠", symptoms)

    def test_a_sentence_is_left_to_the_agent(self):
        with self.assertRaisesRegex(journal.JournalError, "id=value pairs"):
            journal.parse_reply("沒有不舒服，昨晚喝了兩杯", self.questions)
        with self.assertRaisesRegex(journal.JournalError, "empty"):
            journal.parse_reply("  ", self.questions)

    def test_reply_questions_are_the_open_ones_unless_the_numbers_fit_the_whole_set(self):
        by_date = {"2026-12-06": answered(self.questions, "2026-12-06", {"symptoms": "none", "alcohol": "none"})}
        still_open = journal.reply_questions(self.questions, by_date, "2026-12-06", "4 2 1")
        self.assertEqual([q["id"] for q in still_open], ["feel_today", "caffeine_last", "late_meal"])
        whole = journal.reply_questions(self.questions, by_date, "2026-12-06", "1 4 1 2 1")
        self.assertEqual(len(whole), 5)


class CompareTest(unittest.TestCase):
    """Next-morning HRV, resting HR and sleep after usual and unusual days."""

    def setUp(self):
        self.questions = example_questions()
        self.today = dt.date(2026, 12, 31)

    def history(self, days, drink_every=2):
        by_date, metrics = {}, {}
        for i in range(days):
            day = self.today - dt.timedelta(days=i)
            drank = i % drink_every == 1
            by_date[day.isoformat()] = answered(self.questions, day.isoformat(),
                                                {"symptoms": "none", "alcohol": "1_2" if drank else "none"})
            morning = (day + dt.timedelta(days=1)).isoformat()
            metrics[morning] = {"hrv": (48 if drank else 60) + i % 3, "resting_hr": 50 + i % 3,
                                "sleep_minutes": 420 + (i % 4) * 5}
        return by_date, metrics

    def test_a_visible_link_after_five_mornings_each(self):
        by_date, metrics = self.history(20)
        entry = next(e for e in journal.links(self.questions, by_date, metrics, self.today) if e["id"] == "alcohol")
        self.assertTrue(entry["comparable"])
        self.assertTrue(entry["visible"])
        hrv = entry["measures"]["hrv"]
        self.assertEqual((hrv["usual_mornings"], hrv["unusual_mornings"]), (10, 10))
        self.assertLess(hrv["difference"], -10)
        self.assertTrue(hrv["visible"])
        self.assertFalse(entry["measures"]["resting_hr"]["visible"])
        self.assertGreater(journal.link_strength(entry), 3)

    def test_fewer_than_five_mornings_with_a_reading_is_not_compared(self):
        by_date, metrics = self.history(20)
        for morning in list(metrics)[:12]:
            metrics[morning]["hrv"] = None
        entry = next(e for e in journal.links(self.questions, by_date, metrics, self.today) if e["id"] == "alcohol")
        self.assertNotIn("difference", entry["measures"]["hrv"])
        self.assertIn("difference", entry["measures"]["sleep_minutes"])
        symptoms = next(e for e in journal.links(self.questions, by_date, metrics, self.today) if e["id"] == "symptoms")
        self.assertFalse(symptoms["comparable"])
        self.assertEqual(journal.link_strength(symptoms), 0.0)

    def test_answers_to_older_wording_do_not_count(self):
        by_date, metrics = self.history(20)
        reworded = [dict(q, options=q["options"][:2]) if q["id"] == "alcohol" else q for q in self.questions]
        entry = next(e for e in journal.links(reworded, by_date, metrics, self.today) if e["id"] == "alcohol")
        self.assertFalse(entry["comparable"])


class ReplyCliTest(JournalCliCase):
    """`journal record --reply` records a tap or one line of numbers on the day it describes."""

    def test_a_tap_hours_later_lands_on_the_day_it_was_asked_for(self):
        # Asked on Monday morning about Sunday; the tap comes on Tuesday, after Tuesday's own ask.
        _, asked = self.run_cli(["journal", "today", "--now", "2026-12-07T08:00:00"], self.env)
        self.assertEqual(asked["for_date"], "2026-12-06")
        alcohol = next(q for q in asked["questions"] if q["id"] == "alcohol")
        code, out = self.run_cli(["journal", "record", "--now", "2026-12-08T11:30:00",
                                  "--reply", alcohol["options"][1]["tap"]], self.env)
        self.assertEqual(code, 0)
        self.assertEqual(out["for_date"], "2026-12-06")
        stored = journal.read_answers(self.env["GARMIN_BRIEF_JOURNAL_LOG"], example_questions())
        self.assertEqual(list(stored), ["2026-12-06"])
        self.assertEqual(stored["2026-12-06"]["answers"], {"alcohol": "1_2"})
        code, _ = self.run_cli(["journal", "record", "--now", "2026-12-08T11:30:00", "--date", "2026-12-07",
                                "--reply", alcohol["options"][1]["tap"]], self.env)
        self.assertEqual(code, errors.exit_code(errors.CONFIG))

    def test_a_line_of_numbers_answers_the_open_questions(self):
        now = ["--now", "2026-12-07T20:00:00"]
        self.run_cli(["journal", "record", "--answer", "symptoms=none"] + now, self.env)
        code, out = self.run_cli(["journal", "record", "--reply", "4 1 3 1"] + now, self.env)
        self.assertEqual(code, 0)
        self.assertEqual(out["unanswered"], [])
        stored = journal.read_answers(self.env["GARMIN_BRIEF_JOURNAL_LOG"], example_questions())["2026-12-06"]
        self.assertEqual(stored["answers"], {"symptoms": "none", "feel_today": "4", "alcohol": "none",
                                             "caffeine_last": "14_16", "late_meal": "normal"})
        code, out = self.run_cli(["journal", "record", "--reply", "昨晚喝了兩杯"] + now, self.env)
        self.assertEqual(code, errors.exit_code(errors.CONFIG))
        self.assertIn("id=value", out["error"]["message"])

    def test_one_question_takes_a_label(self):
        code, out = self.run_cli(["journal", "record", "--now", "2026-12-07T09:00:00", "--question", "symptoms",
                                  "--reply", "肌肉痠痛"], self.env)
        self.assertEqual(code, 0)
        self.assertTrue(out["symptom_reported"])

    def test_a_late_tap_still_fits_a_question_swapped_out_since(self):
        personal = json.loads(EXAMPLE.read_text(encoding="utf-8"))
        alcohol = next(q for q in personal["questions"] if q["id"] == "alcohol")
        personal["questions"] = [q if q["id"] != "alcohol" else {"id": "stress", "since": "2026-12-08"}
                                 for q in personal["questions"]]
        personal["retired"] = [{"item": alcohol, "on": "2026-12-08", "reason": "same_answer"}]
        path = self.root / "journal.json"
        path.write_text(json.dumps(personal, ensure_ascii=False), encoding="utf-8")
        env = dict(self.env, GARMIN_BRIEF_JOURNAL=str(path))
        code, out = self.run_cli(["journal", "record", "--now", "2026-12-08T11:30:00",
                                  "--reply", "2026-12-06:alcohol=3_plus"], env)
        self.assertEqual(code, 0)
        self.assertEqual(out["for_date"], "2026-12-06")
        library = journal.load_library()
        retired = journal.retired_questions(personal, library)
        stored = journal.read_answers(env["GARMIN_BRIEF_JOURNAL_LOG"], retired)["2026-12-06"]
        self.assertEqual(journal.matching_answers(stored, retired), {"alcohol": "3_plus"})
        code, _ = self.run_cli(["journal", "record", "--now", "2026-12-08T11:30:00",
                                "--answer", "nap=none"], env)
        self.assertEqual(code, errors.exit_code(errors.CONFIG))


class AskedSetTest(unittest.TestCase):
    """The sets the question cards asked, kept per day by digest."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = journal.asked_path(pathlib.Path(self.tmp.name) / "journal-answers.jsonl")
        self.questions = example_questions()
        self.ids = [q["id"] for q in self.questions]
        self.digest = journal.set_digest(self.questions, include_period=True)

    def test_it_is_named_after_the_answers_log(self):
        self.assertEqual(self.path.name, "journal-answers-asked.json")
        self.assertEqual(journal.asked_path(pathlib.Path(self.tmp.name) / "x-asked.json").name, "x-asked-asked.json")

    def test_the_delivered_card_keeps_what_it_showed(self):
        journal.record_asked(self.path, "2026-12-06", self.questions, self.ids[1:])
        self.assertTrue(journal.mark_asked_delivered(self.path, "2026-12-06", self.digest, self.ids[1:]))
        # A tap answered one; a card prepared again from the same set shows one fewer and is never sent.
        journal.record_asked(self.path, "2026-12-06", self.questions, self.ids[2:])
        self.assertEqual(journal.asked_set(self.path, "2026-12-06")["shown"], self.ids[1:])
        self.assertEqual(journal.asked_set(self.path, "2026-12-06", self.digest)["shown"], self.ids[1:])

    def test_a_malformed_day_leaves_the_others(self):
        journal.record_asked(self.path, "2026-12-06", self.questions)
        data = json.loads(self.path.read_text())
        data["days"]["2026-12-05"] = {"sets": {}, "latest": ["x"], "delivered": {"y": 1}}
        bad_label = {"questions": [{**self.questions[0], "options": [{"value": "none"}]}]}
        data["days"]["2026-12-04"] = {"sets": {"d": bad_label}, "latest": "d", "delivered": None}
        self.path.write_text(json.dumps(data))
        self.assertIsNone(journal.asked_set(self.path, "2026-12-05"))
        self.assertIsNone(journal.asked_set(self.path, "2026-12-04"))
        self.assertEqual(journal.asked_set(self.path, "2026-12-06")["set_digest"], self.digest)
        journal.record_asked(self.path, "2026-12-07", self.questions)  # and it is still written

    def test_a_file_that_cannot_be_read_is_not_erased(self):
        journal.record_asked(self.path, "2026-12-06", self.questions)
        before = self.path.read_bytes()
        self.path.chmod(0)
        self.addCleanup(self.path.chmod, 0o600)
        with self.assertRaises(OSError):
            journal.record_asked(self.path, "2026-12-07", self.questions)
        self.path.chmod(0o600)
        self.assertEqual(self.path.read_bytes(), before)

    def test_thirty_days_include_the_last(self):
        journal.record_asked(self.path, "2026-12-01", self.questions)
        journal.record_asked(self.path, "2026-12-02", self.questions)
        journal.record_asked(self.path, "2026-12-31", self.questions)
        self.assertIsNone(journal.asked_set(self.path, "2026-12-01"))
        self.assertIsNotNone(journal.asked_set(self.path, "2026-12-02"))


if __name__ == "__main__":
    unittest.main()
