"""First-week discovery through synthetic setup, scheduled jobs and their receipts."""
import json

import support
from support import DAY, FakeBridge, FakeGarmin, TZ, workout
from test_daily_chat import DailyChatCase
from test_run_entrypoint import garmin, job_argv
import onboarding
import orchestrator as orch
import state


class FirstWeek(DailyChatCase):
    def setup_service(self, channel="watch", *args):
        return self.ok("setup", "--channel", channel, "--tz", TZ, "--trigger",
                       "webhook" if channel == "watch" else "cron", "--wake", "07:00",
                       "--now", "2026-01-07T12:00", *args)["required_triggers"]

    def marks(self):
        return onboarding.load_marks(state.state_dir())

    def watch_morning(self, day, answer=None, services=("morning", "journal")):
        bridge, source = FakeBridge(), FakeGarmin(nights=support.NIGHTS + [support.night("2026-01-11", 420)])
        task = self.task(self.run_morning(day, source, services, bridge=bridge), "morning_card")
        result = self.ok("submit", "--task", task["task_id"], "--now", f"{day}T08:01",
                         stdin=answer or {"detail": "Easy run today.", "sub": "Easy 30min"},
                         garmin=source, bridge=bridge)
        self.assertNotIn("chat_intro", json.dumps(bridge.put_calls))
        return result

    def test_three_briefs_without_replies_then_stop(self):
        self.setup_service()
        for d, expected in [(8, None), (9, "goal"), (10, "plan"), (11, None)]:
            day = f"2026-01-{d:02d}"
            result = self.watch_morning(day)
            task = self.task(result, "journal_chat")
            self.assertEqual(task["evidence"].get("chat_intro"), expected)
            self.assertIn("journal_ask", task["evidence"])
            self.assertNotIn("free days", result["chat_mirror"])
            self.ok("submit", "--task", task["task_id"], "--now", day+"T08:02", stdin={})
            if d == 9:
                self.setup_service()
        self.assertEqual(self.marks()["brief_dates"], ["2026-01-08", "2026-01-09", DAY])

    def test_skip_does_not_count_and_no_journal_uses_only_the_mirror(self):
        self.setup_service()
        self.watch_morning("2026-01-08", {"decision": "skip"})
        self.assertNotIn("brief_dates", self.marks())
        self.watch_morning("2026-01-09")
        out = self.watch_morning(DAY, services=("morning",))
        self.assertIn("achieve", out["chat_mirror"])
        self.assertFalse(out["tasks"])

    def test_known_goal_suppressed_and_never_repeated(self):
        self.setup_service()
        self.watch_morning("2026-01-08")
        result = self.watch_morning("2026-01-09", {"detail": "Rest today.", "sub": "Rest", "skip_intro": True})
        self.assertNotIn("chat_intro", self.task(result, "journal_chat")["evidence"])
        self.assertEqual(state.discovery_step(DAY), "plan")

    def test_chat_only_no_journal_and_skip(self):
        self.setup_service("chat")
        for d, decision, intro in [(7, "skip", None), (8, "delivered", None), (9, "delivered", "goal"),
                                   (10, "delivered", "plan")]:
            day = f"2026-01-{d:02d}"
            task = self.task(self.run_morning(day, channel="chat", services=("morning",)), "morning_chat")
            self.assertEqual(task["evidence"].get("chat_intro"), intro)
            self.assertNotIn("journal_ask", task["evidence"])
            self.ok("submit", "--task", task["task_id"], "--now", day+"T08:01", stdin={"decision": decision})

    def test_one_review_in_mirror_only(self):
        jobs = self.setup_service()
        self.garmin = garmin(acts=[workout(99003, "17:00"), workout(99004, "18:00")])
        job = next(j for j in jobs if j["id"] == "pacepal-webhook")
        res = self.ok(*job_argv(job, DAY+"T19:00"), stdin={"reason": "activity_completed"})
        for expected in ("workout", None):
            task = self.task(res, "activity_card")
            self.assertEqual(task["evidence"].get("chat_intro"), expected)
            code, res = self.submit(task, {"detail": "Good run."}, now=DAY+"T19:01")
            self.assertEqual(code, 0, res)
            self.assertEqual("session feel" in res["chat_mirror"], bool(expected))
            self.assertNotIn("session feel", json.dumps(self.bridge.put_calls))

    def test_record_only_consumes_first_workout(self):
        jobs = self.setup_service()
        self.garmin = garmin(acts=[workout(99003, "17:00"), workout(99004, "18:00")])
        job = next(j for j in jobs if j["id"] == "pacepal-webhook")
        result = self.ok(*job_argv(job, DAY+"T19:00"), stdin={"reason": "activity_completed"})
        code, result = self.submit(self.task(result, "activity_card"), {"decision": "record_only"}, now=DAY+"T19:01")
        self.assertEqual(code, 0, result)
        self.assertNotIn("chat_mirror", result)
        self.assertNotIn("chat_intro", self.task(result, "activity_card")["evidence"])

    def test_existing_installs_manual_refresh_same_day_and_known_context(self):
        self.assertIsNone(state.discovery_step(DAY, commit=True))
        self.setup_service()
        self.assertEqual(state.discovery_step("2026-01-09", commit=True), "journal")
        self.assertIsNone(state.discovery_step("2026-01-09", commit=True))
        ctx = orch.Context(orch.Options(tz=TZ), DAY+"T08:00")
        self.assertIsNone(orch.discovery(ctx, {}, commit=True))
        ctx.options.trigger = "cron"
        self.assertIsNone(orch.discovery(ctx, {orch.SLEEP_UPDATE: {}}, commit=True))
        self.assertEqual(orch.discovery(ctx, {}), "goal")
        self.assertIsNone(orch.discovery(ctx, {"private_context": {"facts": [{"kind": "illness"}]}}, commit=True))
        self.assertIsNone(orch.discovery(ctx, {"activity": {"activity_end_at": 12}}, workout=True, commit=True))
        self.assertNotIn("first_workout_done", self.marks())
        ctx = orch.Context(orch.Options(tz=TZ, trigger="cron", plan="accepted.json"), "2026-01-11T08:00")
        self.assertIsNone(orch.discovery(ctx, {}, commit=True))
        self.assertIsNone(state.discovery_step("2026-01-12"))

    def test_parallel_chat_before_first_submit_reserves_each_question_once(self):
        self.setup_service("chat")
        state.discovery_step("2026-01-09", commit=True)
        for expected in ("goal", None):
            task = self.task(self.run_morning(DAY, channel="chat", services=("morning",)), "morning_chat")
            self.assertEqual(task["evidence"].get("chat_intro"), expected)
        self.assertEqual(self.marks()["brief_dates"], ["2026-01-09"])
        source = garmin(acts=[workout(9087, "06:00")])
        for expected in ("workout", None):
            task = self.task(self.run_morning(DAY, garmin=source, channel="chat",
                                             services=("morning", "activity")), "activity_chat")
            self.assertEqual(task["evidence"].get("chat_intro"), expected)

    def test_old_setup_is_not_enrolled_after_upgrade(self):
        state.mark_onboarding(setup_saved_on=DAY)
        self.setup_service()
        self.assertNotIn("discovery_start", self.marks())

    def test_old_format_is_not_new(self):
        state.write_private_json(state.state_dir() / "services.json", {"schema_version": 0})
        self.setup_service()
        self.assertNotIn("discovery_start", self.marks())

    def test_mirror_off_no_extra_private_message(self):
        jobs = self.setup_service("watch", "--no-mirror-chat")
        self.garmin = garmin(acts=[workout(99003, "17:00")])
        job = next(j for j in jobs if j["id"] == "pacepal-webhook")
        result = self.ok(*job_argv(job, DAY+"T19:00"), stdin={"reason": "activity_completed"})
        task = self.task(result, "activity_card")
        self.assertNotIn("chat_intro", task["evidence"])
        code, result = self.submit(task, {"detail": "Easy walk."}, now=DAY+"T19:01")
        self.assertEqual(code, 0, result)
        self.assertNotIn("chat_mirror", result)
        self.assertTrue(self.marks()["first_workout_done"])

    def test_manual_watch_review_consumes_first_workout_but_preview_does_not(self):
        jobs = self.setup_service()
        self.garmin = garmin(acts=[workout(99003, "17:00")])
        self.ok("activity", "--preview", "--tz", TZ, "--now", DAY+"T18:00")
        self.assertNotIn("first_workout_done", self.marks())
        result = self.ok("activity", "--channel", "watch", "--tz", TZ, "--now", DAY+"T18:01")
        code, result = self.submit(self.task(result, "activity_card"), {"detail": "Good run."}, now=DAY+"T18:02")
        self.assertEqual(code, 0, result)
        self.assertTrue(self.marks()["first_workout_done"])
        self.garmin = garmin(acts=[workout(99003, "17:00"), workout(99004, "18:05")])
        job = next(j for j in jobs if j["id"] == "pacepal-webhook")
        result = self.ok(*job_argv(job, DAY+"T19:00"), stdin={"reason": "activity_completed"})
        self.assertNotIn("chat_intro", self.task(result, "activity_card")["evidence"])

    def test_manual_chat_first_workout(self):
        self.setup_service("chat")
        self.garmin = garmin(acts=[workout(99003, "17:00")])
        result = self.ok("activity", "--channel", "chat", "--tz", TZ, "--now", DAY+"T18:01")
        task = self.task(result, "activity_chat")
        self.assertEqual(task["evidence"]["chat_intro"], "workout")
        self.assertIn("how this session felt", " ".join(task["input"]["decisions"]["delivered"]["rules"]))
        self.ok("submit", "--task", task["task_id"], "--now", DAY+"T18:02",
                stdin={"message": "30 minutes. How did it feel?"})
        self.assertTrue(self.marks()["first_workout_done"])

    def test_full_chat_week_two_walks_no_answers_and_monday_review(self):
        from test_daily_chat import MONDAY_NIGHTS, MONDAY_HRV
        self.ok("setup", "--channel", "chat", "--tz", TZ, "--trigger", "cron",
                "--wake", "07:00", "--now", "2026-01-05T16:00")
        state.mark_onboarding(garmin_verified_at=support.epoch("2026-01-05T15:00"))
        walks = []
        invitations = []
        for d in range(6, 13):
            day = f"2026-01-{d:02d}"
            source = FakeGarmin(nights=MONDAY_NIGHTS, hrv=MONDAY_HRV, acts=walks)
            run = self.run_morning(day, channel="chat", garmin=source)
            task = self.task(run, "morning_chat")
            evidence = task["evidence"]
            self.assertIn("journal_ask", evidence)
            if "chat_intro" in evidence:
                invitations.append((d, evidence["chat_intro"]))
            self.assertEqual("weekly_review" in evidence, d == 12)
            if d == 12:
                report = evidence["weekly_review"]["report"]
                self.assertEqual((report["summary"]["minutes"], report["summary"]["active"]), (48, 2))
                self.assertLess(list(evidence).index("weekly_review"), list(evidence).index("journal_ask"))
            self.ok("submit", "--task", task["task_id"], "--now", day+"T08:01", stdin={}, garmin=source)
            if d in (6, 9):
                walks.append(workout(1000+d, "12:15", kind="walking", minutes=18 if d == 6 else 30, day=day))
                result = self.ok("activity", "--channel", "chat", "--tz", TZ, "--now", day+"T13:00", garmin=source)
                task = self.task(result, "activity_chat")
                if "chat_intro" in task["evidence"]:
                    invitations.append((d, task["evidence"]["chat_intro"]))
                self.ok("submit", "--task", task["task_id"], "--now", day+"T13:01",
                        stdin={"message": "Walk received."}, garmin=source)
        self.assertEqual(invitations, [(6, "workout"), (7, "goal"), (8, "plan")])
        self.assertTrue(state.chat_delivered("2026-01-12", "weekly_review"))

    def test_monday_goal_comes_after_weekly_review_and_daily_questions(self):
        from test_daily_chat import MONDAY, MONDAY_NIGHTS, MONDAY_HRV
        self.setup_service()
        self.watch_morning(DAY)
        source = FakeGarmin(nights=MONDAY_NIGHTS, hrv=MONDAY_HRV)
        bridge = FakeBridge()
        result = self.run_morning(MONDAY, garmin=source, bridge=bridge)
        result = self.ok("submit", "--task", self.task(result, "morning_card")["task_id"],
                         "--now", MONDAY+"T08:01", stdin={"detail": "Easy day.", "sub": "Easy walk"},
                         garmin=source, bridge=bridge)
        self.assertIn("weekly_review, journal_ask, chat_intro", result["delivery_order"][1])
        self.assertEqual(self.task(result, "journal_chat")["evidence"]["chat_intro"], "goal")
        self.assertNotIn("chat_intro", json.dumps(bridge.put_calls))

    def test_monday_privacy_and_workout_feedback_expiry(self):
        self.setup_service("chat")
        for words, until in [("Walk twice every week", []), ("An easy session", ["--until", DAY])]:
            self.ok("context", "add", "--kind", "other", "--words", words, "--tz", TZ,
                    "--now", DAY+"T18:00", *until)
        task = self.task(self.monday(channel="chat"), "morning_chat")
        facts = task["evidence"]
        self.assertEqual([f["words"] for f in facts["private_context"]["facts"]], ["Walk twice every week"])
        self.assertNotIn("Walk twice every week", json.dumps(facts["weekly_review"]["report"]))
        self.assertNotIn("An easy session", json.dumps(facts))
        self.assertNotIn("Walk twice every week", json.dumps(self.marks()))

    def test_localized_mirror_fallbacks(self):
        for stage in ("goal", "plan", "workout"):
            self.assertEqual(len({orch.intro_line(stage, lang) for lang in ("zht","zhs","ja","fr","en")}), 5)
            self.assertEqual(orch.intro_line(stage, None), orch.intro_line(stage, "en"))
