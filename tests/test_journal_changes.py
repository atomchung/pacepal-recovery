import copy
import datetime as dt
import json
import unittest

import support  # noqa: F401  (puts scripts/ on sys.path)
import errors
import journal
import journal_changes as jc
import onboarding

TODAY = dt.date(2026, 12, 14)


def resolved(personal, library):
    questions, problems = journal.validate_personal(personal, library)
    assert not problems, problems
    return questions


def log(questions, answers_by_day):
    """An answers log as read_answers returns it: {day: {id: value}} matched to the current wording."""
    return {day: {"for_date": day, "answers": dict(answers),
                  "question_digests": {q["id"]: journal.question_digest(q) for q in questions if q["id"] in answers}}
            for day, answers in answers_by_day.items()}


def days_before(today, count):
    return [(today - dt.timedelta(days=count - i)).isoformat() for i in range(count)]


class SwapRuleTest(unittest.TestCase):
    def setUp(self):
        self.library = journal.load_library()
        self.personal = journal.first_set("zht")
        self.questions = resolved(self.personal, self.library)

    def due(self, answers_by_day, link_entries=None):
        by_date = log(self.questions, answers_by_day)
        return jc.swap_due(self.personal, self.questions, by_date, TODAY, link_entries)

    def test_fourteen_identical_answers_swap_the_question(self):
        days = days_before(TODAY, 14)
        self.assertEqual(self.due({d: {"symptoms": "none", "alcohol": "none"} for d in days}),
                         [{"id": "alcohol", "reason": "same_answer"}])  # symptoms always stays

    def test_thirteen_or_one_different_answer_keep_it(self):
        self.assertEqual(self.due({d: {"alcohol": "none"} for d in days_before(TODAY, 13)}), [])
        answers = {d: {"alcohol": "none"} for d in days_before(TODAY, 14)}
        answers[days_before(TODAY, 14)[3]] = {"alcohol": "1_2"}
        self.assertEqual(self.due(answers), [])

    def test_the_run_counts_answers_not_calendar_days(self):
        # Fourteen answers spread over four weeks, all the same, with days left blank between them.
        days = days_before(TODAY, 28)[::2]
        self.assertEqual(len(days), 14)
        self.assertEqual(self.due({d: {"late_meal": "normal"} for d in days}),
                         [{"id": "late_meal", "reason": "same_answer"}])

    def test_answers_before_since_do_not_count(self):
        self.personal["questions"][2]["since"] = days_before(TODAY, 5)[0]
        self.questions = resolved(self.personal, self.library)
        self.assertEqual(self.due({d: {"alcohol": "none"} for d in days_before(TODAY, 20)}), [])

    def test_no_link_after_ninety_days_of_answers(self):
        days = days_before(TODAY, 90)
        answers = {d: {"alcohol": "1_2" if i % 3 == 0 else "none"} for i, d in enumerate(days)}
        flat = [{"id": "alcohol", "visible": False, "comparable": True, "measures": {}}]
        self.assertEqual(self.due(answers, flat), [{"id": "alcohol", "reason": "no_link"}])
        linked = [{"id": "alcohol", "visible": True, "comparable": True, "measures": {}}]
        self.assertEqual(self.due(answers, linked), [])
        self.assertEqual(self.due(answers), [])  # without readings the rule is not checked
        del answers[days[0]]
        self.assertEqual(self.due(answers, flat), [])  # 89 days

    def test_feel_stays_until_the_user_asks(self):
        # The weekly review compares the recovery score with it: same answers or no link keep it.
        days = days_before(TODAY, 90)
        self.assertEqual(self.due({d: {"feel_today": "4"} for d in days},
                                  [{"id": "feel_today", "visible": False, "comparable": True, "measures": {}}]), [])
        jc.drop_request(self.personal, "feel_today", TODAY)
        due = jc.swap_due(self.personal, self.questions, {}, TODAY + dt.timedelta(days=1))
        self.assertEqual(due, [{"id": "feel_today", "reason": "user_said"}])

    def test_user_said_it_does_not_apply_swaps_the_next_morning(self):
        jc.drop_request(self.personal, "caffeine_last", TODAY)
        self.assertEqual(self.due({}), [])
        tomorrow = TODAY + dt.timedelta(days=1)
        due = jc.swap_due(self.personal, self.questions, {}, tomorrow)
        self.assertEqual(due, [{"id": "caffeine_last", "reason": "user_said"}])
        with self.assertRaises(jc.ChangeError):
            jc.drop_request(self.personal, "nap", TODAY)


class CandidateQueueTest(unittest.TestCase):
    def setUp(self):
        self.library = journal.load_library()
        self.personal = journal.first_set("zht")

    def test_library_order_after_the_set(self):
        queue = jc.candidate_queue(self.personal, self.library)
        self.assertEqual(queue[:4], ["screen_before_bed", "stress", "worked_late", "late_social"])
        self.assertNotIn("menstrual", queue)
        self.assertNotIn("alcohol", queue)

    def test_mentioned_first_most_recent_first_and_only_if_mentioned(self):
        jc.mention(self.personal, "travel")
        jc.mention(self.personal, "menstrual")
        self.assertEqual(jc.candidate_queue(self.personal, self.library)[:3], ["menstrual", "travel", "screen_before_bed"])

    def test_retired_questions_come_back_only_when_mentioned(self):
        jc.swap(self.personal, self.library, "alcohol", "same_answer", TODAY)
        self.assertNotIn("alcohol", jc.candidate_queue(self.personal, self.library))
        jc.mention(self.personal, "alcohol")
        self.assertEqual(jc.candidate_queue(self.personal, self.library)[0], "alcohol")


class SwapTest(unittest.TestCase):
    def setUp(self):
        self.library = journal.load_library()
        self.personal = journal.first_set("zht")

    def ids(self):
        return [q["id"] for q in self.personal["questions"]]

    def test_swap_takes_the_place_and_is_announced(self):
        change = jc.swap(self.personal, self.library, "alcohol", "same_answer", TODAY)
        self.assertEqual(self.ids(), ["symptoms", "feel_today", "screen_before_bed", "caffeine_last", "late_meal"])
        self.assertEqual(self.personal["questions"][2]["since"], TODAY.isoformat())
        self.assertEqual({k: change[k] for k in ("kind", "out", "in", "reason", "announced")},
                         {"kind": "swap", "out": "alcohol", "in": "screen_before_bed", "reason": "same_answer",
                          "announced": False})
        self.assertEqual(self.personal["retired"][-1]["item"], {"id": "alcohol"})
        self.assertEqual(jc.pending_changes(self.personal), [change])
        delivered = [dict(change)]
        later = jc.swap(self.personal, self.library, "late_meal", "same_answer", TODAY)  # after the card was made
        self.assertNotEqual(later["id"], change["id"])
        self.assertTrue(jc.mark_announced(self.personal, delivered))
        self.assertEqual(jc.pending_changes(self.personal), [later])

    def test_apply_due_swaps_and_an_empty_queue(self):
        due = [{"id": "alcohol", "reason": "same_answer"}, {"id": "late_meal", "reason": "no_link"}]
        changes = jc.apply_due_swaps(self.personal, self.library, due, TODAY)
        self.assertEqual([c["in"] for c in changes], ["screen_before_bed", "stress"])
        small = {qid: q for qid, q in self.library.items() if qid in jc.journal.FIRST_SET + jc.journal.FIRST_SET_FILL}
        personal = journal.first_set("zht")
        self.assertIsNone(jc.swap(personal, small, "alcohol", "same_answer", TODAY))
        self.assertEqual(personal, journal.first_set("zht"))

    def test_revert_after_a_chain_of_swaps_takes_the_slot_back(self):
        jc.swap(self.personal, self.library, "alcohol", "same_answer", TODAY)  # alcohol -> screen_before_bed
        later = TODAY + dt.timedelta(days=15)
        jc.swap(self.personal, self.library, "screen_before_bed", "same_answer", later)  # -> stress
        jc.revert(self.personal, self.library, "alcohol", later + dt.timedelta(days=1))
        self.assertEqual(self.ids(), ["symptoms", "feel_today", "alcohol", "caffeine_last", "late_meal"])

    def test_revert_after_a_swap_and_an_add_takes_the_slot_back(self):
        jc.swap(self.personal, self.library, "alcohol", "same_answer", TODAY)  # alcohol -> screen_before_bed
        strong = {"hrv": {"usual_mornings": 6, "unusual_mornings": 6, "difference": 1.0, "effect": 1.0,
                          "visible": True}}
        links = [{"id": q, "measures": strong, "comparable": True, "visible": True}
                 for q in ("feel_today", "caffeine_last", "late_meal")]
        later = TODAY + dt.timedelta(days=1)
        added = jc.add_question(self.personal, self.library, "worked_late", later, links)
        self.assertEqual((added["out"], added["in"]), ("screen_before_bed", "worked_late"))
        jc.revert(self.personal, self.library, "alcohol", later)
        self.assertEqual(self.ids(), ["symptoms", "feel_today", "alcohol", "caffeine_last", "late_meal"])

    def test_revert_without_the_question_kept_changes_nothing(self):
        jc.swap(self.personal, self.library, "alcohol", "same_answer", TODAY)
        self.personal["retired"] = [r for r in self.personal["retired"] if r["item"]["id"] != "alcohol"]
        before = copy.deepcopy(self.personal)
        with self.assertRaises(jc.ChangeError):
            jc.revert(self.personal, self.library, "alcohol", TODAY)
        self.assertEqual(self.personal, before)

    def test_revert_with_no_slot_to_take_changes_nothing(self):
        jc.swap(self.personal, self.library, "alcohol", "same_answer", TODAY)
        # The question that came in was taken out by hand; the set is full again with another.
        self.personal["questions"][2] = {"id": "stress"}
        before = copy.deepcopy(self.personal)
        with self.assertRaises(jc.ChangeError):
            jc.revert(self.personal, self.library, "alcohol", TODAY)
        self.assertEqual(self.personal, before)

    def test_revert_brings_the_question_back_and_keeps_the_new_one_out(self):
        jc.swap(self.personal, self.library, "alcohol", "same_answer", TODAY)
        later = TODAY + dt.timedelta(days=1)
        undo = jc.revert(self.personal, self.library, "alcohol", later)
        self.assertEqual(self.ids(), ["symptoms", "feel_today", "alcohol", "caffeine_last", "late_meal"])
        self.assertEqual(self.personal["questions"][2]["since"], later.isoformat())
        self.assertTrue(undo["announced"])
        self.assertNotIn("screen_before_bed", jc.candidate_queue(self.personal, self.library))
        with self.assertRaises(jc.ChangeError):
            jc.revert(self.personal, self.library, "alcohol", later)


class OptionRewriteTest(unittest.TestCase):
    def setUp(self):
        self.library = journal.load_library()
        self.personal = journal.first_set("zht")
        self.options = [{"value": "normal", "label": "正常"}, {"value": "skipped", "label": "沒吃晚餐"},
                        {"value": "late_or_big", "label": "晚吃或很飽"}, {"value": "late_snack", "label": "有宵夜"}]

    def test_second_misfit_within_two_weeks(self):
        self.assertFalse(jc.report_misfit(self.personal, "late_meal", "2026-12-01"))
        self.assertFalse(jc.report_misfit(self.personal, "late_meal", "2026-12-01"))  # same day counts once
        self.assertTrue(jc.report_misfit(self.personal, "late_meal", "2026-12-14"))
        self.assertEqual(jc.rewrite_due(self.personal, "2026-12-14"), ["late_meal"])
        self.assertEqual(jc.rewrite_due(self.personal, "2026-12-15"), [])  # the first report fell out

    def test_misfits_more_than_two_weeks_apart(self):
        jc.report_misfit(self.personal, "late_meal", "2026-11-30")
        self.assertFalse(jc.report_misfit(self.personal, "late_meal", "2026-12-14"))

    def test_rewrite_restarts_the_comparison_and_keeps_old_answers(self):
        questions = resolved(self.personal, self.library)
        by_date = log(questions, {d: {"late_meal": "normal"} for d in days_before(TODAY, 14)})
        self.assertEqual(jc.swap_due(self.personal, questions, by_date, TODAY),
                         [{"id": "late_meal", "reason": "same_answer"}])
        jc.report_misfit(self.personal, "late_meal", "2026-12-10")
        jc.report_misfit(self.personal, "late_meal", "2026-12-13")
        change = jc.rewrite_options(self.personal, self.library, "late_meal", self.options, ["normal", "skipped"], TODAY)
        self.assertEqual(change["kind"], "rewrite")
        self.assertNotIn("late_meal", self.personal.get("misfits", {}))
        questions = resolved(self.personal, self.library)
        late = next(q for q in questions if q["id"] == "late_meal")
        self.assertEqual([o["label"] for o in late["options"]][1], "沒吃晚餐")
        self.assertEqual(jc.counted_answers(late, by_date, TODAY), [])
        self.assertEqual(jc.swap_due(self.personal, questions, by_date, TODAY), [])
        self.assertEqual(len(by_date), 14)

    def test_invalid_options_leave_the_set_as_it_was(self):
        before = copy.deepcopy(self.personal)
        with self.assertRaises(jc.ChangeError):
            jc.rewrite_options(self.personal, self.library, "late_meal", self.options[:1], ["normal"], TODAY)
        self.assertEqual(self.personal, before)

    def test_revert_a_rewrite(self):
        jc.rewrite_options(self.personal, self.library, "late_meal", self.options, ["normal"], TODAY)
        jc.revert(self.personal, self.library, "late_meal", TODAY)
        self.assertEqual(self.personal["questions"][4], {"id": "late_meal"})


class AddQuestionTest(unittest.TestCase):
    def setUp(self):
        self.library = journal.load_library()
        self.personal = journal.first_set("zht")

    def entry(self, qid, effect):
        measures = {"hrv": {"usual_mornings": 6, "unusual_mornings": 6, "difference": effect, "effect": effect,
                            "visible": abs(effect) >= journal.LINK_EFFECT}}
        return {"id": qid, "measures": measures, "comparable": True, "visible": abs(effect) >= journal.LINK_EFFECT}

    def test_a_full_set_drops_the_weakest_link(self):
        links = [self.entry("feel_today", 0.9), self.entry("alcohol", -1.2), self.entry("caffeine_last", 0.1),
                 self.entry("late_meal", 0.3)]
        change = jc.add_question(self.personal, self.library, "worked_late", TODAY, links)
        self.assertEqual((change["in"], change["out"]), ("worked_late", "caffeine_last"))
        self.assertEqual(self.personal["questions"][3], {"id": "worked_late", "since": TODAY.isoformat()})
        self.assertEqual(self.personal["retired"][-1]["reason"], "replaced")

    def test_on_a_tie_the_longest_asked_goes_and_symptoms_and_feel_never(self):
        change = jc.add_question(self.personal, self.library, "worked_late", TODAY)
        self.assertEqual(change["out"], "alcohol")
        tomorrow = TODAY + dt.timedelta(days=1)
        change = jc.add_question(self.personal, self.library, "stress", tomorrow)
        self.assertEqual(change["out"], "caffeine_last")
        self.assertIn("worked_late", [q["id"] for q in self.personal["questions"]])
        self.assertEqual(self.personal["questions"][:2], [{"id": "symptoms"}, {"id": "feel_today"}])

    def test_room_left_appends_and_a_custom_question_works(self):
        personal = {"version": 1, "questions": [{"id": "symptoms"}, {"id": "feel_today"}]}
        custom = {"id": "custom_overtime", "prompt": "昨天加班？", "usual": ["no"],
                  "options": [{"value": "no", "label": "沒有"}, {"value": "yes", "label": "有"}]}
        change = jc.add_question(personal, self.library, custom, TODAY)
        self.assertIsNone(change["out"])
        self.assertEqual(personal["questions"][-1]["id"], "custom_overtime")
        self.assertIsNone(jc.add_question(personal, self.library, custom, TODAY))

    def test_the_cap_the_user_set_is_kept(self):
        personal = {"version": 1, "max_questions": 2, "questions": [{"id": "symptoms"}, {"id": "feel_today"}]}
        change = jc.add_question(personal, self.library, "stress", TODAY)
        self.assertEqual(change["out"], "feel_today")
        self.assertEqual(len(personal["questions"]), 2)



class ChangeCommandTest(support.CliCase):
    """`journal change` records what the user said in chat and saves the set."""

    def change(self, *args, now="2026-12-14T20:00:00"):
        return self.call("journal", "change", "--tz", "Asia/Taipei", "--now", now, *args)

    def today(self, now="2026-12-15T08:00:00"):
        return self.call("journal", "today", "--tz", "Asia/Taipei", "--now", now)[1]

    def test_the_onboarding_answer_goes_third_in_the_first_set(self):
        code, out = self.change("--kind", "add", "--question", "stress")
        self.assertEqual((code, out["first_set"]), (0, True))
        self.assertEqual(out["questions"], ["symptoms", "feel_today", "stress", "alcohol", "caffeine_last"])
        self.assertNotIn("changes", json.loads((self.root / "journal.json").read_text()))
        # Once a set is saved, a mention replaces the weakest question instead.
        code, out = self.change("--kind", "add", "--question", "late_meal")
        self.assertEqual((code, out["change"]["kind"]), (0, "add"))
        self.assertNotIn("first_set", out)

    def test_an_invalid_onboarding_question_saves_nothing(self):
        custom = {"id": "sauna", "prompt": "昨天有洗三溫暖嗎？", "options": [{"value": "yes", "label": "有"}],
                  "usual": ["yes"]}
        code, out = self.change("--kind", "add", "--custom", json.dumps(custom, ensure_ascii=False))
        self.assertNotEqual(code, 0, out)
        self.assertFalse((self.root / "journal.json").exists())
        self.assertNotIn("journal_choice_at", onboarding.load_marks(self.root))

    def test_misfit_twice_then_rewrite_on_the_default_set(self):
        code, out = self.change("--kind", "misfit", "--question", "late_meal", now="2026-12-10T20:00:00")
        self.assertEqual((code, out["rewrite_due"]), (0, False))
        saved = self.root / "journal.json"
        self.assertTrue(saved.exists())
        self.assertEqual(out["journal_path"], str(saved))
        code, out = self.change("--kind", "misfit", "--question", "late_meal")
        self.assertTrue(out["rewrite_due"])
        options = '[{"value":"normal","label":"正常"},{"value":"skipped","label":"沒吃晚餐"},{"value":"late","label":"晚吃或宵夜"}]'
        code, out = self.change("--kind", "rewrite", "--question", "late_meal", "--options", options,
                                "--usual", "normal,skipped")
        self.assertEqual((code, out["change"]["kind"]), (0, "rewrite"))
        late = next(q for q in self.today()["questions"] if q["id"] == "late_meal")
        self.assertEqual([o["label"] for o in late["options"]], ["正常", "沒吃晚餐", "晚吃或宵夜"])
        code, out = self.change("--kind", "revert", "--question", "late_meal")
        late = next(q for q in self.today()["questions"] if q["id"] == "late_meal")
        self.assertEqual(late["options"][1]["value"], "late_or_big")

    def test_not_applicable_and_add(self):
        code, out = self.change("--kind", "not_applicable", "--question", "caffeine_last")
        self.assertEqual((code, out["swap_on"]), (0, "2026-12-15"))
        code, out = self.change("--kind", "add", "--question", "worked_late")
        self.assertEqual((out["change"]["in"], out["change"]["out"]), ("worked_late", "alcohol"))
        self.assertEqual(out["questions"], ["symptoms", "feel_today", "worked_late", "caffeine_last", "late_meal"])
        custom = '{"id":"custom_overtime","prompt":"昨天加班到幾點？","usual":["none"],' \
                 '"options":[{"value":"none","label":"沒加班"},{"value":"after_21","label":"21 點後"}]}'
        code, out = self.change("--kind", "add", "--custom", custom)
        self.assertEqual((code, out["change"]["in"]), (0, "custom_overtime"))
        code, out = self.change("--kind", "add", "--question", "custom_overtime")
        self.assertEqual(out["status"], "unchanged")

    def test_bad_input_changes_nothing(self):
        for args in (["--kind", "misfit"], ["--kind", "misfit", "--question", "nap"],
                     ["--kind", "add", "--question", "dog_walk"], ["--kind", "add"],
                     ["--kind", "rewrite", "--question", "late_meal", "--options", "not json"],
                     ["--kind", "revert", "--question", "alcohol"]):
            with self.subTest(args=args):
                code, out = self.change(*args)
                self.assertEqual(code, errors.exit_code(errors.CONFIG), out)
        self.assertFalse((self.root / "journal.json").exists())


if __name__ == "__main__":
    unittest.main()
