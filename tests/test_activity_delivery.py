"""Same-day workout cards and chat reviews with synthetic Garmin and Bridge state."""
import datetime as dt
import json
import time
import unittest
from unittest import mock

import support
import errors
import evidence
import limits
import orchestrator
from support import DAY, TZ, workout

NOT_READY, NOTHING_TO_DO, CONFIG = (errors.exit_code(k) for k in (errors.NOT_READY, errors.NOTHING_TO_DO, errors.CONFIG))


def at(clock, day=DAY):
    return f"{day}T{clock}"


def answer_once(bridge, reply):
    """Bridge answers the next card write with reply; the workout's receipt is kept as Bridge does."""
    original = bridge.put_card

    def put(slot, card):
        bridge.put_card = original
        bridge.put_calls.append((slot, card))
        bridge.receipts.append({"for_date": card["for_date"], "delivery_key": card["activity_key"]})
        return reply
    bridge.put_card = put


class ActivityDeliveryTest(support.CliCase):
    def setUp(self):
        super().setUp()
        self.rows = [workout(101, "08:00", "strength_training"), workout(102, "19:00", "running")]
        self.garmin = support.FakeGarmin(acts=self.rows)

    def activity(self, clock, *args, channel="watch"):
        return self.call("activity", "--channel", channel, "--tz", TZ, "--now", at(clock), *args)

    def prepare(self, clock, *args, channel="watch"):
        code, out = self.activity(clock, *args, channel=channel)
        self.assertEqual(code, 0, out)
        return out, self.task(out)

    def morning_card(self, **fields):
        return {"for_date": DAY, "ver": 5, "state": "easy", "tone": "good", "headline": "EASY DAY",
                "sub": "Easy 30min", "detail": "Keep it easy.", "expires_at": support.epoch(at("23:59")), **fields}

    # --- chat ---

    def test_chat_reviews_each_workout_once_and_commits_it_on_submit(self):
        _, first = self.prepare("09:00", channel="chat")
        self.assertEqual((first["kind"], first["guide"]), ("activity_chat", "references/chat.md"))
        self.assertEqual(first["evidence"]["activity"]["id"], 101)
        self.assertEqual([a["id"] for a in first["evidence"]["today_activities"]], [101])
        # Until the agent says it sent the review, the same workout is offered again.
        _, again = self.prepare("09:05", channel="chat")
        self.assertEqual(again["evidence"]["activity"]["id"], 101)
        code, result = self.submit(again, {"decision": "delivered", "message": "Strength recorded."}, now=at("09:06"))
        self.assertEqual((code, result["status"]), (0, "done"))
        self.assertEqual(result["actions_taken"][0], {"step": "activity", "result": "delivered", "activity_id": "101"})
        self.assertEqual(result["actions_taken"][1]["result"], "already_sent")  # nothing else to review yet
        # The other task for the same workout is not offered again either.
        self.assertEqual(self.activity("09:10", channel="chat")[0], NOTHING_TO_DO)
        _, second = self.prepare("20:00", channel="chat")
        self.assertEqual((second["evidence"]["activity"]["id"], len(second["evidence"]["today_activities"])), (102, 2))
        code, result = self.submit(second, {"decision": "skip"}, now=at("20:01"))
        self.assertEqual((code, result["actions_taken"][0]["result"]), (0, "skip"))
        self.assertEqual(self.activity("20:10", channel="chat")[0], NOTHING_TO_DO)
        # Submitting twice changes nothing.
        code, out = self.submit(second, {"message": "Run recorded."}, now=at("20:11"))
        self.assertEqual((code, out["status"]), (NOTHING_TO_DO, "already_submitted"))
        self.assertEqual(self.bridge.put_calls, [])
        self.assertFalse((self.root / "sent.json").exists())

    def test_a_conversation_writes_each_review_into_its_submit_and_gets_them_all_back_last(self):
        # The final reply reaches the user only after the last submit, so the reviews come back then.
        _, first = self.prepare("20:00", channel="chat")
        delivered = first["input"]["decisions"]["delivered"]
        self.assertEqual((delivered["required"], list(first["input"]["fields"])), (["message"], ["message"]))
        code, out = self.submit(first, {"decision": "delivered"}, now=at("20:01"))
        self.assertEqual((code, out.get("field")), (CONFIG, "message"))
        code, result = self.submit(first, {"message": "Strength 08:00 recorded."}, now=at("20:01"))
        self.assertEqual((code, result["status"]), (0, "needs_agent"))
        self.assertNotIn("reply", result)  # the run's review is still to come
        follow_up = self.task(result, "activity_chat")
        self.assertEqual(follow_up["evidence"]["activity"]["id"], 102)
        # Whichever task for the run the agent submits last, the reply holds both reviews in order.
        _, detour = self.prepare("20:02", "--activity-id", "102", channel="chat")
        code, result = self.submit(detour, {"message": "Run 19:00 recorded."}, now=at("20:03"))
        self.assertEqual((code, result["status"]), (0, "done"))
        self.assertEqual(result["reply"], "Strength 08:00 recorded.\n\nRun 19:00 recorded.")
        # A reply is handed back once: a later conversation starts empty, and skip adds nothing.
        self.rows.append(workout(103, "20:30", "walking"))
        _, walk = self.prepare("21:30", channel="chat")
        code, result = self.submit(walk, {"decision": "skip"}, now=at("21:31"))
        self.assertEqual((code, result["status"]), (0, "done"))
        self.assertNotIn("reply", result)
        self.assertEqual(self.bridge.put_calls, [])

    def test_a_message_from_a_conversation_that_ended_early_is_not_handed_back_later(self):
        # The agent submitted the strength review and stopped before the run's task; an hour later
        # another conversation's reply holds only its own message.
        _, first = self.prepare("20:00", channel="chat")
        code, result = self.submit(first, {"message": "Strength 08:00 recorded."}, now=at("20:01"))
        self.assertEqual((code, result["status"]), (0, "needs_agent"))
        later = time.time() + 3600
        with mock.patch("time.time", return_value=later):
            _, run = self.prepare("21:02", "--activity-id", "102", channel="chat")
            code, result = self.submit(run, {"message": "Run 19:00 recorded."}, now=at("21:03"))
        self.assertEqual((code, result["status"], result["reply"]), (0, "done", "Run 19:00 recorded."))

    def test_a_job_run_submits_after_the_host_sent_the_message(self):
        job = ("run", "evening", *support.JOB, "--channel", "chat", "--trigger", "cron", "--tz", TZ,
               "--services", "activity", "--now", at("20:00"))
        code, result = self.call(*job)
        task = self.task(result, "activity_chat")
        self.assertEqual(task["input"]["decisions"]["delivered"],
                         {"required": [], "optional": [], "rules": ["Submit after the chat message was sent."]})
        code, out = self.submit(task, {"message": "Strength recorded."}, now=at("20:01"))
        self.assertEqual((code, out.get("field")), (CONFIG, "message"))
        code, result = self.submit(task, {}, now=at("20:01"))
        self.assertEqual((code, result["actions_taken"][0]["result"]), (0, "delivered"))
        self.assertNotIn("reply", result)

    def test_chat_review_of_a_requested_workout(self):
        _, task = self.prepare("20:02", "--activity-id", "101", channel="chat")
        self.assertEqual(task["evidence"]["activity"]["id"], 101)
        self.submit(task, {"message": "Strength recorded."}, now=at("20:02"))
        code, out = self.activity("20:03", "--activity-id", "101", channel="chat")
        self.assertEqual((code, out["status"]), (NOTHING_TO_DO, "already_sent"))
        code, out = self.activity("20:03", "--activity-id", "444", channel="chat")
        self.assertEqual((code, out["status"]), (NOT_READY, "not_synced"))
        for bad in ("bad", "-1"):
            self.assertEqual(self.activity("20:04", "--activity-id", bad, channel="chat")[0], CONFIG)

    def test_paginated_and_late_synced_records_keep_each_distinct_id(self):
        self.garmin._acts = [workout(i, "09:00") for i in range(1, 24)]
        _, task = self.prepare("20:00", channel="chat")
        ids = set()
        for remaining in reversed(range(23)):
            facts = task["evidence"]
            self.assertTrue(facts["activities_complete"])
            self.assertEqual(facts["remaining_activities"], remaining)
            ids.add(facts["activity"]["id"])
            code, result = self.submit(task, {"message": f"Workout {facts['activity']['id']}."}, now=at("20:00"))
            self.assertEqual(code, 0, result)
            if remaining:
                # Each submit hands out the next workout.
                task = self.task(result, "activity_chat")
        self.assertEqual(result["tasks"], [])
        self.assertEqual(ids, set(range(1, 24)))
        self.garmin._acts.append(workout(200, "07:00", "walking"))
        self.assertEqual(self.prepare("21:00", channel="chat")[1]["evidence"]["activity"]["id"], 200)

    def test_previous_night_activity_uses_completion_date_without_replaying_older_records(self):
        self.garmin._acts = [workout(103, "23:45", day="2026-01-09"), workout(104, "19:00", day="2026-01-09")]
        code, facts = self.call("activity", "--preview", "--tz", TZ, "--now", at("00:20"))
        self.assertEqual((code, facts["activity"]["id"], facts["date"], facts["remaining_activities"]),
                         (0, 103, DAY, 0))

    def test_preview_is_read_only(self):
        code, facts = self.call("activity", "--preview", "--tz", TZ, "--now", at("20:00"))
        self.assertEqual((code, facts["status"], facts["activity"]["id"], facts["remaining_activities"]),
                         (0, "ready", 101, 1))
        self.assertIn("today_load", facts)
        self.assertEqual((self.bridge.status_calls, self.bridge.put_calls, self.bridge.checkin_calls), (0, [], []))
        self.assertFalse(list(self.root.iterdir()))
        self.garmin._acts = []
        code, out = self.call("activity", "--preview", "--tz", TZ, "--now", at("20:00"))
        self.assertEqual((code, out["status"]), (NOT_READY, "awaiting_activity"))
        self.assertEqual(self.bridge.checkin_calls, [])

    def test_completion_time_uses_actual_elapsed_or_explicit_utc_end(self):
        now = dt.datetime.fromisoformat(f"{DAY}T10:00:00+08:00")
        start = now.replace(hour=8)
        expected = int(start.timestamp()) + 3600
        self.assertEqual(evidence.activity_end_epoch({"elapsedDuration": 3600, "duration": 500}, start, now), expected)
        self.assertEqual(evidence.activity_end_epoch({"endTimeGMT": DAY + "T01:00:00Z"}, start, now), expected)
        for item in ({"duration": 3600}, {"movingDuration": 3600}, {"elapsedDuration": -1},
                     {"elapsedDuration": 999999}, {"endTimeGMT": "invalid"}, {"elapsedDuration": float("nan")}):
            with self.subTest(item=item):
                self.assertIsNone(evidence.activity_end_epoch(item, start, now))

    # --- watch ---

    def test_every_workout_goes_to_the_agent_oldest_first_with_how_long_ago_it_ended(self):
        self.rows.append(dict(workout(103, "19:10", "walking"), elapsedDuration=None))  # no end time
        out, task = self.prepare("20:00")
        # Nothing is recorded on its own: the coach decides for every workout, however old.
        self.assertEqual(self.bridge.put_calls, [])
        self.assertEqual(out["actions_taken"][-1]["result"], "awaiting_agent")
        self.assertEqual((task["kind"], task["guide"], task["evidence"]["activity"]["id"]),
                         ("activity_card", "references/cards.md", 101))
        self.assertEqual(task["evidence"]["activity"]["ended_minutes_ago"], 11 * 60 + 30)
        self.assertEqual(task["evidence"]["remaining_activities"], 2)
        code, result = self.submit(task, {"decision": "record_only"}, now=at("20:01"))
        self.assertEqual(code, 0, result)
        ago = {}
        for clock in ("20:02", "20:03"):
            nxt = self.task(result, "activity_card")
            ago[nxt["evidence"]["activity"]["id"]] = nxt["evidence"]["activity"]["ended_minutes_ago"]
            code, result = self.submit(nxt, {"decision": "record_only"}, now=at(clock))
        self.assertEqual((code, result["tasks"]), (0, []))
        self.assertEqual(ago, {102: 32, 103: None})
        undated = [p for _, p in self.bridge.put_calls if "activity_end_at" not in p]
        self.assertEqual(len(undated), 1)
        self.assertTrue(undated[0]["record_only"])
        # The delivery key reveals no Garmin ID.
        self.assertFalse(any("101" in p["activity_key"] for _, p in self.bridge.put_calls))
    def test_todays_advice_follows_the_last_review_as_its_own_quiet_task(self):
        self.rows[0] = workout(101, "18:00", "strength_training")
        self.bridge.cards["morning"] = self.morning_card()
        out, task = self.prepare("19:40")
        self.assertEqual((task["evidence"]["activity"]["id"], task["evidence"]["remaining_activities"]), (101, 1))
        self.assertEqual(task["evidence"]["morning_context"],
                         {"ver": 5, "state": "easy", "tone": "good", "headline": "EASY DAY", "sub": "Easy 30min",
                          "detail": "Keep it easy."})
        code, result = self.submit(task, {"detail": "Strong lift; stretch tonight."}, now=at("19:41"))
        self.assertEqual(code, 0, result)
        self.assertEqual((result["actions_taken"][0]["step"], result["actions_taken"][0]["result"]),
                         ("activity", "published"))
        self.assertEqual(result["actions_taken"][0]["activity_id"], "101")
        card = self.sent("day")
        support.assert_card_valid(self, "day", card, support.epoch(at("19:41")))
        self.assertEqual((card["detail"], card["state"]), ("Strong lift; stretch tonight.", "payoff"))
        # The next workout comes first; today's advice waits for the last one.
        self.assertEqual([t["kind"] for t in result["tasks"]], ["activity_card"])
        nxt = self.task(result, "activity_card")
        self.assertEqual(nxt["evidence"]["activity"]["id"], 102)
        code, result = self.submit(nxt, {"decision": "record_only"}, now=at("19:45"))
        self.assertEqual(code, 0, result)
        refresh = self.task(result, "morning_refresh")
        self.assertEqual([a["id"] for a in refresh["evidence"]["today_activities"]], [101, 102])
        self.assertEqual(refresh["evidence"]["current_card"]["detail"], "Keep it easy.")
        code, result = self.submit(refresh, {"detail": "Both done; rest tonight.", "sub": "Rest"}, now=at("19:46"))
        self.assertEqual((code, result["tasks"]), (0, []), result)
        # The first review is still on the face: today's advice goes to the long-press only.
        today = self.sent("morning")
        self.assertEqual((today["detail"], today["quiet"], today["replace"], today["headline"]),
                         ("Both done; rest tonight.", True, True, "EASY DAY"))
        self.assertFalse(result["actions_taken"][0]["on_face"])
        # After the last workout no wait was reported to Bridge: catching up says nothing.
        self.assertEqual(self.bridge.checkin_calls, [])

    def test_after_a_workout_without_a_review_todays_advice_goes_on_the_face(self):
        self.rows.pop(0)
        self.bridge.cards["morning"] = self.morning_card()
        _, task = self.prepare("19:40")
        code, result = self.submit(task, {"decision": "record_only"}, now=at("19:41"))
        self.assertEqual((code, result["actions_taken"][0]["result"]), (0, "recorded"), result)
        code, result = self.submit(self.task(result, "morning_refresh"), {"detail": "Run done; rest now.", "sub": "Rest"},
                                   now=at("19:42"))
        self.assertEqual(code, 0, result)
        today = self.sent("morning")
        self.assertNotIn("quiet", today)
        self.assertTrue(result["actions_taken"][0]["on_face"])

    def test_a_failed_read_for_todays_advice_keeps_the_review(self):
        self.rows.pop(0)
        self.bridge.cards["morning"] = self.morning_card()
        _, task = self.prepare("19:40")
        failure = errors.BriefError(errors.TRANSIENT, "synthetic failure")
        with mock.patch.object(orchestrator, "refresh", side_effect=failure):
            code, result = self.submit(task, {"detail": "Run done."}, now=at("19:41"))
        self.assertEqual((code, result["tasks"]), (0, []), result)
        self.assertEqual([(a["step"], a["result"]) for a in result["actions_taken"]],
                         [("activity", "published"), ("morning_refresh", "error")])

    def test_the_answer_rewrites_tonights_bedtime_card_keeping_its_window(self):
        self.rows.pop(0)
        night = {"for_date": DAY, "ver": 7, "state": "bedtime", "tone": "calm", "headline": "BED 23:30",
                 "sub": "Lights out", "detail": "Wind down.", "show_at": support.epoch(at("22:30")),
                 "expires_at": support.epoch(at("23:30"))}  # the in-bed time the run sizes again, so it stays
        self.bridge.cards["bedtime"] = night
        _, task = self.prepare("19:40")
        self.assertEqual(task["evidence"]["bedtime_context"],
                         {"ver": 7, "headline": "BED 23:30", "sub": "Lights out", "detail": "Wind down."})
        code, result = self.submit(task, {"detail": "Run done.", "bedtime": {"detail": "Hard run: in bed on time."}},
                                   now=at("19:41"))
        self.assertEqual(code, 0, result)
        self.assertEqual([(a["step"], a["result"]) for a in result["actions_taken"]],
                         [("activity", "published"), ("bedtime", "rewritten")])
        sent = self.sent("bedtime")
        self.assertEqual((sent["detail"], sent["headline"], sent["sub"], sent["show_at"], sent["expires_at"]),
                         ("Hard run: in bed on time.", "BED 23:30", "Lights out", night["show_at"],
                          night["expires_at"]))

    def test_a_retried_answer_finds_the_review_and_still_asks_for_todays_advice(self):
        self.rows.pop(0)
        self.bridge.cards["morning"] = self.morning_card()
        night = {"for_date": DAY, "ver": 7, "state": "bedtime", "tone": "calm", "headline": "BED 23:30",
                 "sub": "Lights out", "detail": "Wind down.", "show_at": support.epoch(at("22:30")),
                 "expires_at": support.epoch(at("23:30"))}  # the in-bed time the run sizes again, so it stays
        self.bridge.cards["bedtime"] = night
        _, task = self.prepare("19:40")
        # A bedtime line too long for the face is refused before anything is written.
        code, out = self.submit(task, {"detail": "Run done.", "bedtime": {"detail": "Sleep.", "sub": "x" * 40}},
                                now=at("19:41"))
        self.assertEqual((code, out.get("field")), (CONFIG, "sub"))
        self.assertEqual(self.bridge.put_calls, [])
        # The review lands, then Bridge fails on the bedtime card: the task stays open.
        original = self.bridge.put_card

        def fail_on_bedtime(slot, card):
            if slot == "bedtime":
                raise errors.BriefError(errors.TRANSIENT, "synthetic failure")
            return original(slot, card)
        self.bridge.put_card = fail_on_bedtime
        answer = {"detail": "Run done.", "bedtime": {"detail": "Sleep."}}
        code, out = self.submit(task, answer, now=at("19:42"))
        self.assertEqual(code, errors.exit_code(errors.TRANSIENT))
        self.bridge.put_card = original
        # The retry finds the review already sent; today's advice still follows, quietly.
        answer_once(self.bridge, {"duplicate": True, "disposition": None})
        code, out = self.submit(task, answer, now=at("19:43"))
        self.assertEqual(code, 0, out)
        self.assertEqual([a["result"] for a in out["actions_taken"]][:2], ["already_sent", "rewritten"])
        code, out = self.submit(self.task(out, "morning_refresh"), {"detail": "Run done; rest now.", "sub": "Rest"},
                                now=at("19:44"))
        self.assertEqual(code, 0, out)
        self.assertTrue(self.sent("morning")["quiet"])

    def test_a_wrong_rewrite_writes_nothing(self):
        self.rows.pop(0)
        _, task = self.prepare("19:40")
        # No bedtime card: there is nothing to rewrite.
        code, out = self.submit(task, {"detail": "Run done.", "bedtime": {"detail": "Sleep."}}, now=at("19:41"))
        self.assertEqual((code, out.get("field")), (CONFIG, "bedtime"))
        self.assertEqual(self.bridge.put_calls, [])
    def test_without_a_morning_card_the_last_workout_needs_no_refresh(self):
        self.rows.pop(0)
        _, task = self.prepare("19:40")
        code, result = self.submit(task, {"detail": "Easy run done."}, now=at("19:41"))
        self.assertEqual((code, result["status"], result["tasks"]), (0, "done", []))
    def test_record_only_decision_sends_no_card(self):
        self.rows.pop(0)
        _, task = self.prepare("19:40")
        code, result = self.submit(task, {"decision": "record_only"}, now=at("19:41"))
        self.assertEqual(code, 0, result)
        self.assertEqual(result["actions_taken"][0], {"step": "activity", "result": "recorded", "activity_id": "102"})
        payload = self.sent("day")
        self.assertEqual((payload["record_only"], payload["state"]), (True, "payoff"))
        self.assertNotIn("detail", payload)
        # record_only takes no words.
        self.rows.append(workout(104, "19:15"))
        _, task = self.prepare("19:50")
        code, out = self.submit(task, {"decision": "record_only", "detail": "Walk."}, now=at("19:51"))
        self.assertEqual((code, out.get("field")), (CONFIG, "detail"))
    def test_a_late_answer_still_publishes_until_midnight(self):
        self.rows.pop(0)
        _, task = self.prepare("19:40")
        # 3 h after the 19:30 end the review still goes on the watch.
        code, result = self.submit(task, {"detail": "Easy run done."}, now=at("22:31"))
        self.assertEqual((code, result["actions_taken"][0]["result"]), (0, "published"))
        self.assertEqual(self.sent("day")["expires_at"], support.epoch("2026-01-11T00:00"))
        # A night action shows for 30 minutes only: after them the answer is refused, not recorded.
        self.bridge = support.FakeBridge()
        _, task = self.prepare("19:40")
        code, out = self.submit(task, {"detail": "Cool down now.", "night_action": True}, now=at("20:01"))
        self.assertEqual((code, out.get("field")), (CONFIG, "night_action"))
        self.assertEqual(self.bridge.put_calls, [])
        # Another day: too late for any card.
        self.bridge = support.FakeBridge()
        _, task = self.prepare("19:40")
        code, out = self.submit(task, {"detail": "Easy run done."}, now="2026-01-11T07:00")
        self.assertEqual((code, out["status"]), (NOTHING_TO_DO, "expired"))
        self.assertEqual(self.bridge.put_calls, [])
    def test_only_explicit_night_action_gets_short_end_bound(self):
        self.rows.pop(0)
        _, task = self.prepare("19:40")
        self.submit(task, {"detail": "Cool down now."}, now=at("19:41"))
        normal = self.sent("day")
        self.assertNotIn("night_action", normal)
        self.assertEqual(normal["expires_at"], support.epoch("2026-01-11T00:00"))
        self.bridge = support.FakeBridge()
        _, task = self.prepare("19:40")
        self.submit(task, {"detail": "Cool down now.", "night_action": True}, now=at("19:41"))
        urgent = self.sent("day")
        self.assertTrue(urgent["night_action"])
        self.assertEqual(urgent["expires_at"] - urgent["activity_end_at"], 30 * 60)
    def test_late_workout_card_ends_at_midnight(self):
        self.rows[1] = workout(102, "22:30")
        _, task = self.prepare("23:10")
        self.submit(task, {"detail": "Sleep soon."}, now=at("23:11"))
        self.assertEqual(self.sent("day")["expires_at"], support.epoch("2026-01-11T00:00"))

    def test_bridge_dispositions_are_reported_without_a_version(self):
        for answer, code, result in (({"disposition": "recorded"}, 0, "recorded"),
                                     ({"disposition": "superseded"}, NOTHING_TO_DO, "superseded")):
            with self.subTest(disposition=answer["disposition"]):
                self.bridge = support.FakeBridge()
                self.rows[:] = [workout(102, "19:00", "running")]
                _, task = self.prepare("19:40")
                answer_once(self.bridge, answer)
                got, out = self.submit(task, {"detail": "Cool down now."}, now=at("19:41"))
                actions = out["actions_taken"] if got == 0 else out["run_result"]["actions_taken"]
                self.assertEqual((got, actions[0]["result"]), (code, result))
                self.assertNotIn("ver", actions[0])

    def test_invalid_answers_never_write_and_leave_the_task_open(self):
        self.rows.pop(0)
        _, task = self.prepare("19:40")
        for answer, field in (({}, "detail"), ({"detail": "x" * 121}, "detail"),
                              ({"detail": "invalid\nline"}, "detail"), ({"detail": "🥾"}, "detail"),
                              ({"detail": "Walk.", "sub": "extra"}, "sub"),
                              ({"detail": "Walk.", "plan": " "}, "plan"),
                              ({"detail": "Walk.", "plan": "a" * 73}, "plan"),
                              ({"detail": "Walk.", "plan": "Walk\nRun"}, "plan"),
                              ({"decision": "delivered"}, "decision")):
            with self.subTest(answer=answer):
                code, out = self.submit(task, answer, now=at("19:41"))
                self.assertEqual((code, out["error"]["kind"]), (CONFIG, errors.CONFIG))
                self.assertEqual(out.get("field"), field, out)
        for raw in ("not json", "[]", json.dumps({"detail": "Walk.", "extra": 1})):
            with self.subTest(raw=raw):
                self.assertEqual(self.submit(task, raw, now=at("19:41"))[0], CONFIG)
        self.assertEqual(self.bridge.put_calls, [])
        code, result = self.submit(task, {"detail": "Walk."}, now=at("19:42"))
        self.assertEqual((code, result["actions_taken"][0]["result"]), (0, "published"))

    def test_a_failed_publish_leaves_the_task_open_for_a_retry(self):
        _, task = self.prepare("19:40")
        failing = support.FakeBridge()
        failing.receipts, failing.cards = self.bridge.receipts, self.bridge.cards

        def down(slot, card):
            raise errors.BriefError(errors.TRANSIENT, "synthetic failure")
        failing.put_card = down
        code, out = self.submit(task, {"detail": "Walk."}, now=at("19:41"), bridge=failing)
        self.assertEqual((code, out["error"]["retryable"]), (errors.exit_code(errors.TRANSIENT), True))
        code, result = self.submit(task, {"detail": "Walk."}, now=at("19:42"))
        self.assertEqual((code, result["actions_taken"][0]["result"]), (0, "published"))

    def test_nothing_new_reports_the_wait_to_bridge_on_the_watch_only(self):
        self.garmin._acts = []
        code, out = self.activity("20:00")
        self.assertEqual((code, out["status"]), (NOT_READY, "awaiting_activity"))
        self.assertEqual([(c["slot"], c["result"]) for c in self.bridge.checkin_calls], [("day", "awaiting_activity")])
        code, out = self.activity("20:00", channel="chat")
        self.assertEqual((code, out["status"]), (NOT_READY, "awaiting_activity"))
        self.assertEqual(len(self.bridge.checkin_calls), 1)
        # Every synced workout handled: a later wake waits for one still on its way to Garmin.
        self.garmin._acts = [workout(101, "08:00")]
        _, task = self.prepare("20:05")
        self.assertEqual(self.submit(task, {"decision": "record_only"}, now=at("20:06"))[0], 0)
        code, out = self.activity("20:10")
        self.assertEqual((code, out["status"]), (NOT_READY, "awaiting_activity"))
        self.assertEqual(self.bridge.checkin_calls[-1]["result"], "awaiting_activity")

    def test_bedtime_context_checks_the_night_and_the_exact_expiry(self):
        self.garmin._acts = [workout(101, "00:00", minutes=10)]
        prior = (dt.date.fromisoformat(DAY) - dt.timedelta(days=1)).isoformat()
        target = {"ver": 7, "headline": "IN BED BY 00:45", "detail": "Lights out by 00:45."}
        night = dict(target, state="bedtime", for_date=prior, expires_at=support.epoch(at("00:45")))
        for clock, card, expected in (("00:20", night, target), ("00:45", night, None),
                                      ("00:20", dict(night, for_date=DAY), None),
                                      ("00:20", dict(night, state="easy"), None), ("00:20", None, None)):
            with self.subTest(clock=clock, card=card):
                self.bridge = support.FakeBridge(cards={"bedtime": card})
                _, task = self.prepare(clock)
                self.assertEqual(task["evidence"]["bedtime_context"], expected)
                self.assertEqual((self.bridge.put_calls, self.bridge.checkin_calls), ([], []))

    def test_a_bridge_on_an_older_or_malformed_contract_version_is_refused_before_writing(self):
        status = self.bridge.status()
        # With the minimum at 1, a check that coerced or accepted bool would let True, "9" or 9.0 through.
        with mock.patch.object(limits, "CONTRACT_VERSION", 1):
            for version in (0, None, True, "9", 9.0):
                with self.subTest(version=version):
                    self.bridge.status = lambda: dict(status, contract_version=version)
                    code, out = self.activity("20:00")
                    self.assertEqual((code, out["error"]["kind"]), (CONFIG, errors.CONFIG))
                    self.assertEqual(self.bridge.put_calls, [])

    def test_a_bridge_on_a_newer_contract_version_still_gets_cards(self):
        status = dict(self.bridge.status(), contract_version=limits.CONTRACT_VERSION + 1)
        self.bridge.status = lambda: status
        _, task = self.prepare("20:00")
        self.assertEqual(task["kind"], "activity_card")
        code, result = self.submit(task, {"decision": "record_only"}, now=at("20:01"))
        self.assertEqual(code, 0, result)
        self.assertEqual([slot for slot, _ in self.bridge.put_calls], ["day"])

    def test_withdraw_clears_todays_workout_card(self):
        code, out = self.call("activity", "--withdraw", "--tz", TZ, "--now", at("21:00"))
        self.assertEqual((code, out["actions_taken"]), (0, [{"step": "activity", "result": "withdrawn", "for_date": DAY}]))
        self.assertEqual(self.bridge.clear_calls, [("day", DAY)])

    def next_session_task(self):
        """A review of the 08:00 strength session with the 19:00 run in the plan."""
        plan = {"version": 1, "sessions": [
            {"date": DAY, "sport": "strength", "intensity": "moderate", "title": "Lift", "watch_plan": "Lift"},
            {"date": DAY, "sport": "run", "intensity": "easy", "title": "Easy run", "watch_plan": "Easy run",
             "start_time": "19:00"}]}
        plan_path = self.root / "plan.json"
        plan_path.write_text(json.dumps(plan), encoding="utf-8")
        self.bridge = support.FakeBridge(cards={"morning": self.morning_card()})
        return self.prepare("09:00", "--plan", str(plan_path))[1]

    def test_activity_plan_limit_counts_the_label_and_time(self):
        # "Next: 19:00 " adds 12 characters, so 68 plain characters fill the 80-character English page.
        task = self.next_session_task()
        code, out = self.submit(task, {"detail": "Nice work.", "plan": "a" * 69}, now=at("09:01"))
        self.assertEqual((code, out.get("field")), (CONFIG, "plan"))
        self.assertIn("81 characters", out["error"]["message"])
        code, result = self.submit(task, {"detail": "Nice work.", "plan": "a" * 68}, now=at("09:01"))
        self.assertEqual(code, 0, result)
        self.assertEqual(self.sent("day")["plan"], "Next: 19:00 " + "a" * 68)


if __name__ == "__main__":
    unittest.main()
