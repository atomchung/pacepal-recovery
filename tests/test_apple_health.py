"""Tests for optional host-supplied Apple Health enrichment (#198)."""
import datetime as dt
import json
import pathlib
import re
import tempfile
import unittest
from zoneinfo import ZoneInfo

import support  # noqa: F401
import apple_health
import cli
import evidence as ev
import garmin_client
import state

TZ = ZoneInfo("Asia/Taipei")
NOW = dt.datetime(2026, 1, 10, 8, 30, tzinfo=TZ)


def _garmin_activity(start_local, minutes=45, kind="running", aid=101):
    return {
        "activityId": aid,
        "activityName": kind,
        "activityType": {"typeKey": kind},
        "startTimeLocal": start_local,
        "duration": minutes * 60,
        "elapsedDuration": minutes * 60,
        "averageHR": 140,
        "activityTrainingLoad": 60.0,
    }


def _sample_garmin_fixture(activities=None):
    return garmin_client.FixtureGarmin({
        "hrv": support.READY_HRV,
        "sleep_nights": support.NIGHTS,
        "heart_rate": {"calendarDate": "2026-01-10", "restingHeartRate": 50, "lastSevenDaysAvgRestingHeartRate": 50},
        "spo2": {"calendarDate": "2026-01-10", "avgSleepSpO2": 96},
        "summary": [{"calendarDate": "2026-01-10", "totalSteps": 2000, "dailyStepGoal": 8000,
                     "bodyBattery": {"latestValue": 80, "chargedValue": 60}}],
        "activities": activities if activities is not None else [_garmin_activity("2026-01-09 17:30:00", 45, "running", 1)],
    })


class WorkoutDedupeTests(unittest.TestCase):
    def test_drops_garmin_echo_within_15_min_and_keeps_non_garmin_strength(self):
        garmin_items = [_garmin_activity("2026-01-09 17:33:50", 46, "running", 1)]
        ah_workouts = [
            # Garmin echo written to Apple Health (3 min drift, no source field like Muse)
            {
                "id": "healthkit_run",
                "workout_type": "running",
                "start_datetime": "2026-01-09 17:36:00",
                "end_datetime": "2026-01-09 18:22:00",
                "timezone": "Asia/Taipei",
                "active_duration_sec": 2760,
                "distance_meters": 6310.0,
                "energy_burned_kcal": 436,
                "hr_average_bpm": 136,
                "hr_max_bpm": 168,
            },
            # Pure non-Garmin gym strength session (earlier the same day)
            {
                "id": "healthkit_strength",
                "workout_type": "traditionalStrengthTraining",
                "start_datetime": "2026-01-09 12:05:05",
                "end_datetime": "2026-01-09 13:04:50",
                "timezone": "Asia/Taipei",
                "active_duration_sec": 3585.5,
                "distance_meters": 0.0,
                "energy_burned_kcal": 134,
                "hr_average_bpm": 87.46,
                "hr_max_bpm": 113,
            },
        ]
        ext_card, ext_7d, deduped, _ = apple_health.dedupe_workouts(ah_workouts, garmin_items, TZ, NOW)
        self.assertEqual(deduped, 1)
        self.assertEqual(len(ext_card), 1)
        self.assertEqual(ext_card[0]["type"], "traditionalStrengthTraining")
        self.assertEqual(ext_card[0]["minutes"], 60)
        self.assertEqual(ext_card[0]["avg_hr"], 87.5)
        self.assertEqual(ext_card[0]["source"], "apple_health")
        self.assertEqual(len(ext_7d), 1)

    def test_drops_third_party_double_write_by_overlap_ratio(self):
        # Garmin started 17:00-18:00 (60 min); Zwift/Strava in AH started 17:20-17:50 (30 min: 20 min drift, 100% overlap)
        garmin_items = [_garmin_activity("2026-01-09 17:00:00", 60, "cycling", 2)]
        ah_workouts = [{
            "workout_type": "cycling",
            "start_datetime": "2026-01-09 17:20:00",
            "end_datetime": "2026-01-09 17:50:00",
            "timezone": "Asia/Taipei",
        }]
        ext_card, ext_7d, deduped, _ = apple_health.dedupe_workouts(ah_workouts, garmin_items, TZ, NOW)
        self.assertEqual(deduped, 1)
        self.assertEqual(ext_card, [])
        self.assertEqual(ext_7d, [])

    def test_drops_explicit_garmin_source_tag(self):
        ah_workouts = [{
            "workout_type": "running",
            "source": "Garmin Connect",
            "start_datetime": "2026-01-09 07:00:00",
            "end_datetime": "2026-01-09 07:30:00",
            "timezone": "Asia/Taipei",
        }]
        ext_card, _, deduped, _ = apple_health.dedupe_workouts(ah_workouts, [], TZ, NOW)
        self.assertEqual(deduped, 1)
        self.assertEqual(ext_card, [])

    def test_respects_48h_card_window_vs_7d_window_and_drops_unfinished(self):
        ah_workouts = [
            # 4 days ago: in 7d, NOT in 48h card window
            {"workout_type": "yoga", "start_datetime": "2026-01-06 08:00:00", "end_datetime": "2026-01-06 08:45:00"},
            # Future/unfinished: dropped
            {"workout_type": "running", "start_datetime": "2026-01-10 08:00:00", "end_datetime": "2026-01-10 09:00:00"},
        ]
        ext_card, ext_7d, deduped, _ = apple_health.dedupe_workouts(ah_workouts, [], TZ, NOW)
        self.assertEqual(deduped, 0)
        self.assertEqual(ext_card, [])
        self.assertEqual(len(ext_7d), 1)
        self.assertEqual(ext_7d[0]["type"], "yoga")


class BodyAndGaitTests(unittest.TestCase):
    def test_body_composition_aliases_staleness_and_trends(self):
        payload = {
            "daily_metrics": [
                {"date": "2025-12-20", "body_mass_average": 86.0, "body_fat_percentage": 23.8},
                {"date": "2026-01-04", "body_mass_average": 84.9, "body_fat_percentage": 23.1},
                {"date": "2026-01-09", "body_mass_average": 84.2, "body_fat_percentage": 22.7},
                {"date": "2026-01-15", "body_mass_average": 80.0},  # future date ignored
            ]
        }
        summary = apple_health.summarize_body_composition(payload, NOW.date())
        self.assertEqual(summary["latest"]["date"], "2026-01-09")
        self.assertEqual(summary["latest"]["stale_days"], 1)
        self.assertTrue(summary["fresh_for_card"])
        self.assertEqual(summary["trend_7d"]["delta_kg"], -0.7)
        self.assertEqual(summary["trend_7d"]["delta_fat_pct"], -0.4)
        self.assertEqual(summary["trend_28d"]["delta_kg"], -1.8)

    def test_gait_asymmetry_baseline_and_staleness(self):
        payload = {
            "gait": [
                {"date": "2026-01-01", "walking_asymmetry_pct": 1.8},
                {"date": "2026-01-03", "walking_asymmetry_pct": 2.0},
                {"date": "2026-01-05", "walking_asymmetry_pct": 2.2},
                {"date": "2026-01-09", "walking_asymmetry_pct": 6.4, "walking_steadiness_pct": 88.0},
            ]
        }
        summary = apple_health.summarize_gait(payload, NOW.date())
        self.assertEqual(summary["latest"]["walking_asymmetry_pct"], 6.4)
        self.assertEqual(summary["latest"]["stale_days"], 1)
        self.assertTrue(summary["fresh_for_card"])
        self.assertEqual(summary["asymmetry_baseline_28d_pct"], 2.0)


class GarminPrimarySafetyAndOnboardingTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="pacepal-ah-")
        self._old_state = state.os.environ.get("GARMIN_BRIEF_STATE_DIR")
        state.os.environ["GARMIN_BRIEF_STATE_DIR"] = self._tmp.name

    def tearDown(self):
        if self._old_state is None:
            state.os.environ.pop("GARMIN_BRIEF_STATE_DIR", None)
        else:
            state.os.environ["GARMIN_BRIEF_STATE_DIR"] = self._old_state
        self._tmp.cleanup()

    def _write_json(self, name, obj):
        p = pathlib.Path(self._tmp.name) / name
        p.write_text(json.dumps(obj), encoding="utf-8")
        return str(p)

    def test_garmin_recovery_score_and_deviation_unchanged_by_apple_health(self):
        ah_file = self._write_json("ah.json", {
            "workouts": [{
                "workout_type": "traditionalStrengthTraining",
                "start_datetime": "2026-01-09 12:00:00",
                "end_datetime": "2026-01-09 13:00:00",
                "timezone": "Asia/Taipei",
            }],
            "body_composition": [{"date": "2026-01-09", "body_mass_kg": 84.5, "body_fat_pct": 22.7}],
        })
        base = ev.morning(_sample_garmin_fixture(), TZ, NOW)
        enriched = ev.morning(_sample_garmin_fixture(), TZ, NOW, apple_health_path=ah_file)

        self.assertEqual(base["overnight_deviation"], enriched["overnight_deviation"])
        self.assertEqual(base["recovery_score"], enriched["recovery_score"])
        self.assertEqual(base["yesterday_activities"], enriched["yesterday_activities"])
        self.assertIn("apple_health", enriched)
        self.assertEqual(enriched["apple_health"]["role"], "secondary")
        self.assertEqual(len(enriched["apple_health"]["external_activities"]), 1)
        # Auto-marks connected in onboarding.json
        self.assertEqual(apple_health.load_state()["status"], "connected")

    def test_missing_or_corrupt_apple_health_file_degrades_silently(self):
        bad_file = pathlib.Path(self._tmp.name) / "bad.json"
        bad_file.write_text("{not-json", encoding="utf-8")
        missing = str(pathlib.Path(self._tmp.name) / "nope.json")

        for path in (str(bad_file), missing):
            facts = ev.morning(_sample_garmin_fixture(), TZ, NOW, apple_health_path=path)
            self.assertEqual(facts["status"], "ready")
            self.assertNotIn("apple_health", facts)

    def test_progressive_onboarding_state_machine(self):
        today = dt.date(2026, 1, 10)
        # Never prompt outside weekly review (e.g. Day 0)
        self.assertFalse(apple_health.should_prompt("available", today, is_weekly_review=False))
        # Never prompt when host does not support Apple Health
        self.assertFalse(apple_health.should_prompt("unavailable", today, is_weekly_review=True))
        self.assertFalse(apple_health.should_prompt(None, today, is_weekly_review=True))
        # Prompt once at first weekly review when host reports available
        self.assertTrue(apple_health.should_prompt("available", today, is_weekly_review=True))

        # Record first prompt shown -> cooldown blocks for 14 days
        apple_health.record_prompt_shown(today)
        self.assertFalse(apple_health.should_prompt("available", today + dt.timedelta(days=7), is_weekly_review=True))
        self.assertTrue(apple_health.should_prompt("available", today + dt.timedelta(days=14), is_weekly_review=True))

        # Second prompt hits MAX_PROMPTS cap -> permanently silent
        apple_health.record_prompt_shown(today + dt.timedelta(days=14))
        self.assertFalse(apple_health.should_prompt("available", today + dt.timedelta(days=60), is_weekly_review=True))

        # Explicit decline -> permanently silent even with 0 prompts
        state.mark_onboarding(reset=("apple_health",), apple_health={})
        apple_health.record_user_choice("declined")
        self.assertFalse(apple_health.should_prompt("available", today + dt.timedelta(days=60), is_weekly_review=True))

    def test_deferring_a_shown_invitation_counts_it_once(self):
        today = dt.date(2026, 1, 12)
        apple_health.record_prompt_shown(today)  # submit records the delivered weekly review
        apple_health.record_user_choice("deferred", today=today)
        self.assertEqual(apple_health.load_state()["prompted_count"], 1)
        later = today + dt.timedelta(days=apple_health.PROMPT_COOLDOWN_DAYS)
        self.assertTrue(apple_health.should_prompt("available", later, is_weekly_review=True))
        # An offer made in chat, with no invitation recorded, counts when the user defers it.
        state.mark_onboarding(reset=("apple_health",), apple_health={})
        apple_health.record_user_choice("deferred", today=today)
        self.assertEqual(apple_health.load_state()["prompted_count"], 1)

    def test_automatic_detection_keeps_declined_and_needs_a_usable_reading(self):
        valid = self._write_json("valid.json", {"gait": [{"date": "2026-01-09", "walking_asymmetry_pct": 2.0}]})
        empty = self._write_json("empty.json", {})
        ev.morning(_sample_garmin_fixture(), TZ, NOW, apple_health_path=empty)
        ev.morning(_sample_garmin_fixture(), TZ, NOW, apple_health_status="connected")
        self.assertNotEqual(apple_health.load_state().get("status"), "connected")
        facts = ev.morning(_sample_garmin_fixture(), TZ, NOW, apple_health_path=empty)
        self.assertNotIn("apple_health", facts)
        self.assertEqual(facts["apple_health_note"], apple_health.NOTE_EMPTY)

        apple_health.record_user_choice("declined")
        facts = ev.morning(_sample_garmin_fixture(), TZ, NOW, apple_health_path=valid)
        self.assertIn("apple_health", facts)
        self.assertEqual(apple_health.load_state()["status"], "declined")
        # The user's own choice still changes it.
        apple_health.record_user_choice("connected")
        self.assertEqual(apple_health.load_state()["status"], "connected")

    def test_record_changes_are_written_under_the_onboarding_lock(self):
        import fcntl
        path = pathlib.Path(self._tmp.name) / ".onboarding.json.lock"
        held = []
        original = state.write_private_json

        def checking_write(target, data):
            with open(path, "a", encoding="utf-8") as other:
                try:
                    fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    fcntl.flock(other, fcntl.LOCK_UN)
                    held.append(False)
                except BlockingIOError:
                    held.append(True)
            return original(target, data)

        state.mark_onboarding(garmin_key_saved=1)
        state.write_private_json = checking_write
        try:
            apple_health.record_prompt_shown(dt.date(2026, 1, 12))
            apple_health.record_user_choice("deferred", today=dt.date(2026, 1, 12))
            apple_health.record_connected(dt.date(2026, 1, 12))
        finally:
            state.write_private_json = original
        self.assertEqual(held, [True, True, True])
        marks = json.loads((pathlib.Path(self._tmp.name) / "onboarding.json").read_text(encoding="utf-8"))
        self.assertEqual(marks["garmin_key_saved"], 1)
        self.assertEqual(marks["apple_health"]["prompted_count"], 1)

    def test_cli_morning_preview_and_apple_health_subcommands(self):
        ah_file = self._write_json("ah_cli.json", {
            "workouts": [{
                "workout_type": "traditionalStrengthTraining",
                "start_datetime": "2026-01-09 12:00:00",
                "end_datetime": "2026-01-09 13:00:00",
                "timezone": "Asia/Taipei",
            }],
            "body_composition": [{"date": "2026-01-09", "body_mass_kg": 84.5, "body_fat_pct": 22.7}],
        })
        # Before connecting: weekly review invites connection when host reports available
        res = cli.dispatch(cli.parse_args([
            "apple-health", "status", "--host-status", "available", "--weekly-review",
            "--tz", "Asia/Taipei", "--now", "2026-01-10T08:30:00",
        ]))
        self.assertTrue(res["should_prompt"])
        self.assertIn("Apple Health", res["prompt"])

        # Passing --apple-health in morning --preview attaches enrichment and marks connected
        preview = cli.dispatch(
            cli.parse_args([
                "morning", "--preview", "--tz", "Asia/Taipei", "--now", "2026-01-10T08:30:00",
                "--apple-health", ah_file,
            ]),
            garmin_factory=lambda: _sample_garmin_fixture(),
        )
        self.assertIn("apple_health", preview)
        self.assertEqual(len(preview["apple_health"]["external_activities"]), 1)

        # After auto-connect, weekly review no longer prompts
        after = cli.dispatch(cli.parse_args([
            "apple-health", "status", "--host-status", "available", "--weekly-review",
            "--tz", "Asia/Taipei", "--now", "2026-01-10T08:30:00",
        ]))
        self.assertFalse(after["should_prompt"])
        self.assertEqual(after["saved_status"], "connected")

    def test_weekly_review_attaches_apple_health_prompt_and_enrichment(self):
        import orchestrator as orch
        import submit as sub

        # Monday 2026-01-12 with 7 nights in last week (2026-01-05..2026-01-11)
        monday = "2026-01-12T08:30:00"
        nights = [support.night(f"2026-01-{d:02d}", 420) for d in range(5, 12)] + [
            support.night("2026-01-12", 420, start="2026-01-12T00:30:00", end="2026-01-12T07:30:00")]
        garmin_data = {
            "hrv": {"hrvSummary": {"calendarDate": "2026-01-12", "lastNightAvg": 70, "weeklyAvg": 72,
                                   "baseline": {"balancedLow": 65, "balancedUpper": 85}, "status": "BALANCED",
                                   "createTimeStamp": "2026-01-12T00:30:00.0"}},
            "sleep_nights": nights,
            "heart_rate": {"calendarDate": "2026-01-12", "restingHeartRate": 50, "lastSevenDaysAvgRestingHeartRate": 50},
            "spo2": {"calendarDate": "2026-01-12", "avgSleepSpO2": 96},
            "summary": [{"calendarDate": "2026-01-12", "totalSteps": 2000, "dailyStepGoal": 8000,
                         "bodyBattery": {"latestValue": 80, "chargedValue": 60}}],
            "activities": [],
        }
        # 1. Host reports available (not connected yet) -> weekly_review carries apple_health_prompt
        opts = orch.Options(channel="chat", tz="Asia/Taipei", trigger="timer",
                            apple_health_status="available", lang="zht")
        ctx = orch.Context(opts, monday, garmin_factory=lambda: garmin_client.FixtureGarmin(garmin_data))
        facts = ev.morning(ctx.garmin, ctx.tz, ctx.now, apple_health_status="available")
        rev = orch.weekly_review(ctx, facts)
        self.assertIsNotNone(rev)
        self.assertIn("apple_health_prompt", rev)
        self.assertNotIn("apple_health", rev)

        # Delivering the review records prompted_count=1 automatically
        sub.followed_morning({"for_date": "2026-01-12", "evidence": {"weekly_review": rev}}, "delivered")
        self.assertEqual(apple_health.load_state()["prompted_count"], 1)
        self.assertEqual(apple_health.load_state()["last_prompted_date"], "2026-01-12")

        # 2. When Apple Health data is passed -> weekly_review carries enrichment and no prompt
        ah_file = self._write_json("ah_week.json", {
            "body_composition": [
                {"date": "2026-01-06", "body_mass_kg": 85.0},
                {"date": "2026-01-11", "body_mass_kg": 84.2},
            ],
        })
        state.chat_ledger().clear()
        state.write_private_json(state.state_dir() / "chat.json", {})
        opts2 = orch.Options(channel="chat", tz="Asia/Taipei", trigger="timer",
                             apple_health=ah_file, lang="zht")
        ctx2 = orch.Context(opts2, monday, garmin_factory=lambda: garmin_client.FixtureGarmin(garmin_data))
        facts2 = ev.morning(ctx2.garmin, ctx2.tz, ctx2.now, apple_health_path=ah_file)
        rev2 = orch.weekly_review(ctx2, facts2)
        self.assertIsNotNone(rev2)
        self.assertIn("apple_health", rev2)
        self.assertNotIn("apple_health_prompt", rev2)
        self.assertEqual(rev2["apple_health"]["body_composition"]["trend_7d"]["delta_kg"], -0.8)


class _CountingGarmin(garmin_client.FixtureGarmin):
    """The sample fixture, recording each activities read; fail=True makes every read fail."""

    def __init__(self, activities, fail=False):
        super().__init__(_sample_garmin_fixture(activities)._data)
        self.activity_reads, self.fail = [], fail

    def activities(self, start_date, end_date, start=0, limit=garmin_client.ACTIVITY_PAGE_LIMIT):
        self.activity_reads.append((start_date, end_date))
        if self.fail:
            raise ev.errors.BriefError(ev.errors.RATE_LIMIT, "429")
        return super().activities(start_date, end_date, start, limit)


class CompareWindowTests(unittest.TestCase):
    """An Apple Health workout is external only where Garmin activities were actually read."""

    # Garmin copies written into Apple Health without a source field, plus one gym session.
    GARMIN = [_garmin_activity("2026-01-06 07:00:00", 40, "running", 7),
              _garmin_activity("2026-01-09 17:30:00", 45, "running", 8)]
    AH = {"workouts": [
        {"workout_type": "running", "start_datetime": "2026-01-06 07:01:00", "end_datetime": "2026-01-06 07:41:00"},
        {"workout_type": "running", "start_datetime": "2026-01-09 17:31:00", "end_datetime": "2026-01-09 18:16:00"},
        {"workout_type": "traditionalStrengthTraining", "start_datetime": "2026-01-09 12:00:00",
         "end_datetime": "2026-01-09 13:00:00"},
    ]}

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="pacepal-ah-")
        self.addCleanup(self._tmp.cleanup)
        old_state = state.os.environ.get("GARMIN_BRIEF_STATE_DIR")
        state.os.environ["GARMIN_BRIEF_STATE_DIR"] = self._tmp.name

        def restore():
            if old_state is None:
                state.os.environ.pop("GARMIN_BRIEF_STATE_DIR", None)
            else:
                state.os.environ["GARMIN_BRIEF_STATE_DIR"] = old_state
        self.addCleanup(restore)
        self.path = pathlib.Path(self._tmp.name) / "ah.json"
        self.path.write_text(json.dumps(self.AH), encoding="utf-8")

    def garmin_only_reads(self):
        garmin = _CountingGarmin(self.GARMIN)
        ev.morning(garmin, TZ, NOW)
        return len(garmin.activity_reads)

    def test_failed_garmin_read_reports_nothing_as_external(self):
        garmin = _CountingGarmin(self.GARMIN, fail=True)
        facts = ev.morning(garmin, TZ, NOW, apple_health_path=str(self.path))
        self.assertEqual(facts["apple_health"]["external_activities"], [])
        self.assertEqual(facts["apple_health"]["external_workouts_7d"], [])
        self.assertEqual(facts["apple_health"]["workouts_not_compared"], 3)

    def test_week_is_compared_through_the_training_load_read_without_extra_requests(self):
        garmin = _CountingGarmin(self.GARMIN)
        block = ev.morning(garmin, TZ, NOW, apple_health_path=str(self.path))["apple_health"]
        self.assertEqual([w["type"] for w in block["external_workouts_7d"]], ["traditionalStrengthTraining"])
        self.assertEqual((block["deduped_workouts"], block["workouts_not_compared"]), (2, 0))
        self.assertEqual(len(garmin.activity_reads), self.garmin_only_reads())

    def test_failed_training_load_read_compares_only_yesterday_and_today(self):
        class HistoryFails(_CountingGarmin):
            def activities(self, start_date, end_date, start=0, limit=garmin_client.ACTIVITY_PAGE_LIMIT):
                if start_date != "2026-01-09":
                    raise ev.errors.BriefError(ev.errors.RATE_LIMIT, "429")
                return super().activities(start_date, end_date, start, limit)

        block = ev.morning(HistoryFails(self.GARMIN), TZ, NOW, apple_health_path=str(self.path))["apple_health"]
        self.assertEqual([w["type"] for w in block["external_workouts_7d"]], ["traditionalStrengthTraining"])
        self.assertEqual(block["workouts_not_compared"], 1)

class PrivacyGuideTests(unittest.TestCase):
    """Apple Health reasons stay in chat: card text goes through Wrist Bridge to the watch."""

    REFS = pathlib.Path(__file__).resolve().parent.parent / "references"

    def test_guides_keep_apple_health_reasons_off_the_card_and_delete_the_file(self):
        guide = " ".join((self.REFS / "apple-health.md").read_text(encoding="utf-8").split())
        cards = " ".join((self.REFS / "cards.md").read_text(encoding="utf-8").split())
        self.assertNotIn("explanation in `detail`", guide)
        self.assertIn("stay in chat. No card field states them", guide)
        self.assertIn("Delete the file once the run returns", guide)
        self.assertIn("Apple Health values and the reasons drawn from them stay off the card", cards)


class EvalGuideTests(unittest.TestCase):
    def test_readme_names_the_scenario_that_moves_the_review_day(self):
        root = pathlib.Path(__file__).resolve().parent.parent / "evals"
        source = (root / "ppeval" / "scenarios.py").read_text(encoding="utf-8")
        marker = source.index("GARMIN_BRIEF_REVIEW_WEEKDAY")
        scenario = re.findall(r'"(\d{2})-[a-z0-9-]+"', source[:marker])[-1]
        readme = " ".join((root / "README.md").read_text(encoding="utf-8").split())
        self.assertIn(f"scenario {scenario} sets `GARMIN_BRIEF_REVIEW_WEEKDAY`", readme)


HOSTILE_PAYLOADS = (
    {"workouts": [{"start": "2026-01-09T10:00:00", "duration_sec": 1e300}]},
    {"workouts": [{"start": "2026-01-09T10:00:00", "timezone": "../x"}]},
    {"workouts": [{"start": "0001-01-01T00:00:00+14:00", "duration_sec": 600}]},
    {"workouts": [{"start": "9999-12-31T23:59-12:00", "duration_sec": 600}]},
    {"workouts": [{"start": "9999-12-31T23:59:00", "duration_sec": 600000}]},
)


class HostileFileTests(unittest.TestCase):
    def test_parsers_skip_overflowing_values_instead_of_raising(self):
        for payload in HOSTILE_PAYLOADS:
            with self.subTest(payload=payload):
                _, ext_7d, _, _ = apple_health.dedupe_workouts(payload["workouts"], [], TZ, NOW)
                self.assertTrue(all(w["minutes"] is None for w in ext_7d))
        huge = [{"startTimeLocal": "2026-01-09 10:00:00", "elapsedDuration": 1e300},
                {"startTimeLocal": "9999-12-31 23:59:00", "duration": 600000}]
        self.assertEqual(len(apple_health.garmin_intervals(huge, TZ)), 1)

    def test_enrichment_error_leaves_garmin_facts_and_adds_a_note(self):
        base = ev.morning(_sample_garmin_fixture(), TZ, NOW)
        original = apple_health.build_enrichment
        apple_health.build_enrichment = lambda *a, **k: 1 / 0
        try:
            with tempfile.TemporaryDirectory() as tmp:
                path = pathlib.Path(tmp) / "ah.json"
                path.write_text(json.dumps({"gait": []}), encoding="utf-8")
                facts = ev.morning(_sample_garmin_fixture(), TZ, NOW, apple_health_path=str(path))
        finally:
            apple_health.build_enrichment = original
        self.assertNotIn("apple_health", facts)
        self.assertEqual(facts["apple_health_note"], apple_health.NOTE_FAILED)
        self.assertEqual(base["recovery_score"], facts["recovery_score"])
        self.assertEqual(base["overnight_deviation"], facts["overnight_deviation"])


class InputLimitTests(unittest.TestCase):
    def test_refuses_devices_pipes_and_oversized_files_without_reading_them(self):
        import os
        import threading
        with tempfile.TemporaryDirectory() as tmp:
            fifo = pathlib.Path(tmp) / "pipe"
            os.mkfifo(fifo)
            big = pathlib.Path(tmp) / "big.json"
            big.write_text('{"gait": [], "pad": "' + "x" * apple_health.MAX_FILE_BYTES + '"}', encoding="utf-8")
            results = {}

            def load_all():
                for name in ("/dev/zero", str(fifo), str(big)):
                    results[name] = apple_health.load_payload(name)
            worker = threading.Thread(target=load_all, daemon=True)
            worker.start()
            worker.join(10)
            self.assertFalse(worker.is_alive(), "load_payload kept reading")
            self.assertEqual(list(results.values()), [None, None, None])

    def test_drops_implausible_values_and_caps_workout_type(self):
        ext_card, _, _, _ = apple_health.dedupe_workouts([{
            "workout_type": "x" * 5000, "start_datetime": "2026-01-09 12:00:00",
            "end_datetime": "2026-01-09 13:00:00", "hr_average_bpm": -80, "avg_hr": 120, "hr_max_bpm": 999,
            "energy_burned_kcal": -5, "distance_meters": -100}], [], TZ, NOW)
        workout = ext_card[0]
        self.assertEqual(len(workout["type"]), apple_health.MAX_TYPE_CHARS)
        self.assertEqual((workout["avg_hr"], workout["max_hr"], workout["energy_kcal"], workout["distance_m"]),
                         (120.0, None, None, None))
        payload = {
            "body_composition": [{"date": "2026-01-09", "body_mass_kg": -84.0, "body_fat_pct": 150.0, "bmi": 0.5}],
            "gait": [{"date": "2026-01-09", "walking_asymmetry_pct": -3.0, "walking_steadiness_pct": 400.0}],
        }
        self.assertIsNone(apple_health.summarize_body_composition(payload, NOW.date()))
        self.assertIsNone(apple_health.summarize_gait(payload, NOW.date()))
        payload["body_composition"][0]["lean_body_mass_kg"] = 62.0
        latest = apple_health.summarize_body_composition(payload, NOW.date())["latest"]
        self.assertEqual((latest["body_mass_kg"], latest["body_fat_pct"], latest["lean_body_mass_kg"]), (None, None, 62.0))

    def test_garmin_gmt_start_is_read_as_utc(self):
        garmin = [{"activityId": 9, "startTimeGMT": "2026-01-09 09:30:00", "duration": 2700}]
        workout = {"workout_type": "running", "start_datetime": "2026-01-09 17:31:00",
                   "end_datetime": "2026-01-09 18:16:00", "timezone": "Asia/Taipei"}
        ext_card, _, deduped, _ = apple_health.dedupe_workouts([workout], garmin, TZ, NOW)
        self.assertEqual((ext_card, deduped), ([], 1))


class HostileFileRunTests(support.CliCase):
    def test_run_morning_publishes_the_garmin_card_with_a_hostile_file(self):
        for i, payload in enumerate(HOSTILE_PAYLOADS):
            with self.subTest(payload=payload):
                path = self.root / f"ah{i}.json"
                path.write_text(json.dumps(payload), encoding="utf-8")
                code, out = self.call("run", "morning", *support.JOB, "--channel", "watch", "--trigger", "cron",
                                      "--tz", support.TZ, "--now", f"{support.DAY}T08:00",
                                      "--apple-health", str(path),
                                      garmin=support.FakeGarmin(), bridge=support.FakeBridge())
                self.assertEqual(code, 0, out)
                self.assertNotEqual(out.get("kind"), "error", out)
                self.assertIn("morning_card", [t["kind"] for t in out.get("tasks", [])])


if __name__ == "__main__":
    unittest.main()
