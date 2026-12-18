"""The chat after each scheduled morning: Monday's weekly review, then the daily questions, with the
swaps made that morning announced once, and the morning's readings kept for later comparisons.

Every reading here is synthetic.
"""
import datetime as dt
import json
import os
import pathlib
import unittest
from unittest import mock

import support
from support import DAY, TZ, FakeBridge, FakeGarmin, night

import errors
import journal
import readings
import recovery_score
import state

YESTERDAY = "2026-01-09"
MONDAY = "2026-01-12"
WATCH_SERVICES = ("morning", "bedtime", "activity", "journal")
MONDAY_NIGHTS = [night(f"2026-01-{d:02d}", 400 + d) for d in range(1, 12)] + [
    night(MONDAY, 400, start=f"{MONDAY}T00:30:00", end=f"{MONDAY}T06:40:00")]
MONDAY_HRV = {"hrvSummary": dict(support.READY_HRV["hrvSummary"], calendarDate=MONDAY,
                                 createTimeStamp=f"{MONDAY}T00:30:00.0")}


class DailyChatCase(support.CliCase):
    def run_morning(self, day=DAY, garmin=None, services=WATCH_SERVICES, channel="watch", bridge=None):
        """The scheduled morning run at 08:00 on `day`."""
        return self.ok("run", "morning", *support.JOB, "--channel", channel, "--trigger", "cron", "--tz", TZ,
                       "--now", f"{day}T08:00", "--services", *services, garmin=garmin or FakeGarmin(),
                       bridge=bridge or FakeBridge())

    def morning(self, day=DAY, garmin=None, services=WATCH_SERVICES, channel="watch"):
        """The scheduled morning run on `day` with its card handed back (skipped): the tasks of both, since
        what follows the card in chat comes from the card's submit."""
        garmin, bridge = garmin or FakeGarmin(), FakeBridge()
        result = self.run_morning(day, garmin, services, channel, bridge=bridge)
        return self.after_card(result, f"{day}T08:01", garmin=garmin, bridge=bridge)

    def monday(self, **kwargs):
        return self.morning(MONDAY, FakeGarmin(nights=MONDAY_NIGHTS, hrv=MONDAY_HRV), **kwargs)

    def kinds(self, result):
        return [t["kind"] for t in result["tasks"]]

    def answer(self, day, *answers):
        argv = ["journal", "record", "--tz", TZ, "--now", f"{DAY}T07:00", "--date", day]
        for pair in answers:
            argv += ["--answer", pair]
        self.ok(*argv)

    def saved_set(self):
        return json.loads((pathlib.Path(state.state_dir()) / "journal.json").read_text())


class SwapTest(DailyChatCase):
    def test_a_question_answered_the_same_for_two_weeks_is_swapped_and_announced_once(self):
        start = dt.date(2025, 12, 26)
        for i in range(14):
            self.answer((start + dt.timedelta(days=i)).isoformat(), "alcohol=none")
        task = self.task(self.morning(), "journal_chat")
        ask = task["evidence"]["journal_ask"]
        self.assertEqual([q["id"] for q in ask["questions"]],
                         ["symptoms", "feel_today", "screen_before_bed", "caffeine_last", "late_meal"])
        self.assertEqual([{k: v for k, v in c.items() if k != "id"} for c in ask["changes"]],
                         [{"on": DAY, "kind": "swap", "out": "alcohol", "in": "screen_before_bed",
                           "reason": "same_answer", "announced": False,
                           "out_prompt": "昨晚喝酒？", "in_prompt": "睡前滑手機或工作？"}])
        # The new question counts from the day it is first asked about.
        saved = {q["id"]: q for q in self.saved_set()["questions"]}
        self.assertEqual(saved["screen_before_bed"]["since"], YESTERDAY)

        self.ok("submit", "--task", task["task_id"], "--now", f"{DAY}T08:05", stdin={})
        self.assertEqual(self.saved_set()["changes"][-1]["announced"], True)
        tomorrow = self.task(self.morning("2026-01-11", FakeGarmin(nights=MONDAY_NIGHTS)), "journal_chat")
        self.assertNotIn("changes", tomorrow["evidence"]["journal_ask"])

    def test_a_skipped_card_leaves_the_change_to_announce(self):
        start = dt.date(2025, 12, 26)
        for i in range(14):
            self.answer((start + dt.timedelta(days=i)).isoformat(), "alcohol=none")
        task = self.task(self.morning(), "journal_chat")
        self.ok("submit", "--task", task["task_id"], "--now", f"{DAY}T08:05", stdin={"decision": "skip"})
        tomorrow = self.task(self.morning("2026-01-11", FakeGarmin(nights=MONDAY_NIGHTS)), "journal_chat")
        self.assertEqual([c["in"] for c in tomorrow["evidence"]["journal_ask"]["changes"]], ["screen_before_bed"])


class LateReplyTest(DailyChatCase):
    def delivered_card(self, day):
        """The morning of `day`: the card published, then its question card delivered; its journal_ask."""
        garmin, bridge = FakeGarmin(), FakeBridge()
        card = self.task(self.run_morning(day, garmin, bridge=bridge), "morning_card")
        after = self.ok("submit", "--task", card["task_id"], "--now", f"{day}T08:01",
                        stdin={"detail": "Easy run today.", "sub": "Easy 30min"}, garmin=garmin, bridge=bridge)
        questions = self.task(after, "journal_chat")
        self.ok("submit", "--task", questions["task_id"], "--now", f"{day}T08:02", stdin={})
        return questions["evidence"]["journal_ask"]

    def record(self, *argv):
        return self.call("journal", "record", "--tz", TZ, "--now", f"{DAY}T21:00", *argv)

    def last_row(self):
        return [json.loads(line) for line in (pathlib.Path(state.state_dir()) / "journal-answers.jsonl")
                .read_text().splitlines()][-1]

    def test_a_late_reply_after_a_swap_is_read_against_the_card_the_user_saw(self):
        asked = self.delivered_card(YESTERDAY)
        self.assertEqual(asked["for_date"], "2026-01-08")
        card_ids = [q["id"] for q in asked["questions"]]
        self.assertEqual(card_ids[2], "alcohol")
        self.ok("journal", "change", "--tz", TZ, "--now", f"{YESTERDAY}T20:00", "--kind", "not_applicable",
                "--question", "alcohol")
        swapped = self.task(self.morning(), "journal_chat")["evidence"]["journal_ask"]
        self.assertNotIn("alcohol", [q["id"] for q in swapped["questions"]])
        # Another card for that day is prepared with the new set and never sent: it does not count.
        import evidence
        self.assertIsNotNone(evidence.daily_questions(dt.date.fromisoformat(YESTERDAY)))

        # Muse asks the rest of that day one by one: the day keeps the card's set and digest.
        today = self.ok("journal", "today", "--tz", TZ, "--now", f"{DAY}T21:00", "--date", "2026-01-08")
        self.assertEqual([q["id"] for q in today["questions"]], card_ids)
        self.assertEqual(today["set_digest"], asked["set_digest"])
        # The numbers follow the card's order, so the third one is the drinks the card asked about.
        code, out = self.record("--date", "2026-01-08", "--reply", "1 4 2 1 1")
        self.assertEqual((code, out["set_digest"]), (0, asked["set_digest"]), out)
        self.assertEqual(self.last_row()["answers"]["alcohol"], "1_2")
        self.assertEqual(self.last_row()["set_digest"], asked["set_digest"])
        # A digest no card of that day carried is refused, not read against today's set.
        code, out = self.record("--date", "2026-01-08", "--set-digest", "000000000000", "--reply", "1 4 2 1 1")
        self.assertEqual(code, errors.exit_code(errors.CONFIG), out)

    def test_a_tap_from_the_old_card_lands_on_its_day_with_that_cards_digest(self):
        asked = self.delivered_card(YESTERDAY)
        self.ok("journal", "change", "--tz", TZ, "--now", f"{YESTERDAY}T20:00", "--kind", "not_applicable",
                "--question", "alcohol")
        self.morning()
        code, out = self.record("--reply", "2026-01-08:alcohol=none")
        self.assertEqual((code, out["for_date"], out["set_digest"]), (0, "2026-01-08", asked["set_digest"]), out)

    def test_numbers_follow_the_questions_the_card_showed(self):
        self.answer("2026-01-08", "symptoms=sore")  # told in the chat before the card
        asked = self.delivered_card(YESTERDAY)
        self.assertEqual([q["id"] for q in asked["questions"]], ["feel_today", "alcohol", "caffeine_last", "late_meal"])
        code, out = self.record("--reply", "2026-01-08:late_meal=normal")  # one tap first
        self.assertEqual((code, len(out["unanswered"])), (0, 3), out)
        code, out = self.record("--date", "2026-01-08", "--reply", "3 1 2 1")  # then the card's four numbers
        self.assertEqual(code, 0, out)
        self.assertEqual(self.last_row()["answers"], {"feel_today": "3", "alcohol": "none",
                                                      "caffeine_last": "before_14", "late_meal": "normal"})

    def test_a_broken_snapshot_file_leaves_the_morning_and_replies_working(self):
        for broken in ('{"days": [1]}', '{"days": {"2026-01-08": {"sets": {"x": {"questions": [null]}}}}}'):
            with self.subTest(broken=broken):
                (pathlib.Path(state.state_dir()) / "journal-answers-asked.json").write_text(broken)
                self.assertIsNotNone(journal.asked_path(pathlib.Path(state.state_dir()) / "journal-answers.jsonl"))
                self.assertIsNone(journal.asked_set(journal.asked_path(
                    pathlib.Path(state.state_dir()) / "journal-answers.jsonl"), "2026-01-08"))
                code, out = self.record("--date", "2026-01-08", "--answer", "symptoms=none")
                self.assertEqual(code, 0, out)


class CardCopyFirstTest(DailyChatCase):
    def test_monday_sends_the_exact_card_copy_before_review_and_questions(self):
        garmin, bridge = FakeGarmin(nights=MONDAY_NIGHTS, hrv=MONDAY_HRV), FakeBridge()
        run = self.run_morning(MONDAY, garmin, bridge=bridge)
        self.assertNotIn("delivery_order", run)
        result = self.ok("submit", "--task", self.task(run, "morning_card")["task_id"],
                         "--now", f"{MONDAY}T08:01", stdin={"detail": "Easy run today.", "sub": "Easy 30min"},
                         garmin=garmin, bridge=bridge)
        self.assertLess(list(result).index("chat_mirror"), list(result).index("tasks"))
        self.assertEqual(result["delivery_order"], [
            "Send chat_mirror verbatim as one message, including every version line.",
            "Then send a separate journal_chat message: weekly_review, journal_ask."])
        copies = result["chat_mirror"].split("\n\n")
        self.assertEqual(len(copies), 2)
        for slot, text in zip(("morning", "bedtime"), copies):
            card = bridge.cards[slot]
            for line in (card["headline"], card["sub"], card["detail"], f"v{card['ver']}"):
                self.assertIn(line, text)

    def test_the_questions_come_with_the_cards_chat_copy(self):
        garmin, bridge = FakeGarmin(), FakeBridge()
        result = self.run_morning(garmin=garmin, bridge=bridge)
        self.assertEqual(self.kinds(result), ["morning_card"])
        after = self.ok("submit", "--task", self.task(result)["task_id"], "--now", f"{DAY}T08:01",
                        stdin={"detail": "Easy run today.", "sub": "Easy 30min"}, garmin=garmin, bridge=bridge)
        self.assertIn("Easy run today.", after["chat_mirror"])
        self.assertEqual(self.kinds(after), ["journal_chat"])
        self.assertEqual(after["delivery_order"][-1], "Then send a separate journal_chat message: journal_ask.")


class FirstCardHintTest(DailyChatCase):
    def test_the_first_card_line_comes_until_a_question_card_went_out(self):
        task = self.task(self.morning(YESTERDAY), "journal_chat")
        self.assertTrue(task["evidence"]["journal_ask"]["first"])
        self.ok("submit", "--task", task["task_id"], "--now", f"{YESTERDAY}T08:05", stdin={})
        # Unanswered, the next card is still not the first one.
        self.assertNotIn("first", self.task(self.morning(), "journal_chat")["evidence"]["journal_ask"])


class RobustMorningTest(DailyChatCase):
    def test_a_malformed_change_history_leaves_the_card_and_skips_the_questions(self):
        saved = pathlib.Path(state.state_dir()) / "journal.json"
        saved.write_text(json.dumps(dict(journal.first_set("zht"), changes=[None])))
        self.assertEqual(self.kinds(self.morning()), ["morning_card"])

    def test_no_weekly_review_with_a_first_card_made_in_the_setup_chat(self):
        garmin, bridge = FakeGarmin(nights=MONDAY_NIGHTS, hrv=MONDAY_HRV), FakeBridge()
        result = self.ok("morning", "--refresh", "--tz", TZ, "--now", f"{MONDAY}T08:00", garmin=garmin, bridge=bridge)
        result = self.after_card(result, f"{MONDAY}T08:01", garmin=garmin, bridge=bridge)
        ask = self.task(result, "journal_chat")["evidence"]
        self.assertIn("journal_ask", ask)
        self.assertNotIn("weekly_review", ask)


class ConfiguredSetTest(DailyChatCase):
    def test_a_configured_set_not_written_yet_asks_the_first_set_and_takes_the_first_change(self):
        path = pathlib.Path(self.tmp.name) / "workspace-journal.json"
        os.environ["GARMIN_BRIEF_JOURNAL"] = str(path)
        self.addCleanup(os.environ.pop, "GARMIN_BRIEF_JOURNAL", None)
        ask = self.task(self.morning(), "journal_chat")["evidence"]["journal_ask"]
        self.assertEqual(len(ask["questions"]), 5)
        self.ok("journal", "change", "--tz", TZ, "--now", f"{DAY}T20:00", "--kind", "add", "--question", "stress")
        self.assertEqual(json.loads(path.read_text())["questions"][2], {"id": "stress"})


class ReadingsTest(DailyChatCase):
    def test_the_morning_card_keeps_the_nights_readings(self):
        task = self.task(self.run_morning(), "morning_card")
        self.ok("submit", "--task", task["task_id"], "--now", f"{DAY}T08:05",
                stdin={"detail": "Easy run today.", "recovery_score": 60, "sub": "Easy 30min"})
        kept = readings.read(pathlib.Path(state.state_dir()) / "readings.jsonl")
        # The score is the one the card carried (the program's, not the agent's 60), with its version.
        self.assertEqual(kept[DAY], {"hrv": 70, "resting_hr": 50, "sleep_minutes": 360, "recovery_score": 67,
                                     "score_version": recovery_score.VERSION, "calibrating": False})

    def test_a_skipped_card_keeps_the_readings_without_a_score(self):
        task = self.task(self.run_morning(), "morning_card")
        self.ok("submit", "--task", task["task_id"], "--now", f"{DAY}T08:05", stdin={"decision": "skip"})
        kept = readings.read(pathlib.Path(state.state_dir()) / "readings.jsonl")
        self.assertEqual(kept[DAY], {"hrv": 70, "resting_hr": 50, "sleep_minutes": 360})

    def test_the_morning_chat_keeps_them_too(self):
        task = self.task(self.run_morning(services=("morning", "journal"), channel="chat"), "morning_chat")
        self.ok("submit", "--task", task["task_id"], "--now", f"{DAY}T08:05", stdin={})
        self.assertIn(DAY, readings.read(pathlib.Path(state.state_dir()) / "readings.jsonl"))


class FlakyGarmin(FakeGarmin):
    """Answers the first sleep read and refuses the rest, as a rate-limited Garmin would."""

    def sleep_nights(self, start, end):
        if self.sleep_calls:
            self.sleep_calls.append((start, end))
            raise errors.BriefError(errors.RATE_LIMIT, "429")
        return super().sleep_nights(start, end)


class ReviewFailureTest(DailyChatCase):
    def test_a_garmin_failure_in_the_review_leaves_the_card_and_the_questions(self):
        garmin, bridge = FlakyGarmin(nights=MONDAY_NIGHTS, hrv=MONDAY_HRV), FakeBridge()
        card = self.task(self.run_morning(MONDAY, garmin, bridge=bridge), "morning_card")
        code, after = self.call("submit", "--task", card["task_id"], "--now", f"{MONDAY}T08:01",
                                stdin={"detail": "Easy run today.", "sub": "Easy 30min"}, garmin=garmin, bridge=bridge)
        self.assertEqual((code, after["actions_taken"][0]["result"]), (0, "published"), after)
        self.assertIn("Easy run today.", after["chat_mirror"])
        evidence = self.task(after, "journal_chat")["evidence"]
        self.assertIn("journal_ask", evidence)
        self.assertIn("weekly_review", evidence)
        self.assertGreater(len(garmin.sleep_calls), 1)  # the review did try Garmin
        self.assertIn({"step": "bedtime", "result": "error", "kind": "rate_limit", "reason": "429"},
                      after["actions_taken"])

    def test_sleep_read_failure_keeps_weekly_review(self):
        garmin, bridge = FlakyGarmin(nights=MONDAY_NIGHTS, hrv=MONDAY_HRV), FakeBridge()
        card = self.task(self.run_morning(MONDAY, garmin, bridge=bridge, services=("morning", "journal")),
                         "morning_card")
        code, after = self.call("submit", "--task", card["task_id"], "--now", f"{MONDAY}T08:01",
                                stdin={"detail": "Easy run today.", "sub": "Easy 30min"}, garmin=garmin, bridge=bridge)
        self.assertEqual(code, 0, after)
        self.assertNotIn("bedtime", [a["step"] for a in after["actions_taken"]])
        self.assertIn("weekly_review", self.task(after, "journal_chat")["evidence"])
        self.assertIn("journal_ask", self.task(after, "journal_chat")["evidence"])


class SetLockTest(DailyChatCase):
    def test_a_change_from_the_chat_waits_for_the_mornings_write(self):
        import evidence
        with mock.patch.object(evidence, "JOURNAL_LOCK_WAIT", 0.1), evidence.journal_set_lock():
            code, out = self.call("journal", "change", "--tz", TZ, "--now", f"{DAY}T20:00", "--kind", "add",
                                  "--question", "stress")
            # While the morning run holds the set, the questions it would ask are left for later too.
            self.assertIsNone(evidence.daily_questions(dt.date.fromisoformat(DAY)))
        self.assertEqual((code, out["error"]["kind"]), (errors.exit_code(errors.TRANSIENT), errors.TRANSIENT))
        self.assertFalse((pathlib.Path(state.state_dir()) / "journal.json").exists())


class ExplicitSetLockTest(DailyChatCase):
    def test_a_configured_set_is_locked_where_it_is(self):
        import evidence
        configured = pathlib.Path(self.tmp.name) / "mine" / "journal.json"
        configured.parent.mkdir()
        with evidence.journal_set_lock(str(configured)):
            self.assertTrue((configured.parent / ".journal.json.lock").exists())


class ScoresListTest(DailyChatCase):
    def test_the_last_days_list_the_score_next_to_the_feel(self):
        log = pathlib.Path(state.state_dir()) / "readings.jsonl"
        readings.record(log, "2026-01-08", {"hrv": 70, "recovery_score": 82, "score_version": 2, "calibrating": True})
        readings.record(log, "2026-01-09", {"hrv": 60, "recovery_score": 40, "score_version": 2, "calibrating": False})
        self.answer("2026-01-08", "feel_today=2")  # describes the 01-09 morning
        self.answer("2026-01-09", "feel_today=5")  # this morning, before any score
        out = self.ok("journal", "scores", "--tz", TZ, "--now", f"{DAY}T21:00", "--days", "3")
        self.assertEqual((out["from"], out["to"]), ("2026-01-08", DAY))
        self.assertEqual([(d["date"], d["recovery_score"], d["score_version"], d["calibrating"], d["feel"])
                          for d in out["days"]],
                         [("2026-01-08", 82, 2, True, None), ("2026-01-09", 40, 2, False, "2"),
                          (DAY, None, None, None, "5")])


class WeeklyReviewTest(DailyChatCase):
    def test_monday_brings_the_review_before_the_questions(self):
        task = self.task(self.monday(), "journal_chat")
        evidence = task["evidence"]
        self.assertEqual([k for k in evidence if k in ("weekly_review", "journal_ask")], ["weekly_review", "journal_ask"])
        review = evidence["weekly_review"]
        self.assertEqual(review["week"], {"from": "2026-01-05", "to": "2026-01-11"})
        self.assertEqual(review["sleep_nights"], 7)
        self.assertEqual([s["name"] for s in review["sections"]], ["conclusion", "body", "next_week"])
        self.assertEqual(review["sections"][1]["sleep_minutes"]["nights"], 7)

        self.ok("submit", "--task", task["task_id"], "--now", f"{MONDAY}T08:05", stdin={})
        self.assertTrue(state.chat_delivered(MONDAY, "weekly_review"))
        self.assertNotIn("journal_chat", self.kinds(self.monday()))

    def test_failed_watch_write_retries_original_projection_without_repeating_chat(self):
        garmin, bridge = FakeGarmin(nights=MONDAY_NIGHTS, hrv=MONDAY_HRV), FakeBridge(lang="zhs")
        run = self.run_morning(MONDAY, garmin, services=("morning",), bridge=bridge)
        with mock.patch.object(bridge, "put_weekly", side_effect=errors.BriefError(errors.TRANSIENT, "lost")) as put:
            after = self.after_card(run, f"{MONDAY}T08:01", garmin=garmin, bridge=bridge)
        task = self.task(after, "journal_chat")
        self.ok("submit", "--task", task["task_id"], "--now", f"{MONDAY}T08:02", stdin={})
        body = put.call_args.args[0]
        self.assertIn("运动", body["activity_note"])
        self.assertEqual(body["sleep"][1], task["evidence"]["weekly_review"]["report"]["summary"]["sleep"])
        original = bridge.token
        bridge.token = "another-pair"
        self.run_morning(MONDAY, services=("morning",), bridge=bridge)
        self.assertFalse(bridge.weekly_calls)
        bridge.token = original
        for _ in range(2):
            retry = self.run_morning(MONDAY, services=("morning",), bridge=bridge)
            self.assertNotIn("journal_chat", self.kinds(retry))
        self.assertEqual(bridge.weekly_calls, [body])

    def test_failed_chat_reuses_week_despite_late_sync(self):
        first = self.task(self.monday(), "journal_chat")["evidence"]["weekly_review"]
        retry = self.task(self.morning(MONDAY, FakeGarmin(nights=MONDAY_NIGHTS[-1:], hrv=MONDAY_HRV)), "journal_chat")
        self.assertEqual(retry["evidence"]["weekly_review"], first)

    def test_other_days_have_no_review(self):
        self.assertNotIn("weekly_review", self.task(self.morning(), "journal_chat")["evidence"])

    def test_the_review_comes_with_the_journal_service_off(self):
        task = self.task(self.monday(services=("morning", "bedtime", "activity")), "journal_chat")
        self.assertIn("weekly_review", task["evidence"])
        self.assertNotIn("journal_ask", task["evidence"])

    def test_fewer_than_four_nights_still_send(self):
        sparse = [n for n in MONDAY_NIGHTS if n["calendarDate"] not in
                  ("2026-01-05", "2026-01-06", "2026-01-07", "2026-01-08", "2026-01-09")]
        result = self.morning(MONDAY, FakeGarmin(nights=sparse, hrv=MONDAY_HRV),
                                  services=("morning", "bedtime", "activity"))
        report = self.task(result, "journal_chat")["evidence"]["weekly_review"]["report"]
        self.assertEqual(report["summary"]["nights"], 3)
        self.assertNotIn("sleep", report["summary"]["delta"])

    def test_cutoff_without_morning_delivers_week_once_without_questions(self):
        bridge = FakeBridge(lang="zht")
        def run():
            return self.ok("run", "morning", *support.JOB, "--channel", "watch", "--trigger", "cron",
                           "--tz", TZ, "--now", f"{MONDAY}T18:00", "--services", "morning", "journal",
                           garmin=FakeGarmin(nights=MONDAY_NIGHTS[:-1]), bridge=bridge)
        task = self.task(run(), "journal_chat")
        self.assertIn("來自 6 晚", bridge.weekly_calls[0]["sleep_note"])
        self.assertNotIn("journal_ask", task["evidence"])
        self.assertEqual(task["evidence"]["weekly_review"]["sleep_nights"], 6)
        self.ok("submit", "--task", task["task_id"], "--now", f"{MONDAY}T18:01", stdin={})
        self.assertNotIn("journal_chat", self.kinds(run()))
        self.assertFalse(state.chat_delivered(MONDAY, "journal"))

    def test_the_chat_path_carries_it_in_the_morning_chat(self):
        task = self.task(self.monday(services=("morning", "journal"), channel="chat"), "morning_chat")
        self.assertEqual(task["evidence"]["weekly_review"]["week"]["to"], "2026-01-11")
        self.assertIn("journal_ask", task["evidence"])


if __name__ == "__main__":
    unittest.main()
