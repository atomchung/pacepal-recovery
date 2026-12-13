"""The user's private notes: brief.py owns the file, its checks, expiry and the cap, and every advice
task carries the facts still in force. Synthetic data only."""
import datetime as dt
import json
import os
import stat
import unittest
from unittest import mock

import support
from support import TZ
import private_context  # noqa: E402  (support puts scripts/ on the path)
import services  # noqa: E402

NOW = "2026-01-10T09:00:00+08:00"
TAIPEI = dt.timezone(dt.timedelta(hours=8))


def at(text):
    return dt.datetime.fromisoformat(text).astimezone(TAIPEI)


class NotesCommandTest(support.CliCase):
    def context(self, *argv, now=NOW):
        return self.call("context", *argv, "--tz", TZ, "--now", now)

    def add(self, *argv, now=NOW):
        code, out = self.context("add", *argv, now=now)
        self.assertEqual(code, 0, out)
        return out

    def saved(self):
        return json.loads(self.context_file.read_text(encoding="utf-8"))

    def test_add_list_replace_remove(self):
        out = self.add("--kind", "injury", "--words", "右膝下坡會痛")
        self.assertEqual(out["fact"], {"id": "c1", "kind": "injury", "words": "右膝下坡會痛", "said_on": "2026-01-10",
                                       "expires_on": "2026-01-24"})
        self.add("--kind", "travel", "--words", "週五飛東京，週日回來", "--starts", "2026-01-16", "--until", "2026-01-18")
        code, listed = self.context("list")
        self.assertEqual([f["id"] for f in listed["facts"]], ["c1", "c2"])
        code, out = self.context("replace", "c2", "--words", "改成週六飛東京", "--starts", "2026-01-17",
                                 "--until", "2026-01-18")
        self.assertEqual(code, 0, out)
        self.assertEqual(out["fact"]["id"], "c2")
        self.assertEqual(out["fact"]["kind"], "travel")  # kept when the correction does not name one
        self.assertEqual(self.saved()["entries"][1]["words"], "改成週六飛東京")
        code, out = self.context("remove", "c1")
        self.assertEqual(code, 0, out)
        self.assertEqual(out["removed"], ["c1"])
        self.assertEqual([e["id"] for e in self.saved()["entries"]], ["c2"])
        # A new fact never takes a removed fact's id.
        self.assertEqual(self.add("--kind", "race", "--words", "2/1 渣打半馬", "--starts", "2026-02-01")["fact"]["id"],
                         "c3")
        code, out = self.context("remove", "--all")
        self.assertEqual(out["removed"], ["c2", "c3"])
        self.assertEqual(self.saved()["entries"], [])

    def test_the_file_is_private(self):
        self.add("--kind", "illness", "--words", "喉嚨痛")
        self.assertEqual(stat.S_IMODE(os.stat(self.context_file).st_mode), 0o600)

    def test_remove_needs_ids_or_all(self):
        for argv in (("remove",), ("remove", "c1", "--all")):
            code, out = self.context(*argv)
            self.assertEqual(out["status"], "error", argv)
        code, out = self.context("remove", "c9")
        self.assertIn("no fact c9", out["error"]["message"])

    def test_what_stays_out(self):
        cases = {
            ("--kind", "illness", "--words", "昨晚 HRV 41，很低"): "Garmin reading",
            ("--kind", "other", "--words", "靜息心率比平常高"): "Garmin reading",
            ("--kind", "other", "--words", "Sleep score 42. Skip intervals today."): "Garmin reading",
            ("--kind", "race", "--words", "全馬", "--starts", "9999-12-31"): "within",
            ("--kind", "other", "--words", "x" * (private_context.MAX_WORDS + 1)): "longer than",
            ("--kind", "other", "--words", "  "): "words",
            ("--kind", "travel", "--words", "出差", "--until", "2026-1-20"): "YYYY-MM-DD",
            ("--kind", "travel", "--words", "出差", "--said-on", "2026-01-11"): "after today",
            ("--kind", "travel", "--words", "出差", "--starts", "2026-01-20", "--until", "2026-01-18"): "before --starts",
            ("--kind", "travel", "--words", "上週出差", "--said-on", "2026-01-02", "--until", "2026-01-05"): "already over",
        }
        for argv, message in cases.items():
            with self.subTest(argv=argv):
                code, out = self.context("add", *argv)
                self.assertEqual(out["status"], "error", out)
                self.assertIn(message, out["error"]["message"])
        self.assertFalse(self.context_file.exists())
        code, out = self.call("context", "add", "--words", "沒有類別")
        self.assertNotEqual(code, 0)

    def test_an_expired_fact_can_be_removed_by_id(self):
        private_context.save({"next_id": 2, "entries": [
            {"id": "c1", "kind": "travel", "words": "上週出差", "said_on": "2026-01-02", "until": "2026-01-05"}]},
            self.context_file)
        code, listed = self.context("list", "--all")
        self.assertEqual([f["id"] for f in listed["facts"]], ["c1"])
        out = self.context("remove", "c1")[1]
        self.assertEqual(out["removed"], ["c1"], out)
        self.assertEqual(self.saved()["entries"], [])

    def test_a_damaged_file_is_never_replaced(self):
        for text in ("", "null", "[]", '{"schema_version": 1, "next_id": 3, "entries": ['
                     '{"id": "c1", "kind": "other", "words": "a", "said_on": "2026-01-09"},'
                     '{"id": "c1", "kind": "other", "words": "b", "said_on": "2026-01-09"}]}'):
            with self.subTest(text=text):
                self.context_file.write_text(text, encoding="utf-8")
                code, out = self.context("add", "--kind", "other", "--words", "週三加班")
                self.assertEqual(out["status"], "error", out)
                self.assertEqual(self.context_file.read_text(encoding="utf-8"), text)
                self.assertEqual(private_context.evidence(at(NOW))["status"], "unknown")

    def test_an_id_already_stored_is_never_given_again(self):
        self.context_file.write_text(json.dumps({"schema_version": 1, "next_id": 1, "entries": [
            {"id": "c1", "kind": "injury", "words": "右膝會痛", "said_on": "2026-01-09"}]}), encoding="utf-8")
        self.assertEqual(self.add("--kind", "travel", "--words", "週五出差", "--until", "2026-01-16")["fact"]["id"], "c2")

    def test_writers_at_the_same_time_keep_every_fact(self):
        import threading
        errors = []

        def one(n):
            try:
                private_context.add(at(NOW), kind="other", words=f"第 {n} 件事")
            except Exception as err:  # pragma: no cover - reported below
                errors.append(err)
        threads = [threading.Thread(target=one, args=(n,)) for n in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])
        ids = [e["id"] for e in self.saved()["entries"]]
        self.assertEqual(sorted(ids, key=lambda i: int(i[1:])), [f"c{n}" for n in range(1, 9)])

    def test_a_writer_waits_for_the_one_holding_the_notes(self):
        import threading
        self.add("--kind", "injury", "--words", "右膝會痛")
        before = self.context_file.read_text(encoding="utf-8")
        with private_context._locked(self.context_file):
            writer = threading.Thread(target=private_context.add, args=(at(NOW),),
                                      kwargs={"kind": "other", "words": "週三加班"})
            writer.start()
            writer.join(0.3)
            self.assertTrue(writer.is_alive())
            self.assertEqual(self.context_file.read_text(encoding="utf-8"), before)
        writer.join(5)
        self.assertEqual([e["id"] for e in self.saved()["entries"]], ["c1", "c2"])

    def test_a_repeated_add_keeps_one_fact(self):
        first = self.add("--kind", "injury", "--words", "右膝會痛", "--said-on", "2026-01-08")
        again = self.add("--kind", "injury", "--words", "右膝會痛", "--said-on", "2026-01-08")
        self.assertEqual((again["status"], again["fact"]["id"]), ("exists", first["fact"]["id"]))
        self.assertEqual(len(self.saved()["entries"]), 1)

    def test_an_entry_add_would_refuse_hides_only_itself(self):
        private_context.save({"next_id": 3, "entries": [
            {"id": "c1", "kind": "other", "words": "Sleep score 42", "said_on": "2026-01-09"},
            {"id": "c2", "kind": "injury", "words": "右膝會痛", "said_on": "2026-01-09"}]}, self.context_file)
        self.assertEqual([f["id"] for f in private_context.evidence(at(NOW))["facts"]], ["c2"])
        self.assertEqual(self.context("remove", "c1")[1]["removed"], ["c1"])
        self.assertEqual([e["id"] for e in self.saved()["entries"]], ["c2"])

    def test_remove_all_names_every_fact_it_deletes(self):
        private_context.save({"next_id": 3, "entries": [
            {"id": "c1", "kind": "travel", "words": "上週出差", "said_on": "2026-01-02", "until": "2026-01-05"},
            {"id": "c2", "kind": "injury", "words": "右膝會痛", "said_on": "2026-01-09"}]}, self.context_file)
        self.assertEqual(self.context("remove", "--all")[1]["removed"], ["c1", "c2"])

    def test_a_symptom_in_the_users_words_is_kept(self):
        # Words such as 心跳 or 建議 are the user's when they say them; only Garmin's readings stay out.
        self.add("--kind", "illness", "--words", "心跳很快，胸悶", "--until", "2026-01-11")
        self.add("--kind", "injury", "--words", "醫生建議我兩週不要跑")
        self.assertEqual(len(self.saved()["entries"]), 2)

    def test_writes_drop_facts_no_longer_in_force(self):
        self.add("--kind", "travel", "--words", "明天出差", "--until", "2026-01-11")
        self.add("--kind", "injury", "--words", "左腳踝扭到")
        self.add("--kind", "schedule", "--words", "下週去福岡", "--starts", "2026-01-20", now="2026-01-12T08:00:00+08:00")
        self.assertEqual([e["words"] for e in self.saved()["entries"]], ["左腳踝扭到", "下週去福岡"])

    def test_the_cap_counts_only_facts_in_force(self):
        with mock.patch.object(private_context, "MAX_ENTRIES", 2):
            self.add("--kind", "travel", "--words", "今天出差", "--until", "2026-01-10")
            self.add("--kind", "injury", "--words", "右膝痛")
            code, out = self.context("add", "--kind", "injury", "--words", "左肩痠")
            self.assertIn("the most they keep", out["error"]["message"])
            # Tomorrow the trip is over, which frees its place.
            self.add("--kind", "injury", "--words", "左肩痠", now="2026-01-11T08:00:00+08:00")

    def test_list_all_shows_past_facts_until_the_next_write(self):
        self.add("--kind", "travel", "--words", "今天出差", "--until", "2026-01-10")
        code, out = self.context("list", now="2026-01-11T08:00:00+08:00")
        self.assertEqual(out["facts"], [])
        code, out = self.context("list", "--all", now="2026-01-11T08:00:00+08:00")
        self.assertEqual([(f["words"], f["in_force"]) for f in out["facts"]], [("今天出差", False)])

    def test_an_unreadable_file_is_an_error_for_commands(self):
        self.context_file.write_text("{not json", encoding="utf-8")
        code, out = self.context("list")
        self.assertEqual(out["status"], "error")
        self.assertIn("context", out["error"]["message"])


class ExpiryTest(unittest.TestCase):
    def fact(self, **fields):
        return {"id": "c1", "kind": "other", "words": "x", "said_on": "2026-01-10", **fields}

    def test_until_is_the_last_day(self):
        fact = self.fact(until="2026-01-12")
        self.assertTrue(private_context.in_force(fact, at("2026-01-12T23:00:00+08:00")))
        self.assertFalse(private_context.in_force(fact, at("2026-01-13T00:10:00+08:00")))

    def test_an_illness_without_an_end_date_lasts_until_the_next_morning(self):
        fact = self.fact(kind="illness")
        self.assertTrue(private_context.in_force(fact, at("2026-01-10T21:00:00+08:00")))
        self.assertTrue(private_context.in_force(fact, at("2026-01-11T11:59:00+08:00")))
        self.assertFalse(private_context.in_force(fact, at("2026-01-11T12:00:00+08:00")))

    def test_an_illness_with_an_end_date_follows_it(self):
        fact = self.fact(kind="illness", until="2026-01-14")
        self.assertTrue(private_context.in_force(fact, at("2026-01-14T20:00:00+08:00")))

    def test_a_race_ends_on_its_day(self):
        fact = self.fact(kind="race", starts="2026-02-01")
        self.assertTrue(private_context.in_force(fact, at("2026-02-01T20:00:00+08:00")))
        self.assertFalse(private_context.in_force(fact, at("2026-02-02T07:00:00+08:00")))

    def test_an_undated_fact_is_asked_about_on_day_7_and_expires_on_day_14(self):
        fact = self.fact(kind="injury")
        self.assertEqual(private_context.expires_on(fact), dt.date(2026, 1, 24))
        self.assertTrue(private_context.in_force(fact, at("2026-01-23T22:00:00+08:00")))
        self.assertFalse(private_context.in_force(fact, at("2026-01-24T07:00:00+08:00")))
        file = self.notes([fact, self.fact(id="c2", until="2026-03-01")])
        day6, day7 = at("2026-01-16T08:00:00+08:00"), at("2026-01-17T08:00:00+08:00")
        self.assertEqual(private_context.review_due(day6, file=file), [])
        self.assertEqual([f["id"] for f in private_context.review_due(day7, file=file)], ["c1"])
        # Only a chat task's evidence marks it; a card task never asks.
        self.assertEqual([f.get("review") for f in private_context.evidence(day7, review=True, file=file)["facts"]],
                         [True, None])
        self.assertNotIn("review", private_context.evidence(day7, file=file)["facts"][0])
        private_context.mark_asked(private_context.review_due(day7, file=file), day7, file=file)
        self.assertEqual(private_context.review_due(at("2026-01-18T08:00:00+08:00"), file=file), [])

    def test_a_trip_still_ahead_counts_from_its_start(self):
        fact = self.fact(kind="travel", starts="2026-01-30")
        self.assertEqual(private_context.expires_on(fact), dt.date(2026, 2, 13))
        self.assertFalse(private_context.due_for_review(fact, at("2026-02-05T08:00:00+08:00")))
        self.assertTrue(private_context.due_for_review(fact, at("2026-02-06T08:00:00+08:00")))

    def test_dated_facts_and_illness_are_never_asked_about(self):
        for fact in (self.fact(until="2026-03-01"), self.fact(kind="race", starts="2026-02-20"),
                     self.fact(kind="illness", until="2026-02-01")):
            self.assertIsNone(private_context.expires_on(fact))
            self.assertFalse(private_context.due_for_review(fact, at("2026-01-25T08:00:00+08:00")))

    def test_review_and_expiry_can_be_turned_off(self):
        fact = self.fact(kind="injury")
        with mock.patch.object(private_context, "UNDATED_EXPIRY_DAYS", None), \
                mock.patch.object(private_context, "UNDATED_REVIEW_DAYS", None):
            self.assertTrue(private_context.in_force(fact, at("2026-06-10T08:00:00+08:00")))
            self.assertFalse(private_context.due_for_review(fact, at("2026-06-10T08:00:00+08:00")))

    def notes(self, entries):
        import tempfile
        import pathlib
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        file = pathlib.Path(tmp.name) / "context.json"
        private_context.save({"next_id": len(entries) + 1, "entries": entries}, file)
        return file


class TaskEvidenceTest(support.CliCase):
    def setUp(self):
        super().setUp()
        self.bridge.setup_verified_at = None

    def run_job(self, slot="morning", now=NOW, channel="watch"):
        return self.ok("run", slot, *support.JOB, "--channel", channel, "--trigger", "webhook", "--tz", TZ,
                       "--services", *services.WATCH_DEFAULT_SERVICES, "--now", now)

    def write(self, entries):
        private_context.save({"next_id": len(entries) + 1, "entries": entries}, self.context_file)

    def test_the_morning_card_task_carries_the_facts_in_force(self):
        self.write([
            {"id": "c1", "kind": "injury", "words": "右膝下坡會痛", "said_on": "2025-12-30"},
            {"id": "c2", "kind": "travel", "words": "上週出差", "said_on": "2026-01-02", "until": "2026-01-05"},
            {"id": "c3", "kind": "illness", "words": "昨晚喉嚨痛", "said_on": "2026-01-09"},
        ])
        task = self.task(self.run_job(), "morning_card")
        self.assertEqual(task["evidence"]["private_context"], {"status": "ok", "facts": [
            {"id": "c1", "kind": "injury", "words": "右膝下坡會痛", "said_on": "2025-12-30",
             "expires_on": "2026-01-13"},
            {"id": "c3", "kind": "illness", "words": "昨晚喉嚨痛", "said_on": "2026-01-09"}]})

    def test_no_notes_is_an_empty_list_and_a_broken_file_is_unknown(self):
        task = self.task(self.run_job(), "morning_card")
        self.assertEqual(task["evidence"]["private_context"], {"status": "ok", "facts": []})
        self.context_file.write_text("{not json", encoding="utf-8")
        result = self.ok("morning", "--channel", "chat", "--force", "--tz", TZ, "--now", NOW)
        task = self.task(result, "morning_chat")
        self.assertEqual(task["evidence"]["private_context"], {"status": "unknown", "facts": []})

    def test_the_evening_bedtime_task_carries_the_facts(self):
        self.write([{"id": "c1", "kind": "race", "words": "週日渣打半馬", "said_on": "2026-01-08",
                     "starts": "2026-01-11"}])
        self.run_job()
        result = self.run_job(slot="evening", now="2026-01-10T20:00:00+08:00")
        bedtime = [t for t in result["tasks"] if t["kind"] == "bedtime_card"]
        self.assertTrue(bedtime, result)
        for task in bedtime:
            self.assertEqual([f["id"] for f in task["evidence"]["private_context"]["facts"]], ["c1"])


class AskOnceTest(support.CliCase):
    """An undated fact 7 days old is asked about once, in the chat the user already gets that day."""

    def setUp(self):
        super().setUp()
        private_context.save({"next_id": 2, "entries": [
            {"id": "c1", "kind": "injury", "words": "右膝下坡會痛", "said_on": "2026-01-03"}]}, self.context_file)

    def asked(self):
        return json.loads(self.context_file.read_text(encoding="utf-8"))["entries"][0].get("asked_on")

    def test_the_morning_cards_chat_copy_asks_once(self):
        argv = ("run", "morning", *support.JOB, "--channel", "watch", "--trigger", "webhook", "--tz", TZ,
                "--services", *services.WATCH_DEFAULT_SERVICES, "--lang", "zht", "--now", NOW)
        task = self.task(self.ok(*argv), "morning_card")
        self.assertNotIn("review", task["evidence"]["private_context"]["facts"][0])  # the card does not ask
        code, out = self.submit(task, {"recovery_score": 70, "detail": "照計畫輕鬆跑", "sub": "輕鬆跑40分"},
                                now=NOW)
        self.assertEqual(code, 0, out)
        self.assertTrue(out["chat_mirror"].startswith("今日建議"), out["chat_mirror"])
        self.assertTrue(out["chat_mirror"].endswith(
            "你 1/3 說「右膝下坡會痛」，現在還是這樣嗎？沒回覆的話，1/17 起就不再參考。"), out["chat_mirror"])
        self.assertEqual(self.asked(), "2026-01-10")

    def test_a_chat_message_asks_and_delivering_it_marks_the_fact(self):
        result = self.ok("morning", "--channel", "chat", "--force", "--tz", TZ, "--now", NOW)
        task = self.task(result, "morning_chat")
        self.assertIs(task["evidence"]["private_context"]["facts"][0]["review"], True)
        self.assertIsNone(self.asked())
        code, out = self.submit(task, {"decision": "delivered", "message": "早安……右膝下坡還會痛嗎？"}, now=NOW)
        self.assertEqual(code, 0, out)
        self.assertEqual(self.asked(), "2026-01-10")
        task = self.task(self.ok("morning", "--channel", "chat", "--force", "--tz", TZ, "--now", NOW), "morning_chat")
        self.assertNotIn("review", task["evidence"]["private_context"]["facts"][0])

    def test_a_fact_corrected_after_the_task_was_made_keeps_its_own_question(self):
        task = self.task(self.ok("morning", "--channel", "chat", "--force", "--tz", TZ, "--now", NOW), "morning_chat")
        self.ok("context", "replace", "c1", "--words", "右膝還是會痛", "--tz", TZ, "--now", NOW)
        self.submit(task, {"decision": "delivered", "message": "早安，右膝還在痛就先不跑下坡。"}, now=NOW)
        self.assertIsNone(self.asked())

    def test_notes_that_cannot_be_written_do_not_fail_the_card(self):
        argv = ("run", "morning", *support.JOB, "--channel", "watch", "--trigger", "webhook", "--tz", TZ,
                "--services", *services.WATCH_DEFAULT_SERVICES, "--lang", "zht", "--now", NOW)
        task = self.task(self.ok(*argv), "morning_card")
        with mock.patch.object(private_context, "save", side_effect=OSError("read-only")) as save:
            code, out = self.submit(task, {"recovery_score": 70, "detail": "照計畫輕鬆跑", "sub": "輕鬆跑40分"},
                                    now=NOW)
        self.assertEqual(code, 0, out)
        save.assert_called()
        self.assertTrue(out["chat_mirror"].startswith("今日建議"), out)
        self.assertNotIn("右膝", out["chat_mirror"])  # nothing recorded, so nothing asked
        self.assertIsNone(self.asked())

    def test_a_preview_hands_the_question_over_once(self):
        argv = ("morning", "--preview", "--tz", TZ, "--now", NOW)
        first = self.ok(*argv)
        self.assertIs(first["private_context"]["facts"][0]["review"], True)
        self.assertEqual(first["private_context"]["facts"][0]["question"],
                         'On Jan 3 you said "右膝下坡會痛". Is that still so? Without a reply it stops counting '
                         'from Jan 17.')
        self.assertEqual(self.asked(), "2026-01-10")
        self.assertNotIn("review", self.ok(*argv)["private_context"]["facts"][0])

    def test_a_preview_shows_the_fact_as_claimed(self):
        real = private_context.evidence
        with mock.patch.object(private_context, "evidence", lambda *a, **k: dict(real(*a, **k), facts=[])):
            out = self.ok("morning", "--preview", "--tz", TZ, "--now", NOW)
        self.assertEqual([(f["id"], f["review"]) for f in out["private_context"]["facts"]], [("c1", True)])
        self.assertIn("右膝下坡會痛", out["private_context"]["facts"][0]["question"])

    def test_a_skipped_chat_message_asks_nothing(self):
        task = self.task(self.ok("morning", "--channel", "chat", "--force", "--tz", TZ, "--now", NOW), "morning_chat")
        self.submit(task, {"decision": "skip"}, now=NOW)
        self.assertIsNone(self.asked())

    def test_english_question(self):
        import orchestrator
        facts = [{"said_on": "2026-01-03", "words": "knee hurts downhill", "expires_on": "2026-01-17"}]
        self.assertEqual(orchestrator.review_questions(facts, "en"),
                         'On Jan 3 you said "knee hurts downhill". Is that still so? Without a reply it stops '
                         'counting from Jan 17.')


class SetupKeepsTheFileTest(support.CliCase):
    def test_setup_makes_the_file_and_the_first_run_reports_whether_it_found_it(self):
        self.bridge.setup_verified_at = None
        self.ok("setup", "--channel", "watch", "--trigger", "webhook", "--tz", TZ, "--wake", "07:00", "--now", NOW)
        self.assertEqual(json.loads(self.context_file.read_text(encoding="utf-8"))["entries"], [])
        argv = ("run", "morning", *support.JOB, "--channel", "watch", "--trigger", "webhook", "--tz", TZ,
                "--services", *services.WATCH_DEFAULT_SERVICES, "--now", NOW)
        report = self.task(self.ok(*argv), "setup_verified")
        self.assertIs(report["evidence"]["private_context_kept"], True)

    def test_a_run_that_does_not_find_the_file_says_so(self):
        self.bridge.setup_verified_at = None
        argv = ("run", "morning", *support.JOB, "--channel", "watch", "--trigger", "webhook", "--tz", TZ,
                "--services", *services.WATCH_DEFAULT_SERVICES, "--now", NOW)
        report = self.task(self.ok(*argv), "setup_verified")
        self.assertIs(report["evidence"]["private_context_kept"], False)
        rules = " ".join(report["input"]["decisions"]["delivered"]["rules"])
        self.assertIn("private_context_kept false", rules)

    def test_a_file_the_run_cannot_read_counts_as_not_kept(self):
        self.bridge.setup_verified_at = None
        self.context_file.write_text("{broken", encoding="utf-8")
        argv = ("run", "morning", *support.JOB, "--channel", "watch", "--trigger", "webhook", "--tz", TZ,
                "--services", *services.WATCH_DEFAULT_SERVICES, "--now", NOW)
        report = self.task(self.ok(*argv), "setup_verified")
        self.assertIs(report["evidence"]["private_context_kept"], False)


if __name__ == "__main__":
    unittest.main()
