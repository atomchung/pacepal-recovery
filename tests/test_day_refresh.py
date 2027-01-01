"""Day-advice refresh: today_load facts, the quiet `morning --refresh` task, the step_goal wake and the
follow-ups after a workout card. Synthetic Garmin data and an in-memory Bridge; no network."""
import datetime as dt
import io
import json
import unittest
import urllib.error
from unittest.mock import patch

import support
from support import TZ, DAY

import bridge_client  # noqa: E402  (support puts scripts/ on the path)
import cards  # noqa: E402
import coach  # noqa: E402
import errors  # noqa: E402
import evidence  # noqa: E402
import services  # noqa: E402

EXPIRES = int(dt.datetime.fromisoformat(DAY + "T23:59+08:00").timestamp())
LOAD_ROW = {"bodyBattery": {"latestValue": 60, "chargedValue": 40}, "totalSteps": 10234, "dailyStepGoal": 8000,
            "moderateIntensityMinutes": 20, "vigorousIntensityMinutes": 15, "averageStressLevel": 31,
            "maxStressLevel": 88}
EXPECTED_LOAD = {"steps": 10234, "step_goal": 8000, "intensity_minutes": 50, "stress_avg": 31, "stress_max": 88}
NULL_LOAD = dict.fromkeys(EXPECTED_LOAD)
CONFIG = errors.exit_code(errors.CONFIG)
NOTHING = errors.exit_code(errors.NOTHING_TO_DO)
ZH_DETAIL = ("昨晚睡眠六小時，比平常少一小時，心率變異在正常範圍。今天保持輕鬆，下午可以散步三十分鐘，"
             "晚上早點上床，明天再看恢復情況決定是否加量。" * 2)[:120]
ZH_PLAN = ("今日另排：" + "輕鬆跑三十分鐘配速六分半，結束後伸展十分鐘並補充水分與蛋白質" * 3)[:72]
WATCH_JOB = (*support.JOB, "--channel", "watch", "--trigger", "webhook", "--tz", TZ,
             "--services", "morning", "bedtime", "activity")


class LoadGarmin(support.FakeGarmin):
    """Garmin with today's steps, intensity minutes and stress in its dailysummaries row."""

    def __init__(self, row=LOAD_ROW, **kwargs):
        super().__init__(**kwargs)
        self.row = row
        self.summary_days = []

    def summary(self, day):
        self.summary_days.append(day)
        return self._count({"data": [self.row]})


class RefreshBridge(support.FakeBridge):
    """FakeBridge that answers a quiet replace the way the contract describes."""

    def __init__(self, *, reject=None, **kwargs):
        super().__init__(**kwargs)
        self.reject = reject  # a field Bridge names in a 422 answer

    def put_card(self, slot, card):
        if self.reject:
            raise errors.BriefError(errors.CONFIG, f"Wrist Bridge refused the card [field={self.reject}]",
                                    http_status=422, field=self.reject)
        return super().put_card(slot, card)


def morning_card(**fields):
    return {"slot": "morning", "ver": 5, "for_date": DAY, "state": "push", "tone": "good",
            "headline": "恢復 72/100", "sub": "輕鬆跑 30-45分鐘", "detail": "睡眠充足，今天可以輕鬆跑四十分鐘。",
            "show_at": EXPIRES - 50000, "expires_at": EXPIRES, **fields}


def run_workout(aid, clock):
    return {"activityId": aid, "startTimeLocal": f"{DAY} {clock}:00", "duration": 2400, "elapsedDuration": 2400,
            "activityType": {"typeKey": "running"}}


def zh_card(**fields):
    return {"for_date": DAY, "state": "easy", "tone": "neutral", "headline": "恢復 100/100",
            "sub": "輕鬆跑 30-45分鐘", "detail": ZH_DETAIL, "show_at": 1796083200, "expires_at": 1796086800, **fields}


class DayRefreshTest(support.CliCase):
    def setUp(self):
        super().setUp()
        self.garmin = LoadGarmin()

    def refresh(self, clock, *extra, garmin=None, bridge=None):
        return self.call("morning", "--refresh", *extra, "--tz", TZ, "--now", f"{DAY}T{clock}",
                         garmin=garmin, bridge=bridge)

    def refresh_task(self, bridge, clock="12:00", garmin=None):
        code, out = self.refresh(clock, bridge=bridge, garmin=garmin)
        self.assertEqual(code, 0, out)
        return self.task(out, "morning_refresh")

    def submit_refresh(self, answer, *, bridge, clock="12:00", lang=None):
        extra = ("--lang", lang) if lang else ()
        code, out = self.call("morning", "--refresh", *extra, "--tz", TZ, "--now", f"{DAY}T{clock}", bridge=bridge)
        self.assertEqual(code, 0, out)
        return self.submit(self.task(out, "morning_refresh"), answer, now=f"{DAY}T{clock}", bridge=bridge)

    # --- today_load ---

    def test_today_load_counts_vigorous_minutes_twice_and_nulls_missing_fields(self):
        self.assertEqual(evidence.today_load(LOAD_ROW), EXPECTED_LOAD)
        self.assertEqual(evidence.today_load({}), NULL_LOAD)
        self.assertEqual(evidence.today_load({"vigorousIntensityMinutes": 10})["intensity_minutes"], 20)
        self.assertEqual(evidence.today_load({"totalSteps": "many"})["steps"], None)

    def test_morning_facts_read_today_load_from_the_same_dailysummaries_call(self):
        garmin = LoadGarmin()
        facts = self.ok("morning", "--preview", "--tz", TZ, "--now", f"{DAY}T09:00", garmin=garmin)
        self.assertEqual(facts["today_load"], EXPECTED_LOAD)
        self.assertEqual(facts["body_battery"]["now"], 60)
        # Today is read once; the recovery score reads the three days before for their stress.
        self.assertEqual(garmin.summary_days.count(DAY), 1)
        facts = self.ok("morning", "--preview", "--tz", TZ, "--now", f"{DAY}T09:00",
                        garmin=LoadGarmin(row={"bodyBattery": {}}))
        self.assertEqual(facts["today_load"], NULL_LOAD)
        # The morning card task carries the same reading.
        task = self.task(self.ok("morning", "--channel", "watch", "--tz", TZ, "--now", f"{DAY}T09:00",
                                 garmin=LoadGarmin()))
        self.assertEqual(task["evidence"]["today_load"], EXPECTED_LOAD)

    def test_activity_review_facts_carry_today_load(self):
        garmin = LoadGarmin(acts=[run_workout(101, "07:00")])
        bridge = support.FakeBridge(cards={"morning": morning_card()})
        preview = self.ok("activity", "--preview", "--tz", TZ, "--now", f"{DAY}T09:00", garmin=garmin)
        self.assertEqual(preview["today_load"], EXPECTED_LOAD)
        for channel in ("watch", "chat"):
            with self.subTest(channel=channel):
                out = self.ok("activity", "--channel", channel, "--tz", TZ, "--now", f"{DAY}T08:00",
                              garmin=garmin, bridge=bridge)
                self.assertEqual(self.task(out)["evidence"]["today_load"], EXPECTED_LOAD)

    # --- morning --refresh: the task ---

    def test_refresh_reads_the_current_card_finished_workouts_and_load_without_writing(self):
        garmin = LoadGarmin(acts=[run_workout(101, "07:00"), run_workout(102, "18:00")])
        bridge = support.FakeBridge(cards={"morning": morning_card(recovery_data={"score": 72})})
        code, out = self.refresh("12:00", garmin=garmin, bridge=bridge)
        self.assertEqual((code, out["status"], out["command"]), (0, "needs_agent", "morning --refresh"))
        task = self.task(out, "morning_refresh")
        facts = task["evidence"]
        self.assertEqual((facts["kind"], facts["date"], task["for_date"]), ("morning_refresh", DAY, DAY))
        self.assertEqual(facts["current_card"]["detail"], morning_card()["detail"])
        self.assertEqual(facts["current_card"]["ver"], 5)
        # The morning's score caps the refresh, so the agent sees it.
        self.assertEqual(facts["current_card"]["recovery_score"], 72)
        self.assertEqual([a["id"] for a in facts["today_activities"]], [101])  # 18:00 has not happened yet
        self.assertEqual(facts["today_load"], EXPECTED_LOAD)
        self.assertEqual(facts["planned_sessions"], [])
        self.assertEqual(task["guide"], "references/cards.md")
        self.assertEqual(task["submit"]["command"], f"python3 scripts/brief.py submit --task {task['task_id']}")
        self.assertEqual(set(task["input"]["decisions"]), {"publish", "skip"})
        self.assertEqual((bridge.put_calls, bridge.checkin_calls), ([], []))

    def test_refresh_from_the_chat_without_todays_card_prepares_the_first_card(self):
        # A symptom said before the morning run reaches the watch now, without the wait for sleep.
        for cards_ in ({}, {"morning": morning_card(for_date="2026-01-09")}):
            with self.subTest(cards=cards_):
                bridge = support.FakeBridge(cards=dict(cards_))
                code, out = self.refresh("06:30", garmin=support.FakeGarmin(nights=support.NIGHTS_BEFORE_SYNC),
                                         bridge=bridge)
                self.assertEqual(code, 0, out)
                task = self.task(out, "morning_card")
                self.assertEqual(task["guide"], "references/cards.md")
                self.assertNotIn("overnight_upload_pending", task["evidence"])
                self.assertEqual(bridge.put_calls, [])

    def test_the_morning_run_keeps_the_first_card_made_from_the_chat(self):
        bridge = support.FakeBridge()
        code, out = self.refresh("06:30", garmin=support.FakeGarmin(nights=support.NIGHTS_BEFORE_SYNC), bridge=bridge)
        answer = {"headline": "今天不練", "sub": "今天休息", "state": "rest", "detail": "胸悶先就醫，今天不訓練。"}
        code, out = self.submit(self.task(out, "morning_card"), answer, now=f"{DAY}T06:31", bridge=bridge)
        self.assertEqual((code, out["actions_taken"][0]["result"]), (0, "published"))
        self.assertEqual(bridge.cards["morning"]["headline"], "今天不練")
        code, out = self.call("morning", "--channel", "watch", "--tz", TZ, "--now", f"{DAY}T08:00",
                              garmin=support.FakeGarmin(), bridge=bridge)
        self.assertEqual((code, out["status"]), (NOTHING, "already_published"))
        self.assertEqual(bridge.cards["morning"]["headline"], "今天不練")

    def test_refresh_rejects_conflicting_flags(self):
        for extra in (("--channel", "watch"), ("--force",), ("--preview",), ("--withdraw",)):
            with self.subTest(extra=extra):
                code, out = self.refresh("12:00", *extra, bridge=support.FakeBridge(cards={"morning": morning_card()}))
                self.assertEqual((code, out["error"]["kind"]), (CONFIG, "config"))

    # --- submitting a refresh ---

    def test_a_refresh_from_the_chat_goes_on_the_face_and_keeps_the_mornings_pose(self):
        bridge = RefreshBridge(cards={"morning": morning_card()})
        code, out = self.submit_refresh({"detail": "已跑完四十分鐘，今天剩下伸展與早睡。", "sub": "晚上伸展早睡"},
                                        bridge=bridge)
        self.assertEqual(code, 0, out)
        slot, payload = bridge.put_calls[0]
        self.assertEqual(slot, "morning")
        # The chat changed the day and no other card carries it: an ordinary replace the face shows.
        self.assertEqual((payload["replace"], payload["expected_slot_ver"]), (True, 0))
        self.assertNotIn("quiet", payload)
        self.assertEqual((payload["state"], payload["tone"], payload["headline"]), ("push", "good", "恢復 72/100"))
        self.assertEqual(payload["detail"], "已跑完四十分鐘，今天剩下伸展與早睡。")
        self.assertNotIn("decay", payload)
        action = out["actions_taken"][0]
        self.assertEqual((action["step"], action["result"], action["state"]), ("morning_refresh", "published", "push"))
        self.assertGreater(action["ver"], 1)
        self.assertEqual((out["status"], out["tasks"]), ("done", []))
        support.assert_card_valid(self, "morning", {k: v for k, v in payload.items()
                                                    if k not in ("replace", "expected_slot_ver")})

    def test_refresh_rules_leave_card_placement_to_pacepal(self):
        task = self.refresh_task(RefreshBridge(cards={"morning": morning_card()}))
        rules = " ".join(task["input"]["decisions"]["publish"]["rules"])
        self.assertNotIn("on_face", task["evidence"])
        self.assertNotIn("on_face", rules)
        self.assertIn("The card replaces today's advice; PacePal decides where it shows.", rules)

    def test_skip_leaves_the_card_as_it_is(self):
        bridge = RefreshBridge(cards={"morning": morning_card()})
        code, out = self.submit_refresh({"decision": "skip"}, bridge=bridge)
        self.assertEqual((code, out["actions_taken"][0]["result"], bridge.put_calls), (0, "unchanged", []))
        code, out = self.submit_refresh({"decision": "skip", "detail": "x"}, bridge=bridge)
        self.assertEqual((code, out["field"]), (CONFIG, "detail"))

    def test_refresh_replaces_a_headline_that_only_names_the_day(self):
        bridge = RefreshBridge(cards={"morning": morning_card(state="easy", tone="easy", headline="今日")})
        code, out = self.submit_refresh({"detail": "肌力課練完了，今晚 23:00 前睡。", "sub": "23:00 前睡"},
                                        bridge=bridge, clock="18:00", lang="zht")
        self.assertEqual(code, 0, out)
        _, payload = bridge.put_calls[0]
        self.assertEqual(payload["headline"], "今天輕鬆練")
        self.assertLessEqual(len(payload["sub"]), coach.FACE_SUB_CHINESE)

    def test_a_pose_change_needs_its_headline(self):
        answer = {"detail": "Legs are heavy; walk 20 min instead.", "state": "rest",
                  "suggest": {"activity": "Walk", "minutes": "20"}}
        bridge = RefreshBridge(cards={"morning": morning_card()})
        code, out = self.submit_refresh(answer, bridge=bridge, clock="15:00", lang="en")
        self.assertEqual((code, out["field"]), (CONFIG, "headline"))
        self.assertIn("the pose changes", out["error"]["message"])
        self.assertEqual(bridge.put_calls, [])
        code, out = self.submit_refresh(dict(answer, headline="Walk instead"), bridge=bridge, clock="15:00", lang="en")
        self.assertEqual(code, 0, out)
        payload = bridge.put_calls[0][1]
        self.assertEqual((payload["state"], payload["tone"], payload["headline"], payload["sub"]),
                         ("rest", "alert", "WALK INSTEAD", "Walk 20min"))
        # The morning's score caps the pose: a refresh cannot go above it.
        scored = morning_card(state="easy", tone="easy", recovery_data={"score": 50})
        bridge = RefreshBridge(cards={"morning": scored})
        code, out = self.submit_refresh({"detail": "Feeling great; run the tempo.", "state": "push",
                                         "headline": "Tempo after all", "sub": "Tempo 40min"}, bridge=bridge,
                                        clock="15:00", lang="en")
        self.assertEqual((code, out["field"], bridge.put_calls), (CONFIG, "state", []))
        code, out = self.submit_refresh({"detail": "Rest the rest of today.", "state": "rest",
                                         "headline": "Easy now", "sub": "Stretch only"}, bridge=bridge,
                                        clock="15:00", lang="en")
        payload = bridge.put_calls[0][1]
        self.assertEqual((code, payload["state"], payload["headline"], payload["sub"]),
                         (0, "rest", "EASY NOW", "Stretch only"))
        code, out = self.submit_refresh({"detail": "x" * 81, "sub": "Walk 20min"},
                                        bridge=RefreshBridge(cards={"morning": morning_card()}), clock="15:00")
        self.assertEqual((code, out["field"]), (CONFIG, "detail"))

    def test_refresh_keeps_the_mornings_numbers_and_score(self):
        numbers = {"score": 72, "hrv_ms": 61, "rhr_bpm": 52, "sleep_min": 455}
        bridge = RefreshBridge(cards={"morning": morning_card(recovery_data=numbers)})
        self.submit_refresh({"detail": "Run done; stretch tonight.", "sub": "Stretch tonight"}, bridge=bridge)
        self.assertEqual(bridge.put_calls[0][1]["recovery_data"], numbers)
        # One score a day: an agent's recovery_score on a refresh is ignored.
        bridge = RefreshBridge(cards={"morning": morning_card(recovery_data=numbers)})
        code, out = self.submit_refresh({"detail": "Legs heavy; rest.", "recovery_score": 30, "sub": "Rest today"},
                                        bridge=bridge)
        self.assertEqual(code, 0, out)
        self.assertEqual(bridge.put_calls[0][1]["recovery_data"], numbers)
        self.assertEqual((bridge.put_calls[0][1]["state"], bridge.put_calls[0][1]["headline"]),
                         ("push", "恢復 72/100"))
        bridge = RefreshBridge(cards={"morning": morning_card()})
        self.submit_refresh({"detail": "Run done; stretch tonight.", "sub": "Stretch tonight"}, bridge=bridge)
        self.assertNotIn("recovery_data", bridge.put_calls[0][1])

    def test_refresh_sizes_the_card_with_the_recall_decay(self):
        card = zh_card(plan="今日另排：輕鬆跑三十分鐘")
        self.assertEqual(cards.sync_response_bytes("morning", card, quiet=True),
                         cards.sync_response_bytes("morning", card) + len("recall") - len("seen"))
        # The contract's limit fits the widest plan: shortening shows only under a smaller one.
        limit = 829
        real = cards.limits.get
        self.enterContext(patch.object(cards.limits, "get", lambda *keys, **kw: limit
                                       if keys == ("max_sync_response_bytes",) else real(*keys, **kw)))
        quiet_card, loud_card = dict(card, plan=ZH_PLAN), dict(card, plan=ZH_PLAN)
        cards.fit_plan_to_watch("morning", quiet_card, quiet=True)
        cards.fit_plan_to_watch("morning", loud_card)
        self.assertLess(len(quiet_card["plan"]), len(loud_card["plan"]))
        self.assertLessEqual(cards.sync_response_bytes("morning", quiet_card, quiet=True), limit)

    def test_refresh_without_a_card_on_bridge_ends_quietly(self):
        answer = {"detail": "Walk.", "sub": "Walk 20min"}
        # Bridge refuses a quiet card when today has no morning card to replace.
        bridge = RefreshBridge(reject="quiet", cards={"morning": morning_card()})
        code, out = self.submit_refresh(answer, bridge=bridge)
        self.assertEqual((code, out["status"]), (NOTHING, "no_morning_card"))
        self.assertEqual(out["run_result"]["actions_taken"][0]["result"], "no_morning_card")
        # Any other refused field is a config error naming it.
        bridge = RefreshBridge(reject="detail", cards={"morning": morning_card()})
        code, out = self.submit_refresh(answer, bridge=bridge)
        self.assertEqual((code, out["error"]["kind"]), (CONFIG, "config"))

    def test_a_task_from_yesterday_is_expired(self):
        bridge = RefreshBridge(cards={"morning": morning_card()})
        task = self.refresh_task(bridge)
        code, out = self.submit(task, {"detail": "Walk.", "sub": "Walk 20min"}, now="2026-01-11T08:00", bridge=bridge)
        self.assertEqual((code, out["status"], bridge.put_calls), (NOTHING, "expired", []))

    def test_bridge_client_names_the_rejected_field(self):
        body = json.dumps({"error": "validation_error", "message": "publish the morning card first",
                           "field": "quiet"}).encode()

        def opener(request, timeout):
            raise urllib.error.HTTPError(request.full_url, 422, "x", {}, io.BytesIO(body))

        client = bridge_client.BridgeClient("https://bridge.invalid", "t", opener=opener, sleep=lambda s: None)
        with self.assertRaises(errors.BriefError) as err:
            client.put_card("morning", dict(morning_card(), quiet=True, replace=True))
        self.assertEqual((err.exception.code, err.exception.field, err.exception.http_status), (CONFIG, "quiet", 422))

    # --- step_goal wake and the follow-ups after a workout card ---

    def run_webhook(self, *args, event=None, bridge, garmin=None):
        argv = args or WATCH_JOB
        return self.call("run", "webhook", *argv, "--now", f"{DAY}T16:00:00+08:00",
                         stdin=event or {"reason": "step_goal", "at": 1}, garmin=garmin, bridge=bridge)

    def test_step_goal_wake_returns_a_refresh_task(self):
        bridge = support.FakeBridge(cards={"morning": morning_card()})
        code, res = self.run_webhook(bridge=bridge, garmin=LoadGarmin(acts=[run_workout(101, "07:00")]))
        self.assertEqual((code, res["status"], res["reason"]), (0, "needs_agent", "step_goal"))
        task = self.task(res, "morning_refresh")
        self.assertTrue(task["submit"]["command"].startswith("python3 scripts/brief.py submit --task morning_refresh-"))
        self.assertEqual(task["evidence"]["today_load"], EXPECTED_LOAD)
        self.assertEqual(bridge.put_calls, [])
        # The stored task carries the job's options: submit needs no flags.
        code, out = self.submit(task, {"detail": "Steps done; easy evening.", "sub": "Easy evening"},
                                now=f"{DAY}T16:01", bridge=bridge)
        self.assertEqual((code, out["actions_taken"][0]["result"]), (0, "published"))

    def test_step_goal_wake_ends_quietly_without_a_card_or_morning_service(self):
        code, res = self.run_webhook(bridge=support.FakeBridge())
        self.assertEqual((code, res["status"], res["actions_taken"][0]["result"]), (0, "done", "no_morning_card"))
        code, res = self.run_webhook(*support.JOB, "--channel", "watch", "--trigger", "webhook", "--tz", TZ,
                                     "--services", "bedtime", "activity",
                                     bridge=support.FakeBridge(cards={"morning": morning_card()}))
        self.assertEqual((res["status"], res["actions_taken"]), ("done", [{"step": "morning", "result": "disabled"}]))
        code, res = self.run_webhook(*support.JOB, "--channel", "chat", "--trigger", "webhook", "--tz", TZ,
                                     "--services", "morning", "activity", bridge=support.FakeBridge())
        self.assertEqual((code, res["status"], res["actions_taken"][0]["result"]), (0, "done", "ignored"))

    def test_webhook_event_must_be_a_json_object_with_a_reason(self):
        for event in ("", "not json", "[]", json.dumps({"at": 1})):
            with self.subTest(event=event):
                code, out = self.call("run", "webhook", *WATCH_JOB, "--now", f"{DAY}T16:00", stdin=event or " ")
                self.assertEqual((code, out["error"]["kind"]), (CONFIG, "config"))
        code, out = self.call("run", "webhook", *WATCH_JOB, "--now", f"{DAY}T16:00", stdin={"reason": "ping"})
        self.assertEqual((code, out["pong"], out["actions_taken"]), (0, True, [{"step": "webhook", "result": "pong"}]))
        code, out = self.call("run", "webhook", *WATCH_JOB, "--now", f"{DAY}T16:00", stdin={"reason": "new_kind"})
        self.assertEqual((code, out["actions_taken"][0]["result"]), (0, "ignored"))

    def test_webhook_job_lists_step_goal_with_the_morning_service(self):
        jobs = services.build_trigger_plan("watch", ["morning", "activity"], "webhook", wake="07:00",
                                           evening_at="21:00", timezone=TZ)
        webhook = next(j for j in jobs if j["id"] == "pacepal-webhook")
        self.assertEqual(webhook["events"], ["morning_awaiting_sleep", "step_goal", "activity_completed", "ping"])
        self.assertTrue(webhook["command"].startswith(
            "python3 scripts/brief.py update && python3 scripts/brief.py run webhook "
            f"--jobs-version {services.JOBS_VERSION} --channel watch"))
        self.assertNotIn("--payload", webhook["command"])
        # The whole text of each job is printed: the checkout, the command, the event and the result.
        for job in jobs:
            save, body = (("save the webhook request body to a temporary file BODY, ", " < BODY")
                          if job is webhook else ("", ""))
            self.assertEqual(job["job_text"], f"In {services.REPO}, {save}run `{job['command']}{body}`, then handle "
                                              "its result as SKILL.md there says.")
        jobs = services.build_trigger_plan("watch", ["activity"], "webhook", wake="07:00",
                                           evening_at="21:00", timezone=TZ)
        self.assertNotIn("step_goal", next(j for j in jobs if j["id"] == "pacepal-webhook")["events"])

    def activity_task(self, bridge, garmin, clock="08:00"):
        out = self.ok("activity", "--channel", "watch", "--tz", TZ, "--now", f"{DAY}T{clock}",
                      garmin=garmin, bridge=bridge)
        return self.task(out, "activity_card")

    def test_a_refresh_task_follows_a_workout_and_may_change_nothing(self):
        for answer in ({"detail": "Nice easy run."}, {"decision": "record_only"}):
            with self.subTest(answer=answer):
                garmin = LoadGarmin(acts=[run_workout(101, "07:00")])
                bridge = support.FakeBridge(cards={"morning": morning_card()})
                task = self.activity_task(bridge, garmin)
                code, out = self.submit(task, answer, now=f"{DAY}T08:00", garmin=garmin, bridge=bridge)
                self.assertEqual((code, out["status"]), (0, "needs_agent"))
                code, out = self.submit(self.task(out, "morning_refresh"), {"decision": "skip"}, now=f"{DAY}T08:01",
                                        garmin=garmin, bridge=bridge)
                self.assertEqual((code, out["tasks"], out["status"]), (0, [], "done"))
                self.assertEqual([s for s, _ in bridge.put_calls], ["day"])

    def test_no_refresh_follows_a_review_when_the_morning_service_is_off(self):
        # Like the step_goal wake: a stopped morning service's card is left alone.
        garmin = LoadGarmin(acts=[run_workout(101, "15:00")])
        bridge = support.FakeBridge(cards={"morning": morning_card()})
        code, res = self.run_webhook(*support.JOB, "--channel", "watch", "--trigger", "webhook", "--tz", TZ,
                                     "--services", "bedtime", "activity",
                                     event={"reason": "activity_completed"}, bridge=bridge, garmin=garmin)
        task = self.task(res, "activity_card")
        code, out = self.submit(task, {"detail": "Nice easy run."}, now=f"{DAY}T16:01", garmin=garmin, bridge=bridge)
        self.assertEqual((code, out["actions_taken"][0]["result"], out["tasks"]), (0, "published", []))
        self.assertNotIn("morning_refresh", [a["step"] for a in out["actions_taken"]])

    def test_the_next_fresh_workout_follows_the_review(self):
        garmin = LoadGarmin(acts=[run_workout(101, "07:00"), run_workout(102, "08:00")])
        bridge = support.FakeBridge(cards={"morning": morning_card()})
        task = self.activity_task(bridge, garmin, clock="09:00")
        self.assertEqual((task["evidence"]["activity"]["id"], task["evidence"]["remaining_activities"]), (101, 1))
        code, out = self.submit(task, {"detail": "Nice easy run."}, now=f"{DAY}T09:00", garmin=garmin, bridge=bridge)
        nxt = self.task(out, "activity_card")
        self.assertEqual((code, nxt["evidence"]["activity"]["id"]), (0, 102))
        code, out = self.submit(nxt, {"detail": "Second run done."}, now=f"{DAY}T09:01", garmin=garmin, bridge=bridge)
        self.assertEqual((code, [t["kind"] for t in out["tasks"]]), (0, ["morning_refresh"]))
        self.assertEqual([s for s, _ in bridge.put_calls], ["day", "day"])

    def test_contract_lists_the_recall_decay_and_step_goal_event(self):
        limits = support.load_limits()
        self.assertEqual(limits["decays"], ["seen", "window", "recall"])
        self.assertIn("step_goal", limits["sync_events"])
        self.assertIn("step_goal", limits["webhook_reasons"])


if __name__ == "__main__":
    unittest.main()
