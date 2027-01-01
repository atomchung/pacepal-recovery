"""Behaviour tests for the brief.py commands on synthetic data (no network, no real account)."""
import base64
import datetime as dt
import hashlib
import http.server
import io
import json
import os
import threading
import time
import unittest
from unittest.mock import patch
import urllib.error
from zoneinfo import ZoneInfo

import support
from support import (DAY, NIGHTS, NIGHTS_BEFORE_SYNC, READY_HRV, SAMPLE_FIXTURE, TZ, FakeBridge, FakeGarmin,
                     assert_card_valid, load_limits, night, workout)

import bridge_client  # noqa: E402
import cards  # noqa: E402
import cli  # noqa: E402
import coach  # noqa: E402
import errors  # noqa: E402
import recovery_score  # noqa: E402
import evidence  # noqa: E402
import garmin_client  # noqa: E402
import http_client  # noqa: E402
import onboarding  # noqa: E402
import state  # noqa: E402

CONFIG, AUTH, RATE, TRANSIENT = (errors.exit_code(k) for k in (errors.CONFIG, errors.AUTH, errors.RATE_LIMIT,
                                                               errors.TRANSIENT))
NOT_READY, NOTHING = errors.exit_code(errors.NOT_READY), errors.exit_code(errors.NOTHING_TO_DO)
AT_9 = ("--tz", TZ, "--now", f"{DAY}T09:00")


def jwt(hours=24):
    payload = base64.urlsafe_b64encode(json.dumps({"exp": time.time() + hours * 3600}).encode()).decode().rstrip("=")
    return f"h.{payload}.s"


class Response(io.BytesIO):
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def http_error(req, code, body=b"{}", headers=None):
    return urllib.error.HTTPError(req.full_url, code, "x", headers or {}, io.BytesIO(body))


def valid_status(**extra):
    return {"paired": True, "contract_version": 3, "cards": {"morning": None, "day": None, "bedtime": None},
            "checkins": {"morning": None, "day": None, "bedtime": None},
            "slot_revisions": {"morning": 0, "day": 0, "bedtime": 0}, "activity_receipts": [], **extra}


class Case(support.CliCase):
    """CliCase with the morning and workout steps these tests repeat."""

    def prepared(self, *argv, **kwargs):
        """Run a prepare command and return its single task."""
        return self.task(self.ok(*argv, **kwargs))

    def morning_task(self, *extra, now=f"{DAY}T09:00", **kwargs):
        return self.prepared("morning", "--channel", "watch", "--tz", TZ, "--now", now, *extra, **kwargs)

    def publish_morning(self, answer, *extra, now=f"{DAY}T09:00", bridge=None, garmin=None):
        """Prepare today's morning card and submit answer; returns (code, output, bridge).

        An answer's recovery_score stands for the program's score: it is pinned and left out of the answer."""
        if "recovery_score" in answer:
            answer = dict(answer)
            self.pin_score(answer.pop("recovery_score"))
        bridge = bridge or FakeBridge()
        task = self.morning_task(*extra, now=now, bridge=bridge, garmin=garmin)
        code, out = self.submit(task, answer, now=now, bridge=bridge, garmin=garmin)
        return code, out, bridge

    def error_kind(self, out):
        return out["error"]["kind"]


class MorningEvidenceTest(Case):
    def test_preview_is_on_demand_with_full_baselines_and_preserves_daily_delivery(self):
        args = ("--tz", TZ, "--now", f"{DAY}T08:00")
        preview = self.ok("morning", "--preview", *args)
        self.assertEqual((preview["kind"], preview["status"], preview["date"], preview["timezone"]),
                         ("morning", "ready", DAY, TZ))
        self.assertEqual((preview["sleep"]["minutes"], preview["hrv"]["last_night"], preview["resting_hr"]["today"]),
                         (360, 70, 50))
        self.assertIn("balanced_low", preview["hrv"])
        self.assertIn("personal_training_load", preview)
        self.assertFalse(preview["overnight_upload_pending"])
        self.assertEqual(self.ok("morning", "--preview", *args), dict(preview, requests=preview["requests"] * 2))
        # The preview marks nothing: the chat summary is still handed out, and only its submit closes the day.
        task = self.prepared("morning", "--channel", "chat", *args)
        self.assertEqual(task["kind"], "morning_chat")
        self.assertEqual(self.submit(task, {"decision": "delivered", "message": "Recovery looks fine."})[0], 0)
        self.assertEqual(self.call("morning", "--channel", "chat", *args)[0], NOTHING)

    def test_preview_distinguishes_service_choice_from_a_watch_attempt(self):
        for channel in ("chat", "watch", None):
            with self.subTest(channel=channel), patch.object(
                    cli.services, "saved_setup", return_value={"channel": channel} if channel else None):
                result = self.ok("morning", "--preview", *AT_9)
                delivery = result["delivery"]
                self.assertEqual(delivery["selected_channel"], channel)
                self.assertIs(delivery["watch_update_attempted"], False)
                self.assertEqual("Chat only" in delivery["guide"], channel == "chat")
                self.assertEqual("morning --refresh" in delivery["guide"], channel == "watch")

    def test_saved_note_does_not_claim_to_update_or_check_a_watch(self):
        with patch.object(cli.services, "saved_setup", return_value={"channel": "chat"}):
            note = self.ok("context", "add", "--kind", "injury", "--words", "腳踝扭傷", *AT_9)
            self.assertEqual(note["delivery"]["selected_channel"], "chat")
            self.assertIs(note["delivery"]["watch_update_attempted"], False)
            changed = self.ok("context", "replace", note["fact"]["id"], "--kind", "injury",
                              "--words", "左腳踝扭傷", *AT_9)
            self.assertEqual(note["delivery"], changed["delivery"])

    def test_preview_reports_current_measurements_without_guessing_why_data_is_missing(self):
        stale = {"hrvSummary": dict(READY_HRV["hrvSummary"], calendarDate="2026-01-09")}
        for nights, sleep, rhr in [(NIGHTS, 360, {"restingHeartRate": 50}), (NIGHTS_BEFORE_SYNC, None, {})]:
            with self.subTest(sleep=sleep):
                preview = self.ok("morning", "--preview", "--tz", TZ, "--now", f"{DAY}T08:00",
                                  garmin=FakeGarmin(hrv=stale, nights=nights, rhr=rhr))
                self.assertEqual((preview["sleep"]["minutes"], preview["hrv"]["last_night"],
                                  preview["resting_hr"]["today"]), (sleep, None, rhr.get("restingHeartRate")))

    def test_preview_rejects_delivery_flags_before_contacting_services(self):
        def no_garmin():
            raise AssertionError("Garmin must not be read")
        for flags in [("--channel", "watch"), ("--withdraw",), ("--force",)]:
            with self.subTest(flags=flags):
                code, out = self.call("morning", "--preview", "--tz", TZ, *flags, garmin=no_garmin)
                self.assertEqual((code, self.error_kind(out)), (CONFIG, errors.CONFIG))

    def test_chat_morning_waits_for_a_usual_wearers_sleep_until_the_cutoff(self):
        missing = FakeGarmin(hrv={"hrvSummary": None}, nights=NIGHTS_BEFORE_SYNC)
        for clock in ("08:00", "17:54:59"):
            code, out = self.call("morning", "--channel", "chat", "--tz", TZ, "--now", f"{DAY}T{clock}", garmin=missing)
            self.assertEqual((code, out["status"]), (NOT_READY, "awaiting_sleep"))
        code, out = self.call("morning", "--channel", "chat", "--tz", TZ, "--now", f"{DAY}T17:55", garmin=missing)
        self.assertEqual((code, out["status"]), (NOTHING, "sleep_missing"))
        code, out = self.call("morning", "--channel", "chat", "--tz", TZ, "--now", f"{DAY}T18:20")
        self.assertEqual((code, out["status"]), (NOTHING, "already_sent"))

    def test_morning_ready_from_sleep_when_hrv_missing(self):
        stale = json.loads(json.dumps(READY_HRV))
        stale["hrvSummary"].update(calendarDate="2026-01-09", createTimeStamp="2026-01-09T00:30:00.0")
        for name, payload in (("empty body", None), ("no summary", {"hrvSummary": None}), ("yesterday's", stale)):
            with self.subTest(hrv=name):
                out = self.ok("morning", "--preview", *AT_9, garmin=FakeGarmin(hrv=payload))
                self.assertEqual(out["status"], "ready")
                self.assertEqual(out["hrv"], {"last_night": None, "weekly_avg": None, "balanced_low": None,
                                              "balanced_high": None, "status": None})
                self.assertEqual((out["data_arrived"], out["minutes_after_wake"]), (None, None))
                self.assertEqual((out["sleep"]["minutes"], out["sleep"]["end"]), (360, "06:30"))
                self.assertFalse(out["coverage"]["hrv"])
        # A sleep end time alone also counts as last night's sleep having arrived.
        end_only = NIGHTS_BEFORE_SYNC + [dict(NIGHTS[-1], sleepTimeSeconds=None)]
        out = self.ok("morning", "--preview", *AT_9, garmin=FakeGarmin(hrv={"hrvSummary": None}, nights=end_only))
        self.assertEqual((out["status"], out["sleep"]["end"], out["overnight_upload_pending"]), ("ready", "06:30", False))

    def test_morning_without_usual_sleep_reports_at_once_without_partial_readings(self):
        placeholder = dict(NIGHTS[-1], sleepTimeSeconds=None, sleepEndTimestampLocal=None)
        missing = FakeGarmin(hrv={"hrvSummary": None}, nights=NIGHTS_BEFORE_SYNC[-3:] + [placeholder])
        task = self.prepared("morning", "--channel", "chat", "--tz", TZ, "--now", f"{DAY}T07:05", garmin=missing)
        out = task["evidence"]
        self.assertEqual((out["status"], out["hrv"]["last_night"]), ("ready", None))
        self.assertEqual((out["sleep"]["recorded_prev_7"], out["overnight_upload_pending"]), (3, True))
        self.assertEqual((out["resting_hr"]["today"], out["resting_hr"]["avg_7d"]), (None, 48))
        self.assertEqual(out["body_battery"], {"now": None, "charged_today": None})
        self.assertFalse(out["coverage"]["resting_hr"])

    def test_chat_empty_read_can_retry_and_an_error_does_not_consume_the_day(self):
        source = garmin_client.FixtureGarmin({})
        args = ("morning", "--channel", "chat", "--tz", TZ, "--now", f"{DAY}T11:15")
        code, out = self.call(*args, garmin=lambda: source)
        self.assertEqual((code, out["status"]), (NOT_READY, "awaiting_data"))
        broken = FakeGarmin()
        with patch.object(broken, "heart_rate", side_effect=errors.BriefError(errors.TRANSIENT, "network failure")):
            code, out = self.call(*args, garmin=broken)
        self.assertEqual((code, self.error_kind(out), out["error"]["retryable"]), (TRANSIENT, errors.TRANSIENT, True))
        self.assertFalse(state.chat_delivered(DAY, "morning"))
        task = self.prepared(*args)
        self.assertFalse(state.chat_delivered(DAY, "morning"))
        self.ok("submit", "--task", task["task_id"], stdin={"message": "Recovery looks fine."})
        self.assertTrue(state.chat_delivered(DAY, "morning"))

    def test_morning_ready_facts(self):
        out = self.ok("morning", "--preview", *AT_9)
        self.assertEqual(out["status"], "ready")
        self.assertEqual((out["sleep"]["minutes"], out["sleep"]["need_minutes"], out["sleep"]["shortfall_minutes"]),
                         (360, 450, 90))
        self.assertNotIn("sleep_debt_7d_minutes", out)
        self.assertEqual((out["data_arrived"], out["minutes_after_wake"]), ("08:30", 120))

    def test_morning_reports_hrv_without_prescribing_a_decision(self):
        low = json.loads(json.dumps(READY_HRV))
        low["hrvSummary"]["lastNightAvg"] = 60
        out = self.ok("morning", "--preview", *AT_9, garmin=FakeGarmin(hrv=low))
        self.assertEqual(out["hrv"]["last_night"], 60)
        self.assertNotIn("hint", out)

    def test_fixed_offset_timezone_matches_iana_name(self):
        out = self.ok("morning", "--preview", "--tz", "+08:00", "--now", f"{DAY}T09:00")
        self.assertEqual((out["data_arrived"], out["timezone"]), ("08:30", "+08:00"))

    def test_missing_timezone_is_a_config_error(self):
        code, out = self.call("morning", "--preview", "--now", f"{DAY}T09:00")
        self.assertEqual((code, out["status"], self.error_kind(out), out["error"]["retryable"]),
                         (CONFIG, "error", errors.CONFIG, False))

    def test_missing_recovery_measurements_have_no_comparison(self):
        coverage = evidence.recovery_coverage(
            sleep={"minutes": None, "need_minutes": None},
            hrv={"last_night": None, "balanced_low": None, "status": None},
            rhr={"today": None, "avg_7d": None},
            resp={"last_night": None, "avg_prev_7": None, "valid_days": 0})
        self.assertEqual(coverage, {"hrv": False, "resting_hr": False, "sleep": False, "respiration": False})

    def test_respiration_average_needs_five_valid_nights(self):
        for valid, avg in ((4, None), (5, 14.0)):
            with self.subTest(valid=valid):
                nights = [night(f"2026-01-{d:02d}", 450, resp=(14.0 if d < 3 + valid else None)) for d in range(3, 10)]
                nights.append(night(DAY, 450, resp=16.0, start=f"{DAY}T00:00:00", end=f"{DAY}T07:30:00"))
                out = self.ok("morning", "--preview", *AT_9, garmin=FakeGarmin(nights=nights))
                self.assertEqual((out["respiration"]["valid_days"], out["respiration"]["avg_prev_7"]), (valid, avg))
                self.assertEqual(out["coverage"]["respiration"], avg is not None)

    def test_morning_yesterday_activities_and_graceful_fallback(self):
        acts = [
            {"activityId": 1, "activityName": "Easy Run", "activityType": {"typeKey": "running"},
             "startTimeLocal": "2026-01-09 07:00:00", "duration": 2700, "averageHR": 145, "activityTrainingLoad": 68},
            {"activityId": 2, "activityName": "Core", "activityType": {"typeKey": "strength_training"},
             "startTimeLocal": "2026-01-09 19:00:00", "duration": 1200, "averageHR": 110, "activityTrainingLoad": 20},
        ]
        out = self.ok("morning", "--preview", *AT_9, garmin=FakeGarmin(acts=acts))
        self.assertTrue(out["activities_complete"])
        self.assertEqual(out["yesterday_workout_minutes"], 65)
        self.assertEqual(out["yesterday_activities"][0], {"type": "running", "minutes": 45, "avg_hr": 145, "training_load": 68})
        failing = FakeGarmin(activities_error=errors.BriefError(errors.TRANSIENT, "unavailable"))
        out = self.ok("morning", "--preview", *AT_9, garmin=failing)
        self.assertEqual((out["activities_complete"], out["yesterday_workout_minutes"], out["yesterday_activities"]),
                         (False, None, []))

    def test_a_full_activity_page_is_read_again_before_the_day_counts_as_complete(self):
        many = [{"activityId": i, "activityType": {"typeKey": "walking"}, "startTimeLocal": "2026-01-09 08:00:00",
                 "duration": 600} for i in range(20)]
        out = self.ok("morning", "--preview", *AT_9, garmin=FakeGarmin(acts=many))
        self.assertTrue(out["activities_complete"])
        self.assertEqual(out["yesterday_workout_minutes"], 200)

    def test_absent_activity_response_cannot_establish_zero_load(self):
        class NoData:
            def activities(self, *args, **kwargs):
                return {"message": "unavailable"}

        now = dt.datetime(2026, 1, 10, 9, tzinfo=ZoneInfo(TZ))
        yesterday, _, complete, today = evidence.fetch_morning_activities(NoData(), now.tzinfo, now)
        self.assertEqual(today, [])
        facts = evidence.personal_training_load(NoData(), dt.date(2026, 1, 10), yesterday, complete)
        self.assertFalse(complete)
        self.assertIsNone(facts["yesterday_load"])
        self.assertFalse(facts["history_complete"])
        self.assertIsNone(facts["recorded_days_by_activity"])

    def test_activity_mix_counts_distinct_recorded_days_without_requiring_load(self):
        acts = [{"startTimeLocal": "2026-01-" + day + " 08:00:00", "activityType": {"typeKey": kind}}
                for day, kind in [("07", "running"), ("07", "running"), ("06", "running"),
                                  ("06", "strength_training"), ("05", None), ("09", "walking")]]
        history = evidence.personal_training_load(FakeGarmin(acts=acts), dt.date(2026, 1, 10), [], True)
        self.assertEqual(history["recorded_days_by_activity"], {"running": 2, "strength_training": 1})
        self.assertIsNone(history["median_training_day_load"])

    def test_training_load_compares_only_complete_recorded_training_days(self):
        acts = [{"startTimeLocal": "2026-01-07 08:00:00", "activityTrainingLoad": 30},
                {"startTimeLocal": "2026-01-07 18:00:00", "activityTrainingLoad": 40},
                {"startTimeLocal": "2026-01-06 08:00:00", "activityTrainingLoad": 90},
                {"startTimeLocal": "2026-01-05 08:00:00"}]
        history = evidence.personal_training_load(FakeGarmin(acts=acts), dt.date(2026, 1, 10),
                                                  [{"training_load": 4}, {"training_load": 96}], True)
        self.assertEqual(history["days_with_load"], 2)
        self.assertEqual(history["median_training_day_load"], 80)
        self.assertEqual(history["yesterday_load"], 100)

    def test_preview_and_the_morning_task_share_the_same_evidence(self):
        session = {"date": DAY, "sport": "run", "intensity": "easy", "title": "Easy run", "watch_plan": "30 minutes easy"}
        plan_path = self.root / "accepted.json"
        plan_path.write_text(json.dumps({"version": 1, "sessions": [session]}))
        preview = self.ok("morning", "--preview", *AT_9, "--plan", str(plan_path))
        task = self.morning_task("--plan", str(plan_path))
        for key in ("coverage", "personal_training_load", "hrv", "planned_sessions"):
            self.assertEqual(preview[key], task["evidence"][key])
        self.assertEqual(preview["planned_sessions"][0]["title"], "Easy run")
        self.assertEqual(self.bridge.put_calls, [])


class BedtimeTest(Case):
    def test_chat_bedtime_waits_then_is_due(self):
        code, out = self.call("bedtime", "--channel", "chat", "--tz", TZ, "--wake", "07:30", "--now", f"{DAY}T22:29")
        self.assertEqual((code, out["status"], out["remind_at"]), (NOT_READY, "not_due", "22:30"))
        task = self.prepared("bedtime", "--channel", "chat", "--tz", TZ, "--wake", "07:30", "--now", f"{DAY}T22:40")
        facts = task["evidence"]
        self.assertEqual((task["kind"], facts["need_minutes"], facts["in_bed_by"], facts["remind_at"]),
                         ("bedtime_chat", 460, "23:30", "22:30"))  # capped 60min before the 00:30 habit
        self.ok("submit", "--task", task["task_id"], stdin={"decision": "delivered", "message": "In bed by 23:30."})
        code, out = self.call("bedtime", "--channel", "chat", "--tz", TZ, "--now", f"{DAY}T22:45")
        self.assertEqual((code, out["status"]), (NOTHING, "already_sent"))
        # A new wake time for tonight sizes the reminder again and delivers it again.
        again = self.prepared("bedtime", "--channel", "chat", "--tz", TZ, "--wake", "06:30", "--now", f"{DAY}T22:50")
        self.assertEqual((again["evidence"]["wake"], again["evidence"]["wake_source"]), ("06:30", "tonight_override"))

    def test_chat_bedtime_after_midnight_belongs_to_previous_evening(self):
        task = self.prepared("bedtime", "--channel", "chat", "--tz", TZ, "--wake", "07:30", "--now", "2026-01-11T00:10")
        self.assertEqual((task["for_date"], task["evidence"]["night_of"]), (DAY, DAY))

    def test_bedtime_defaults_to_garmin_optimal_window(self):
        # No recorded night has an end time, so there is no usual wake to use.
        garmin = FakeGarmin(nights=[night(f"2026-01-{d:02d}", 420) for d in range(3, 11)])
        out = self.ok("bedtime", "--preview", "--tz", TZ, "--now", f"{DAY}T23:00", garmin=garmin)
        self.assertEqual((out["wake"], out["wake_source"]), ("07:30", "garmin_optimal_window"))

    def test_bedtime_waits_for_a_stale_night_only_until_the_morning_cutoff(self):
        stale = FakeGarmin(nights=[night(f"2026-01-{d:02d}", 420) for d in range(3, 10)])
        code, out = self.call("bedtime", "--preview", "--tz", TZ, "--wake", "07:30", "--now", f"{DAY}T17:50", garmin=stale)
        self.assertEqual((code, out["status"]), (NOT_READY, "not_synced"))
        out = self.ok("bedtime", "--preview", "--tz", TZ, "--wake", "07:30", "--now", f"{DAY}T17:55", garmin=stale)
        self.assertEqual((out["status"], out["sleep_basis"], out["need_minutes"]), ("due", "usual", 450))

    def test_circular_median_across_midnight(self):
        med = evidence.circular_median_minutes([23 * 60 + 30, 23 * 60 + 50, 10, 30])
        self.assertEqual(evidence.format_minutes_hhmm(med), "00:00")
        self.assertEqual(evidence.format_minutes_hhmm(evidence.circular_median_minutes([1410, 30])), "00:00")
        outlier = evidence.circular_median_minutes([23 * 60, 23 * 60 + 10, 23 * 60 + 20, 2 * 60])
        self.assertEqual(evidence.format_minutes_hhmm(outlier), "23:15")
        self.assertEqual(evidence.circular_earlier_minutes(15, 23 * 60 + 30), 45)
        self.assertEqual(evidence.circular_earlier_minutes(23 * 60 + 30, 0), -30)

    def test_bedtime_14_nights_and_habit_metrics(self):
        starts = ["2025-12-27T23:30:00", "2025-12-28T23:50:00", "2025-12-30T00:10:00", "2025-12-31T00:30:00",
                  "2025-12-31T23:30:00", "2026-01-01T23:50:00", "2026-01-03T00:10:00", "2026-01-04T00:30:00",
                  "2026-01-04T23:30:00", "2026-01-05T23:50:00", "2026-01-07T00:10:00", "2026-01-08T00:30:00",
                  "2026-01-08T23:30:00", "2026-01-10T00:30:00"]
        nights_14 = []
        for i, start in enumerate(starts):
            day = (dt.date(2025, 12, 28) + dt.timedelta(days=i)).isoformat()
            item = night(day, 440, need=450, next_need=480, start=start, end=f"{day}T07:20:00")
            item["nextSleepNeed"]["baseline"] = 450
            nights_14.append(item)
        garmin = FakeGarmin(nights=nights_14)
        out = self.ok("bedtime", "--preview", "--tz", TZ, "--wake", "07:30", "--now", f"{DAY}T22:55", garmin=garmin)
        self.assertEqual(garmin.sleep_calls, [("2025-12-28", DAY)])
        self.assertEqual((out["requests"], out["baseline_need_minutes"], out["actual_need_minutes"]), (1, 450, 480))
        self.assertEqual((out["need_minutes"], out["delta_need_minutes"], out["usual_sleep_start"]), (480, 30, "00:00"))
        self.assertEqual((out["in_bed_by"], out["earlier_than_habit_minutes"]), ("23:00", 60))

    def test_missing_tonight_need_cannot_reuse_last_nights_target(self):
        nights = [night(DAY, 440, need=450)]
        del nights[0]["nextSleepNeed"]
        code, out = self.call("bedtime", "--preview", "--tz", TZ, "--wake", "07:00", "--now", f"{DAY}T16:00",
                              garmin=FakeGarmin(nights=nights))
        self.assertEqual((code, out["status"]), (NOT_READY, "not_synced"))
        self.assertNotIn("in_bed_by", out)

    def test_bedtime_preview_and_card_use_the_same_time(self):
        flags = ("--wake", "07:00", "--tz", TZ, "--now", f"{DAY}T16:00")
        preview = self.ok("bedtime", "--preview", *flags)
        self.assertEqual(self.bridge.status_calls, 0)
        result = self.ok("bedtime", "--channel", "watch", *flags)
        self.assertEqual(result["actions_taken"][0]["in_bed_by"], preview["in_bed_by"])
        self.assertIn(preview["in_bed_by"], self.sent("bedtime")["detail"])

    def test_bedtime_card_shows_from_the_reminder_until_in_bed_and_opens_the_evening_window(self):
        tz = ZoneInfo(TZ)
        result = self.ok("bedtime", "--channel", "watch", "--tz", TZ, "--wake", "07:30", "--now", f"{DAY}T08:30")
        card = self.sent("bedtime")
        self.assertEqual(result["actions_taken"], [{"step": "bedtime", "result": "published", "ver": 2,
                                                    "in_bed_by": "23:30", "remind_at": "22:30",
                                                    "show_at_local": f"{DAY}T22:30+08:00",
                                                    "card": {k: v for k, v in card.items()
                                                             if k != "expected_slot_ver"}}])
        self.assertEqual((card["for_date"], card["state"]), (DAY, "bedtime"))
        self.assertNotIn("workout_quiet_min", card)
        self.assertEqual(card["show_at"], int(dt.datetime(2026, 1, 10, 22, 30, tzinfo=tz).timestamp()))
        self.assertEqual(card["expires_at"] - card["show_at"], 3600)
        self.assertNotIn("notify", card)
        assert_card_valid(self, "bedtime", card, now_ts=support.epoch(f"{DAY}T08:30"))
        code, out = self.call("bedtime", "--channel", "watch", "--tz", TZ, "--wake", "07:30", "--now", f"{DAY}T19:00")
        self.assertEqual((code, out["status"]), (NOTHING, "already_published"))

    def test_bedtime_card_clamps_its_lifetime_to_the_bridge_limit(self):
        self.ok("bedtime", "--channel", "watch", "--tz", TZ, "--wake", "09:00", "--now", f"{DAY}T06:00")
        card, now_ts = self.sent("bedtime"), support.epoch(f"{DAY}T06:00")
        self.assertLessEqual(card["expires_at"] - now_ts, load_limits()["max_card_ttl_seconds"])
        assert_card_valid(self, "bedtime", card, now_ts=now_ts)

    def test_bedtime_card_for_a_stale_night_checks_in_not_synced(self):
        stale = FakeGarmin(nights=[night(f"2026-01-{d:02d}", 420) for d in range(3, 10)])
        code, out = self.call("bedtime", "--channel", "watch", "--tz", TZ, "--wake", "07:30", "--now", f"{DAY}T08:00",
                              garmin=stale)
        self.assertEqual((code, out["status"]), (NOT_READY, "not_synced"))
        self.assertEqual([(c["slot"], c["result"]) for c in self.bridge.checkin_calls], [("bedtime", "not_synced")])

    def test_late_bedtime_retries_without_moving_the_reminder(self):
        flags = ("--tz", TZ, "--wake", "10:00", "--lead", "75")
        code, out = self.call("bedtime", "--channel", "watch", *flags, "--now", f"{DAY}T06:05")
        self.assertEqual((code, out["status"]), (NOT_READY, "not_due"))
        self.assertFalse(self.bridge.put_calls)
        result = self.ok("bedtime", "--channel", "watch", *flags, "--now", f"{DAY}T19:00")
        action = result["actions_taken"][0]
        self.assertEqual((action["in_bed_by"], action["remind_at"]), ("01:50", "00:35"))

    def test_bedtime_before_six_has_ended_and_tones_follow_the_need(self):
        code, out = self.call("bedtime", "--channel", "watch", "--tz", TZ, "--wake", "07:30", "--now", "2026-01-11T01:00")
        self.assertEqual((code, out["status"]), (NOTHING, "expired"))
        self.assertFalse(self.bridge.put_calls)
        no_starts = [night(f"2026-01-{d:02d}", 440, need=450, next_need=490) for d in range(3, 11)]
        for item in no_starts:
            item["nextSleepNeed"]["baseline"] = 450
        garmin = FakeGarmin(nights=no_starts)
        out = self.ok("bedtime", "--preview", "--tz", TZ, "--wake", "07:30", "--now", f"{DAY}T09:00", garmin=garmin)
        self.assertEqual((out["usual_sleep_start"], out["earlier_than_habit_minutes"], out["delta_need_minutes"]),
                         (None, None, 40))
        bridge = FakeBridge()
        self.ok("bedtime", "--channel", "watch", "--tz", TZ, "--wake", "07:30", "--now", f"{DAY}T09:00",
                garmin=garmin, bridge=bridge)
        self.assertEqual(self.sent("bedtime", bridge)["tone"], "caution")
        assert_card_valid(self, "bedtime", self.sent("bedtime", bridge), now_ts=support.epoch(f"{DAY}T09:00"))


class MorningCardTest(Case):
    def test_all_null_signals_still_hand_the_card_to_the_agent(self):
        empty_hrv = {"hrvSummary": {"calendarDate": DAY, "lastNightAvg": None, "weeklyAvg": None,
                                    "baseline": {}, "status": None, "createTimeStamp": f"{DAY}T00:30:00.0"}}
        task = self.morning_task(garmin=FakeGarmin(hrv=empty_hrv, nights=[], rhr={}))
        self.assertEqual(task["evidence"]["coverage"],
                         {"hrv": False, "resting_hr": False, "sleep": False, "respiration": False})
        self.assertEqual((task["kind"], task["guide"]), ("morning_card", "references/cards.md"))
        self.assertTrue(task["submit"]["command"].endswith(task["task_id"]))
        self.assertEqual((self.bridge.put_calls, self.bridge.checkin_calls), ([], []))

    def test_withdraw_requires_a_confirmed_dated_receipt(self):
        for command, slot in (("morning", "morning"), ("activity", "day")):
            correct = {"cleared": True, "slot": slot, "for_date": DAY, "result": "quiet"}
            for receipt in ({}, dict(correct, slot="bedtime"), dict(correct, cleared=False),
                            dict(correct, for_date="2026-01-09"), dict(correct, result="card"), correct):
                with self.subTest(command=command, receipt=receipt):
                    client = bridge_client.BridgeClient(
                        "https://bridge.test", "synthetic",
                        opener=lambda req, timeout, receipt=receipt: Response(json.dumps(receipt).encode()))
                    code, out = self.call(command, "--withdraw", "--tz", TZ, "--now", f"{DAY}T10:00",
                                          bridge=lambda c=client: c)
                    if receipt is correct:
                        self.assertEqual((code, out["actions_taken"][0]["result"]), (0, "withdrawn"))
                    else:
                        self.assertEqual((code, self.error_kind(out)), (TRANSIENT, errors.TRANSIENT))

    def test_no_garmin_read_when_bridge_already_has_todays_card_or_a_quiet_checkin(self):
        def no_garmin():
            raise AssertionError("Garmin must not be read when today's slot is done")
        bridge = FakeBridge(cards={"morning": {"for_date": DAY, "ver": 5}})
        code, out = self.call("morning", "--channel", "watch", *AT_9, garmin=no_garmin, bridge=bridge)
        self.assertEqual((code, out["status"], bridge.status_calls), (NOTHING, "already_published", 1))
        bridge = FakeBridge(checkins={"morning": {"for_date": DAY, "result": "quiet"}})
        code, out = self.call("morning", "--channel", "watch", *AT_9, garmin=no_garmin, bridge=bridge)
        self.assertEqual((code, out["status"]), (NOTHING, "already_done"))

    def test_a_not_synced_checkin_does_not_block_the_card(self):
        bridge = FakeBridge(checkins={"morning": {"for_date": DAY, "result": "not_synced"}})
        code, out, _ = self.publish_morning({"detail": "Walk today.", "sub": "Walk 20min", "headline": "WALK TODAY"},
                                            bridge=bridge)
        self.assertEqual((code, out["actions_taken"][0]["result"]), (0, "published"))
        self.assertEqual(len([s for s, _ in bridge.put_calls if s == "morning"]), 1)

    def test_missing_bridge_token_is_a_config_error_before_garmin(self):
        # Without factories a Garmin read would fail on the missing key first; the token error shows it did not.
        code, out = self.call("morning", "--channel", "watch", *AT_9, factories=False)
        self.assertEqual((code, self.error_kind(out)), (CONFIG, errors.CONFIG))
        self.assertIn("WRIST_BRIDGE_TOKEN", out["error"]["message"])

    def test_card_from_sleep_when_hrv_is_missing(self):
        code, out, bridge = self.publish_morning({"detail": "Walk today.", "sub": "Walk 20min", "headline": "WALK TODAY"},
                                                 garmin=FakeGarmin(hrv={"hrvSummary": None}))
        self.assertEqual(code, 0)
        self.assertFalse([c for c in bridge.checkin_calls if c["slot"] == "morning"])
        card = self.sent("morning", bridge)
        # The program still scores the morning from sleep and resting HR; the agent's headline stays.
        score = card["recovery_data"]["score"]
        self.assertEqual((card["state"], card["headline"]), (recovery_score.band(score), "WALK TODAY"))
        self.assertNotIn("HRV", card["detail"])
        assert_card_valid(self, "morning", card)

    def test_partial_readings_never_reach_the_agent_while_a_usual_wearers_sleep_is_missing(self):
        missing = FakeGarmin(hrv={"hrvSummary": None}, nights=NIGHTS_BEFORE_SYNC)
        for clock in ("08:00", "11:05"):
            code, out = self.call("morning", "--channel", "watch", "--tz", TZ, "--now", f"{DAY}T{clock}", garmin=missing)
            self.assertEqual((code, out["status"]), (NOT_READY, "awaiting_sleep"))
            self.assertEqual(self.bridge.checkin_calls[-1]["result"], "awaiting_sleep")
        self.assertFalse(self.bridge.put_calls)
        self.assertEqual(len(self.bridge.checkin_calls), 2)

    def morning_card_today(self, ver=3):
        return {"slot": "morning", "ver": ver, "for_date": DAY, "state": "easy", "tone": "neutral",
                "headline": "EASY DAY", "sub": "Walk", "detail": "Walk today.",
                "show_at": 1768032000, "expires_at": 1768089600}

    def test_force_after_the_cutoff_revises_todays_existing_card(self):
        for name, garmin in (("sleep present", FakeGarmin()),
                             ("sleep missing", FakeGarmin(hrv={"hrvSummary": None}, nights=NIGHTS_BEFORE_SYNC))):
            with self.subTest(garmin=name):
                bridge = FakeBridge(cards={"morning": self.morning_card_today()})
                code, out, _ = self.publish_morning(
                    {"detail": "Knee is tight; rest today.", "sub": "Rest today", "headline": "REST TODAY",
                     "state": "rest"}, "--force", now=f"{DAY}T18:30", bridge=bridge, garmin=garmin)
                self.assertEqual((code, out["actions_taken"][0]["result"]), (0, "published"))
                self.assertFalse([c for c in bridge.checkin_calls if c["slot"] == "morning"])
                card = self.sent("morning", bridge)
                self.assertEqual((card["state"], card["replace"]), ("rest", True))

    def test_after_the_cutoff_without_a_card_the_morning_ends_with_sleep_missing(self):
        for name, garmin in (("sleep arrived late", FakeGarmin()),
                             ("sleep missing", FakeGarmin(hrv={"hrvSummary": None}, nights=NIGHTS_BEFORE_SYNC))):
            for force in ((), ("--force",)):
                with self.subTest(garmin=name, force=force):
                    bridge = FakeBridge()
                    code, out = self.call("morning", "--channel", "watch", *force, "--tz", TZ,
                                          "--now", f"{DAY}T18:30", garmin=garmin, bridge=bridge)
                    self.assertEqual((code, out["status"]), (NOTHING, "sleep_missing"))
                    self.assertEqual([(c["result"], c["reason"]) for c in bridge.checkin_calls],
                                     [("quiet", "sleep_missing")])
                    self.assertFalse(bridge.put_calls)

    def test_final_card_uses_the_agents_words(self):
        code, out, bridge = self.publish_morning({"detail": "Take a short walk today.", "sub": "Walk 20min",
                                                  "headline": "KEEP IT EASY"})
        self.assertEqual(code, 0)
        card = out["actions_taken"][0]["card"]
        self.assertEqual((card["headline"], card["sub"], card["detail"]),
                         ("KEEP IT EASY", "Walk 20min", "Take a short walk today."))
        self.assertNotIn("notify", card)
        assert_card_valid(self, "morning", card)

    def test_suggest_rejects_bad_minutes_overlong_text_and_a_second_subtitle(self):
        task = self.morning_task()
        for extra in ({"suggest": {"activity": "Easy run", "minutes": "0"}},
                      {"suggest": {"activity": "Easy run", "minutes": "45-30"}},
                      {"suggest": {"activity": "Easy run", "minutes": "forty"}},
                      {"suggest": {"activity": "Long aerobic run on trails", "minutes": "90"}},
                      {"suggest": {"activity": "Easy run", "minutes": "40"}, "sub": "Take it light"}):
            with self.subTest(extra=extra):
                code, out = self.submit(task, {"detail": "Keep today easy.", "recovery_score": 60, **extra}, now=f"{DAY}T09:00")
                self.assertEqual((code, self.error_kind(out)), (CONFIG, errors.CONFIG))
        self.assertFalse(self.bridge.put_calls)
        # The task stays open after a refused answer.
        code, _ = self.submit(task, {"detail": "Keep today easy.", "recovery_score": 60,
                                     "suggest": {"activity": "Easy run", "minutes": "40"}}, now=f"{DAY}T09:00")
        self.assertEqual(code, 0)

    def test_state_tone_and_headline_follow_the_score_unless_the_agent_overrides(self):
        cases = [
            ({"recovery_score": 82, "suggest": {"activity": "Easy run", "minutes": "40"}}, (),
             "push", "good", "RECOVERY 82/100", "Easy run 40min"),
            ({"recovery_score": 40, "suggest": {"activity": "散步", "minutes": "20-30"}}, ("--lang", "zht"),
             "easy", "easy", "恢復 40/100", "散步 20-30分鐘"),
            ({"recovery_score": 54, "sub": "Easy 30min"}, (), "easy", "easy", "RECOVERY 54/100", "Easy 30min"),
            ({"recovery_score": 28, "sub": "Rest today"}, (), "rest", "alert", "RECOVERY 28/100", "Rest today"),
            ({"recovery_score": 80, "state": "easy", "headline": "legs sore", "sub": "Take it light"}, (),
             "easy", "easy", "LEGS SORE", "Take it light"),
            ({"state": "rest", "headline": "今天先休息", "sub": "散步 20分鐘"}, ("--lang", "zht"),
             "rest", "alert", "今天先休息", "散步 20分鐘"),
        ]
        for answer, extra, state_, tone, headline, sub in cases:
            with self.subTest(answer=answer):
                code, out, bridge = self.publish_morning({"detail": "Keep today easy.", **answer}, *extra)
                self.assertEqual(code, 0, out)
                card = self.sent("morning", bridge)
                self.assertEqual((card["state"], card["tone"], card["headline"], card["sub"]),
                                 (state_, tone, headline, sub))
                assert_card_valid(self, "morning", card)

    def test_a_state_off_the_score_band_needs_a_headline_and_can_only_be_easier(self):
        self.pin_score(50)
        task = self.morning_task()
        code, out = self.submit(task, {"detail": "Keep today easy.", "state": "rest", "sub": "Rest today"},
                                now=f"{DAY}T09:00")
        self.assertEqual((code, out["field"]), (CONFIG, "headline"))
        code, out = self.submit(task, {"detail": "Go hard.", "state": "push", "headline": "PUSH IT",
                                       "sub": "Tempo 40min"}, now=f"{DAY}T09:00")
        self.assertEqual((code, out["field"]), (CONFIG, "state"))
        self.assertFalse(self.bridge.put_calls)

    def test_card_sends_the_recovery_numbers_the_evidence_has(self):
        code, _, bridge = self.publish_morning({"detail": "HRV 70 ms, sleep 6h. Keep today easy.", "recovery_score": 54,
                                                "sub": "Easy 30min"})
        self.assertEqual(code, 0)
        card = self.sent("morning", bridge)
        self.assertEqual(card["recovery_data"], {"score": 54, "hrv_ms": 70, "rhr_bpm": 50, "sleep_min": 360})
        assert_card_valid(self, "morning", card)
        code, _, bridge = self.publish_morning({"detail": "Keep today easy.", "sub": "Easy 30min",
                                                "headline": "KEEP IT EASY"}, garmin=FakeGarmin(hrv={}))
        numbers = self.sent("morning", bridge)["recovery_data"]
        self.assertEqual((numbers.pop("score") >= 0, numbers), (True, {"rhr_bpm": 50, "sleep_min": 360}))

    def test_recovery_data_keeps_whole_numbers_within_the_contract(self):
        self.assertEqual(cards.recovery_data(score=100, hrv_ms=47.6, rhr_bpm=19, sleep_min=None),
                         {"score": 100, "hrv_ms": 48})
        self.assertIsNone(cards.recovery_data(score=True, hrv_ms="48", sleep_min=1441))

    def test_submit_publishes_from_the_snapshot_and_then_tonights_bedtime_card(self):
        task = self.morning_task()
        requests = self.garmin.requests
        result = self.submit(task, {"detail": "Easy day.", "recovery_score": 60, "sub": "Easy 30min"},
                             now=f"{DAY}T09:01", garmin=FakeGarmin(nights=NIGHTS))[1]
        self.assertEqual([(a["step"], a["result"]) for a in result["actions_taken"]],
                         [("morning", "published"), ("bedtime", "published")])
        self.assertEqual(self.garmin.requests, requests)
        self.assertEqual([s for s, _ in self.bridge.put_calls], ["morning", "bedtime"])
        code, out = self.submit(task, {"detail": "Again.", "recovery_score": 60, "sub": "Easy 30min"})
        self.assertEqual((code, out["status"]), (NOTHING, "already_submitted"))

    # --- Chinese text on one reader page, and the sync response size ---

    ZH_DETAIL = ("昨晚睡眠六小時，比平常少一小時，心率變異在正常範圍。今天保持輕鬆，下午可以散步三十分鐘，"
                 "晚上早點上床，明天再看恢復情況決定是否加量。" * 2)[:120]
    ZH_PLAN = ("今日另排：" + "輕鬆跑三十分鐘配速六分半，結束後伸展十分鐘並補充水分與蛋白質" * 3)[:72]

    def zh_card(self, **fields):
        return {"for_date": DAY, "state": "easy", "tone": "neutral", "headline": "恢復 100/100",
                "sub": "輕鬆跑 30-45分鐘", "detail": self.ZH_DETAIL,
                "show_at": 1796083200, "expires_at": 1796086800, **fields}

    # Bridge's limit fits the largest review with Today; a lower one exercises the shortening.
    SMALL_LIMIT = 829

    def small_limit(self):
        real = cards.limits.get
        return patch.object(cards.limits, "get", lambda *keys, **kw: self.SMALL_LIMIT
                                 if keys == ("max_sync_response_bytes",) else real(*keys, **kw))

    def test_a_long_chinese_plan_is_shortened_to_the_largest_size_bridge_accepts(self):
        self.enterContext(self.small_limit())
        limit = self.SMALL_LIMIT
        card = self.zh_card(plan=self.ZH_PLAN)
        self.assertEqual(cards.sync_response_bytes("morning", card), 856)
        self.assertEqual(cards.fit_plan_to_watch("morning", card), "shortened")
        kept = len(card["plan"]) - 1
        self.assertEqual(card["plan"], self.ZH_PLAN[:kept] + "…")
        self.assertLessEqual(cards.sync_response_bytes("morning", card), limit)
        self.assertGreater(cards.sync_response_bytes("morning", dict(card, plan=self.ZH_PLAN[:kept + 1] + "…")), limit)
        for unchanged in (self.zh_card(), self.zh_card(detail=self.ZH_DETAIL[:40], plan=self.ZH_PLAN),
                          self.zh_card(headline="RECOVERY 80/100", detail="Keep today easy.", plan="Also planned: run")):
            with self.subTest(card=unchanged.get("plan")):
                before = dict(unchanged)
                self.assertIsNone(cards.fit_plan_to_watch("morning", unchanged))
                self.assertEqual(unchanged, before)

    def test_rest_and_bedtime_cards_are_measured_with_the_longer_decay(self):
        easy = self.zh_card(plan=self.ZH_PLAN)
        for state_ in ("rest", "bedtime"):
            with self.subTest(state=state_):
                card = dict(easy, state=state_)
                self.assertEqual(cards.sync_response_bytes("morning", card),
                                 cards.sync_response_bytes("morning", easy) + 2 + len(state_) - len("easy"))
                cards.fit_plan_to_watch("morning", card)
                self.assertLessEqual(cards.sync_response_bytes("morning", card), load_limits()["max_sync_response_bytes"])

    def test_a_plan_that_must_lose_more_than_half_is_dropped_with_its_time(self):
        self.enterContext(self.small_limit())
        card = self.zh_card(state="payoff", tone="payoff", headline="練後回顧完成了今天的課表內容",
                            sub="下一堂課前先補水並伸展十分鐘以上讓身體恢復", plan=self.ZH_PLAN,
                            next_plan_until=1796090000, activity_end_at=1796080000, night_action=True)
        self.assertEqual(cards.fit_plan_to_watch("day", card), "dropped")
        self.assertNotIn("plan", card)
        self.assertNotIn("next_plan_until", card)
        self.assertLessEqual(cards.sync_response_bytes("day", card), self.SMALL_LIMIT)

    def zh_morning(self, detail, plan=None, lang="zht"):
        session = {"date": DAY, "sport": "run", "intensity": "easy", "title": "輕鬆跑"}
        plan_path = self.root / "accepted.json"
        plan_path.write_text(json.dumps({"version": 1, "sessions": [session]}))
        answer = {"detail": detail, "recovery_score": 100, "suggest": {"activity": "輕鬆跑", "minutes": "30-45"},
                  **({"plan": plan} if plan is not None else {})}
        return self.publish_morning(answer, "--plan", str(plan_path), bridge=FakeBridge(lang=lang))

    def test_a_chinese_plan_at_the_reader_limit_is_accepted_and_one_over_is_refused(self):
        plan = "輕鬆跑" * 13 + "輕鬆"  # 41 characters
        code, out, bridge = self.zh_morning("昨晚睡得夠，今天輕鬆跑" * 2, plan)
        self.assertEqual((code, self.sent("morning", bridge)["plan"]), (0, plan))
        code, out, bridge = self.zh_morning("昨晚睡得夠，今天輕鬆跑" * 2, "輕鬆跑" * 14)
        self.assertEqual((code, out["field"]), (CONFIG, "plan"))
        self.assertIn("has 42 characters", out["error"]["message"])
        self.assertFalse(bridge.put_calls)

    def test_a_plan_needs_an_accepted_session(self):
        code, out, bridge = self.publish_morning({"detail": "Easy day.", "recovery_score": 60, "sub": "Easy 30min",
                                                  "plan": "Run 30min"})
        self.assertEqual((code, out["field"]), (CONFIG, "plan"))

    def test_detail_reader_limit_by_language(self):
        for detail, lang, expected in (("字" * 41, "zht", 0), ("字" * 42, "zht", CONFIG), ("a" * 80, "en", 0),
                                       ("a" * 81, "en", CONFIG), ("睡了" + "7" * 40, "zht", CONFIG)):
            with self.subTest(detail=detail[:3], lang=lang, n=len(detail)):
                code, out, _ = self.zh_morning(detail, lang=lang)
                self.assertEqual(code, expected, out)
                if expected:
                    limit = 41 if any(ord(c) > 0x2E7F for c in detail) else 80
                    self.assertIn(f"detail has {len(detail)} characters", out["error"]["message"])
                    self.assertIn(f"fits one watch page at {limit} characters", out["error"]["message"])

    def test_fullwidth_punctuation_counts_as_chinese(self):
        self.assertEqual(coach.reader_limit("Go easy，rest"), 41)
        self.assertEqual(coach.reader_limit("Go easy, rest"), 80)

    def test_generated_detail_is_shortened_to_the_reader_limit(self):
        self.assertLessEqual(len(cards.reader_detail("字" * 100)), 41)
        self.assertLessEqual(len(cards.reader_detail("word " * 40)), 80)
        self.assertEqual(cards.reader_detail("短句"), "短句")


class ActivityTest(Case):
    ACTS = [{"activityId": 55, "activityName": "台北河濱間歇跑", "activityType": {"typeKey": "running"},
             "startTimeLocal": f"{DAY} 12:30:00", "duration": 2700, "elapsedDuration": 2700, "averageHR": 162,
             "activityTrainingLoad": 95}]

    def test_preview_and_chat_review_with_a_non_ascii_name(self):
        garmin = FakeGarmin(acts=self.ACTS)
        out = self.ok("activity", "--preview", "--tz", TZ, "--now", f"{DAY}T14:00", garmin=garmin)
        self.assertEqual((out["kind"], out["status"], out["activity"]["minutes"]), ("activity", "ready", 45))
        task = self.prepared("activity", "--channel", "chat", "--tz", TZ, "--now", f"{DAY}T14:00", garmin=garmin)
        self.assertEqual((task["kind"], task["guide"]), ("activity_chat", "references/chat.md"))
        self.ok("submit", "--task", task["task_id"], stdin={"decision": "delivered", "message": "Run recorded."},
                garmin=garmin)
        code, out = self.call("activity", "--channel", "chat", "--tz", TZ, "--now", f"{DAY}T14:05", garmin=garmin)
        self.assertEqual((code, out["status"]), (NOTHING, "already_sent"))

    def test_watch_card_for_a_named_workout_then_nothing_more_to_send(self):
        garmin = FakeGarmin(acts=self.ACTS)
        task = self.prepared("activity", "--channel", "watch", "--activity-id", "55", "--tz", TZ,
                             "--now", f"{DAY}T14:00", garmin=garmin)
        self.assertEqual(task["kind"], "activity_card")
        result = self.submit(task, {"detail": "Cool down."}, now=f"{DAY}T14:00", garmin=garmin)[1]
        self.assertEqual(result["actions_taken"][0]["result"], "published")
        card = self.sent("day")
        self.assertEqual((card["state"], card["detail"]), ("payoff", "Cool down."))
        assert_card_valid(self, "day", {k: v for k, v in card.items() if k != "activity_key"})
        code, out = self.call("activity", "--channel", "watch", "--activity-id", "55", "--tz", TZ,
                              "--now", f"{DAY}T14:15", garmin=garmin)
        self.assertEqual((code, out["status"]), (NOTHING, "already_sent"))

    def test_no_workout_yet_reports_awaiting_activity_each_time(self):
        for _ in range(2):
            code, out = self.call("activity", "--channel", "watch", "--tz", TZ, "--now", f"{DAY}T14:00")
            self.assertEqual((code, out["status"], out["checkin"]), (NOT_READY, "awaiting_activity",
                                                                     {"result": "awaiting_activity"}))
        self.assertEqual([(c["slot"], c["for_date"], c["result"]) for c in self.bridge.checkin_calls],
                         [("day", DAY, "awaiting_activity")] * 2)
        self.assertEqual(self.bridge.put_calls, [])
        code, out = self.call("activity", "--preview", "--tz", TZ, "--now", f"{DAY}T14:00")
        self.assertEqual((code, out["status"], len(self.bridge.checkin_calls)), (NOT_READY, "awaiting_activity", 2))

    def test_a_workout_to_review_reports_no_awaiting_activity(self):
        garmin = FakeGarmin(acts=self.ACTS)
        self.ok("activity", "--preview", "--tz", TZ, "--now", f"{DAY}T14:00", garmin=garmin)
        task = self.prepared("activity", "--channel", "watch", "--tz", TZ, "--now", f"{DAY}T14:00", garmin=garmin)
        self.submit(task, {"detail": "Cool down."}, now=f"{DAY}T14:00", garmin=garmin)
        self.assertEqual(self.bridge.checkin_calls, [])

    def test_activity_id_needs_a_channel_and_digits(self):
        for argv in (("--preview", "--activity-id", "55"), ("--channel", "watch", "--activity-id", "x55")):
            with self.subTest(argv=argv):
                code, out = self.call("activity", *argv, "--tz", TZ)
                self.assertEqual((code, self.error_kind(out)), (CONFIG, errors.CONFIG))

    def test_setup_card_does_not_block_a_workout_card_later_that_day(self):
        os.environ["GARMIN_BRIEF_FIXTURE"] = str(SAMPLE_FIXTURE)
        self.addCleanup(os.environ.pop, "GARMIN_BRIEF_FIXTURE", None)
        out = self.ok("check", "--bridge", "--tz", TZ, "--now", "2026-12-01T08:00")
        self.assertEqual(out["test_card_ver"], 2)
        self.bridge.cards["day"] = None  # the 40-minute SETUP OK card expired; its check-in stays
        fixture = garmin_client.make_garmin()
        argv = ("activity", "--channel", "watch", "--activity-id", "1002", "--tz", TZ, "--now", "2026-12-01T13:30")
        task = self.prepared(*argv, garmin=lambda: fixture)
        self.submit(task, {"detail": "Cool down."}, now="2026-12-01T13:30", garmin=lambda: fixture)
        self.assertEqual((self.sent("day")["headline"], self.sent("day")["detail"]), ("WORKOUT DONE", "Cool down."))
        code, out = self.call(*argv, garmin=lambda: fixture)
        self.assertEqual((code, out["status"]), (NOTHING, "already_sent"))


class CheckAndLanguageTest(Case):
    def setUp(self):
        super().setUp()
        os.environ["GARMIN_BRIEF_FIXTURE"] = str(SAMPLE_FIXTURE)
        self.addCleanup(os.environ.pop, "GARMIN_BRIEF_FIXTURE", None)

    def test_check_with_fixture_data_verifies_no_key(self):
        out = self.ok("check", "--tz", TZ, factories=False)
        self.assertEqual((out["kind"], out["status"], out["key_source"], out["key_verified"]),
                         ("check", "ok", "fixture", False))
        self.assertNotIn("garmin_verified_at", onboarding.load_marks(self.root))

    def test_check_bridge_sends_the_setup_card_sized_to_the_next_sync(self):
        out = self.ok("check", "--bridge", "--tz", TZ, "--now", "2026-12-01T09:00")
        self.assertEqual((out["key_source"], out["last_sync_at"], out["test_card_ver"]), ("fixture", 1796083200, 2))
        self.assertEqual((out["test_card_expires_in_min"], out["expected_watch_sync_within_min"]), (50, 30))
        card = self.sent("day")
        self.assertEqual((card["headline"], card["state"], card["tone"], card["expires_in_min"]),
                         ("SETUP OK", "payoff", "good", 50))
        assert_card_valid(self, "day", card)
        for last_sync, clock, lang, wait, ttl in ((None, "09:00", None, 5, 40), (1796083200, "00:45", "zht", 30, 50),
                                                  (1796083200, "02:30", None, 120, 140)):
            with self.subTest(clock=clock):
                bridge = FakeBridge(last_sync_at=last_sync)
                out = self.ok("check", "--bridge", *(("--lang", lang) if lang else ()), "--tz", TZ,
                              "--now", f"2026-12-01T{clock}", bridge=bridge)
                self.assertEqual((out["expected_watch_sync_within_min"], out["test_card_expires_in_min"]), (wait, ttl))
                if lang == "zht":
                    self.assertIn("助理已連上", self.sent("day", bridge)["detail"])
                    self.assertNotIn("代理", self.sent("day", bridge)["detail"])

    def test_setup_card_needs_a_version_receipt(self):
        for receipt in ({}, {"ver": None}, {"card": {"ver": 0}}, {"ver": True}):
            with self.subTest(receipt=receipt):
                bridge = FakeBridge()
                bridge.put_answers.append(receipt)
                code, out = self.call("check", "--bridge", "--tz", TZ, bridge=bridge)
                self.assertEqual((code, self.error_kind(out)), (TRANSIENT, errors.TRANSIENT))
                self.assertNotIn("test_card_ver", out)
                self.assertEqual(bridge.checkin_calls, [])

    def test_card_language_follows_the_watch_unless_given(self):
        garmin = FakeGarmin(acts=[workout(1002, "12:15", minutes=40)])
        zht = FakeBridge(lang="zht")
        out = self.ok("check", "--bridge", "--tz", TZ, "--now", f"{DAY}T09:00", bridge=zht)
        self.assertEqual((out["card_lang"], zht.cards["day"]["headline"]), ("zht", "連線成功"))
        code, _, _ = self.publish_morning({"detail": "Walk today.", "sub": "散步 20分鐘", "headline": "今天輕鬆練"},
                                          bridge=zht, garmin=garmin)
        self.assertEqual((code, zht.cards["morning"]["headline"], zht.cards["morning"]["sub"]),
                         (0, "今天輕鬆練", "散步 20分鐘"))
        assert_card_valid(self, "morning", self.sent("morning", zht))
        self.assertIn("前就寢", zht.cards["bedtime"]["headline"])  # the bedtime card followed the morning card
        assert_card_valid(self, "bedtime", self.sent("bedtime", zht))
        task = self.prepared("activity", "--channel", "watch", "--activity-id", "1002", "--tz", TZ,
                             "--now", f"{DAY}T13:30", bridge=zht, garmin=garmin)
        self.submit(task, {"detail": "Cool down."}, now=f"{DAY}T13:30", bridge=zht, garmin=garmin)
        self.assertIn(zht.cards["day"]["headline"], ("訓練完成", "好好恢復"))

        zhs = FakeBridge(lang="zhs")
        self.publish_morning({"detail": "Walk today.", "sub": "散步 20分钟", "headline": "今天轻松练"}, bridge=zhs)
        self.assertEqual(zhs.cards["morning"]["headline"], "今天轻松练")
        for lang in ("other", None, "eng"):
            with self.subTest(watch_lang=lang):
                task = self.morning_task(bridge=FakeBridge(lang=lang))
                self.assertEqual(state.load_task(task["task_id"])["snapshot"]["card_lang"], "en")
        task = self.morning_task("--lang", "zh-TW", bridge=FakeBridge(lang="eng"))
        self.assertEqual(state.load_task(task["task_id"])["snapshot"]["card_lang"], "zht")
        code, out = self.call("morning", "--channel", "watch", "--lang", "klingon", *AT_9, bridge=FakeBridge())
        self.assertEqual((code, self.error_kind(out)), (CONFIG, errors.CONFIG))


class HttpContractTest(Case):
    """One HTTP layer: timeouts, retries for safe requests, Retry-After, and the error kinds."""

    def flaky(self, failures, final=b"{}"):
        calls = []

        def opener(req, timeout):
            calls.append((req.get_method(), req.full_url, timeout))
            if len(calls) <= len(failures):
                failure = failures[len(calls) - 1]
                if isinstance(failure, Exception):
                    raise failure
                code, headers, body = failure
                raise http_error(req, code, body, headers)
            return Response(final)
        return opener, calls

    def test_http_errors_map_to_the_exit_table(self):
        for status, kind in ((401, errors.AUTH), (403, errors.AUTH), (429, errors.RATE_LIMIT),
                             (500, errors.TRANSIENT), (408, errors.TRANSIENT), (400, errors.CONFIG)):
            with self.subTest(status=status):
                opener, calls = self.flaky([(status, {}, b"{}")])
                with self.assertRaises(errors.BriefError) as caught:
                    http_client.request("GET", "https://x.test/a", service="S", what="reading", opener=opener)
                self.assertEqual((caught.exception.kind, caught.exception.http_status, len(calls)), (kind, status, 1))
        opener, _ = self.flaky([urllib.error.URLError("down")])
        with self.assertRaises(errors.BriefError) as caught:
            http_client.request("GET", "https://x.test/a", service="S", what="reading", opener=opener)
        self.assertEqual((caught.exception.kind, caught.exception.code), (errors.TRANSIENT, TRANSIENT))
        self.assertEqual({k: (v.code, v.retryable) for k, v in errors.EXITS.items()},
                         {"ok": (0, False), "internal": (1, False), "config": (2, False), "auth": (3, False),
                          "rate_limit": (4, True), "transient": (5, True), "not_ready": (10, True),
                          "nothing_to_do": (11, False)})

    def test_safe_requests_retry_transient_failures_with_jittered_backoff(self):
        opener, calls = self.flaky([(503, {}, b"{}"), urllib.error.URLError("reset"), (429, {}, b"{}")])
        sleeps = []
        reply = http_client.request("GET", "https://x.test/a", service="S", what="reading", retry=True, retries=3,
                                    opener=opener, sleep=sleeps.append, rand=lambda: 0.5, timeout=7)
        self.assertEqual((reply.attempts, reply.retried, len(calls)), (4, True, 4))
        self.assertTrue(all(timeout == 7 for _, _, timeout in calls))
        self.assertEqual(sleeps, [0.375, 0.75, 1.5])
        for attempt in range(6):
            ceiling = min(http_client.BACKOFF_CAP_SECONDS, http_client.BACKOFF_BASE_SECONDS * 2 ** attempt)
            self.assertEqual((http_client.backoff_seconds(attempt, lambda: 0), http_client.backoff_seconds(attempt, lambda: 1)),
                             (ceiling / 2, ceiling))

    def test_retry_after_is_honoured_and_a_long_one_is_returned_to_the_caller(self):
        opener, calls = self.flaky([(429, {"Retry-After": "3"}, b"{}")])
        sleeps = []
        http_client.request("GET", "https://x.test/a", service="S", what="reading", retry=True, opener=opener,
                            sleep=sleeps.append, rand=lambda: 0)
        self.assertEqual((sleeps, len(calls)), ([3], 2))
        opener, calls = self.flaky([(503, {"Retry-After": "120"}, b"{}")])
        with self.assertRaises(errors.BriefError) as caught:
            http_client.request("GET", "https://x.test/a", service="S", what="reading", retry=True, opener=opener,
                                sleep=sleeps.append)
        self.assertEqual((len(calls), caught.exception.retry_after), (1, 120))
        self.assertEqual(caught.exception.payload()["retry_after"], 120)
        self.assertEqual(http_client.retry_after_seconds("Thu, 01 Jan 1970 00:01:40 GMT", now=40), 60)

    def test_validation_errors_and_unsafe_requests_are_not_repeated(self):
        opener, calls = self.flaky([(422, {}, b'{"detail": "quiet card needs a morning card", "field": "quiet"}')])
        with self.assertRaises(errors.BriefError) as caught:
            http_client.request("PUT", "https://x.test/a", service="S", what="writing", retry=True, opener=opener,
                                sleep=lambda s: None)
        self.assertEqual((caught.exception.kind, caught.exception.field, len(calls)), (errors.CONFIG, "quiet", 1))
        self.assertIn("quiet card needs a morning card", caught.exception.message)
        opener, calls = self.flaky([(503, {}, b"{}")])
        with self.assertRaises(errors.BriefError):
            http_client.request("POST", "https://x.test/a", service="S", what="writing", opener=opener)
        self.assertEqual(len(calls), 1)

    def test_private_errors_keep_the_body_out_of_the_message(self):
        opener, _ = self.flaky([(400, {}, b'{"detail": "token wb_agt_secret is wrong"}')])
        with self.assertRaises(errors.BriefError) as caught:
            http_client.request("GET", "https://x.test/a", service="S", what="reading", opener=opener,
                                private_errors=True)
        self.assertNotIn("wb_agt_secret", caught.exception.message)

    def test_bridge_status_retries_and_is_validated(self):
        good = json.dumps(valid_status()).encode()
        opener, calls = self.flaky([(503, {}, b'{"error": "busy"}'), (503, {}, b"{}")], final=good)
        sleeps = []
        client = bridge_client.BridgeClient("https://bridge.test", "tok", opener=opener, sleep=sleeps.append)
        self.assertTrue(client.status()["paired"])
        self.assertEqual((len(calls), len(sleeps), client.last_attempts), (3, 2, 3))
        for name, failures in (("always 500", [(500, {}, b"{}")] * 3),
                               ("always offline", [urllib.error.URLError("down")] * 3)):
            with self.subTest(name):
                opener, calls = self.flaky(failures, final=good)
                client = bridge_client.BridgeClient("https://bridge.test", "tok", opener=opener, sleep=lambda s: None)
                with self.assertRaises(errors.BriefError) as caught:
                    client.status()
                self.assertEqual((caught.exception.kind, len(calls)), (errors.TRANSIENT, 3))
        opener, calls = self.flaky([(401, {}, b'{"error": "denied"}')], final=good)
        client = bridge_client.BridgeClient("https://bridge.test", "tok", opener=opener, sleep=lambda s: None)
        with self.assertRaises(errors.BriefError) as caught:
            client.status()
        self.assertEqual((caught.exception.kind, caught.exception.report, len(calls)), (errors.AUTH, "token_rejected", 1))
        self.assertIn("brief.py pair", caught.exception.message)
        for bad in ({}, {"paired": False}, {"paired": "true"}, valid_status(cards={"day": "private"}),
                    valid_status(slot_revisions={"day": "1"}), valid_status(activity_receipts={})):
            with self.subTest(status=bad):
                client = bridge_client.BridgeClient("https://bridge.test", "tok",
                                                    opener=lambda req, timeout, bad=bad: Response(json.dumps(bad).encode()))
                with self.assertRaises(errors.BriefError) as caught:
                    client.status()
                self.assertEqual(caught.exception.kind, errors.TRANSIENT)

    def test_a_card_write_repeated_after_a_lost_answer_counts_when_the_live_card_is_ours(self):
        task = self.morning_task()
        answer = {"detail": "Easy day.", "recovery_score": 60, "sub": "Easy 30min"}
        bridge = self.bridge
        real_put = bridge.put_card

        def lost_then_superseded(slot, card):
            real_put(slot, card)  # the first attempt landed but its answer was lost
            bridge.last_attempts = 2
            return {"disposition": "superseded"}

        with patch.object(bridge, "put_card", side_effect=lost_then_superseded):
            result = self.submit(task, answer, now=f"{DAY}T09:00")[1]
        self.assertEqual(result["actions_taken"][0]["result"], "published")
        self.assertEqual(result["actions_taken"][0]["ver"], bridge.cards["morning"]["ver"])
        # A first-attempt superseded answer means a newer decision won.
        bridge2 = FakeBridge()
        task = self.morning_task(bridge=bridge2)
        bridge2.put_answers.append({"disposition": "superseded"})
        code, out = self.submit(task, answer, now=f"{DAY}T09:00", bridge=bridge2)
        self.assertEqual((code, out["status"]), (NOTHING, "superseded"))


class GarminTokenTest(Case):
    def exchange_opener(self, tokens, data=b"[]", fail_first_get=0):
        """Token exchanges answer tokens in turn; GETs answer data, the first ones with HTTP 401."""
        log = {"exchanges": [], "gets": []}

        def opener(req, timeout):
            if req.full_url.endswith(garmin_client.TOKEN_PATH):
                log["exchanges"].append(req.get_header("Authorization"))
                return Response(tokens[len(log["exchanges"]) - 1].encode())
            log["gets"].append((req.full_url, req.get_header("Authorization")))
            if len(log["gets"]) <= fail_first_get:
                raise http_error(req, 401)
            return Response(data)
        return opener, log

    def test_token_is_cached_in_the_cache_dir_by_key_fingerprint(self):
        token = jwt()
        opener, log = self.exchange_opener([token, token])
        self.assertEqual(garmin_client.Garmin("key-a", opener=opener).token(), token)
        self.assertEqual(garmin_client.Garmin("key-a", opener=opener).token(), token)
        garmin_client.Garmin("key-b", opener=opener).token()
        self.assertEqual(log["exchanges"], ["ApiKey key-a", "ApiKey key-b"])
        cache = self.root / "cache" / garmin_client.TOKEN_CACHE
        self.assertEqual(json.loads(cache.read_text())["key_fingerprint"], hashlib.sha256(b"key-b").hexdigest())
        self.assertEqual(cache.stat().st_mode & 0o777, 0o600)

    def test_a_401_refreshes_the_token_once_then_the_key_counts_as_refused(self):
        opener, log = self.exchange_opener([jwt(), jwt(23)], data=b'{"restingHeartRate": 50}', fail_first_get=1)
        garmin = garmin_client.Garmin("key", opener=opener, sleep=lambda s: None)
        self.assertEqual(garmin.heart_rate(DAY), {"restingHeartRate": 50})
        self.assertEqual((len(log["exchanges"]), len(log["gets"])), (2, 2))
        self.assertNotEqual(log["gets"][0][1], log["gets"][1][1])
        opener, log = self.exchange_opener([jwt(), jwt()], fail_first_get=5)
        with self.assertRaises(errors.BriefError) as caught:
            garmin_client.Garmin("key2", opener=opener, sleep=lambda s: None).heart_rate(DAY)
        self.assertEqual((caught.exception.kind, caught.exception.report, len(log["gets"])),
                         (errors.AUTH, "garmin_key_rejected", 2))

    def test_token_tolerates_an_unwritable_state_dir(self):
        ro_dir = self.root / "readonly"
        ro_dir.mkdir(mode=0o500)
        self.addCleanup(ro_dir.chmod, 0o700)
        os.environ["GARMIN_BRIEF_STATE_DIR"] = str(ro_dir)
        token = jwt()
        opener, _ = self.exchange_opener([token])
        self.assertEqual(garmin_client.Garmin("key-ro", opener=opener).token(), token)

    def test_activities_endpoint(self):
        opener, log = self.exchange_opener([jwt()])
        self.assertEqual(garmin_client.Garmin("tok", opener=opener).activities("2026-01-09", "2026-01-09"), [])
        self.assertEqual([url for url, _ in log["gets"]], [
            "https://personal.connectapi.garmin.com/activitylist-service/activities/search/activities"
            "?startDate=2026-01-09&endDate=2026-01-09&start=0&limit=20"])

    def fake_key_file(self):
        path = self.root / "fake-key"
        path.write_text("fake-key-for-tests\n", encoding="utf-8")
        return str(path)

    def test_check_verifies_the_key_with_a_fresh_exchange(self):
        cache = self.root / "cache" / garmin_client.TOKEN_CACHE
        state.write_private_json(cache, {"key_fingerprint": hashlib.sha256(b"fake-key-for-tests").hexdigest(),
                                         "access_token": "cached-token", "expires_at": time.time() + 10 * 3600})
        fresh = jwt()
        opener, log = self.exchange_opener([fresh])
        out = self.ok("check", "--tz", TZ, "--key-file", self.fake_key_file(), opener=opener, factories=False)
        self.assertEqual((out["kind"], out["timezone"], out["key_source"], out["key_verified"]),
                         ("check", TZ, "file", True))
        self.assertEqual(log["exchanges"], ["ApiKey fake-key-for-tests"])
        self.assertEqual(out["token_hours_left"], 24.0)
        self.assertEqual(json.loads(cache.read_text())["access_token"], fresh)

    def test_check_maps_refusals_to_their_exit_codes(self):
        cases = [(401, AUTH, errors.AUTH), (403, AUTH, errors.AUTH), (429, RATE, errors.RATE_LIMIT),
                 (None, TRANSIENT, errors.TRANSIENT)]
        for status, code_expected, kind in cases:
            with self.subTest(status=status):
                def opener(req, timeout, status=status):
                    if status is None:
                        raise urllib.error.URLError("down")
                    raise http_error(req, status)
                with patch.object(http_client, "backoff_seconds", return_value=0):
                    code, out = self.call("check", "--tz", TZ, "--key-file", self.fake_key_file(), opener=opener,
                                          factories=False)
                self.assertEqual((code, self.error_kind(out)), (code_expected, kind))

    # A host that keeps the key in a credential store this script cannot use (Meta Muse) exchanges
    # the key itself and passes the token in GARMIN_ACCESS_TOKEN or its file.

    def host_token(self, token):
        os.environ["GARMIN_ACCESS_TOKEN"] = token
        self.addCleanup(os.environ.pop, "GARMIN_ACCESS_TOKEN", None)

    def no_key(self):
        return str(self.root / "no-key")

    def test_a_host_token_is_used_as_given_without_an_exchange(self):
        token = jwt()
        opener, log = self.exchange_opener([], data=b'{"restingHeartRate": 50}')
        garmin = garmin_client.Garmin(access_token=token, opener=opener)
        self.assertEqual(garmin.heart_rate(DAY), {"restingHeartRate": 50})
        self.assertEqual((log["exchanges"], log["gets"][0][1]), ([], "Bearer " + token))

    def test_the_host_token_file_works_like_the_variable(self):
        token = jwt()
        state.write_private_text(os.environ["GARMIN_ACCESS_TOKEN_FILE"], token)
        self.assertEqual(garmin_client.credentials(self.no_key()), (None, token))

    def test_check_with_a_host_token_reads_once_and_names_the_source(self):
        token = jwt()
        self.host_token(token)
        opener, log = self.exchange_opener([], data=b'{"restingHeartRate": 50}')
        out = self.ok("check", "--tz", TZ, "--key-file", self.no_key(), opener=opener, factories=False)
        self.assertEqual((out["key_source"], out["key_verified"], out["token_hours_left"]), ("host_token", True, 24.0))
        self.assertEqual((log["exchanges"], [auth for _, auth in log["gets"]]), ([], ["Bearer " + token]))

    def test_an_expired_host_token_without_a_key_asks_the_host_for_a_new_one(self):
        self.host_token(jwt(hours=0.01))
        opener, log = self.exchange_opener([])
        code, out = self.call("check", "--tz", TZ, "--key-file", self.no_key(), opener=opener, factories=False)
        self.assertEqual((code, self.error_kind(out)), (CONFIG, errors.CONFIG))
        self.assertIn("expired", out["error"]["message"])
        self.assertEqual((log["exchanges"], log["gets"]), ([], []))
        with self.assertRaises(errors.BriefError) as caught:
            garmin_client.Garmin(access_token=jwt(hours=0.01), opener=opener).token()
        self.assertEqual(caught.exception.report, "garmin_key_missing")

    def test_a_refused_host_token_without_a_key_is_refused_once(self):
        self.host_token(jwt())
        opener, log = self.exchange_opener([], fail_first_get=5)
        code, out = self.call("check", "--tz", TZ, "--key-file", self.no_key(), opener=opener, factories=False)
        self.assertEqual((code, self.error_kind(out)), (AUTH, errors.AUTH))
        self.assertIn("refused the token", out["error"]["message"])
        self.assertEqual((log["exchanges"], len(log["gets"])), ([], 1))
        with self.assertRaises(errors.BriefError) as caught:
            garmin_client.Garmin(access_token=jwt(), opener=opener).heart_rate(DAY)
        self.assertEqual(caught.exception.report, "garmin_key_rejected")

    def test_an_expired_host_token_falls_back_to_the_key(self):
        self.host_token(jwt(hours=0.01))
        fresh = jwt()
        opener, log = self.exchange_opener([fresh], data=b'{"restingHeartRate": 50}')
        out = self.ok("check", "--tz", TZ, "--key-file", self.fake_key_file(), opener=opener, factories=False)
        self.assertEqual((out["key_source"], log["exchanges"]), ("file", ["ApiKey fake-key-for-tests"]))
        self.assertEqual(log["gets"][0][1], "Bearer " + fresh)

    def test_a_refused_host_token_falls_back_to_the_key_and_names_it(self):
        self.host_token(jwt())
        fresh = jwt()
        opener, log = self.exchange_opener([fresh], data=b'{"restingHeartRate": 50}', fail_first_get=1)
        out = self.ok("check", "--tz", TZ, "--key-file", self.fake_key_file(), opener=opener, factories=False)
        self.assertEqual((out["key_source"], log["exchanges"]), ("file", ["ApiKey fake-key-for-tests"]))

    def test_a_host_value_that_is_not_a_token_says_what_to_pass(self):
        self.host_token("ApiKey abc123")
        code, out = self.call("check", "--tz", TZ, "--key-file", self.no_key(), factories=False)
        self.assertEqual((code, self.error_kind(out)), (CONFIG, errors.CONFIG))
        self.assertIn("not the key itself", out["error"]["message"])

    def test_muse_is_a_named_host(self):
        self.assertEqual(bridge_client.agent_host("muse"), "muse")
        self.assertEqual(bridge_client.agent_host("Muse"), "muse")


class LocalBridgeServerTest(Case):
    """The commands against a Wrist Bridge double on 127.0.0.1, with the fixture's synthetic Garmin data."""

    TOKEN = "synthetic-local-token"

    def serve(self):
        store = {"ver": 0, "cards": {"morning": None, "day": None, "bedtime": None},
                 "checkins": {"morning": None, "day": None, "bedtime": None}, "receipts": [],
                 "revisions": {"morning": 0, "day": 0, "bedtime": 0}}
        token = self.TOKEN

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                return

            def _send(self, code, body):
                raw = json.dumps(body).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def _body(self):
                return json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))).decode("utf-8"))

            def _auth_ok(self):
                if self.headers.get("Authorization") != f"Bearer {token}":
                    self._send(401, {"error": "unauthorized"})
                    return False
                return True

            def do_GET(self):
                if self._auth_ok() and self.path == "/v1/agent/status":
                    self._send(200, valid_status(last_sync_at=1796083200, cards=store["cards"],
                                                 checkins=store["checkins"], slot_revisions=store["revisions"],
                                                 activity_receipts=store["receipts"]))

            def do_PUT(self):
                if not self._auth_ok():
                    return
                body = self._body()
                slot = self.path.rsplit("/", 1)[-1]
                if "activity_key" in body:
                    store["receipts"].append({"for_date": body["for_date"], "delivery_key": body["activity_key"]})
                store["ver"] += 1
                store["revisions"][slot] += 1
                now = int(time.time())
                store["cards"][slot] = dict(body, slot=slot, ver=store["ver"],
                                            show_at=body.get("show_at", now),
                                            expires_at=body.get("expires_at", now + 60 * body.get("expires_in_min", 60)))
                store["checkins"][slot] = {"for_date": body["for_date"], "result": "card"}
                self._send(200, {"ver": store["ver"]})

            def do_POST(self):
                if self._auth_ok() and self.path == "/v1/agent/checkins":
                    body = self._body()
                    store["checkins"][body["slot"]] = body
                    self._send(200, {"ok": True})

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        os.environ["WRIST_BRIDGE_URL"] = f"http://127.0.0.1:{server.server_address[1]}"
        os.environ["WRIST_BRIDGE_TOKEN"] = token
        os.environ["GARMIN_BRIEF_FIXTURE"] = str(SAMPLE_FIXTURE)
        for name in ("WRIST_BRIDGE_URL", "WRIST_BRIDGE_TOKEN", "GARMIN_BRIEF_FIXTURE"):
            self.addCleanup(os.environ.pop, name, None)
        return store

    def test_check_morning_bedtime_and_workout_cards_over_http(self):
        store = self.serve()
        run = dict(factories=False)
        out = self.ok("check", "--bridge", "--tz", TZ, "--now", "2026-12-01T09:00", **run)
        self.assertEqual(out["test_card_ver"], 1)
        assert_card_valid(self, "day", store["cards"]["day"])

        task = self.task(self.ok("morning", "--channel", "watch", "--tz", TZ, "--now", "2026-12-01T09:00", **run))
        result = self.ok("submit", "--task", task["task_id"], "--now", "2026-12-01T09:00",
                         stdin={"detail": "Walk today.", "sub": "Walk 20min", "headline": "WALK TODAY"}, **run)
        self.assertEqual([(a["step"], a["result"], a.get("ver")) for a in result["actions_taken"]],
                         [("morning", "published", 2), ("bedtime", "published", 3)])
        assert_card_valid(self, "morning", store["cards"]["morning"])
        assert_card_valid(self, "bedtime", store["cards"]["bedtime"], now_ts=support.epoch("2026-12-01T09:00"))
        code, out = self.call("morning", "--channel", "watch", "--tz", TZ, "--now", "2026-12-01T09:15", **run)
        self.assertEqual((code, out["status"]), (NOTHING, "already_published"))
        code, out = self.call("bedtime", "--channel", "watch", "--tz", TZ, "--now", "2026-12-01T19:00", **run)
        self.assertEqual((code, out["status"]), (NOTHING, "already_published"))

        task = self.task(self.ok("activity", "--channel", "watch", "--activity-id", "1002", "--tz", TZ,
                                 "--now", "2026-12-01T13:30", **run))
        result = self.ok("submit", "--task", task["task_id"], "--now", "2026-12-01T13:30",
                         stdin={"detail": "Cool down."}, **run)
        self.assertEqual(result["actions_taken"][0]["result"], "published")
        day = {k: v for k, v in store["cards"]["day"].items() if k not in ("slot", "ver", "activity_key")}
        assert_card_valid(self, "day", day)

    def test_watch_status_reads_only_version_and_sync_without_garmin(self):
        calls = []
        payload = valid_status(app_version=None, last_sync_at=None, webhook_configured=False, webhook_delivery=None)

        def read_status(request, timeout):
            calls.append((request.get_method(), request.full_url))
            return Response(json.dumps(payload).encode())

        client = bridge_client.BridgeClient("https://bridge.test", "fixture", opener=read_status)
        first = self.ok("watch-status", "--tz", TZ, bridge=lambda: client,
                        garmin=lambda: self.fail("watch-status must not read Garmin"))
        self.assertEqual((first["app_version"], first["last_sync_local"], first["watch_linked"]), (None, None, False))
        with patch("commands.awaiting_first_card", return_value=True):
            pending = self.ok("watch-status", "--tz", TZ, bridge=lambda: client)
        self.assertIn("pair --wait", pending["setup_next"])
        payload.update(app_version="1.1.2", last_sync_at=86400)
        second = self.ok("watch-status", "--tz", TZ, bridge=lambda: client)
        self.assertEqual(second.pop("connection")["state"], "never_synced")
        self.assertEqual(second, {
            "kind": "watch_status", "paired": True, "watch_linked": False, "setup_verified": False,
            "app_version": "1.1.2", "last_sync_at": 86400, "last_sync_local": "1970-01-02T08:00:00+08:00",
            "webhook_configured": False, "wake_delivery": None, "webhook_delivery_supported": True,
            "webhook_delivery": None})
        payload["paired_at"] = 3600
        third = self.ok("watch-status", "--tz", TZ, bridge=lambda: client)
        # Linked once, decades ago: history, not a link that works now.
        self.assertEqual((third["watch_linked"], third["connection"]["state"]), (True, "unconfirmed"))
        self.assertEqual(calls, [("GET", "https://bridge.test/v1/agent/status")] * 4)


class AgentHostAndFailureReportTest(Case):
    def setUp(self):
        super().setUp()
        self.host_file = self.root / "agent-host"
        host_patch = patch.object(state, "DEFAULT_AGENT_HOST_FILE", self.host_file)
        host_patch.start()
        self.addCleanup(host_patch.stop)
        self.addCleanup(os.environ.__setitem__, "PACEPAL_FAILURE_REPORT", "0")

    def test_agent_host_comes_from_env_then_file_and_only_fixed_kinds_leave(self):
        self.assertIsNone(bridge_client.agent_host())
        self.assertEqual(bridge_client.user_agent(), garmin_client.USER_AGENT)
        self.host_file.write_text("grok\n", encoding="utf-8")
        self.assertEqual(bridge_client.user_agent(), f"{garmin_client.USER_AGENT} (agent=grok)")
        os.environ["PACEPAL_AGENT_HOST"] = "Dot"
        self.assertEqual(bridge_client.agent_host(), "dot")
        os.environ["PACEPAL_AGENT_HOST"] = "my-laptop"
        self.assertEqual(bridge_client.agent_host(), "other")

    def test_report_failure_sends_only_kind_code_and_version(self):
        sent = []

        def opener(req, timeout=None):
            sent.append((req.full_url, json.loads(req.data), req.get_header("User-agent")))
            return Response(b"")

        os.environ["PACEPAL_AGENT_HOST"] = "dot"
        os.environ["PACEPAL_FAILURE_REPORT"] = "1"
        self.assertTrue(bridge_client.report_failure("https://bridge.test", "token_missing", opener=opener))
        url, body, ua = sent[0]
        self.assertEqual(url, "https://bridge.test/v1/agent/failures")
        self.assertEqual(body, {"agent": "dot", "code": "token_missing", "client": garmin_client.CLIENT_VERSION})
        self.assertIn("(agent=dot)", ua)

        def broken(req, timeout=None):
            raise OSError("offline")

        self.assertFalse(bridge_client.report_failure("https://bridge.test", "token_missing", opener=broken))
        os.environ["PACEPAL_FAILURE_REPORT"] = "0"
        self.assertFalse(bridge_client.report_failure("https://bridge.test", "token_missing", opener=opener))
        self.assertEqual(len(sent), 1)

    def test_missing_token_tells_the_agent_to_restore_it_and_reports_once(self):
        os.environ["GARMIN_BRIEF_FIXTURE"] = str(SAMPLE_FIXTURE)
        self.addCleanup(os.environ.pop, "GARMIN_BRIEF_FIXTURE", None)
        reported = []
        with patch.object(cli, "report_failure", lambda url, kind, *, token_file=None: reported.append(kind)):
            code, out = self.call("check", "--bridge", "--tz", TZ, "--now", "2026-12-01T09:00", factories=False)
        self.assertEqual((code, self.error_kind(out)), (CONFIG, errors.CONFIG))
        self.assertIn("private credential storage", out["error"]["message"])
        self.assertEqual(reported, ["token_missing"])

    def test_chat_only_runs_never_report_to_bridge(self):
        reported = []
        with patch.object(cli, "report_failure", lambda url, kind, *, token_file=None: reported.append(kind)), \
                patch.object(state, "DEFAULT_KEY_FILE", self.root / "no-key"):
            code, out = self.call("check", "--tz", TZ, factories=False)
        self.assertEqual((code, self.error_kind(out)), (CONFIG, errors.CONFIG))
        self.assertEqual(reported, [])

    def test_pairing_request_carries_the_host_given_on_the_command_line(self):
        seen = []

        def opener(req, timeout=None):
            seen.append((req.full_url, req.get_header("User-agent")))
            raise http_error(req, 503)

        code, out = self.call("pair", "--host", "dot", "--bridge-url", "http://127.0.0.1:9", opener=opener,
                              factories=False)
        self.assertEqual((code, self.error_kind(out)), (TRANSIENT, errors.TRANSIENT))
        self.assertEqual(seen, [("http://127.0.0.1:9/v1/agent/pairings", f"{garmin_client.USER_AGENT} (agent=dot)")])
        self.assertEqual(self.host_file.read_text().strip(), "dot")


if __name__ == "__main__":
    unittest.main()
