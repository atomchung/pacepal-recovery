"""Cards the assistant sends to Wrist Bridge: no `decay`, no `notify`, the right state per task.

Exit rules belong to Bridge (docs/card-strategy.md in garmin-watch-face-bridge); the assistant only picks
`state` and `tone`. Every length limit comes from bridge/contracts/limits.json. Synthetic Garmin data
and an in-memory Bridge; no network."""
import json
import os
import unittest
from unittest.mock import patch

import support
from support import TZ

import cards  # noqa: E402  (support puts scripts/ on the path)
import coach  # noqa: E402
import errors  # noqa: E402
import limits  # noqa: E402

LIMITS = support.load_limits()
FORBIDDEN_KEYS = ("decay", "notify")
NOW = "2026-01-10T09:00"
# Recovery-score bands for the morning card: (score, state, tone).
MORNING_BANDS = [(100, "push", "good"), (67, "push", "good"), (66, "easy", "easy"), (34, "easy", "easy"),
                 (33, "rest", "alert"), (0, "rest", "alert")]
RUN = {"activityId": 55, "activityName": "Easy run", "activityType": {"typeKey": "running"},
       "startTimeLocal": "2026-01-10 12:30:00", "duration": 2700, "elapsedDuration": 2700,
       "averageHR": 150, "activityTrainingLoad": 60}
SESSION = {"date": "2026-01-10", "sport": "run", "intensity": "easy", "title": "輕鬆跑"}
PLANNED_STRENGTH = {"date": "2026-12-02", "sport": "strength", "intensity": "moderate", "title": "Upper Lift",
                    "duration_min": 40, "watch_plan": "Pull-up 4x6, Bench 4x8, Row 3x10"}


class CardPayloadTest(support.CliCase):
    def check_puts(self, bridge):
        """Every card brief.py put is valid and carries no Bridge-owned key."""
        for slot, card in bridge.put_calls:
            for key in FORBIDDEN_KEYS:
                self.assertNotIn(key, card, f"{slot} card carries {key}")
            self.assertNotEqual(card.get("state"), "breathe", "the watch makes breathe cards itself")
            if not card.get("record_only"):
                support.assert_card_valid(self, slot, card)

    def morning(self, answer, *, lang=None, plan=None):
        """Prepare today's morning card and submit an answer; returns (code, output, bridge).

        An answer's recovery_score stands for the program's score: it is pinned and left out of the answer."""
        if "recovery_score" in answer:
            answer = dict(answer)
            self.pin_score(answer.pop("recovery_score"))
        bridge = support.FakeBridge(lang=lang)
        extra = ("--plan", plan) if plan else ()
        task = self.task(self.ok("morning", "--channel", "watch", "--tz", TZ, "--now", NOW, *extra, bridge=bridge),
                         "morning_card")
        code, out = self.submit(task, answer, now=NOW, bridge=bridge)
        self.check_puts(bridge)
        return code, out, bridge

    def morning_card(self, answer, **kwargs):
        code, out, bridge = self.morning(dict({"detail": "Keep today easy.", "sub": "Easy 30min"}, **answer),
                                         **kwargs)
        self.assertEqual(code, 0, out)
        return self.sent("morning", bridge)

    def plan_file(self):
        path = self.root / "accepted.json"
        path.write_text(json.dumps({"version": 1, "sessions": [SESSION]}), encoding="utf-8")
        return str(path)

    # --- morning state and tone ---

    def test_morning_state_follows_the_recovery_score_thresholds(self):
        for score, state, tone in MORNING_BANDS:
            with self.subTest(score=score):
                card = self.morning_card({"recovery_score": score})
                self.assertEqual((card["state"], card["tone"]), (state, tone))
                self.assertEqual(card["headline"], f"RECOVERY {score}/100")

    def test_an_easier_state_with_a_headline_overrides_the_scores_pose(self):
        for state in ("push", "easy", "rest"):
            with self.subTest(state=state):
                card = self.morning_card({"recovery_score": 80, "state": state, "headline": "MY CALL"})
                self.assertEqual(card["state"], state)
                self.assertEqual(card["tone"], LIMITS["default_tone_by_state"][state])

    def test_a_state_above_the_scores_pose_is_refused(self):
        for score, state in ((50, "push"), (20, "easy"), (20, "push")):
            with self.subTest(score=score, state=state):
                code, out, bridge = self.morning({"detail": "Go.", "sub": "Tempo 40min", "headline": "MY CALL",
                                                  "recovery_score": score, "state": state})
                self.assertEqual((code, out["field"]), (errors.exit_code(errors.CONFIG), "state"))
                self.assertIn("the score sets the highest pose", out["error"]["message"])
                self.assertEqual(bridge.put_calls, [])

    def test_without_a_score_the_highest_pose_is_easy(self):
        code, out, bridge = self.morning({"detail": "Go.", "sub": "Tempo 40min", "headline": "MY CALL",
                                          "recovery_score": None, "state": "push"})
        self.assertEqual((code, out["field"], bridge.put_calls), (errors.exit_code(errors.CONFIG), "state", []))
        self.assertIn("needs a recovery score", out["error"]["message"])
        for state in ("easy", "rest"):
            with self.subTest(state=state):
                code, out, bridge = self.morning({"detail": "Keep it light.", "sub": "Walk 30min", "headline": "MY CALL",
                                                  "recovery_score": None, "state": state})
                self.assertEqual(code, 0, out)
                self.assertEqual(self.sent("morning", bridge)["state"], state)

    def test_an_easier_state_needs_a_headline(self):
        code, out, bridge = self.morning({"detail": "Keep today easy.", "sub": "Easy 30min",
                                          "recovery_score": 80, "state": "easy"})
        self.assertEqual((code, out["error"]["kind"], out["field"]), (errors.exit_code(errors.CONFIG), "config",
                                                                     "headline"))
        self.assertIn("easier than the pose of today's recovery score", out["error"]["message"])
        self.assertEqual(bridge.put_calls, [])
        # The score's own pose needs no headline of its own.
        card = self.morning_card({"recovery_score": 50, "state": "easy"})
        self.assertEqual((card["state"], card["headline"]), ("easy", "RECOVERY 50/100"))

    def test_the_agents_recovery_score_is_ignored(self):
        self.pin_score(80)
        bridge = support.FakeBridge()
        task = self.task(self.ok("morning", "--channel", "watch", "--tz", TZ, "--now", NOW, bridge=bridge),
                         "morning_card")
        code, out = self.submit(task, {"detail": "Keep today easy.", "sub": "Easy 30min", "recovery_score": 20},
                                now=NOW, bridge=bridge)
        self.assertEqual(code, 0, out)
        card = self.sent("morning", bridge)
        self.assertEqual((card["state"], card["headline"], card["recovery_data"]["score"]),
                         ("push", "RECOVERY 80/100", 80))

    def test_morning_without_a_score_is_a_neutral_easy_card(self):
        self.pin_score(None)
        card = self.morning_card({"headline": "KEEP IT EASY"})
        self.assertEqual((card["state"], card["tone"]), ("easy", "neutral"))
        self.assertEqual((card["headline"], card["sub"]), ("KEEP IT EASY", "Easy 30min"))
        self.assertNotIn("score", card.get("recovery_data", {}))

    def test_morning_without_a_score_or_headline_is_refused(self):
        self.pin_score(None)
        code, out, bridge = self.morning({"detail": "Keep today easy.", "sub": "Easy 30min"})
        self.assertEqual((code, out["field"]), (errors.exit_code(errors.CONFIG), "headline"))
        self.assertIn("publish needs headline", out["error"]["message"])
        self.assertEqual(bridge.put_calls, [])
        # A refused answer leaves the task open for a corrected one.
        self.assertEqual(self.sent("morning", bridge), None)

    def test_a_refused_answer_can_be_corrected_on_the_same_task(self):
        self.pin_score(None)
        bridge = support.FakeBridge()
        task = self.task(self.ok("morning", "--channel", "watch", "--tz", TZ, "--now", NOW, bridge=bridge))
        code, _ = self.submit(task, {"detail": "Keep today easy.", "sub": "Easy 30min"}, now=NOW, bridge=bridge)
        self.assertEqual(code, errors.exit_code(errors.CONFIG))
        code, out = self.submit(task, {"detail": "Keep today easy.", "sub": "Easy 30min", "headline": "EASY DAY"},
                                now=NOW, bridge=bridge)
        self.assertEqual((code, out["actions_taken"][0]["result"]), (0, "published"))
        code, again = self.submit(task, {"detail": "Again.", "sub": "Easy 30min", "headline": "EASY DAY"},
                                  now=NOW, bridge=bridge)
        self.assertEqual((code, again["status"]), (errors.exit_code(errors.NOTHING_TO_DO), "already_submitted"))
        self.assertEqual(len([s for s, _ in bridge.put_calls if s == "morning"]), 1)

    def test_the_morning_card_sends_the_recovery_data_numbers(self):
        card = self.morning_card({"recovery_score": 72})
        self.assertEqual(card["recovery_data"], {"score": 72, "hrv_ms": 70, "rhr_bpm": 50, "sleep_min": 360})

    def test_the_suggestion_takes_the_unit_of_the_card_language(self):
        for lang, sub in (("en", "Easy run 30-45min"), ("zht", "輕鬆跑 30-45分鐘")):
            with self.subTest(lang=lang):
                activity = "Easy run" if lang == "en" else "輕鬆跑"
                code, out, bridge = self.morning({"detail": "Keep today easy.", "recovery_score": 60,
                                                  "suggest": {"activity": activity, "minutes": "30-45"}}, lang=lang)
                self.assertEqual(code, 0, out)
                self.assertEqual(self.sent("morning", bridge)["sub"], sub)
        code, out, _ = self.morning({"detail": "Keep today easy.", "recovery_score": 60, "sub": "Easy",
                                     "suggest": {"activity": "Run", "minutes": "30"}})
        self.assertEqual((code, out["field"]), (errors.exit_code(errors.CONFIG), "suggest"))
        code, out, _ = self.morning({"detail": "Keep today easy.", "recovery_score": 60,
                                     "suggest": {"activity": "Run", "minutes": "0"}})
        self.assertEqual((code, out["field"]), (errors.exit_code(errors.CONFIG), "suggest"))

    # --- reader limits and plan fitting, from limits.json ---

    def test_morning_detail_reader_limit_by_language(self):
        for lang, ok, long in (("zht", "字" * 41, "字" * 42), ("en", "a" * 80, "a" * 81)):
            with self.subTest(lang=lang):
                code, out, _ = self.morning({"detail": ok, "recovery_score": 80, "sub": "Easy 30min"}, lang=lang)
                self.assertEqual(code, 0, out)
                code, out, bridge = self.morning({"detail": long, "recovery_score": 80, "sub": "Easy 30min"},
                                                 lang=lang)
                self.assertEqual((code, out["field"]), (errors.exit_code(errors.CONFIG), "detail"))
                self.assertIn(f"detail has {len(long)} characters", out["error"]["message"])
                self.assertEqual(bridge.put_calls, [])
        # Mixed Chinese and digits count as Chinese.
        code, out, _ = self.morning({"detail": "睡了" + "7" * 40, "recovery_score": 80, "sub": "Easy 30min"})
        self.assertIn("fits one watch page at 41 characters", out["error"]["message"])

    def test_a_chinese_plan_at_the_reader_limit_is_accepted_and_over_it_refused(self):
        plan = "輕鬆跑" * 13 + "輕鬆"  # 41 characters
        answer = {"detail": "昨晚睡得夠，今天輕鬆跑", "recovery_score": 100,
                  "suggest": {"activity": "輕鬆跑", "minutes": "30-45"}}
        code, out, bridge = self.morning(dict(answer, plan=plan), lang="zht", plan=self.plan_file())
        self.assertEqual(code, 0, out)
        self.assertEqual(self.sent("morning", bridge)["plan"], plan)
        code, out, bridge = self.morning(dict(answer, plan="輕鬆跑" * 14), lang="zht", plan=self.plan_file())
        self.assertEqual((code, out["field"]), (errors.exit_code(errors.CONFIG), "plan"))
        self.assertIn("plan has 42 characters", out["error"]["message"])
        self.assertEqual(bridge.put_calls, [])

    def test_a_plan_needs_an_accepted_session_for_the_date(self):
        code, out, bridge = self.morning({"detail": "Keep today easy.", "recovery_score": 70, "sub": "Easy 30min",
                                          "plan": "Easy run 30 min"})
        self.assertEqual((code, out["field"]), (errors.exit_code(errors.CONFIG), "plan"))
        self.assertEqual(bridge.put_calls, [])

    def test_the_plan_is_fitted_to_the_sync_size_limit_in_limits_json(self):
        plan = "輕鬆跑" * 13 + "輕鬆"
        answer = {"detail": "昨晚睡眠六小時比平常少一小時心率變異正常今天保持輕鬆下午散步三十分鐘晚上早點上床",
                  "recovery_score": 100, "suggest": {"activity": "輕鬆跑", "minutes": "30-45"}, "plan": plan}
        code, out, bridge = self.morning(answer, lang="zht", plan=self.plan_file())
        full = self.sent("morning", bridge)
        self.assertEqual((code, full["plan"]), (0, plan))  # the shipped limit fits it untouched
        self.assertNotIn("plan_fit", out["actions_taken"][0])
        with_plan = cards.sync_response_bytes("morning", full)
        without = cards.sync_response_bytes("morning", {k: v for k, v in full.items() if k != "plan"})
        smaller = dict(LIMITS, max_sync_response_bytes=(with_plan + without) // 2)
        path = self.root / "limits.json"
        path.write_text(json.dumps(smaller), encoding="utf-8")
        with patch.object(limits, "PATH", path):
            code, out, bridge = self.morning(answer, lang="zht", plan=self.plan_file())
        self.assertEqual(code, 0, out)
        self.assertIn(out["actions_taken"][0]["plan_fit"], ("shortened", "dropped"))
        card = self.sent("morning", bridge)
        self.assertLess(len(card.get("plan", "")), len(plan))
        self.assertLessEqual(cards.sync_response_bytes("morning", card), smaller["max_sync_response_bytes"])

    # --- other slots ---

    def test_bedtime_card(self):
        bridge = support.FakeBridge()
        out = self.ok("bedtime", "--channel", "watch", "--tz", TZ, "--wake", "07:30", "--now", "2026-01-10T08:30",
                      bridge=bridge)
        self.assertEqual((out["status"], out["actions_taken"][0]["result"]), ("done", "published"))
        self.assertEqual(len(bridge.put_calls), 1)
        slot, card = bridge.put_calls[0]
        self.assertEqual((slot, card["state"]), ("bedtime", "bedtime"))
        self.check_puts(bridge)

    def test_workout_review_is_a_payoff_card_in_every_language(self):
        for lang in ("en", "zht", "zhs"):
            with self.subTest(lang=lang):
                bridge = support.FakeBridge()
                garmin = support.FakeGarmin(acts=[RUN])
                out = self.ok("activity", "--channel", "watch", "--activity-id", "55", "--tz", TZ,
                              "--now", "2026-01-10T14:00", "--lang", lang, garmin=garmin, bridge=bridge)
                task = self.task(out, "activity_card")
                code, res = self.submit(task, {"detail": "Cool down."}, now="2026-01-10T14:00", garmin=garmin,
                                        bridge=bridge)
                self.assertEqual((code, res["actions_taken"][0]["result"]), (0, "published"), res)
                card = self.sent("day", bridge)
                self.assertEqual((card["state"], card["tone"], card["detail"]), ("payoff", "payoff", "Cool down."))
                self.check_puts(bridge)
        self.assertEqual(card["headline"], "训练完成")

    def test_connection_test_card_is_payoff(self):
        os.environ["GARMIN_BRIEF_FIXTURE"] = str(support.SAMPLE_FIXTURE)
        self.addCleanup(os.environ.pop, "GARMIN_BRIEF_FIXTURE", None)
        bridge = support.FakeBridge()
        code, out = self.call("check", "--bridge", "--tz", TZ, "--now", "2026-12-01T09:00", bridge=bridge)
        self.assertEqual(code, 0, out)
        self.assertEqual(len(bridge.put_calls), 1)
        slot, card = bridge.put_calls[0]
        self.assertEqual((slot, card["state"]), ("day", "payoff"))
        self.check_puts(bridge)

    def test_the_planned_workout_review_is_a_payoff_card(self):
        plan = {"version": 1, "sessions": [PLANNED_STRENGTH]}
        facts = {"date": "2026-12-02", "activity": {"type": "strength_training", "minutes": 40}}
        for lang in ("en", "zht", "zhs"):
            with self.subTest(lang=lang):
                card = coach.build_planned_activity_card(facts, plan, lang=lang)
                self.assertEqual((card["state"], card["tone"]), ("payoff", "payoff"))
                for key in FORBIDDEN_KEYS:
                    self.assertNotIn(key, card)


if __name__ == "__main__":
    unittest.main()
