"""A copy in chat of each watch card a host job publishes (`chat_mirror`), and how the user turns it off."""
import shlex

import support
import cli
import errors
import orchestrator
import services
import state
from support import TZ, workout
from test_run_entrypoint import garmin, job_argv, run_args

MORNING = "2026-01-10T09:00:00+08:00"
MORNING_ANSWER = {"detail": "Slept well; a steady run fits today.", "sub": "Easy 40min"}


class RefusingBridge(support.FakeBridge):
    """Wrist Bridge refuses every card it is sent."""

    def put_card(self, slot, card):
        self.put_calls.append((slot, card))
        raise errors.BriefError(errors.CONFIG, "Wrist Bridge refused the card (HTTP 422)")


class ChatMirrorTest(support.CliCase):
    def setUp(self):
        super().setUp()
        self.garmin = garmin()
        self.pin_score(72)

    def setup_watch(self, *extra, trigger="webhook"):
        return self.ok("setup", "--channel", "watch", "--tz", TZ, "--trigger", trigger, "--wake", "07:00", *extra)

    def run_job(self, jobs, job_id, now, event=None):
        job = next(j for j in jobs if j["id"] == job_id)
        return self.ok(*job_argv(job, now), stdin=event)

    def morning_card(self, jobs, answer=MORNING_ANSWER):
        task = self.task(self.run_job(jobs, "pacepal-morning", MORNING), "morning_card")
        return self.submit(task, answer, now="2026-01-10T09:01:00+08:00")

    # --- the default: on ---

    def test_a_new_watch_setup_says_its_jobs_send_the_cards_to_chat(self):
        res = self.setup_watch()
        self.assertIs(res["config"]["mirror_chat"], True)
        for job in res["required_triggers"]:
            with self.subTest(job=job["id"]):
                self.assertIs(job["chat_mirror"], True)
                self.assertIn("goes to chat", job["purpose"])
                self.assertNotIn("--no-mirror-chat", job["command"])
        # A chat setup has no watch cards to copy.
        chat = self.ok("setup", "--channel", "chat", "--tz", TZ, "--trigger", "cron", "--wake", "07:00")
        self.assertNotIn("mirror_chat", chat["config"])
        self.assertTrue(all("chat_mirror" not in job for job in chat["required_triggers"]))

    def test_the_morning_job_copies_the_morning_card_and_tonights_bedtime_card(self):
        code, result = self.morning_card(self.setup_watch()["required_triggers"])
        self.assertEqual(code, 0, result)
        morning = next(a for a in result["actions_taken"] if a["step"] == "morning")
        card, night = self.bridge.cards["morning"], self.bridge.cards["bedtime"]
        self.assertEqual((morning["result"], morning["ver"]), ("published", card["ver"]))
        # One message: today's card, then tonight's bedtime card that the same run put on Wrist Bridge.
        today, bedtime = result["chat_mirror"].split("\n\n")
        self.assertEqual(today.splitlines()[0], f"Today | {card['headline']}")
        for text in (card["sub"], card["detail"], "Recovery 72/100", "HRV 70 ms", "Resting HR 50 bpm",
                     "Sleep 6h 00m", f"Card v{card['ver']}"):
            self.assertIn(text, today)
        self.assertEqual(bedtime.splitlines(), [f"Bedtime | {night['headline']}", night["sub"], night["detail"],
                                                f"Card v{night['ver']}"])
        # The evening run finds tonight's card already on Wrist Bridge and sends no second copy of it.
        res = self.run_job(self.setup_watch()["required_triggers"], "pacepal-evening", "2026-01-10T20:00:00+08:00")
        self.assertEqual(res["actions_taken"][0]["result"], "already_published")
        self.assertNotIn("chat_mirror", res)
        code, kept = self.submit(self.task(res, "bedtime_card"), {"decision": "skip"}, now="2026-01-10T20:01:00+08:00")
        self.assertEqual((code, kept["actions_taken"][0]["result"]), (0, "unchanged"))
        self.assertNotIn("chat_mirror", kept)

    def test_a_published_workout_review_comes_back_as_its_chat_copy(self):
        self.garmin = garmin(acts=[workout(99003, "17:00")])
        jobs = self.setup_watch()["required_triggers"]
        res = self.run_job(jobs, "pacepal-webhook", "2026-01-10T17:40:00+08:00", event={"reason": "activity_completed"})
        self.assertNotIn("chat_mirror", res)
        code, result = self.submit(self.task(res, "activity_card"), {"detail": "Good run; eat soon."},
                                   now="2026-01-10T17:41:00+08:00")
        self.assertEqual(code, 0, result)
        card = self.bridge.cards["day"]
        self.assertEqual(result["chat_mirror"].splitlines(),
                         [f"Workout review | {card['headline']}", card["sub"], "Good run; eat soon.",
                          f"Card v{card['ver']}"])

    def test_a_review_that_rewrites_tonights_card_copies_both(self):
        self.garmin = garmin(acts=[workout(99005, "17:00")])
        jobs = self.setup_watch()["required_triggers"]
        self.morning_card(jobs)
        res = self.run_job(jobs, "pacepal-webhook", "2026-01-10T17:40:00+08:00", event={"reason": "activity_completed"})
        answer = {"detail": "Hard run; eat soon.",
                  "bedtime": {"detail": "Hard day: lights out on time tonight."}}
        code, result = self.submit(self.task(res, "activity_card"), answer, now="2026-01-10T17:41:00+08:00")
        self.assertEqual(code, 0, result)
        review, night = self.bridge.cards["day"], self.bridge.cards["bedtime"]
        # Today's quiet rewrite stays on the long-press; the review and the rewritten bedtime card are copied.
        self.assertEqual([part.splitlines()[0] for part in result["chat_mirror"].split("\n\n")],
                         [f"Workout review | {review['headline']}", f"Bedtime | {night['headline']}"])
        self.assertIn("Hard day: lights out on time tonight.", result["chat_mirror"])
        self.assertIn(f"Card v{night['ver']}", result["chat_mirror"])
        code, quiet = self.submit(self.task(result, "morning_refresh"),
                                  {"detail": "Rest for the rest of today.", "sub": "Rest"},
                                  now="2026-01-10T17:42:00+08:00")
        self.assertEqual((code, quiet["actions_taken"][0]["result"]), (0, "published"), quiet)
        self.assertNotIn("chat_mirror", quiet)

    def test_the_evening_run_copies_a_bedtime_card_it_publishes_and_each_rewrite(self):
        jobs = self.setup_watch()["required_triggers"]
        for answer, rewritten in (({"detail": "Two hard days: lights out on time."}, True), ({"decision": "skip"}, False)):
            with self.subTest(rewritten=rewritten):
                self.bridge = support.FakeBridge()
                self.root.joinpath(state.CHAT_LEDGER).unlink(missing_ok=True)  # a fresh night for each answer
                # No morning card today: the evening run is the first to put tonight's card on Wrist Bridge.
                res = self.run_job(jobs, "pacepal-evening", "2026-01-10T20:00:00+08:00")
                machine = dict(self.bridge.cards["bedtime"])
                self.assertEqual(res["actions_taken"][0]["result"], "published")
                self.assertEqual(res["chat_mirror"].splitlines(),
                                 [f"Bedtime | {machine['headline']}", machine["sub"], machine["detail"],
                                  f"Card v{machine['ver']}"])
                code, result = self.submit(self.task(res, "bedtime_card"), answer, now="2026-01-10T20:01:00+08:00")
                self.assertEqual(code, 0, result)
                if rewritten:
                    card = self.bridge.cards["bedtime"]
                    self.assertEqual(result["chat_mirror"].splitlines(),
                                     [f"Bedtime | {card['headline']}", card["sub"], "Two hard days: lights out on time.",
                                      f"Card v{card['ver']}"])
                else:
                    self.assertNotIn("chat_mirror", result)
                    self.assertNotIn("delivery_order", result)

    def test_the_copy_is_in_the_card_language(self):
        card = {"headline": "恢復 72/100", "sub": "輕鬆跑 40分鐘", "detail": "昨晚睡得不錯，今天穩穩跑。",
                "plan": "18:00 節奏跑 8K", "recovery_data": {"score": 72, "hrv_ms": 58, "rhr_bpm": 52, "sleep_min": 365}}
        self.assertEqual(orchestrator.mirror_text("morning", card, 3, "zht").splitlines(), [
            "今日建議｜恢復 72/100", "輕鬆跑 40分鐘", "昨晚睡得不錯，今天穩穩跑。", "今日課表：18:00 節奏跑 8K",
            "恢復 72/100 · HRV 58 ms · 靜息心率 52 bpm · 睡眠 6h 05m", "卡片 v3"])
        self.assertEqual(orchestrator.mirror_text("bedtime", {"headline": "23:00 前就寝", "sub": "今晚需睡 7小时",
                                                              "detail": "今晚需睡 7小时。"}, 5, "zhs").splitlines(),
                         ["睡前｜23:00 前就寝", "今晚需睡 7小时", "今晚需睡 7小时。", "卡片 v5"])

    # --- nothing published, nothing copied ---

    def test_no_copy_when_set_card_does_not_publish(self):
        jobs = self.setup_watch()["required_triggers"]
        # Bridge kept a newer card for the slot.
        self.bridge.put_answers = [{"disposition": "superseded"}]
        code, out = self.morning_card(jobs)
        self.assertEqual((code, out["status"]), (errors.exit_code(errors.NOTHING_TO_DO), "superseded"))
        self.assertNotIn("chat_mirror", out)
        self.assertNotIn("chat_mirror", out["run_result"])
        self.assertNotIn("delivery_order", out["run_result"])
        # Bridge refused the card.
        self.bridge = RefusingBridge()
        code, out = self.morning_card(jobs)
        self.assertEqual((code, out["error"]["kind"]), (errors.exit_code(errors.CONFIG), errors.CONFIG))
        self.assertNotIn("chat_mirror", out)

    def test_no_copy_when_the_agent_writes_no_card(self):
        jobs = self.setup_watch()["required_triggers"]
        code, out = self.morning_card(jobs, {"decision": "skip"})
        self.assertEqual((code, out["actions_taken"][0]["result"]), (0, "skipped"))
        # The skipped morning card is not copied; tonight's bedtime card still went up, so it is.
        night = self.bridge.cards["bedtime"]
        self.assertEqual(out["chat_mirror"].splitlines()[0], f"Bedtime | {night['headline']}")
        self.assertNotIn("Today", out["chat_mirror"])
        self.garmin = garmin(acts=[workout(99004, "17:00")])
        res = self.run_job(jobs, "pacepal-webhook", "2026-01-10T17:40:00+08:00", event={"reason": "activity_completed"})
        code, out = self.submit(self.task(res, "activity_card"), {"decision": "record_only"},
                                now="2026-01-10T17:41:00+08:00")
        self.assertEqual((code, out["actions_taken"][0]["result"]), (0, "recorded"))
        self.assertNotIn("chat_mirror", out)

    def test_a_conversation_replies_itself_and_gets_no_copy(self):
        task = self.task(self.ok("morning", "--channel", "watch", "--tz", TZ, "--now", MORNING), "morning_card")
        code, result = self.submit(task, MORNING_ANSWER, now="2026-01-10T09:01:00+08:00")
        self.assertEqual((code, result["actions_taken"][0]["result"]), (0, "published"))
        self.assertNotIn("chat_mirror", result)
        self.assertNotIn("delivery_order", result)

    # --- turned off ---

    def test_no_mirror_chat_keeps_the_cards_off_chat_until_turned_back_on(self):
        res = self.setup_watch("--no-mirror-chat")
        self.assertIs(res["config"]["mirror_chat"], False)
        for job in res["required_triggers"]:
            self.assertIs(job["chat_mirror"], False)
            self.assertNotIn("chat", job["purpose"])
            self.assertEqual(run_args(job["command"])[-1], "--no-mirror-chat")
            self.assertIsNone(services.job_mismatch(cli.parse_args(run_args(job["command"]))))
        code, result = self.morning_card(res["required_triggers"])
        self.assertEqual((code, result["actions_taken"][0]["result"]), (0, "published"))
        self.assertNotIn("chat_mirror", result)
        self.assertNotIn("delivery_order", result)
        # Setting up again without the flag keeps the saved choice; --mirror-chat turns it back on.
        self.assertIs(self.setup_watch()["config"]["mirror_chat"], False)
        again = self.setup_watch("--mirror-chat")
        self.assertIs(again["config"]["mirror_chat"], True)
        self.assertTrue(all("--no-mirror-chat" not in job["command"] for job in again["required_triggers"]))
        # services status expects the jobs the saved choice prints.
        status = self.ok("services", "status")
        self.assertTrue(all(job["chat_mirror"] for job in status["expected_jobs"]))

    def test_a_card_language_and_no_copy_both_reach_every_job(self):
        res = self.setup_watch("--lang", "en", "--no-mirror-chat")
        self.assertEqual((res["config"]["lang"], res["config"]["mirror_chat"]), ("en", False))
        for job in res["required_triggers"]:
            args = cli.parse_args(run_args(job["command"]))
            self.assertEqual((args.lang, args.mirror_chat), ("en", False), job["id"])
            self.assertIsNone(services.job_mismatch(args))
        # A later update notice carries both choices into the next setup.
        choices = cli.job_choices(cli.parse_args(run_args(res["required_triggers"][0]["command"])))
        self.assertEqual((choices["--lang"], choices["--no-mirror-chat"]), ("en", True))

    # --- users who set up before this ---

    def test_jobs_from_before_the_copy_mirror_cards_and_name_the_change(self):
        old = ["--jobs-version", "1", "--channel", "watch", "--trigger", "webhook", "--tz", TZ,
               "--services", *services.WATCH_DEFAULT_SERVICES, "--wake", "07:00"]
        res = self.ok("run", "morning", *old, "--now", MORNING)
        task = self.task(res, "setup_outdated")
        self.assertEqual(len(task["evidence"]["changes"]), 1)
        self.assertIn("also goes to the user's chat", task["evidence"]["changes"][0])
        self.assertTrue(any("changes" in rule for rule in task["input"]["decisions"]["delivered"]["rules"]))
        # The old job ran, and the card it publishes comes back as its chat copy: the new default.
        code, result = self.submit(self.task(res, "morning_card"), {"recovery_score": 72, "sub": "Easy run", "detail": "Easy day."},
                                   now=MORNING)
        self.assertEqual(code, 0, result)
        self.assertTrue(result["chat_mirror"].startswith("Today | "), result.get("chat_mirror"))
        # The update notice's setup choices leave the copy at its new default: on.
        choices = task["evidence"]["job_choices"]
        argv = ["setup", "--wake", "07:00"]
        for flag, value in choices.items():
            argv += [flag, *value] if isinstance(value, list) else [flag, value]
        again = self.ok(*argv)
        self.assertIs(again["config"]["mirror_chat"], True)
        self.assertTrue(all(job["chat_mirror"] for job in again["required_triggers"]))
        # A job of this version with the copy off carries that choice into the next setup.
        off = self.setup_watch("--no-mirror-chat")["required_triggers"][0]
        self.assertIs(cli.job_choices(cli.parse_args(run_args(off["command"])))["--no-mirror-chat"], True)
        self.assertEqual(shlex.split(off["command"])[-1], "--no-mirror-chat")
        # A chat job has no watch cards: its notice names only the chat change.
        chat = ["--jobs-version", "1", "--channel", "chat", "--trigger", "cron", "--tz", TZ, "--services", "morning"]
        task = self.task(self.ok("run", "morning", *chat, "--now", "2026-01-11T09:00:00+08:00"), "setup_outdated")
        self.assertEqual(task["evidence"]["changes"], [services.JOBS_CHANGES[3]["chat"]])


if __name__ == "__main__":
    import unittest
    unittest.main()
