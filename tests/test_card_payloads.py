"""Cards the assistant sends to Wrist Bridge: no `decay`, no `notify`, the right state per command.

Exit rules belong to Bridge (docs/card-strategy.md in garmin-watch-face-bridge); the assistant only picks
`state` and `tone`. Synthetic Garmin data and an in-memory Bridge; no network."""
import contextlib
import io
import json
import os
import pathlib
import tempfile
import unittest

import test_brief as fixtures
import test_coach as coach_tests

brief = fixtures.brief
TZ = fixtures.TZ
LIMITS = fixtures.load_limits()
FORBIDDEN_KEYS = ("decay", "notify")
# Recovery-score bands for the morning card: (score, state, tone).
MORNING_BANDS = [(100, "push", "good"), (67, "push", "good"), (66, "easy", "easy"), (34, "easy", "easy"),
                 (33, "rest", "alert"), (0, "rest", "alert")]
RUN = {"activityId": 55, "activityName": "Easy run", "activityType": {"typeKey": "running"},
       "startTimeLocal": "2026-01-10 12:30:00", "duration": 2700, "elapsedDuration": 2700,
       "averageHR": 150, "activityTrainingLoad": 60}


class CardPayloadTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = contextlib.ExitStack()
        self.addCleanup(env.close)
        for name in ("GARMIN_BRIEF_TZ", "GARMIN_PERSONAL_API_KEY", "GARMIN_BRIEF_FIXTURE", "WRIST_BRIDGE_URL",
                     "WRIST_BRIDGE_TOKEN"):
            env.enter_context(fixtures._unset(name))
        os.environ["GARMIN_BRIEF_STATE_DIR"] = tmp.name
        os.environ["WRIST_BRIDGE_TOKEN_FILE"] = str(pathlib.Path(tmp.name) / "no-token")
        self.addCleanup(os.environ.pop, "GARMIN_BRIEF_STATE_DIR", None)
        self.addCleanup(os.environ.pop, "WRIST_BRIDGE_TOKEN_FILE", None)

    def sent_card(self, *argv, garmin=None):
        """Run a command against an in-memory Bridge and return (slot, card) of the single card it put."""
        bridge = fixtures.FakeBridge()
        with contextlib.redirect_stdout(io.StringIO()):
            code = brief.main(list(argv), garmin_factory=lambda: garmin or fixtures.FullFakeGarmin(),
                              bridge_factory=lambda: bridge)
        self.assertEqual(code, brief.EXIT_OK, argv)
        self.assertEqual(len(bridge.put_calls), 1, argv)
        slot, card = bridge.put_calls[0]
        for key in FORBIDDEN_KEYS:
            self.assertNotIn(key, card, f"{argv[0]} card carries {key}")
        self.assertNotEqual(card["state"], "breathe", "the watch makes breathe cards itself")
        fixtures.assert_card_valid(self, slot, card)
        return slot, card

    def morning(self, *extra):
        return self.sent_card("morning", "--post", "--coach-detail", "Keep today easy.",
                              "--sub", "Easy 30min", "--tz", TZ,
                              "--now", "2026-01-10T09:00", *extra)

    def test_morning_state_follows_the_recovery_score_thresholds(self):
        for score, state, tone in MORNING_BANDS:
            with self.subTest(score=score):
                slot, card = self.morning("--recovery-score", str(score))
                self.assertEqual((slot, card["state"], card["tone"]), ("morning", state, tone))

    def test_explicit_morning_state_wins_over_the_score(self):
        for state in ("push", "easy", "rest"):
            with self.subTest(state=state):
                _, card = self.morning("--recovery-score", "50", "--state", state)
                self.assertEqual(card["state"], state)
                self.assertEqual(card["tone"], LIMITS["default_tone_by_state"][state])

    def test_morning_without_a_score_is_a_neutral_easy_card(self):
        _, card = self.morning("--headline", "KEEP IT EASY")
        self.assertEqual((card["state"], card["tone"]), ("easy", "neutral"))
        self.assertEqual((card["headline"], card["sub"]), ("KEEP IT EASY", "Easy 30min"))

    def test_morning_without_a_score_or_headline_is_refused(self):
        bridge = fixtures.FakeBridge()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = brief.main(["morning", "--post", "--coach-detail", "Keep today easy.", "--sub", "Easy 30min",
                               "--tz", TZ, "--now", "2026-01-10T09:00"],
                              garmin_factory=lambda: fixtures.FullFakeGarmin(), bridge_factory=lambda: bridge)
        self.assertEqual(code, brief.EXIT_CONFIG)
        self.assertIn("needs the face headline", out.getvalue())
        self.assertEqual(bridge.put_calls, [])

    def test_bedtime_card(self):
        slot, card = self.sent_card("bedtime", "--post", "--tz", TZ, "--wake", "07:30", "--now", "2026-01-10T08:30")
        self.assertEqual((slot, card["state"]), ("bedtime", "bedtime"))

    def test_workout_review_is_a_payoff_card_in_every_language(self):
        for lang in ("en", "zht", "zhs"):
            with self.subTest(lang=lang):
                slot, card = self.sent_card("activity", "--post", "--activity-id", "55", "--coach-detail", "Cool down.",
                                            "--tz", TZ, "--now", "2026-01-10T14:00", "--lang", lang,
                                            garmin=fixtures.FullFakeGarmin(acts=[RUN]))
                self.assertEqual((slot, card["state"], card["tone"]), ("day", "payoff", "payoff"))
        self.assertEqual(card["headline"], "训练完成")

    def test_connection_test_card_is_payoff(self):
        os.environ["GARMIN_BRIEF_FIXTURE"] = str(fixtures.SAMPLE_FIXTURE)
        self.addCleanup(os.environ.pop, "GARMIN_BRIEF_FIXTURE", None)
        slot, card = self.sent_card("check", "--bridge", "--tz", TZ, "--now", "2026-12-01T09:00")
        self.assertEqual((slot, card["state"]), ("day", "payoff"))

    def test_the_planned_workout_review_is_a_payoff_card(self):
        plan = coach_tests.make_sample_plan()
        date = "2026-12-02"
        plan["sessions"].append(dict(plan["sessions"][1], date=date))
        facts = {"date": date, "activity": {"type": "strength_training", "minutes": 40}}
        for lang in ("en", "zht", "zhs"):
            with self.subTest(lang=lang):
                card = coach_tests.coach.build_planned_activity_card(facts, plan, lang=lang)
                self.assertEqual((card["state"], card["tone"]), ("payoff", "payoff"))
                for key in FORBIDDEN_KEYS:
                    self.assertNotIn(key, card)

if __name__ == "__main__":
    unittest.main()
