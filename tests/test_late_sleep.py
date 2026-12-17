"""Last night's sleep that reaches Garmin after today's advice went out: the card and the chat are
updated once. Synthetic Garmin data and an in-memory Bridge; no network."""
import datetime as dt
import unittest
from unittest.mock import patch

import support
import test_morning_sleep as mornings  # modules, not their test classes: those would run here again
from test_morning_sleep import ADVICE_ONLY, ANSWER, UNWORN_NIGHT, SeriesGarmin, WaitBridge, ts

import errors
import evidence as ev
import state

UPDATED = dict(ANSWER, headline="READY TO RUN")


_BRIDGE = WaitBridge.__init__


def older_bridge(self, **kwargs):
    """A Bridge from before morning cards took recheck times."""
    _BRIDGE(self, **kwargs)
    self.card_rechecks = False


class LateSleepCase(support.CliCase):
    at = mornings.MorningWaitTest.at
    job = mornings.MorningWaitTest.job
    prepare = mornings.MorningWaitTest.prepare

    def answer(self, bridge, garmin, clock, out, answer):
        code, out = self.submit(self.task(out, "morning_card"), answer, now=self.at(bridge, garmin, clock),
                                garmin=garmin, bridge=bridge)
        self.assertEqual(code, 0, out)
        return out

    def provisional(self, sleep_at=None, trigger="hook", **kwargs):
        """07:20 sees the empty night, 08:50 puts up the card without it."""
        bridge, garmin = WaitBridge(), SeriesGarmin(*UNWORN_NIGHT, sleep_at=sleep_at)
        self.job(bridge, garmin, "07:20", trigger=trigger, **kwargs)
        _, out = self.job(bridge, garmin, "08:50", trigger=trigger, **kwargs)
        return bridge, garmin, self.answer(bridge, garmin, "08:50", out, ADVICE_ONLY)


class LateSleepCardTest(LateSleepCase):
    def test_the_sleep_replaces_the_card_once_and_then_stays_quiet(self):
        for trigger in ("webhook", "hook", "cron", "timer"):
            with self.subTest(trigger):
                bridge, garmin, _ = self.provisional("10:00", trigger)
                code, out = self.job(bridge, garmin, "10:20", trigger=trigger)
                task = self.task(out, "morning_card")
                self.assertEqual(task["evidence"]["sleep_update"]["current_card"]["sub"], "No sleep data yet")
                self.assertNotIn("no_overnight_data", task["evidence"])
                done = self.answer(bridge, garmin, "10:20", out, UPDATED)
                card = self.sent("morning", bridge)
                self.assertEqual((card["headline"], card["sub"], card["recovery_data"]["sleep_min"]),
                                 ("READY TO RUN", "Easy 30min", 360))
                self.assertTrue(done["chat_mirror"].startswith("Last night's sleep has arrived."), done)
                self.assertNotIn("I'll update this", done["chat_mirror"])
                before, reads = len(bridge.put_calls), len(garmin.calls)
                _, out = self.job(bridge, garmin, "12:20", trigger=trigger)
                self.assertEqual((out["status"], len(bridge.put_calls), len(garmin.calls)), ("done", before, reads))
                self.assertNotIn("chat_mirror", out)

    def test_a_look_without_sleep_changes_nothing_and_says_nothing(self):
        bridge, garmin, _ = self.provisional()
        before = len(bridge.put_calls)
        for clock in ("09:20", "10:20", "11:50", "13:50"):
            code, out = self.job(bridge, garmin, clock, trigger="hook")
            self.assertEqual((code, out["status"], len(bridge.put_calls)), (0, "done", before), out)
            self.assertNotIn("chat_mirror", out)

    def test_every_host_sends_bridge_the_same_looks_and_promises_the_update(self):
        for trigger in ("webhook", "hook", "cron", "timer"):
            with self.subTest(trigger):
                bridge, _, out = self.provisional(trigger=trigger)
                self.assertIn("No sleep data yet", out["chat_mirror"])
                self.assertIn("I'll update this when last night's sleep arrives.", out["chat_mirror"])
                self.assertEqual(bridge.put_calls[-1][1]["recheck_at"],
                                 [ts(c) for c in ("09:20", "10:20", "11:50", "13:50")])
                self.assertIsNone(state.late_sleep(support.DAY))

    def test_a_bridge_from_before_the_looks_gets_a_card_it_accepts(self):
        for trigger, promised in (("webhook", False), ("hook", False), ("cron", True), ("timer", True)):
            with self.subTest(trigger), patch.object(WaitBridge, "__init__", older_bridge):
                bridge, garmin, out = self.provisional("10:00", trigger)
                self.assertNotIn("recheck_at", bridge.put_calls[-1][1])
                self.assertEqual("I'll update this" in out["chat_mirror"], promised)
                _, out = self.job(bridge, garmin, "10:20", trigger=trigger)
                self.assertIn("sleep_update", self.task(out, "morning_card")["evidence"])

    def test_the_full_card_ends_the_looks(self):
        bridge, garmin, _ = self.provisional("10:00")
        _, out = self.job(bridge, garmin, "10:20", trigger="hook")
        self.answer(bridge, garmin, "10:20", out, UPDATED)
        self.assertEqual(bridge.put_calls[-1][1]["recheck_at"], [])
        self.assertIsNone(bridge.status()["morning_recheck"])

    def test_a_card_made_again_before_the_sleep_keeps_the_looks(self):
        bridge, garmin, _ = self.provisional("10:00")
        _, out = self.prepare(bridge, garmin, "09:00", "--force")
        self.answer(bridge, garmin, "09:00", out, dict(ADVICE_ONLY, sub="Easy 30min"))
        self.assertNotIn("recheck_at", bridge.put_calls[-1][1])
        _, out = self.job(bridge, garmin, "10:20", trigger="hook")
        self.assertIn("sleep_update", self.task(out, "morning_card")["evidence"])

    def test_a_first_card_with_the_sleep_asks_for_no_looks(self):
        bridge, garmin = WaitBridge(), SeriesGarmin(*UNWORN_NIGHT, sleep_at="07:00")
        _, out = self.job(bridge, garmin, "07:20", trigger="hook")
        self.answer(bridge, garmin, "07:20", out, ANSWER)
        self.assertNotIn("recheck_at", bridge.put_calls[-1][1])

    def test_a_card_too_late_for_another_look_promises_nothing(self):
        bridge, garmin = WaitBridge(), SeriesGarmin(*UNWORN_NIGHT)
        _, out = self.job(bridge, garmin, "17:10", trigger="hook")
        out = self.answer(bridge, garmin, "17:10", out, ADVICE_ONLY)
        self.assertNotIn("I'll update this", out["chat_mirror"])

    def test_a_timer_host_is_told_each_next_look(self):
        bridge, garmin, out = self.provisional(trigger="timer")
        self.assertIn("T09:20", out["retry_at"])
        _, out = self.job(bridge, garmin, "09:20", trigger="timer")
        self.assertIn("T10:20", out["retry_at"])
        _, out = self.job(bridge, garmin, "13:50", trigger="timer")
        self.assertIsNone(out["retry_at"])

    def test_a_card_is_known_by_its_label_when_bridge_has_no_looks(self):
        bridge, garmin, _ = self.provisional("10:00", "cron")
        bridge.recheck = None
        _, out = self.job(bridge, garmin, "10:20", trigger="cron")
        self.assertIn("sleep_update", self.task(out, "morning_card")["evidence"])

    def test_a_card_whose_text_changed_since_is_still_updated(self):
        bridge, garmin, _ = self.provisional("10:00")
        bridge.cards["morning"].update(sub="Rest of the day easy")
        _, out = self.job(bridge, garmin, "10:20", trigger="hook")
        current = self.task(out, "morning_card")["evidence"]["sleep_update"]["current_card"]
        self.assertEqual(current["sub"], "Rest of the day easy")

    def test_a_full_card_without_its_recovery_page_is_left_alone(self):
        """Wrist Bridge drops that page when the watch sync would not fit."""
        bridge, garmin = WaitBridge(), SeriesGarmin(*UNWORN_NIGHT, sleep_at="07:00")
        _, out = self.job(bridge, garmin, "07:20", trigger="cron")
        self.answer(bridge, garmin, "07:20", out, ANSWER)
        bridge.cards["morning"].pop("recovery_data", None)
        _, out = self.job(bridge, garmin, "08:30", trigger="cron")
        self.assertEqual((out["status"], out["tasks"]), ("done", []))

    def test_a_card_changed_while_the_update_was_written_is_not_overwritten(self):
        bridge, garmin, _ = self.provisional("10:00")
        _, out = self.job(bridge, garmin, "10:20", trigger="hook")
        task = self.task(out, "morning_card")
        bridge.revisions["morning"] += 1
        before = dict(bridge.cards["morning"])
        _, out = self.submit(task, UPDATED, now=self.at(bridge, garmin, "10:21"), garmin=garmin, bridge=bridge)
        self.assertEqual(bridge.cards["morning"], before)
        _, out = self.job(bridge, garmin, "11:50", trigger="hook")  # the next look tries again
        self.assertIn("sleep_update", self.task(out, "morning_card")["evidence"])

    def test_keeping_the_card_is_not_asked_again_and_sends_no_check_in(self):
        bridge, garmin, _ = self.provisional("10:00")
        _, out = self.job(bridge, garmin, "10:20", trigger="hook")
        checkins = len(bridge.checkin_bodies)
        self.submit(self.task(out, "morning_card"), {"decision": "skip"}, now=self.at(bridge, garmin, "10:20"),
                    garmin=garmin, bridge=bridge)
        self.assertEqual(len(bridge.checkin_bodies), checkins)
        _, out = self.job(bridge, garmin, "11:50", trigger="hook")
        self.assertEqual((out["status"], out["tasks"]), ("done", []))

    def test_a_failed_read_stays_quiet_and_leaves_the_update_to_the_next_look(self):
        failed = errors.BriefError(errors.TRANSIENT, "fixture")
        for read in ("sleep_nights", "activities"):
            with self.subTest(read):
                bridge, garmin, _ = self.provisional("09:00", "timer")
                with patch.object(garmin, read, side_effect=failed):
                    code, out = self.job(bridge, garmin, "09:20", trigger="timer")
                self.assertEqual((code, out["tasks"]), (0, []), out)
                self.assertIn("T10:20", out["retry_at"])
                _, out = self.job(bridge, garmin, "10:20", trigger="timer")
                self.assertIn("sleep_update", self.task(out, "morning_card")["evidence"])

    def test_a_card_another_machine_updated_is_left_alone(self):
        bridge, garmin, _ = self.provisional("10:00")
        _, out = self.job(bridge, garmin, "10:20", trigger="cron")
        self.answer(bridge, garmin, "10:20", out, UPDATED)
        _, out = self.job(bridge, garmin, "12:20", trigger="cron")
        self.assertEqual((out["status"], out["tasks"]), ("done", []))

    def test_a_late_answer_for_another_day_keeps_todays_looks(self):
        state.save_late_sleep(support.DAY, [ts("09:20")])
        state.clear_late_sleep("2026-01-09")
        self.assertEqual(state.late_sleep(support.DAY), [ts("09:20")])

    def test_no_update_in_the_evening(self):
        bridge, garmin, _ = self.provisional("17:50", "cron")
        _, out = self.job(bridge, garmin, "18:00", trigger="cron")
        self.assertEqual((out["status"], out["tasks"]), ("done", []))

    def test_the_bedtime_card_is_sized_again_and_the_questions_are_not_repeated(self):
        services = ("morning", "bedtime", "journal")
        bridge, garmin, first = self.provisional("10:00", services_=services)
        self.assertIn(("bedtime", "published"), [(a["step"], a["result"]) for a in first["actions_taken"]])
        _, out = self.job(bridge, garmin, "10:20", trigger="hook", services_=services)
        done = self.answer(bridge, garmin, "10:20", out, UPDATED)
        self.assertIn("bedtime", [a["step"] for a in done["actions_taken"]])
        self.assertEqual([t for t in done["tasks"] if t["kind"] == "journal_chat"], [])


class LateSleepChatTest(LateSleepCase):
    def chat(self, garmin, clock):
        return self.call("run", "morning", *support.JOB, "--channel", "chat", "--trigger", "cron", "--tz", support.TZ,
                         "--services", "morning", "--now", self.at(None, garmin, clock), garmin=garmin)

    def test_the_chat_summary_is_updated_once(self):
        garmin = SeriesGarmin(*UNWORN_NIGHT, sleep_at="10:00")
        self.chat(garmin, "07:20")
        _, out = self.chat(garmin, "08:50")
        self.submit(self.task(out, "morning_chat"), {"decision": "delivered"}, now=self.at(None, garmin, "08:50"),
                    garmin=garmin)
        _, out = self.chat(garmin, "09:50")
        self.assertEqual(out["tasks"], [])
        _, out = self.chat(garmin, "10:20")
        task = self.task(out, "morning_chat")
        self.assertIn("sleep_update", task["evidence"])
        self.assertEqual(task["evidence"]["sleep"]["minutes"], 360)
        self.submit(task, {"decision": "delivered"}, now=self.at(None, garmin, "10:20"), garmin=garmin)
        _, out = self.chat(garmin, "12:20")
        self.assertEqual(out["tasks"], [])


class LateSleepTimesTest(unittest.TestCase):
    def test_at_most_four_looks_and_none_late_in_the_day(self):
        zone = ev.timezone(support.TZ)
        looks = lambda clock: ev.late_sleep_times(dt.datetime.fromtimestamp(ts(clock), zone), zone)
        self.assertEqual(looks("08:50"), [ts(c) for c in ("09:20", "10:20", "11:50", "13:50")])
        self.assertEqual(looks("16:30"), [ts("17:00")])
        self.assertEqual(looks("17:20"), [])


if __name__ == "__main__":
    unittest.main()
