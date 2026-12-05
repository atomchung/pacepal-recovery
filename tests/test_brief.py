"""Behaviour tests for scripts/brief.py on synthetic data (no network, no real account)."""
import base64
import contextlib
import datetime as dt
import hashlib
import http.server
import importlib.util
import io
import json
import os
import pathlib
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import urllib.error

ROOT = pathlib.Path(__file__).resolve().parents[1]
LIMITS_PATH = ROOT / "bridge" / "contracts" / "limits.json"
SAMPLE_FIXTURE = ROOT / "tests" / "fixture_sample.json"
spec = importlib.util.spec_from_file_location("brief", ROOT / "scripts" / "brief.py")
brief = importlib.util.module_from_spec(spec)
spec.loader.exec_module(brief)

TZ = "Asia/Taipei"


def local_ms(text):
    """Encode a local wall-clock time the way Garmin's *Local fields do (as if it were UTC)."""
    return int(dt.datetime.fromisoformat(text).replace(tzinfo=dt.timezone.utc).timestamp() * 1000)


def night(day, minutes, need=450, resp=14.0, next_need=460, start=None, end=None):
    return {"calendarDate": day, "sleepTimeSeconds": minutes * 60, "averageRespirationValue": resp,
            "sleepNeed": {"actual": need, "baseline": need, "feedback": "NO_CHANGE"},
            "nextSleepNeed": {"actual": next_need, "feedback": "INCREASED", "trainingFeedback": "INCREASED"},
            "sleepScores": {"overall": {"value": 72}},
            "sleepStartTimestampLocal": local_ms(start) if start else None,
            "sleepEndTimestampLocal": local_ms(end) if end else None,
            "sleepAlignment": {"optimalSleepWindowEndMins": 450}}


NIGHTS = [night(f"2026-01-{d:02d}", 420) for d in range(3, 10)] + [
    night("2026-01-10", 360, start="2026-01-10T00:30:00", end="2026-01-10T06:30:00")]
NIGHTS_BEFORE_SYNC = NIGHTS[:-1]  # last night's sleep has not reached Garmin yet
READY_HRV ={"hrvSummary": {"calendarDate": "2026-01-10", "lastNightAvg": 70, "weeklyAvg": 72,
                            "baseline": {"balancedLow": 65, "balancedUpper": 85}, "status": "BALANCED",
                            "createTimeStamp": "2026-01-10T00:30:00.0"}}


class FakeGarmin:
    def __init__(self, hrv=READY_HRV, nights=NIGHTS):
        self.requests, self._hrv, self._nights = 0, hrv, nights

    def _count(self, value):
        self.requests += 1
        return value

    def hrv(self, day):
        return self._count(self._hrv)

    def sleep_nights(self, start, end):
        return self._count([n for n in self._nights if start <= n["calendarDate"] <= end])

    def heart_rate(self, day):
        return self._count({"restingHeartRate": 50, "lastSevenDaysAvgRestingHeartRate": 48})

    def spo2(self, day):
        return self._count({"avgSleepSpO2": None, "lowestSpO2": None})

    def summary(self, day):
        return self._count({"data": [{"bodyBattery": {"latestValue": 60, "chargedValue": 40}}]})


class BriefTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = contextlib.ExitStack()
        for name in (
            "GARMIN_BRIEF_TZ",
            "GARMIN_PERSONAL_API_KEY",
            "GARMIN_BRIEF_FIXTURE",
            "WRIST_BRIDGE_URL",
            "WRIST_BRIDGE_TOKEN",
        ):
            self.env.enter_context(_unset(name))
        os.environ["GARMIN_BRIEF_STATE_DIR"] = self.tmp.name
        os.environ["WRIST_BRIDGE_TOKEN_FILE"] = str(pathlib.Path(self.tmp.name) / "no-token")

    def tearDown(self):
        os.environ.pop("GARMIN_BRIEF_STATE_DIR", None)
        os.environ.pop("WRIST_BRIDGE_TOKEN_FILE", None)
        self.env.close()
        self.tmp.cleanup()

    def call(self, *argv, garmin=None, opener=None):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = brief.main(list(argv), garmin_factory=lambda: garmin or FakeGarmin(), opener=opener)
        text = out.getvalue()
        return code, (json.loads(text) if text.strip().startswith("{") else text)

    def fake_key_file(self):
        """A synthetic key file, so check never falls back to the real default key file."""
        path = pathlib.Path(self.tmp.name) / "fake-key"
        path.write_text("fake-key-for-tests\n", encoding="utf-8")
        return str(path)

    def test_preview_is_on_demand_and_preserves_daily_delivery(self):
        args = ("--tz", TZ, "--now", "2026-01-10T08:00")
        marker = pathlib.Path(self.tmp.name) / "sent.json"
        code, preview = self.call("morning", "--preview", *args)
        self.assertEqual(code, brief.EXIT_OK)
        self.assertEqual(preview, {
            "kind": "morning_preview", "status": "ready", "date": "2026-01-10", "timezone": TZ,
            "sleep_minutes": 360, "hrv_ms": 70, "resting_hr_bpm": 50,
        })
        self.assertFalse(marker.exists())
        self.assertEqual(self.call("morning", *args)[0], brief.EXIT_OK)
        sent = marker.read_bytes()
        self.assertEqual(self.call("morning", "--preview", *args), (brief.EXIT_OK, preview))
        self.assertEqual(marker.read_bytes(), sent)
        self.assertEqual(self.call("morning", *args)[0], brief.EXIT_DONE)

    def test_preview_reports_current_measurements_without_guessing_why_data_is_missing(self):
        stale = {"hrvSummary": dict(READY_HRV["hrvSummary"], calendarDate="2026-01-09")}
        for nights, sleep, rhr in [(NIGHTS, 360, {"restingHeartRate": 50}), (NIGHTS_BEFORE_SYNC, None, {})]:
            with self.subTest(sleep=sleep):
                garmin = FullFakeGarmin(hrv=stale, nights=nights, rhr=rhr)
                code, preview = self.call("morning", "--preview", "--tz", TZ, "--now", "2026-01-10T08:00",
                                          garmin=garmin)
                self.assertEqual((code, preview["sleep_minutes"], preview["hrv_ms"], preview["resting_hr_bpm"]),
                                 (brief.EXIT_OK, sleep, None, rhr.get("restingHeartRate")))
                message = brief.render_text(preview)
                self.assertIn("昨晚 HRV：無可用紀錄", message)
                self.assertNotIn("同步", message)
                self.assertNotIn("None", message)

    def test_preview_rejects_delivery_and_training_flags_before_contacting_services(self):
        for flags in [("--post",), ("--hold",), ("--force",), ("--plan", "unused.json")]:
            with self.subTest(flags=flags):
                code, result = self.call("morning", "--preview", "--tz", TZ, *flags)
                self.assertEqual(code, brief.EXIT_CONFIG)
                self.assertIn("--preview", result["reason"])
        self.assertFalse((pathlib.Path(self.tmp.name) / "sent.json").exists())

    def test_morning_reads_available_evidence_before_cutoff(self):
        missing = FakeGarmin(hrv={"hrvSummary": None}, nights=NIGHTS_BEFORE_SYNC)
        code, out = self.call("morning", "--tz", TZ, "--now", "2026-01-10T08:00", garmin=missing)
        self.assertEqual((code, out["status"], out["resting_hr"]["today"]), (brief.EXIT_OK, "ready", 50))

    def test_morning_reports_partial_evidence_once_after_cutoff(self):
        missing = FakeGarmin(hrv={"hrvSummary": None}, nights=NIGHTS_BEFORE_SYNC)
        code, out = self.call("morning", "--tz", TZ, "--now", "2026-01-10T11:05", garmin=missing)
        self.assertEqual((code, out["status"], out["hrv"]["last_night"]), (brief.EXIT_OK, "ready", None))
        code, out = self.call("morning", "--tz", TZ, "--now", "2026-01-10T11:20", garmin=missing)
        self.assertEqual((code, out["status"]), (brief.EXIT_DONE, "already_sent"))

    def test_morning_ready_from_sleep_when_hrv_missing(self):
        stale = json.loads(json.dumps(READY_HRV))
        stale["hrvSummary"].update(calendarDate="2026-01-09", createTimeStamp="2026-01-09T00:30:00.0")
        for name, payload in (("empty body", None), ("no summary", {"hrvSummary": None}), ("yesterday's summary", stale)):
            with self.subTest(hrv=name):
                code, out = self.call("morning", "--force", "--tz", TZ, "--now", "2026-01-10T09:00", garmin=FakeGarmin(hrv=payload))
                self.assertEqual((code, out["status"]), (brief.EXIT_OK, "ready"))
                self.assertEqual(out["hrv"], {"last_night": None, "weekly_avg": None, "balanced_low": None,
                                              "balanced_high": None, "status": None})
                self.assertEqual((out["data_arrived"], out["minutes_after_wake"]), (None, None))
                self.assertEqual((out["sleep"]["minutes"], out["sleep"]["end"]), (360, "06:30"))
                self.assertFalse(out["coverage"]["hrv"])

                self.assertIn("昨晚睡眠：6 小時 0 分", brief.render_text(out))
        # A sleep end time alone also counts as last night's sleep having arrived.
        end_only = NIGHTS_BEFORE_SYNC + [dict(NIGHTS[-1], sleepTimeSeconds=None)]
        code, out = self.call("morning", "--force", "--tz", TZ, "--now", "2026-01-10T09:00",
                              garmin=FakeGarmin(hrv={"hrvSummary": None}, nights=end_only))
        self.assertEqual((code, out["status"], out["sleep"]["end"]), (brief.EXIT_OK, "ready", "06:30"))

    def test_morning_omits_missing_overnight_fields_after_cutoff(self):
        placeholder = dict(NIGHTS[-1], sleepTimeSeconds=None, sleepEndTimestampLocal=None)
        missing = FakeGarmin(hrv={"hrvSummary": None}, nights=NIGHTS_BEFORE_SYNC + [placeholder])
        code, out = self.call("morning", "--tz", TZ, "--now", "2026-01-10T11:05", garmin=missing)
        self.assertEqual((code, out["status"], out["hrv"]["last_night"]), (brief.EXIT_OK, "ready", None))

    def test_chat_only_empty_read_can_retry_and_error_does_not_consume_day(self):
        marker = pathlib.Path(self.tmp.name) / "sent.json"
        source = brief.FixtureGarmin({})
        args = ("morning", "--tz", TZ, "--now", "2026-01-10T11:15")
        code, facts = self.call(*args, garmin=source)
        self.assertEqual((code, facts["status"], facts["sleep"]["shortfall_minutes"]), (0, "awaiting_data", None))
        self.assertEqual(self.call(*args, "--text", garmin=source), (0, "同步中\n"))
        self.assertFalse(marker.exists())
        with patch.object(source, "heart_rate", side_effect=brief.Outcome(brief.EXIT_NETWORK, "error", "network failure")):
            self.assertEqual(self.call(*args, garmin=source)[0], brief.EXIT_NETWORK)
        self.assertFalse(marker.exists())
        self.assertEqual(self.call(*args, garmin=FakeGarmin())[1]["status"], "ready")
        self.assertTrue(marker.exists())

    def test_morning_ready_facts(self):
        code, out = self.call("morning", "--tz", TZ, "--now", "2026-01-10T09:00")
        self.assertEqual(code, brief.EXIT_OK)
        self.assertEqual(out["status"], "ready")
        self.assertEqual((out["sleep"]["minutes"], out["sleep"]["need_minutes"], out["sleep"]["shortfall_minutes"]), (360, 450, 90))
        self.assertNotIn("sleep_debt_7d_minutes", out)
        self.assertEqual((out["data_arrived"], out["minutes_after_wake"]), ("08:30", 120))



    def test_morning_reports_hrv_without_prescribing_a_decision(self):
        low = json.loads(json.dumps(READY_HRV))
        low["hrvSummary"]["lastNightAvg"] = 60
        code, out = self.call("morning", "--tz", TZ, "--now", "2026-01-10T09:00", garmin=FakeGarmin(hrv=low))
        self.assertEqual(out["hrv"]["last_night"], 60)
        self.assertNotIn("hint", out)

    def test_bedtime_waits_then_is_due(self):
        code, out = self.call("bedtime", "--tz", TZ, "--wake", "07:30", "--now", "2026-01-10T22:19")
        self.assertEqual((code, out["status"]), (brief.EXIT_LATER, "later"))
        code, out = self.call("bedtime", "--tz", TZ, "--wake", "07:30", "--now", "2026-01-10T22:40")
        self.assertEqual(code, brief.EXIT_OK)
        self.assertEqual((out["need_minutes"], out["in_bed_by"], out["remind_at"]), (460, "23:20", "22:20"))

    def test_bedtime_after_midnight_belongs_to_previous_evening(self):
        code, out = self.call("bedtime", "--tz", TZ, "--wake", "07:30", "--now", "2026-01-11T00:10")
        self.assertEqual((code, out["night_of"]), (brief.EXIT_OK, "2026-01-10"))

    def test_bedtime_defaults_to_garmin_optimal_window(self):
        code, out = self.call("bedtime", "--tz", TZ, "--now", "2026-01-10T23:00")
        self.assertEqual((out["wake"], out["wake_source"]), ("07:30", "garmin_optimal_window"))

    def test_fixed_offset_timezone_matches_iana_name(self):
        code, out = self.call("morning", "--tz", "+08:00", "--now", "2026-01-10T09:00")
        self.assertEqual((code, out["data_arrived"], out["timezone"]), (brief.EXIT_OK, "08:30", "+08:00"))

    def test_missing_timezone_is_a_config_error(self):
        code, out = self.call("morning", "--now", "2026-01-10T09:00")
        self.assertEqual((code, out["status"]), (brief.EXIT_CONFIG, "error"))

    def test_http_errors_map_to_exit_codes(self):
        for status, expected in ((401, brief.EXIT_REFUSED), (403, brief.EXIT_REFUSED), (429, brief.EXIT_RATE), (500, brief.EXIT_NETWORK)):
            def opener(request, timeout, status=status):
                raise urllib.error.HTTPError(request.full_url, status, "x", {}, None)
            with self.assertRaises(brief.Outcome) as caught:
                brief.http("GET", "/x", authorization="Bearer t", opener=opener)
            self.assertEqual(caught.exception.code, expected)

        def offline(request, timeout):
            raise urllib.error.URLError("down")
        with self.assertRaises(brief.Outcome) as caught:
            brief.http("GET", "/x", authorization="Bearer t", opener=offline)
        self.assertEqual(caught.exception.code, brief.EXIT_NETWORK)

    def test_token_is_cached_per_key(self):
        posts = []
        payload = base64.urlsafe_b64encode(json.dumps({"exp": time.time() + 86400}).encode()).decode().rstrip("=")
        token = f"h.{payload}.s"

        class Response(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        def opener(request, timeout):
            posts.append(request.get_header("Authorization"))
            return Response(token.encode())

        self.assertEqual(brief.bearer_token("key-a", opener=opener), token)
        self.assertEqual(brief.bearer_token("key-a", opener=opener), token)
        brief.bearer_token("key-b", opener=opener)
        self.assertEqual(posts, ["ApiKey key-a", "ApiKey key-b"])

    def test_check_verifies_key_with_fresh_token_exchange(self):
        key_file = self.fake_key_file()
        cache = pathlib.Path(self.tmp.name) / "token.json"
        brief.write_private(cache, {"key_fingerprint": hashlib.sha256(b"fake-key-for-tests").hexdigest(),
                                    "access_token": "cached-token", "expires_at": time.time() + 10 * 3600})
        payload = base64.urlsafe_b64encode(json.dumps({"exp": time.time() + 86400}).encode()).decode().rstrip("=")
        fresh = f"h.{payload}.s"
        posts = []

        class Response(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        def opener(request, timeout):
            posts.append((request.get_method(), request.full_url, request.get_header("Authorization")))
            return Response(fresh.encode())

        code, out = self.call("check", "--tz", TZ, "--key-file", key_file, opener=opener)
        self.assertEqual((code, out["status"], out["key_verified"]), (brief.EXIT_OK, "ok", True))
        self.assertEqual((out["kind"], out["timezone"], out["key_source"], out["state_dir"]), ("check", TZ, "file", self.tmp.name))
        self.assertEqual(posts, [("POST", brief.ORIGIN + brief.TOKEN_PATH, "ApiKey fake-key-for-tests")])
        self.assertEqual(out["token_cached_hours_left"], 24.0)
        self.assertEqual(json.loads(cache.read_text(encoding="utf-8"))["access_token"], fresh)

    def test_check_reports_refused_key_as_exit_3(self):
        key_file = self.fake_key_file()
        for status in (401, 403):
            with self.subTest(status=status):
                def opener(request, timeout, status=status):
                    raise urllib.error.HTTPError(request.full_url, status, "x", {}, None)
                code, out = self.call("check", "--tz", TZ, "--key-file", key_file, opener=opener)
                self.assertEqual((code, out["status"]), (brief.EXIT_REFUSED, "error"))

    def test_check_reports_rate_limit_as_exit_4(self):
        def opener(request, timeout):
            raise urllib.error.HTTPError(request.full_url, 429, "x", {}, None)
        code, out = self.call("check", "--tz", TZ, "--key-file", self.fake_key_file(), opener=opener)
        self.assertEqual((code, out["status"]), (brief.EXIT_RATE, "error"))

    def test_check_reports_network_error_as_exit_5(self):
        def opener(request, timeout):
            raise urllib.error.URLError("down")
        code, out = self.call("check", "--tz", TZ, "--key-file", self.fake_key_file(), opener=opener)
        self.assertEqual((code, out["status"]), (brief.EXIT_NETWORK, "error"))


class FullFakeGarmin(FakeGarmin):
    """Configurable Garmin mock supporting activities, custom RHR, and request capture."""

    def __init__(self, hrv=READY_HRV, nights=NIGHTS, rhr=None, acts=None, activities_error=None):
        super().__init__(hrv=hrv, nights=nights)
        self._rhr = rhr if rhr is not None else {"restingHeartRate": 50, "lastSevenDaysAvgRestingHeartRate": 48}
        self._acts = acts if acts is not None else []
        self._activities_error = activities_error
        self.sleep_calls = []

    def sleep_nights(self, start, end):
        self.sleep_calls.append((start, end))
        return super().sleep_nights(start, end)

    def heart_rate(self, day):
        return self._count(self._rhr)

    def activities(self, start_date, end_date, start=0, limit=20):
        self.requests += 1
        if self._activities_error is not None:
            raise self._activities_error
        matched = []
        for item in self._acts:
            local_day = brief.activity_local_date(item)
            if local_day is None or (start_date <= local_day <= end_date):
                matched.append(item)
        return matched[start:start + limit]


class FakeBridge:
    """In-memory Wrist Bridge client double matching /v1/agent/* semantics."""

    token = "synthetic-local-only"

    def __init__(self, *, paired=True, last_sync_at=1796083200, cards=None, checkins=None):
        self.paired = paired
        self.last_sync_at = last_sync_at
        self.cards = {"morning": None, "day": None, "bedtime": None, **(cards or {})}
        self.checkins = {"morning": None, "day": None, "bedtime": None, **(checkins or {})}
        self.ver = 1
        self.status_calls = 0
        self.put_calls = []
        self.checkin_calls = []
        self.fallback_ack_calls = []
        self.force_already_acknowledged = False
        self.force_already_seen = False
        self.watch_lang = None

    def status(self):
        self.status_calls += 1
        return {
            "slot_revisions": {"day": 0, "morning": 0, "bedtime": 0}, "card_contract": 2,
            "activity_receipts": [{"for_date": c["for_date"], "delivery_key": c["activity_key"]}
                                  for _, c in self.put_calls if "activity_key" in c],
            "paired": self.paired,
            "last_sync_at": self.last_sync_at,
            "app_version": "1.1.0",
            "watch_lang": self.watch_lang,
            "cards": dict(self.cards),
            "checkins": dict(self.checkins),
        }

    def put_card(self, slot, card):
        self.ver += 1
        saved = {"slot": slot, "ver": self.ver, "fallback_sent_at": None, **card}
        self.cards[slot] = saved
        self.checkins[slot] = {"for_date": card["for_date"], "result": "card", "at": int(time.time())}
        self.put_calls.append((slot, card))
        return saved

    def check_in(self, slot, for_date, result, reason=None):
        entry = {"slot": slot, "for_date": for_date, "result": result, "reason": reason}
        self.checkins[slot] = entry
        self.checkin_calls.append(entry)
        return {"ok": True, **entry}

    def clear_card(self, slot, for_date, *, hold=False):
        self.last_hold = hold
        self.cards[slot] = None
        self.check_in(slot, for_date, "quiet")
        return {"slot": slot, "for_date": for_date, "result": "quiet", "cleared": True}

    def ack_fallback(self, slot, ver):
        self.fallback_ack_calls.append((slot, ver))
        card = self.cards.get(slot)
        if not isinstance(card, dict) or card.get("ver") != ver:
            raise brief.Outcome(brief.EXIT_NETWORK, "error", "card mismatch")
        if self.force_already_seen:
            return {
                "acknowledged": False,
                "already_acknowledged": False,
                "already_seen": True,
                "slot": slot,
                "ver": ver,
                "fallback_sent_at": None,
            }
        if self.force_already_acknowledged or card.get("fallback_sent_at") is not None:
            ts = card.get("fallback_sent_at") or int(time.time())
            card["fallback_sent_at"] = ts
            return {
                "acknowledged": False,
                "already_acknowledged": True,
                "slot": slot,
                "ver": ver,
                "fallback_sent_at": ts,
            }
        ts = int(time.time())
        card["fallback_sent_at"] = ts
        return {
            "acknowledged": True,
            "already_acknowledged": False,
            "slot": slot,
            "ver": ver,
            "fallback_sent_at": ts,
        }


def load_limits():
    if LIMITS_PATH.exists():
        return json.loads(LIMITS_PATH.read_text(encoding="utf-8"))
    return {
        "slots": ["morning", "day", "bedtime"],
        "states": ["rest", "breathe", "bedtime", "easy", "push", "payoff"],
        "tones": ["alert", "caution", "calm", "easy", "good", "payoff", "neutral"],
        "decays": ["seen", "window"],
        "notify_states": ["rest", "bedtime"],
        "max_lengths": {
            "headline": 18,
            "sub": 26,
            "detail": 120,
            "notify_title": 20,
            "notify_sub": 30,
            "notify_body": 80,
        },
        "max_card_ttl_seconds": 64800,
    }


def assert_card_valid(test, slot, card, now_ts=None):
    limits = load_limits()
    max_len = limits["max_lengths"]
    test.assertIn(slot, limits["slots"])
    test.assertIn(card["state"], limits["states"])
    test.assertIn(card["tone"], limits["tones"])
    test.assertIn(card["decay"], limits["decays"])

    def is_printable_text(text):
        return isinstance(text, str) and len(text) > 0 and brief.coach.is_printable_watch_text(text)

    test.assertTrue(is_printable_text(card["headline"]), f"bad headline: {card['headline']!r}")
    test.assertEqual(card["headline"], card["headline"].upper())
    test.assertLessEqual(len(card["headline"]), max_len["headline"])
    test.assertTrue(is_printable_text(card["sub"]), f"bad sub: {card['sub']!r}")
    test.assertLessEqual(len(card["sub"]), max_len["sub"])
    test.assertTrue(is_printable_text(card["detail"]), f"bad detail: {card['detail']!r}")
    test.assertLessEqual(len(card["detail"]), max_len["detail"])

    if "expires_in_min" in card:
        test.assertGreater(card["expires_in_min"], 0)
        test.assertLessEqual(card["expires_in_min"] * 60, limits["max_card_ttl_seconds"])
    else:
        test.assertIn("show_at", card)
        test.assertIn("expires_at", card)
        test.assertGreater(card["expires_at"], card["show_at"])
        if now_ts is not None:
            test.assertGreater(card["expires_at"], now_ts)
            test.assertLessEqual(card["expires_at"] - now_ts, limits["max_card_ttl_seconds"])

    notify = card.get("notify")
    if notify is not None:
        test.assertIn(card["state"], limits["notify_states"])
        test.assertEqual(notify["id"], f"{card['for_date']}-{slot}")
        test.assertTrue(is_printable_text(notify["title"]))
        test.assertLessEqual(len(notify["title"]), max_len["notify_title"])
        test.assertTrue(is_printable_text(notify["sub"]))
        test.assertLessEqual(len(notify["sub"]), max_len["notify_sub"])
        test.assertTrue(is_printable_text(notify["body"]))
        test.assertLessEqual(len(notify["body"]), max_len["notify_body"])

    # Verify projected watch sync response stays within max_sync_response_bytes (768 UTF-8 bytes)
    wire_card = {k: v for k, v in card.items() if k not in ("for_date", "show_in_min", "expires_in_min")}
    wire_card.setdefault("show_at", 1796083200)
    wire_card.setdefault("expires_at", 1796095800)
    wire_card["ver"] = 999
    sync_payload = {"ver": 999, "card": wire_card, "next_at": 1796134500, "agent_seen_at": 1796083300}
    raw_bytes = json.dumps(sync_payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    test.assertLessEqual(len(raw_bytes), limits.get("max_sync_response_bytes", 768))


class CloudAndMetricsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = contextlib.ExitStack()
        for name in (
            "GARMIN_BRIEF_TZ",
            "GARMIN_PERSONAL_API_KEY",
            "GARMIN_BRIEF_FIXTURE",
            "WRIST_BRIDGE_URL",
            "WRIST_BRIDGE_TOKEN",
        ):
            self.env.enter_context(_unset(name))
        os.environ["GARMIN_BRIEF_STATE_DIR"] = self.tmp.name
        os.environ["WRIST_BRIDGE_TOKEN_FILE"] = str(pathlib.Path(self.tmp.name) / "no-token")

    def tearDown(self):
        os.environ.pop("GARMIN_BRIEF_STATE_DIR", None)
        os.environ.pop("WRIST_BRIDGE_TOKEN_FILE", None)
        self.env.close()
        self.tmp.cleanup()

    def call(self, *argv, garmin=None, garmin_factory=None, bridge=None, bridge_factory=None):
        out = io.StringIO()
        g_factory = garmin_factory if garmin_factory is not None else (lambda: garmin or FullFakeGarmin())
        b_factory = bridge_factory if bridge_factory is not None else ((lambda: bridge) if bridge is not None else None)
        with contextlib.redirect_stdout(out):
            code = brief.main(list(argv), garmin_factory=g_factory, bridge_factory=b_factory)
        text = out.getvalue()
        return code, (json.loads(text) if text.strip().startswith("{") else text)

    # --- T1: measured comparison coverage ---

    def test_missing_recovery_measurements_have_no_comparison(self):
        hint = brief.recovery_coverage(
            sleep={"minutes": None, "need_minutes": None},
            hrv={"last_night": None, "balanced_low": None, "status": None},
            rhr={"today": None, "avg_7d": None},
            resp={"last_night": None, "avg_prev_7": None, "valid_days": 0},
        )
        self.assertEqual(hint, {"hrv": False, "resting_hr": False, "sleep": False, "respiration": False})

    def test_render_text_handles_unknown_safely(self):
        facts = {
            "kind": "morning",
            "status": "ready",
            "date": "2026-01-10", "yesterday_activities": [],
            "hint": {"level": "unknown", "reasons": [], "coverage": {"hrv": False, "resting_hr": False, "sleep": False, "respiration": False}},
            "sleep": {"minutes": None, "need_minutes": None},
            "hrv": {"last_night": None, "balanced_low": None, "balanced_high": None},
            "resting_hr": {"today": None, "avg_7d": None},
        }
        rendered = brief.render_text(facts)
        self.assertIn("今日靜息心率：無可用紀錄", rendered)
        self.assertNotIn("少睡", rendered)

    def test_morning_post_all_null_signals_keeps_slot_available_for_agent(self):
        empty_hrv = {"hrvSummary": {"calendarDate": "2026-01-10", "lastNightAvg": None, "weeklyAvg": None,
                                    "baseline": {}, "status": None, "createTimeStamp": "2026-01-10T00:30:00.0"}}
        garmin = FullFakeGarmin(hrv=empty_hrv, nights=[], rhr={})
        bridge = FakeBridge()
        code, out = self.call("morning", "--post", "--tz", TZ, "--now", "2026-01-10T09:00", garmin=garmin, bridge=bridge)
        self.assertEqual(code, brief.EXIT_OK)

        self.assertEqual(out["coverage"], {"hrv": False, "resting_hr": False, "sleep": False, "respiration": False})
        self.assertEqual(bridge.put_calls, [])
        self.assertEqual(bridge.checkin_calls, [])
        self.assertEqual(out["status"], "awaiting_agent")

    # --- T1: respiration valid_days & >= 5 nights threshold ---

    def test_respiration_under_5_valid_nights_returns_null_avg(self):
        nights = [night(f"2026-01-{d:02d}", 450, resp=(14.0 if d <= 6 else None)) for d in range(3, 10)] + [
            night("2026-01-10", 450, resp=16.5, start="2026-01-10T00:00:00", end="2026-01-10T07:30:00")
        ]
        code, out = self.call("morning", "--tz", TZ, "--now", "2026-01-10T09:00", garmin=FullFakeGarmin(nights=nights))
        self.assertEqual(code, brief.EXIT_OK)
        self.assertEqual(out["respiration"]["valid_days"], 4)
        self.assertIsNone(out["respiration"]["avg_prev_7"])
        self.assertFalse(out["coverage"]["respiration"])

    def test_respiration_at_least_5_valid_nights_computes_avg(self):
        nights = [night(f"2026-01-{d:02d}", 450, resp=(14.0 if d <= 7 else None)) for d in range(3, 10)] + [
            night("2026-01-10", 450, resp=15.6, start="2026-01-10T00:00:00", end="2026-01-10T07:30:00")
        ]
        code, out = self.call("morning", "--tz", TZ, "--now", "2026-01-10T09:00", garmin=FullFakeGarmin(nights=nights))
        self.assertEqual(code, brief.EXIT_OK)
        self.assertEqual(out["respiration"]["valid_days"], 5)
        self.assertEqual(out["respiration"]["avg_prev_7"], 14.0)
        self.assertTrue(out["coverage"]["respiration"])


    # --- T1: bedtime 14 nights, stale rejection, circular median & habit metrics ---

    def test_bedtime_rejects_stale_night(self):
        stale_nights = [night(f"2026-01-{d:02d}", 420) for d in range(3, 10)]  # ends 2026-01-09, missing 2026-01-10
        code, out = self.call("bedtime", "--tz", TZ, "--wake", "07:30", "--now", "2026-01-10T22:55", garmin=FullFakeGarmin(nights=stale_nights))
        self.assertEqual((code, out["status"]), (brief.EXIT_LATER, "later"))

    def test_circular_median_across_midnight(self):
        # 23:30, 23:50, 00:10, 00:30 -> 00:00 (0), NOT 12:00 (720)
        med = brief.circular_median_minutes([23 * 60 + 30, 23 * 60 + 50, 10, 30])
        self.assertEqual(brief.format_minutes_hhmm(med), "00:00")
        # 23:30 and 00:30 -> 00:00
        self.assertEqual(brief.format_minutes_hhmm(brief.circular_median_minutes([1410, 30])), "00:00")
        # 3 normal nights + 1 late outlier -> median stays near cluster
        med_outlier = brief.circular_median_minutes([23 * 60, 23 * 60 + 10, 23 * 60 + 20, 2 * 60])
        self.assertEqual(brief.format_minutes_hhmm(med_outlier), "23:15")
        # Signed earlier_than_habit across midnight
        self.assertEqual(brief.circular_earlier_minutes(15, 23 * 60 + 30), 45)    # 23:30 is 45m earlier than 00:15
        self.assertEqual(brief.circular_earlier_minutes(23 * 60 + 30, 0), -30)    # 00:00 is 30m later than 23:30

    def test_bedtime_14_nights_and_habit_metrics(self):
        starts = [
            "2025-12-27T23:30:00", "2025-12-28T23:50:00", "2025-12-30T00:10:00", "2025-12-31T00:30:00",
            "2025-12-31T23:30:00", "2026-01-01T23:50:00", "2026-01-03T00:10:00", "2026-01-04T00:30:00",
            "2026-01-04T23:30:00", "2026-01-05T23:50:00", "2026-01-07T00:10:00", "2026-01-08T00:30:00",
            "2026-01-08T23:30:00", "2026-01-10T00:30:00",
        ]
        nights_14 = []
        base = dt.date(2025, 12, 28)
        for i, s in enumerate(starts):
            d = (base + dt.timedelta(days=i)).isoformat()
            item = night(d, 440, need=450, next_need=480, start=s, end=f"{d}T07:20:00")
            item["nextSleepNeed"]["baseline"] = 450
            nights_14.append(item)
        garmin = FullFakeGarmin(nights=nights_14)
        code, out = self.call("bedtime", "--tz", TZ, "--wake", "07:30", "--now", "2026-01-10T22:55", garmin=garmin)
        self.assertEqual(code, brief.EXIT_OK)
        self.assertEqual(garmin.sleep_calls, [("2025-12-28", "2026-01-10")])
        self.assertEqual(out["requests"], 1)
        self.assertEqual(out["baseline_need_minutes"], 450)
        self.assertEqual(out["actual_need_minutes"], 480)
        self.assertEqual(out["need_minutes"], 480)
        self.assertEqual(out["delta_need_minutes"], 30)
        self.assertEqual(out["usual_sleep_start"], "00:00")
        self.assertEqual(out["in_bed_by"], "23:00")  # 07:30 - (480 + 30) = 23:00
        self.assertEqual(out["earlier_than_habit_minutes"], 60)  # 23:00 is 60m earlier than 00:00

    # --- T1: yesterday activities ---

    def test_morning_yesterday_activities_and_graceful_fallback(self):
        acts = [
            {"activityId": 1, "activityName": "Easy Run", "activityType": {"typeKey": "running"},
             "startTimeLocal": "2026-01-09 07:00:00", "duration": 2700, "averageHR": 145, "activityTrainingLoad": 68},
            {"activityId": 2, "activityName": "Core", "activityType": {"typeKey": "strength_training"},
             "startTimeLocal": "2026-01-09 19:00:00", "duration": 1200, "averageHR": 110, "activityTrainingLoad": 20},
        ]
        code, out = self.call("morning", "--tz", TZ, "--now", "2026-01-10T09:00", garmin=FullFakeGarmin(acts=acts))
        self.assertEqual(code, brief.EXIT_OK)
        self.assertTrue(out["activities_complete"])
        self.assertEqual(out["yesterday_workout_minutes"], 65)
        self.assertEqual(len(out["yesterday_activities"]), 2)
        self.assertEqual(out["yesterday_activities"][0], {"type": "running", "minutes": 45, "avg_hr": 145, "training_load": 68})

        # Fallback when activities endpoint returns an error
        err_garmin = FullFakeGarmin(activities_error=brief.Outcome(brief.EXIT_NETWORK, "error", "unavailable"))
        code, out = self.call("morning", "--force", "--tz", TZ, "--now", "2026-01-10T09:00", garmin=err_garmin)
        self.assertEqual(code, brief.EXIT_OK)
        self.assertFalse(out["activities_complete"])
        self.assertIsNone(out["yesterday_workout_minutes"])
        self.assertEqual(out["yesterday_activities"], [])

    # --- T1: --post stateless pre-check, no Garmin call when already done, not_synced retry ---

    def test_morning_hold_clears_existing_advice_without_garmin(self):
        b = FakeBridge(cards={"morning": {"state": "push", "for_date": "2026-01-10"}})
        code, result = self.call("morning", "--post", "--hold", "--tz", TZ,
                                 "--now", "2026-01-10T08:00", bridge=b,
                                 garmin_factory=lambda: self.fail("unexpected Garmin call"))
        self.assertEqual((code, result["status"]), (0, "held"))
        self.assertIsNone(b.cards["morning"])
        self.assertFalse(b.put_calls)
        self.assertTrue(b.last_hold)
        self.assertEqual(b.checkins["morning"]["result"], "quiet")

    def test_hold_and_withdraw_require_confirmed_dated_slot(self):
        for command, flag, slot in (("morning", "--hold", "morning"), ("activity", "--withdraw", "day")):
            correct = {"cleared": True, "slot": slot, "for_date": "2026-01-10", "result": "quiet"}
            for receipt in (None, {}, dict(correct, slot="bedtime"), dict(correct, cleared=False),
                            dict(correct, for_date="2026-01-09"), dict(correct, result="card")):
                bridge = FakeBridge()
                with self.subTest(flag=flag, receipt=receipt), patch.object(bridge, "clear_card", return_value=receipt):
                    code, out = self.call(command, "--post", flag, "--tz", TZ, "--now", "2026-01-10T10:00", bridge=bridge)
                    self.assertEqual((code, out["status"]), (brief.EXIT_NETWORK, "error"))
            code, out = self.call(command, "--post", flag, "--tz", TZ, "--now", "2026-01-10T10:00", bridge=FakeBridge())
            self.assertEqual((code, out["status"]), (brief.EXIT_OK, "held" if flag == "--hold" else "withdrawn"))

    def test_post_skips_garmin_when_bridge_has_card_or_quiet_checkin(self):
        garmin_created = []

        def fail_if_called():
            garmin_created.append(True)
            raise AssertionError("Garmin must not be called when Bridge already has today's slot done")

        # Case 1: Bridge already has today's card
        bridge_card = FakeBridge(cards={"morning": {"for_date": "2026-01-10", "ver": 5}})
        code, out = self.call("morning", "--post", "--tz", TZ, "--now", "2026-01-10T09:00",
                              garmin_factory=fail_if_called, bridge=bridge_card)
        self.assertEqual((code, out["status"]), (brief.EXIT_DONE, "already_sent"))
        self.assertEqual(garmin_created, [])
        self.assertEqual(bridge_card.status_calls, 1)

        # Case 2: Bridge already has quiet checkin for today
        bridge_quiet = FakeBridge(checkins={"morning": {"for_date": "2026-01-10", "result": "quiet"}})
        code, out = self.call("morning", "--post", "--tz", TZ, "--now", "2026-01-10T09:00",
                              garmin_factory=fail_if_called, bridge=bridge_quiet)
        self.assertEqual((code, out["status"]), (brief.EXIT_DONE, "already_sent"))
        self.assertEqual(garmin_created, [])

    def test_post_not_synced_checkin_does_not_block_retry_and_no_sent_json(self):
        bridge = FakeBridge(checkins={"morning": {"for_date": "2026-01-10", "result": "not_synced"}})
        garmin = FullFakeGarmin()
        code, out = self.call("morning", "--post", "--coach-detail", "Walk today.", "--tz", TZ, "--now", "2026-01-10T09:00", garmin=garmin, bridge=bridge)
        self.assertEqual(code, brief.EXIT_OK)
        self.assertGreater(garmin.requests, 0)
        self.assertEqual(len(bridge.put_calls), 1)
        self.assertFalse((pathlib.Path(self.tmp.name) / "sent.json").exists())

    def test_post_missing_bridge_config_fails_with_exit_config(self):
        garmin_called = []
        code, out = self.call("morning", "--post", "--tz", TZ, "--now", "2026-01-10T09:00",
                              garmin_factory=lambda: garmin_called.append(True))
        self.assertEqual((code, out["status"]), (brief.EXIT_CONFIG, "error"))
        self.assertEqual(garmin_called, [])

    def test_morning_post_ready_from_sleep_when_hrv_missing(self):
        bridge = FakeBridge()
        code, out = self.call("morning", "--post", "--coach-detail", "Walk today.", "--tz", TZ, "--now", "2026-01-10T09:00",
                              garmin=FullFakeGarmin(hrv={"hrvSummary": None}), bridge=bridge)
        self.assertEqual((code, out["status"]), (brief.EXIT_OK, "ready"))
        self.assertEqual((out["hrv"]["last_night"], out["hrv"]["status"], out["data_arrived"]), (None, None, None))
        self.assertEqual(bridge.checkin_calls, [])
        self.assertEqual(len(bridge.put_calls), 1)
        slot, card = bridge.put_calls[0]
        self.assertEqual((slot, card["state"], card["tone"]), ("morning", "easy", "neutral"))
        self.assertNotEqual(card["headline"], "SYNC WATCH")
        self.assertNotIn("HRV", card["detail"])
        assert_card_valid(self, slot, card)

    def test_partial_readings_do_not_publish_before_or_after_cutoff(self):
        missing = FullFakeGarmin(hrv={"hrvSummary": None}, nights=NIGHTS_BEFORE_SYNC)
        bridge = FakeBridge()
        for time in ("08:00", "11:05"):
            code, out = self.call("morning", "--post", "--tz", TZ, "--now", f"2026-01-10T{time}",
                                  garmin=missing, bridge=bridge)
            self.assertEqual((code, out["status"]), (brief.EXIT_OK, "awaiting_agent"))
            self.assertIsNone(out["hrv"]["last_night"])
            self.assertFalse(bridge.put_calls or bridge.checkin_calls)
        code, out = self.call("morning", "--post", "--coach-detail", "Keep your planned walk short.",
                              "--tz", TZ, "--now", "2026-01-10T11:06", garmin=missing, bridge=bridge)
        self.assertEqual((code, out["bridge"]["card"]["detail"]), (0, "Keep your planned walk short."))

    def test_bedtime_preview_and_final_use_the_same_time(self):
        bridge = FakeBridge()
        flags = ("--wake", "07:00", "--tz", TZ, "--now", "2026-01-10T16:00")
        code, preview = self.call("bedtime", "--preview", *flags, garmin=FullFakeGarmin(), bridge=bridge)
        self.assertEqual(code, 0)
        self.assertEqual(bridge.status_calls, 0)
        code, final = self.call("bedtime", "--post", *flags, garmin=FullFakeGarmin(), bridge=bridge)
        self.assertEqual(code, 0)
        self.assertEqual(preview["in_bed_by"], final["in_bed_by"])
        self.assertIn(preview["in_bed_by"], final["bridge"]["card"]["detail"])

    def test_full_chat_preview_uses_post_evidence_without_publishing(self):
        session = {"date": "2026-01-10", "sport": "run", "intensity": "easy",
                   "title": "Easy run", "watch_plan": "30 minutes easy"}
        plan_path = pathlib.Path(self.tmp.name) / "accepted.json"
        plan_path.write_text(json.dumps({"version": 1, "sessions": [session]}))
        args = ("--tz", TZ, "--now", "2026-01-10T09:00", "--plan", str(plan_path))
        code, preview = self.call("morning", "--preview", "--full", *args, garmin=FullFakeGarmin())
        pending_code, pending = self.call("morning", "--post", *args, garmin=FullFakeGarmin(), bridge=FakeBridge())
        self.assertEqual((code, pending_code), (0, 0))
        for key in ("coverage", "personal_training_load", "hrv", "planned_sessions"):
            self.assertEqual(preview[key], pending[key])
        self.assertEqual(preview["planned_sessions"][0]["title"], "Easy run")
        self.assertNotIn("bridge", preview)
        self.assertEqual(self.call("morning", *args, garmin=FullFakeGarmin())[0], 0)

    def test_missing_tonight_need_cannot_reuse_last_nights_target(self):
        nights = [night("2026-01-10", 440, need=450)]
        del nights[0]["nextSleepNeed"]
        code, out = self.call("bedtime", "--preview", "--tz", TZ, "--wake", "07:00",
                              "--now", "2026-01-10T16:00", garmin=FullFakeGarmin(nights=nights))
        self.assertEqual(code, brief.EXIT_LATER)
        self.assertNotIn("in_bed_by", out)

    def test_absent_activity_response_cannot_establish_zero_load(self):
        class NoData:
            def activities(self, *args, **kwargs):
                return {"message": "unavailable"}

        yesterday, _, complete = brief.fetch_yesterday_activities(NoData(), "2026-01-09")
        facts = brief.personal_training_load(NoData(), dt.date(2026, 1, 10), yesterday, complete)
        self.assertFalse(complete)
        self.assertIsNone(facts["yesterday_load"])
        self.assertFalse(facts["history_complete"])

    def test_training_load_compares_only_complete_recorded_training_days(self):
        acts = [{"startTimeLocal": "2026-01-07 08:00:00", "activityTrainingLoad": 30},
                {"startTimeLocal": "2026-01-07 18:00:00", "activityTrainingLoad": 40},
                {"startTimeLocal": "2026-01-06 08:00:00", "activityTrainingLoad": 90},
                {"startTimeLocal": "2026-01-05 08:00:00"}]
        history = brief.personal_training_load(FullFakeGarmin(acts=acts), dt.date(2026, 1, 10),
                                               [{"training_load": 4}, {"training_load": 96}], True)
        self.assertEqual(history["days_with_load"], 2)
        self.assertEqual(history["median_training_day_load"], 80)
        self.assertEqual(history["yesterday_load"], 100)

    def test_bedtime_post_morning_anchors_to_tonight_with_show_at_and_expires_at(self):
        tz_obj = brief.ZoneInfo(TZ)
        now = dt.datetime(2026, 1, 10, 8, 30, tzinfo=tz_obj)
        bridge = FakeBridge()
        code, out = self.call("bedtime", "--post", "--tz", TZ, "--wake", "07:30", "--now", "2026-01-10T08:30",
                              garmin=FullFakeGarmin(), bridge=bridge)
        self.assertEqual(code, brief.EXIT_OK)
        self.assertEqual(out["night_of"], "2026-01-10")
        slot, card = bridge.put_calls[0]
        self.assertEqual((slot, card["for_date"], card["state"], card["decay"]), ("bedtime", "2026-01-10", "bedtime", "window"))
        expected_show = int(dt.datetime(2026, 1, 10, 22, 20, tzinfo=tz_obj).timestamp())
        expected_exp = int(dt.datetime(2026, 1, 10, 23, 20, tzinfo=tz_obj).timestamp())
        self.assertEqual(card["show_at"], expected_show)
        self.assertEqual(card["expires_at"], expected_exp)
        self.assertEqual(card["expires_at"] - card["show_at"], 60 * 60)
        self.assertNotIn("notify", card)
        assert_card_valid(self, slot, card, now_ts=int(now.timestamp()))

    def test_bedtime_post_clamps_ttl_to_18h(self):
        tz_obj = brief.ZoneInfo(TZ)
        now = dt.datetime(2026, 1, 10, 6, 0, tzinfo=tz_obj)
        bridge = FakeBridge()
        # Wake 09:00 puts the deadline after midnight, beyond 18h from this early run.
        code, out = self.call("bedtime", "--post", "--tz", TZ, "--wake", "09:00", "--now", "2026-01-10T06:00",
                              garmin=FullFakeGarmin(), bridge=bridge)
        self.assertEqual(code, brief.EXIT_OK)
        slot, card = bridge.put_calls[0]
        now_ts = int(now.timestamp())
        self.assertLessEqual(card["expires_at"] - now_ts, brief.MAX_CARD_TTL_SECONDS)
        self.assertGreater(card["expires_at"], card["show_at"])
        assert_card_valid(self, slot, card, now_ts=now_ts)

    def test_bedtime_post_stale_night_checks_in_not_synced(self):
        stale = [night(f"2026-01-{d:02d}", 420) for d in range(3, 10)]
        bridge = FakeBridge()
        code, out = self.call("bedtime", "--post", "--tz", TZ, "--wake", "07:30", "--now", "2026-01-10T08:00",
                              garmin=FullFakeGarmin(nights=stale), bridge=bridge)
        self.assertEqual((code, out["status"]), (brief.EXIT_LATER, "later"))
        self.assertEqual(bridge.checkin_calls[-1]["slot"], "bedtime")
        self.assertEqual(bridge.checkin_calls[-1]["result"], "not_synced")

    # --- T1: activity subcommand & activity --post ---

    def test_activity_local_and_post_with_non_ascii_name(self):
        acts = [
            {"activityId": 55, "activityName": "台北河濱間歇跑", "activityType": {"typeKey": "running"},
             "startTimeLocal": "2026-01-10 12:30:00", "duration": 2700, "elapsedDuration": 2700, "averageHR": 162, "activityTrainingLoad": 95},
        ]
        # Local mode
        code, out = self.call("activity", "--tz", TZ, "--now", "2026-01-10T14:00", garmin=FullFakeGarmin(acts=acts))
        self.assertEqual((code, out["kind"], out["status"]), (brief.EXIT_OK, "activity", "ready"))
        self.assertEqual(out["activity"]["minutes"], 45)
        code, out = self.call("activity", "--tz", TZ, "--now", "2026-01-10T14:05", garmin=FullFakeGarmin(acts=acts))
        self.assertEqual((code, out["status"]), (brief.EXIT_DONE, "already_sent"))

        # --post mode
        bridge = FakeBridge()
        code, out = self.call("activity", "--post", "--activity-id", "55", "--coach-detail", "Cool down.", "--tz", TZ, "--now", "2026-01-10T14:00",
                              garmin=FullFakeGarmin(acts=acts), bridge=bridge)
        self.assertEqual(code, brief.EXIT_OK)
        slot, card = bridge.put_calls[0]
        self.assertEqual((slot, card["state"], card["decay"]), ("day", "payoff", "seen"))
        assert_card_valid(self, slot, card)

        # Second --post run consumes no new version
        code, out = self.call("activity", "--post", "--activity-id", "55", "--coach-detail", "Cool down.", "--tz", TZ, "--now", "2026-01-10T14:15",
                              garmin=FullFakeGarmin(acts=acts), bridge=bridge)
        self.assertEqual((code, out["status"]), (brief.EXIT_DONE, "already_sent"))

    def test_activity_later_when_no_activity_today(self):
        bridge = FakeBridge()
        code, out = self.call("activity", "--post", "--tz", TZ, "--now", "2026-01-10T14:00",
                              garmin=FullFakeGarmin(acts=[]), bridge=bridge)
        self.assertEqual((code, out["status"]), (brief.EXIT_LATER, "later"))
        self.assertEqual(bridge.checkin_calls[-1]["slot"], "day")
        self.assertEqual(bridge.checkin_calls[-1]["result"], "not_synced")

    # --- T1: check --bridge & GARMIN_BRIEF_FIXTURE ---

    def test_check_bridge_with_fixture_posts_setup_ok_card(self):
        os.environ["GARMIN_BRIEF_FIXTURE"] = str(SAMPLE_FIXTURE)
        bridge = FakeBridge(paired=True, last_sync_at=1796083200)
        code, out = self.call("check", "--bridge", "--tz", TZ, "--now", "2026-12-01T09:00",
                              garmin_factory=None, bridge=bridge)
        self.assertEqual(code, brief.EXIT_OK)
        self.assertEqual(out["key_source"], "fixture")
        self.assertTrue(out["paired"])
        self.assertEqual(out["last_sync_at"], 1796083200)
        self.assertEqual(out["test_card_ver"], 2)
        self.assertEqual(out["test_card_expires_in_min"], 40)
        self.assertEqual(out["expected_watch_sync_within_min"], 30)
        self.assertIn("watch_delivery_note", out)
        self.assertIn("30", out["watch_delivery_note"])
        self.assertIn("bridge_status", out)
        slot, card = bridge.put_calls[0]
        self.assertEqual((slot, card["headline"], card["state"], card["tone"], card["expires_in_min"]),
                         ("day", "SETUP OK", "payoff", "good", 40))
        assert_card_valid(self, slot, card)

        # Freshly paired watch (last_sync_at is None) expects first sync within 5 minutes
        bridge_fresh = FakeBridge(paired=True, last_sync_at=None)
        code2, out2 = self.call("check", "--bridge", "--tz", TZ, "--now", "2026-12-01T09:00",
                                garmin_factory=None, bridge=bridge_fresh)
        self.assertEqual(code2, brief.EXIT_OK)
        self.assertEqual(out2["expected_watch_sync_within_min"], 5)
        self.assertIn("5", out2["watch_delivery_note"])

    def test_first_card_requires_pairing_and_version_receipts(self):
        os.environ["GARMIN_BRIEF_FIXTURE"] = str(SAMPLE_FIXTURE)
        for status in ({}, {"paired": False}, {"paired": "true"}):
            with self.subTest(status=status):
                bridge = FakeBridge()
                bridge.status = lambda: status
                code, result = self.call("check", "--bridge", "--tz", TZ, bridge=bridge)
                self.assertEqual((code, result["status"]), (brief.EXIT_NETWORK, "error"))
                self.assertEqual(bridge.put_calls, [])
        for receipt in ({}, {"ver": None}, {"card": {"ver": 0}}, {"ver": True}):
            with self.subTest(receipt=receipt):
                bridge = FakeBridge()
                bridge.put_card = lambda slot, card: receipt
                code, result = self.call("check", "--bridge", "--tz", TZ, bridge=bridge)
                self.assertEqual((code, result["status"]), (brief.EXIT_NETWORK, "error"))
                self.assertNotIn("test_card_ver", result)
                self.assertEqual(bridge.checkin_calls, [])

    def test_bearer_token_tolerates_unwritable_state_dir(self):
        ro_dir = pathlib.Path(self.tmp.name) / "readonly"
        ro_dir.mkdir(mode=0o500)
        os.environ["GARMIN_BRIEF_STATE_DIR"] = str(ro_dir)
        payload = base64.urlsafe_b64encode(json.dumps({"exp": time.time() + 86400}).encode()).decode().rstrip("=")
        token = f"h.{payload}.s"

        class Response(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        try:
            got = brief.bearer_token("key-ro", opener=lambda req, timeout: Response(token.encode()))
            self.assertEqual(got, token)
        finally:
            ro_dir.chmod(0o700)

    def test_garmin_activities_endpoint_and_truncation_flag(self):
        seen_urls = []

        class Response(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        def opener(req, timeout):
            seen_urls.append(req.full_url)
            return Response(b"[]")

        g = brief.Garmin("tok", opener=opener)
        self.assertEqual(g.activities("2026-01-09", "2026-01-09"), [])
        self.assertEqual(
            seen_urls,
            ["https://personal.connectapi.garmin.com/activitylist-service/activities/search/activities?startDate=2026-01-09&endDate=2026-01-09&start=0&limit=20"],
        )

        # A full first page needs a second read before the day is complete.
        many = [
            {"activityId": i, "activityType": {"typeKey": "walking"},
             "startTimeLocal": "2026-01-09 08:00:00", "duration": 600}
            for i in range(20)
        ]
        code, out = self.call("morning", "--tz", TZ, "--now", "2026-01-10T09:00", garmin=FullFakeGarmin(acts=many))
        self.assertEqual(code, brief.EXIT_OK)
        self.assertTrue(out["activities_complete"])
        self.assertEqual(out["yesterday_workout_minutes"], 200)

    def test_final_today_uses_the_agent_sentence(self):
        bridge = FakeBridge()
        code, out = self.call("morning", "--post", "--coach-detail", "Take a short walk today.",
                              "--tz", TZ, "--now", "2026-01-10T09:00",
                              garmin=FullFakeGarmin(), bridge=bridge)
        self.assertEqual(code, brief.EXIT_OK)
        card = out["bridge"]["card"]
        self.assertEqual((card["headline"], card["detail"]), ("TODAY", "Take a short walk today."))
        self.assertNotIn("notify", card)
        assert_card_valid(self, "morning", card)

    def test_bedtime_post_before_6am_and_late_night_expiry_guard_and_tones(self):
        tz_obj = brief.ZoneInfo(TZ)
        bridge = FakeBridge()
        code, out = self.call("bedtime", "--post", "--tz", TZ, "--wake", "07:30", "--now", "2026-01-11T01:00",
                              garmin=FullFakeGarmin(), bridge=bridge)
        self.assertEqual((code, out["status"]), (brief.EXIT_DONE, "expired"))
        self.assertFalse(bridge.put_calls)

        # Missing sleepStartTimestampLocal across all nights -> usual_sleep_start & earlier_than_habit_minutes are None
        no_starts = [night(f"2026-01-{d:02d}", 440, need=450, next_need=490) for d in range(3, 11)]
        for item in no_starts:
            item["nextSleepNeed"]["baseline"] = 450
        bridge = FakeBridge()
        code, out = self.call("bedtime", "--post", "--tz", TZ, "--wake", "07:30", "--now", "2026-01-10T09:00",
                              garmin=FullFakeGarmin(nights=no_starts), bridge=bridge)
        self.assertEqual(code, brief.EXIT_OK)
        self.assertIsNone(out["usual_sleep_start"])
        self.assertIsNone(out["earlier_than_habit_minutes"])
        self.assertEqual(out["delta_need_minutes"], 40)
        # delta_need >= 30 -> tone == "caution"
        self.assertEqual(bridge.put_calls[0][1]["tone"], "caution")
        assert_card_valid(self, "bedtime", bridge.put_calls[0][1],
                          now_ts=int(dt.datetime(2026, 1, 10, 9, 0, tzinfo=tz_obj).timestamp()))


class BridgeHttpTest(unittest.TestCase):
    """Tests for BridgeClient retries, HTTP error mapping, and live localhost HTTP flow."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = contextlib.ExitStack()
        for name in (
            "GARMIN_BRIEF_TZ",
            "GARMIN_PERSONAL_API_KEY",
            "GARMIN_BRIEF_FIXTURE",
            "WRIST_BRIDGE_URL",
            "WRIST_BRIDGE_TOKEN",
        ):
            self.env.enter_context(_unset(name))
        os.environ["GARMIN_BRIEF_STATE_DIR"] = self.tmp.name
        os.environ["WRIST_BRIDGE_TOKEN_FILE"] = str(pathlib.Path(self.tmp.name) / "no-token")

    def tearDown(self):
        os.environ.pop("GARMIN_BRIEF_STATE_DIR", None)
        os.environ.pop("WRIST_BRIDGE_TOKEN_FILE", None)
        self.env.close()
        self.tmp.cleanup()

    def test_bridge_client_retries_5xx_and_network_errors_twice(self):
        sleeps = []

        class Response(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        # Fail twice with 503, succeed on 3rd attempt
        attempts = [0]

        def flaky_503(req, timeout):
            attempts[0] += 1
            if attempts[0] <= 2:
                raise urllib.error.HTTPError(req.full_url, 503, "unavailable", {}, io.BytesIO(b'{"error":"busy"}'))
            return Response(b'{"paired":true}')

        client = brief.BridgeClient("https://bridge.example", "tok", opener=flaky_503, sleep=sleeps.append)
        self.assertEqual(client.status(), {"paired": True})
        self.assertEqual(attempts[0], 3)
        self.assertEqual(len(sleeps), 2)

        # Persistent 500 -> 3 attempts total -> EXIT_NETWORK (5)
        attempts_500 = [0]
        sleeps.clear()

        def always_500(req, timeout):
            attempts_500[0] += 1
            raise urllib.error.HTTPError(req.full_url, 500, "err", {}, io.BytesIO(b'{"error":"boom"}'))

        client = brief.BridgeClient("https://bridge.example", "tok", opener=always_500, sleep=sleeps.append)
        with self.assertRaises(brief.Outcome) as caught:
            client.status()
        self.assertEqual(caught.exception.code, brief.EXIT_NETWORK)
        self.assertEqual(attempts_500[0], 3)
        self.assertEqual(len(sleeps), 2)

        # Persistent network error -> 3 attempts total -> EXIT_NETWORK (5)
        attempts_net = [0]
        sleeps.clear()

        def always_offline(req, timeout):
            attempts_net[0] += 1
            raise urllib.error.URLError("down")

        client = brief.BridgeClient("https://bridge.example", "tok", opener=always_offline, sleep=sleeps.append)
        with self.assertRaises(brief.Outcome) as caught:
            client.status()
        self.assertEqual(caught.exception.code, brief.EXIT_NETWORK)
        self.assertEqual(attempts_net[0], 3)

    def test_bridge_client_401_and_429_do_not_retry(self):
        for status_code, expected in ((401, brief.EXIT_REFUSED), (429, brief.EXIT_RATE)):
            calls = [0]

            def opener(req, timeout, status_code=status_code, calls=calls):
                calls[0] += 1
                raise urllib.error.HTTPError(req.full_url, status_code, "x", {}, io.BytesIO(b'{"error":"denied"}'))

            client = brief.BridgeClient("https://bridge.example", "tok", opener=opener, sleep=lambda _: None)
            with self.assertRaises(brief.Outcome) as caught:
                client.status()
            self.assertEqual(caught.exception.code, expected)
            self.assertEqual(calls[0], 1)

    def test_end_to_end_localhost_bridge_with_fixture_file(self):
        store = {"ver": 0, "cards": {"morning": None, "day": None, "bedtime": None},
                 "checkins": {"morning": None, "day": None, "bedtime": None}}
        expected_token = "wb_agt_test_secret_123"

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

            def _auth_ok(self):
                if self.headers.get("Authorization") != f"Bearer {expected_token}":
                    self._send(401, {"error": "unauthorized"})
                    return False
                return True

            def do_GET(self):
                if not self._auth_ok():
                    return
                if self.path == "/v1/agent/status":
                    self._send(200, {"paired": True, "last_sync_at": 1796083200,
                                     "slot_revisions": {"day": 0, "morning": 0, "bedtime": 0}, "card_contract": 2, "activity_receipts": [], "cards": store["cards"], "checkins": store["checkins"]})
                    return
                self._send(404, {"error": "not_found"})

            def do_PUT(self):
                if not self._auth_ok():
                    return
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                if self.path.startswith("/v1/agent/cards/"):
                    slot = self.path.rsplit("/", 1)[-1]
                    store["ver"] += 1
                    saved = {"slot": slot, "ver": store["ver"], "views": 0, "dismissed_ver": None,
                             "last_action": None, "fallback_sent_at": None, **body}
                    store["cards"][slot] = saved
                    store["checkins"][slot] = {"for_date": body["for_date"], "result": "card", "at": 1796083300}
                    self._send(200, saved)
                    return
                self._send(404, {"error": "not_found"})

            def do_POST(self):
                if not self._auth_ok():
                    return
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                if self.path == "/v1/agent/checkins":
                    store["checkins"][body["slot"]] = body
                    self._send(200, {"ok": True})
                    return
                if self.path.startswith("/v1/agent/cards/") and self.path.endswith("/fallback-ack"):
                    slot = self.path.split("/")[-2]
                    card = store["cards"].get(slot)
                    if not isinstance(card, dict):
                        self._send(404, {"error": "card_not_found"})
                        return
                    if card.get("ver") != body.get("ver"):
                        self._send(409, {"error": "version_mismatch"})
                        return
                    if card.get("fallback_sent_at") is not None:
                        self._send(200, {
                            "acknowledged": False,
                            "already_acknowledged": True,
                            "slot": slot,
                            "ver": card["ver"],
                            "fallback_sent_at": card["fallback_sent_at"],
                        })
                        return
                    card["fallback_sent_at"] = 1796134200
                    self._send(200, {
                        "acknowledged": True,
                        "already_acknowledged": False,
                        "slot": slot,
                        "ver": card["ver"],
                        "fallback_sent_at": 1796134200,
                    })
                    return
                self._send(404, {"error": "not_found"})

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            port = server.server_address[1]
            os.environ["GARMIN_BRIEF_FIXTURE"] = str(SAMPLE_FIXTURE)
            os.environ["WRIST_BRIDGE_URL"] = f"http://127.0.0.1:{port}"
            os.environ["WRIST_BRIDGE_TOKEN"] = expected_token

            def run_cli(*argv):
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    code = brief.main(list(argv))
                return code, json.loads(buf.getvalue())

            # 1. check --bridge
            code, out = run_cli("check", "--bridge", "--tz", TZ, "--now", "2026-12-01T09:00")
            self.assertEqual((code, out["paired"], out["test_card_ver"]), (brief.EXIT_OK, True, 1))
            assert_card_valid(self, "day", store["cards"]["day"])

            # 2. morning --post -> posts the final Today card; second call exits 11
            code, out = run_cli("morning", "--post", "--coach-detail", "Walk today.", "--tz", TZ, "--now", "2026-12-01T09:00")
            self.assertEqual((code, out["bridge"]["state"], out["bridge"]["ver"]), (brief.EXIT_OK, "easy", 2))
            assert_card_valid(self, "morning", store["cards"]["morning"])
            code, out = run_cli("morning", "--post", "--coach-detail", "Walk today.", "--tz", TZ, "--now", "2026-12-01T09:15")
            self.assertEqual((code, out["status"]), (brief.EXIT_DONE, "already_sent"))

            # 3. bedtime --post in the morning -> posts scheduled bedtime card; second call exits 11
            code, out = run_cli("bedtime", "--post", "--tz", TZ, "--now", "2026-12-01T09:00")
            self.assertEqual((code, out["bridge"]["state"], out["bridge"]["ver"]), (brief.EXIT_OK, "bedtime", 3))
            now_ts = int(dt.datetime(2026, 12, 1, 9, 0, tzinfo=brief.ZoneInfo(TZ)).timestamp())
            assert_card_valid(self, "bedtime", store["cards"]["bedtime"], now_ts=now_ts)
            code, out = run_cli("bedtime", "--post", "--tz", TZ, "--now", "2026-12-01T19:00")
            self.assertEqual((code, out["status"]), (brief.EXIT_DONE, "already_sent"))

            # 4. activity --post (WITHOUT --force) still posts day card even after check --bridge ran earlier today!
            code, out = run_cli("activity", "--post", "--activity-id", "1002", "--coach-detail", "Cool down.", "--tz", TZ, "--now", "2026-12-01T13:30")
            self.assertEqual((code, out["bridge"]["slot"], out["bridge"]["ver"]), (brief.EXIT_OK, "day", 4))
            assert_card_valid(self, "day", store["cards"]["day"])

            # 5. fallback --slot bedtime over localhost HTTP: due after 35m guard window, then exit 11 on rerun
            bed_show = store["cards"]["bedtime"]["show_at"]
            due_iso = dt.datetime.fromtimestamp(bed_show + 36 * 60, tz=brief.ZoneInfo(TZ)).isoformat()
            code, out = run_cli("fallback", "--slot", "bedtime", "--tz", TZ, "--now", due_iso)
            self.assertEqual((code, out["kind"], out["slot"], out["ver"]), (brief.EXIT_OK, "fallback", "bedtime", 3))
            self.assertEqual(out["reason"], "watch_not_synced_since_show")
            self.assertEqual(out["fallback_sent_at"], 1796134200)
            code, out = run_cli("fallback", "--slot", "bedtime", "--tz", TZ, "--now", due_iso)
            self.assertEqual((code, out["status"]), (brief.EXIT_DONE, "already_sent"))
        finally:
            server.shutdown()
            server.server_close()

    def test_self_review_check_bridge_does_not_block_same_day_activity_after_expiry(self):
        """Self-review: check --bridge must not poison today's day check-in for activity --post."""
        store = {"ver": 0, "cards": {"morning": None, "day": None, "bedtime": None},
                 "checkins": {"morning": None, "day": None, "bedtime": None}}

        class StatefulBridge:
            token = "synthetic"
            receipts = []
            def status(self):
                return {"slot_revisions": {"day": 0, "morning": 0, "bedtime": 0}, "card_contract": 2, "activity_receipts": self.receipts, "paired": True, "last_sync_at": 1796083200,
                        "cards": dict(store["cards"]), "checkins": dict(store["checkins"])}

            def put_card(self, slot, card):
                if "activity_key" in card:
                    self.receipts.append({"for_date": card["for_date"], "delivery_key": card["activity_key"]})
                store["ver"] += 1
                saved = {"slot": slot, "ver": store["ver"], **card}
                store["cards"][slot] = saved
                store["checkins"][slot] = {"for_date": card["for_date"], "result": "card"}
                return saved

            def check_in(self, slot, for_date, result, reason=None):
                store["checkins"][slot] = {"for_date": for_date, "result": result, "reason": reason}
                return {"ok": True}

        os.environ["GARMIN_BRIEF_FIXTURE"] = str(SAMPLE_FIXTURE)
        bridge = StatefulBridge()
        args_chk = brief.parse_args(["check", "--bridge", "--tz", TZ, "--now", "2026-12-01T08:00"])
        res_chk = brief.run(args_chk, bridge_factory=lambda: bridge)
        self.assertEqual(res_chk["test_card_ver"], 1)

        # Simulate 40-minute SETUP OK expiry (card purged, checkins retained on Bridge)
        store["cards"]["day"] = None

        # Scheduled activity --post (no --force) MUST still post today's workout card
        args_act = brief.parse_args(["activity", "--post", "--activity-id", "1002", "--coach-detail", "Cool down.", "--tz", TZ, "--now", "2026-12-01T13:30"])
        res_act = brief.run(args_act, bridge_factory=lambda: bridge)
        self.assertEqual(res_act["bridge"]["slot"], "day")
        self.assertEqual(res_act["bridge"]["card"]["headline"], "WORKOUT DONE")

        # Subsequent duplicate activity --post MUST now skip with EXIT_DONE
        with self.assertRaises(brief.Outcome) as caught:
            brief.run(args_act, bridge_factory=lambda: bridge)
        self.assertEqual(caught.exception.code, brief.EXIT_DONE)

    def test_bedtime_has_no_default_workout_gap(self):
        args = brief.parse_args(["bedtime", "--post"])
        self.assertEqual(args.workout_quiet, 0)

    def test_late_bedtime_retries_without_moving_reminder_and_honors_quiet_minutes(self):
        bridge = FakeBridge()
        args = brief.parse_args(["bedtime", "--post", "--tz", TZ, "--wake", "10:00",
                                 "--lead", "75", "--workout-quiet", "20", "--now", "2026-01-10T06:05"])
        with self.assertRaises(brief.Outcome) as caught:
            brief.run(args, garmin_factory=FullFakeGarmin, bridge_factory=lambda: bridge)
        self.assertEqual(caught.exception.code, brief.EXIT_LATER)
        self.assertFalse(bridge.put_calls)
        args.now = "2026-01-10T19:00"
        result = brief.run(args, garmin_factory=FullFakeGarmin, bridge_factory=lambda: bridge)
        self.assertEqual(result["in_bed_by"], "01:50")
        self.assertEqual(result["remind_at"], "00:35")
        self.assertEqual(result["workout_until_local"], "2026-01-11T00:35+08:00")
        self.assertEqual(bridge.put_calls[0][1]["workout_quiet_min"], 0)

    # --- Issue #10: watch-first unread phone fallback ---

    def call(self, *argv, bridge=None):
        out = io.StringIO()
        b_factory = (lambda: bridge) if bridge is not None else None
        with contextlib.redirect_stdout(out):
            code = brief.main(list(argv), bridge_factory=b_factory)
        text = out.getvalue()
        return code, (json.loads(text) if text.strip().startswith("{") else text)

    def _sample_card(self, *, slot, state, show_at, expires_at, ver=5, views=0,
                     dismissed_ver=None, last_action=None, fallback_sent_at=None):
        return {
            "for_date": "2026-01-10",
            "ver": ver,
            "state": state,
            "tone": "alert" if state == "rest" else "calm",
            "headline": "REST & HYDRATE" if state == "rest" else "IN BED BY 22:30",
            "sub": "Body feels off today" if state == "rest" else "Need 8h00m tonight",
            "detail": (
                "HRV 52 (low), RHR +5. Go light, hydrate, rest early."
                if state == "rest"
                else "Need 8h00m tonight. Lights out by 22:30 for 07:00 wake."
            ),
            "decay": "window",
            "show_at": show_at,
            "expires_at": expires_at,
            "views": views,
            "dismissed_ver": dismissed_ver,
            "last_action": last_action,
            "fallback_sent_at": fallback_sent_at,
        }

    def test_fallback_never_calls_garmin_and_works_without_garmin_key(self):
        tz_obj = brief.ZoneInfo(TZ)
        show_at = int(dt.datetime(2026, 1, 10, 21, 45, tzinfo=tz_obj).timestamp())
        expires_at = int(dt.datetime(2026, 1, 10, 23, 15, tzinfo=tz_obj).timestamp())
        bridge = FakeBridge(
            last_sync_at=show_at + 30 * 60,
            cards={"bedtime": self._sample_card(slot="bedtime", state="bedtime", show_at=show_at, expires_at=expires_at)},
        )

        def forbidden_garmin():
            raise AssertionError("fallback must never contact Garmin Personal API")

        with _unset("GARMIN_PERSONAL_API_KEY"), _unset("GARMIN_BRIEF_FIXTURE"):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                code = brief.main(
                    ["fallback", "--slot", "bedtime", "--tz", TZ, "--now", "2026-01-10T22:25"],
                    garmin_factory=forbidden_garmin,
                    bridge_factory=lambda: bridge,
                )
        out = json.loads(buf.getvalue())
        self.assertEqual(code, brief.EXIT_OK)
        self.assertEqual(out["reason"], "unseen_on_watch")
        self.assertEqual(bridge.status_calls, 1)
        self.assertEqual(bridge.fallback_ack_calls, [("bedtime", 5)])

    def test_fallback_bedtime_guard_window_reasons_text_and_dedup(self):
        tz_obj = brief.ZoneInfo(TZ)
        show_at = int(dt.datetime(2026, 1, 10, 21, 45, tzinfo=tz_obj).timestamp())
        expires_at = int(dt.datetime(2026, 1, 10, 23, 15, tzinfo=tz_obj).timestamp())
        card = self._sample_card(slot="bedtime", state="bedtime", show_at=show_at, expires_at=expires_at, ver=7)
        bridge = FakeBridge(last_sync_at=show_at + 30 * 60, cards={"bedtime": card})

        # Before show_at -> EXIT_LATER (not_due)
        code, out = self.call("fallback", "--slot", "bedtime", "--tz", TZ, "--now", "2026-01-10T21:40", bridge=bridge)
        self.assertEqual((code, out["status"]), (brief.EXIT_LATER, "not_due"))

        # Inside 35m sync guard window (34m elapsed) -> EXIT_LATER (not_due), no ack
        code, out = self.call("fallback", "--slot", "bedtime", "--tz", TZ, "--now", "2026-01-10T22:19", bridge=bridge)
        self.assertEqual((code, out["status"]), (brief.EXIT_LATER, "not_due"))
        self.assertEqual(bridge.fallback_ack_calls, [])

        # Exactly at 35m elapsed, views==0, last_sync_at > show_at -> EXIT_OK unseen_on_watch
        code, out = self.call("fallback", "--slot", "bedtime", "--tz", TZ, "--now", "2026-01-10T22:20", bridge=bridge)
        self.assertEqual(code, brief.EXIT_OK)
        for key in ("slot", "ver", "state", "headline", "sub", "detail", "show_at", "expires_at", "last_sync_at", "reason"):
            self.assertIn(key, out)
        self.assertEqual((out["slot"], out["ver"], out["state"], out["reason"]),
                         ("bedtime", 7, "bedtime", "unseen_on_watch"))
        self.assertEqual(out["detail"], card["detail"])
        self.assertEqual(bridge.fallback_ack_calls, [("bedtime", 7)])

        # Stateless rerun after fallback_sent_at is set -> EXIT_DONE already_sent, no second ack
        code, out = self.call("fallback", "--slot", "bedtime", "--tz", TZ, "--now", "2026-01-10T22:25", bridge=bridge)
        self.assertEqual((code, out["status"]), (brief.EXIT_DONE, "already_sent"))
        self.assertEqual(bridge.fallback_ack_calls, [("bedtime", 7)])

        # Unsynced watch cases: last_sync_at <= show_at and last_sync_at is None
        for sync_ts in (show_at, show_at - 600, None):
            fresh_card = self._sample_card(slot="bedtime", state="bedtime", show_at=show_at, expires_at=expires_at, ver=8)
            b2 = FakeBridge(last_sync_at=sync_ts, cards={"bedtime": fresh_card})
            code, out = self.call("fallback", "--slot", "bedtime", "--tz", TZ, "--now", "2026-01-10T22:20", bridge=b2)
            self.assertEqual((code, out["reason"], out["last_sync_at"]),
                             (brief.EXIT_OK, "watch_not_synced_since_show", sync_ts))

        # --text mode renders direct Traditional Chinese without hedging or duplicated sub
        text_card = self._sample_card(slot="bedtime", state="bedtime", show_at=show_at, expires_at=expires_at, ver=9)
        b_text = FakeBridge(last_sync_at=show_at + 1800, cards={"bedtime": text_card})
        code, text = self.call("fallback", "--slot", "bedtime", "--text", "--tz", TZ, "--now", "2026-01-10T22:20", bridge=b_text)
        self.assertEqual(code, brief.EXIT_OK)
        self.assertIn("IN BED BY 22:30", text)
        self.assertIn(text_card["detail"], text)
        self.assertEqual(text.count("Need 8h00m tonight"), 1)
        self.assertNotIn("估計", text)

    def test_fallback_skips_seen_dismissed_actioned_missing_and_expired_cards(self):
        tz_obj = brief.ZoneInfo(TZ)
        show_at = int(dt.datetime(2026, 1, 10, 21, 45, tzinfo=tz_obj).timestamp())
        expires_at = int(dt.datetime(2026, 1, 10, 23, 15, tzinfo=tz_obj).timestamp())

        # 1. views >= 1
        b_views = FakeBridge(
            last_sync_at=show_at + 1800,
            cards={"bedtime": self._sample_card(slot="bedtime", state="bedtime", show_at=show_at, expires_at=expires_at, views=1)},
        )
        code, out = self.call("fallback", "--slot", "bedtime", "--tz", TZ, "--now", "2026-01-10T22:25", bridge=b_views)
        self.assertEqual((code, out["status"]), (brief.EXIT_DONE, "already_seen"))
        self.assertEqual(b_views.fallback_ack_calls, [])

        # 2. dismissed_ver == ver
        b_dismiss = FakeBridge(
            last_sync_at=show_at + 1800,
            cards={"bedtime": self._sample_card(slot="bedtime", state="bedtime", show_at=show_at, expires_at=expires_at, ver=5, dismissed_ver=5)},
        )
        code, out = self.call("fallback", "--slot", "bedtime", "--tz", TZ, "--now", "2026-01-10T22:25", bridge=b_dismiss)
        self.assertEqual((code, out["status"]), (brief.EXIT_DONE, "already_seen"))

        # 3. last_action non-null (e.g. ok / snooze tapped on watch notification)
        b_action = FakeBridge(
            last_sync_at=show_at + 1800,
            cards={"bedtime": self._sample_card(
                slot="bedtime", state="bedtime", show_at=show_at, expires_at=expires_at,
                last_action={"notify_id": "2026-01-10-bedtime", "action": "ok", "at": show_at + 60},
            )},
        )
        code, out = self.call("fallback", "--slot", "bedtime", "--tz", TZ, "--now", "2026-01-10T22:25", bridge=b_action)
        self.assertEqual((code, out["status"]), (brief.EXIT_DONE, "already_seen"))

        # 4. Card at or past expires_at -> no_card (never sends after expiry)
        b_exp = FakeBridge(
            last_sync_at=show_at + 1800,
            cards={"bedtime": self._sample_card(slot="bedtime", state="bedtime", show_at=show_at, expires_at=expires_at)},
        )
        code, out = self.call("fallback", "--slot", "bedtime", "--tz", TZ, "--now", "2026-01-10T23:15", bridge=b_exp)
        self.assertEqual((code, out["status"]), (brief.EXIT_DONE, "no_card"))
        self.assertEqual(b_exp.fallback_ack_calls, [])

        # 5. Missing slot card -> no_card
        b_empty = FakeBridge(last_sync_at=show_at + 1800)
        code, out = self.call("fallback", "--slot", "bedtime", "--tz", TZ, "--now", "2026-01-10T22:25", bridge=b_empty)
        self.assertEqual((code, out["status"]), (brief.EXIT_DONE, "no_card"))

    def test_fallback_morning_rest_only_default_80m_guard_and_all_states_flag(self):
        tz_obj = brief.ZoneInfo(TZ)
        show_at = int(dt.datetime(2026, 1, 10, 7, 15, tzinfo=tz_obj).timestamp())
        expires_at = int(dt.datetime(2026, 1, 10, 13, 15, tzinfo=tz_obj).timestamp())

        # easy / push skipped by default on morning slot
        for st_name in ("easy", "push"):
            b_skip = FakeBridge(
                last_sync_at=show_at + 3600,
                cards={"morning": self._sample_card(slot="morning", state=st_name, show_at=show_at, expires_at=expires_at)},
            )
            code, out = self.call("fallback", "--slot", "morning", "--tz", TZ, "--now", "2026-01-10T08:45", bridge=b_skip)
            self.assertEqual((code, out["status"]), (brief.EXIT_DONE, "skipped_state"))
            # Passing --all-states opts in
            code2, out2 = self.call("fallback", "--slot", "morning", "--all-states", "--tz", TZ, "--now", "2026-01-10T08:45", bridge=b_skip)
            self.assertEqual((code2, out2["state"], out2["reason"]), (brief.EXIT_OK, st_name, "unseen_on_watch"))

        # rest card respects default 80m guard window (79m -> not_due, 80m -> due; leaves 10m margin for 90m cron)
        b_rest = FakeBridge(
            last_sync_at=show_at + 3600,
            cards={"morning": self._sample_card(slot="morning", state="rest", show_at=show_at, expires_at=expires_at)},
        )
        code, out = self.call("fallback", "--slot", "morning", "--tz", TZ, "--now", "2026-01-10T08:34", bridge=b_rest)
        self.assertEqual((code, out["status"]), (brief.EXIT_LATER, "not_due"))

        # Custom --min-shown-min overrides default
        b_custom = FakeBridge(
            last_sync_at=show_at + 600,
            cards={"morning": self._sample_card(slot="morning", state="rest", show_at=show_at, expires_at=expires_at)},
        )
        code_c, out_c = self.call("fallback", "--slot", "morning", "--min-shown-min", "20", "--tz", TZ, "--now", "2026-01-10T07:35", bridge=b_custom)
        self.assertEqual((code_c, out_c["reason"]), (brief.EXIT_OK, "unseen_on_watch"))

        # At 80m exact boundary -> EXIT_OK
        code, out = self.call("fallback", "--slot", "morning", "--tz", TZ, "--now", "2026-01-10T08:35", bridge=b_rest)
        self.assertEqual((code, out["state"], out["reason"]), (brief.EXIT_OK, "rest", "unseen_on_watch"))

    def test_fallback_dry_run_two_step_ack_seen_race_and_404_409_convergence(self):
        tz_obj = brief.ZoneInfo(TZ)
        show_at = int(dt.datetime(2026, 1, 10, 21, 45, tzinfo=tz_obj).timestamp())
        expires_at = int(dt.datetime(2026, 1, 10, 23, 15, tzinfo=tz_obj).timestamp())
        bridge = FakeBridge(
            last_sync_at=show_at + 1800,
            cards={"bedtime": self._sample_card(slot="bedtime", state="bedtime", show_at=show_at, expires_at=expires_at, ver=5)},
        )

        # 1. --dry-run does not burn fallback_sent_at
        code, out = self.call("fallback", "--slot", "bedtime", "--dry-run", "--tz", TZ, "--now", "2026-01-10T22:25", bridge=bridge)
        self.assertEqual((code, out["dry_run"], out["fallback_sent_at"]), (brief.EXIT_OK, True, None))
        self.assertEqual(bridge.fallback_ack_calls, [])

        # 2. --ack-ver records acknowledgement explicitly after delivery
        code2, out2 = self.call("fallback", "--slot", "bedtime", "--ack-ver", "5", "--tz", TZ, "--now", "2026-01-10T22:25", bridge=bridge)
        self.assertEqual((code2, out2["kind"], out2["status"], out2["ver"]), (brief.EXIT_OK, "fallback_ack", "acknowledged", 5))
        self.assertEqual(bridge.fallback_ack_calls, [("bedtime", 5)])

        # 3. Race where watch syncs views=1 between GET and ACK -> EXIT_DONE already_seen
        b_race = FakeBridge(
            last_sync_at=show_at + 1800,
            cards={"bedtime": self._sample_card(slot="bedtime", state="bedtime", show_at=show_at, expires_at=expires_at, ver=6)},
        )
        b_race.force_already_seen = True
        code3, out3 = self.call("fallback", "--slot", "bedtime", "--tz", TZ, "--now", "2026-01-10T22:25", bridge=b_race)
        self.assertEqual((code3, out3["status"]), (brief.EXIT_DONE, "already_seen"))

        # 4. BridgeClient.ack_fallback maps HTTP 404 -> EXIT_DONE (no_card) and 409 -> EXIT_LATER (not_due)
        for status_code, expected_exit, expected_status in (
            (404, brief.EXIT_DONE, "no_card"),
            (409, brief.EXIT_LATER, "not_due"),
        ):
            def opener(request, timeout, sc=status_code):
                raise urllib.error.HTTPError(request.full_url, sc, "err", {}, io.BytesIO(b'{"error":"race"}'))

            client = brief.BridgeClient("https://bridge.example", "tok", opener=opener, sleep=lambda _: None)
            with self.assertRaises(brief.Outcome) as caught:
                client.ack_fallback("bedtime", 5)
            self.assertEqual((caught.exception.code, caught.exception.status), (expected_exit, expected_status))

    def test_fallback_concurrent_race_already_acknowledged_returns_already_sent(self):
        tz_obj = brief.ZoneInfo(TZ)
        show_at = int(dt.datetime(2026, 1, 10, 21, 45, tzinfo=tz_obj).timestamp())
        expires_at = int(dt.datetime(2026, 1, 10, 23, 15, tzinfo=tz_obj).timestamp())
        bridge = FakeBridge(
            last_sync_at=show_at + 1800,
            cards={"bedtime": self._sample_card(slot="bedtime", state="bedtime", show_at=show_at, expires_at=expires_at)},
        )
        bridge.force_already_acknowledged = True
        code, out = self.call("fallback", "--slot", "bedtime", "--tz", TZ, "--now", "2026-01-10T22:25", bridge=bridge)
        self.assertEqual((code, out["status"]), (brief.EXIT_DONE, "already_sent"))

    def test_auto_watch_lang_zht_zhs_fallback_and_overrides(self):
        # 1. Bridge reports watch_lang="zht" -> morning, bedtime, check, activity all emit Traditional Chinese
        os.environ["GARMIN_BRIEF_FIXTURE"] = str(SAMPLE_FIXTURE)
        b_zht = FakeBridge()
        b_zht.watch_lang = "zht"
        code, out = self.call("check", "--bridge", "--tz", TZ, "--now", "2026-12-01T09:00", bridge=b_zht)
        self.assertEqual((code, out["card_lang"], b_zht.cards["day"]["headline"]), (brief.EXIT_OK, "zht", "連線成功"))
        assert_card_valid(self, "day", b_zht.cards["day"])

        code_m, out_m = self.call("morning", "--post", "--coach-detail", "Walk today.", "--tz", TZ, "--now", "2026-12-01T09:00", bridge=b_zht)
        self.assertEqual((code_m, out_m["bridge"]["card_lang"]), (brief.EXIT_OK, "zht"))
        self.assertEqual(b_zht.cards["morning"]["headline"], "今日")
        assert_card_valid(self, "morning", b_zht.cards["morning"])

        code_b, out_b = self.call("bedtime", "--post", "--tz", TZ, "--now", "2026-12-01T09:00", bridge=b_zht)
        self.assertEqual((code_b, out_b["bridge"]["card_lang"]), (brief.EXIT_OK, "zht"))
        self.assertIn("前就寢", b_zht.cards["bedtime"]["headline"])
        assert_card_valid(self, "bedtime", b_zht.cards["bedtime"])

        # Same-day activity --post still runs after zht check --bridge ("連線成功")!
        code_a, out_a = self.call("activity", "--post", "--activity-id", "1002", "--coach-detail", "Cool down.", "--tz", TZ, "--now", "2026-12-01T13:30", bridge=b_zht)
        self.assertEqual((code_a, out_a["bridge"]["card_lang"]), (brief.EXIT_OK, "zht"))
        self.assertIn(b_zht.cards["day"]["headline"], ("訓練完成", "好好恢復"))
        assert_card_valid(self, "day", b_zht.cards["day"])

        # 2. Bridge reports watch_lang="zhs" -> Simplified Chinese
        b_zhs = FakeBridge()
        b_zhs.watch_lang = "zhs"
        code_s, out_s = self.call("morning", "--post", "--coach-detail", "Walk today.", "--tz", TZ, "--now", "2026-12-01T09:00", bridge=b_zhs)
        self.assertEqual((code_s, out_s["bridge"]["card_lang"]), (brief.EXIT_OK, "zhs"))
        self.assertEqual(b_zhs.cards["morning"]["headline"], "今日")
        assert_card_valid(self, "morning", b_zhs.cards["morning"])

        # 3. Unsupported watch_lang="other" or None -> English fallback
        for wl in ("other", None, "eng"):
            b_fb = FakeBridge()
            b_fb.watch_lang = wl
            code_f, out_f = self.call("morning", "--post", "--coach-detail", "Walk today.", "--tz", TZ, "--now", "2026-12-01T09:00", bridge=b_fb)
            self.assertEqual((code_f, out_f["bridge"]["card_lang"]), (brief.EXIT_OK, "en"))
            self.assertEqual(b_fb.cards["morning"]["headline"], "TODAY")

        # 4. Explicit --lang overrides watch_lang; invalid --lang fails with EXIT_CONFIG
        b_ovr = FakeBridge()
        b_ovr.watch_lang = "eng"
        code_o, out_o = self.call("morning", "--post", "--coach-detail", "Walk today.", "--lang", "zh-TW", "--tz", TZ, "--now", "2026-12-01T09:00", bridge=b_ovr)
        self.assertEqual((code_o, out_o["bridge"]["card_lang"], b_ovr.cards["morning"]["headline"]), (brief.EXIT_OK, "zht", "今日"))

        code_bad, _ = self.call("morning", "--post", "--coach-detail", "Walk today.", "--lang", "klingon", "--tz", TZ, "--now", "2026-12-01T09:00", bridge=FakeBridge())
        self.assertEqual(code_bad, brief.EXIT_CONFIG)

    def test_watch_status_reads_only_version_and_sync_without_garmin(self):
        calls = []
        payload = {"paired": True, "app_version": None, "last_sync_at": None, "cards": {"day": "private"}}

        def read_status(request, timeout):
            calls.append((request.get_method(), request.full_url))
            return io.BytesIO(json.dumps(payload).encode())

        bridge = brief.BridgeClient("https://bridge.test", "fixture", opener=read_status)
        args = brief.parse_args(["watch-status", "--tz", "Asia/Taipei"])
        pending = brief.run(args, bridge_factory=lambda: bridge)
        self.assertIsNone(pending["app_version"])
        self.assertIsNone(pending["last_sync_local"])
        payload.update(app_version="1.1.2", last_sync_at=86400)
        self.assertEqual(brief.run(args, bridge_factory=lambda: bridge), {
            "kind": "watch_status", "paired": True, "app_version": "1.1.2",
            "last_sync_at": 86400, "last_sync_local": "1970-01-02T08:00:00+08:00",
        })
        self.assertEqual(calls, [("GET", "https://bridge.test/v1/agent/status")] * 2)

    def test_pair_command_claims_token_saves_0600_and_never_prints_secret(self):
        secret_token = "fixture-token"
        claimed_codes = []

        class PairHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                return

            def _send(self, code, payload):
                raw = json.dumps(payload).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                if self.path == "/v1/pair/claim":
                    claimed_codes.append(body.get("code"))
                    if body.get("code") == "AP3HMEXQ":
                        self._send(200, {"token": secret_token})
                    else:
                        self._send(404, {"error": "not_found", "message": "Pairing code not found."})
                    return
                if self.path == "/v1/agent/checkins":
                    self._send(200, {"ok": True})
                    return
                self._send(404, {"error": "not_found"})

            def do_GET(self):
                if self.path == "/v1/agent/status" and self.headers.get("Authorization") == f"Bearer {secret_token}":
                    self._send(200, {"paired": True, "last_sync_at": None, "watch_lang": "zht", "cards": {}, "checkins": {}})
                    return
                self._send(401, {"error": "unauthorized"})

            def do_PUT(self):
                if self.headers.get("Authorization") == f"Bearer {secret_token}":
                    self._send(200, {"ver": 1})
                    return
                self._send(401, {"error": "unauthorized"})

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), PairHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            port = server.server_address[1]
            bridge_url = f"http://127.0.0.1:{port}"
            token_file = pathlib.Path(self.tmp.name) / "wrist-bridge-token"

            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                code = brief.main(["pair", "--code", "AP3H MEXQ", "--bridge-url", bridge_url, "--token-file", str(token_file)])
            raw_out = buf.getvalue()
            self.assertEqual(code, brief.EXIT_OK)
            self.assertNotIn(secret_token, raw_out, "pair command must never print the raw token")
            parsed = json.loads(raw_out)
            self.assertEqual(parsed["status"], "paired")
            self.assertEqual(claimed_codes, ["AP3HMEXQ"])
            self.assertEqual(token_file.read_text(encoding="utf-8").strip(), secret_token)
            self.assertEqual(token_file.stat().st_mode & 0o777, 0o600)

            # Subsequent check --bridge uses the saved token file automatically without WRIST_BRIDGE_TOKEN env
            os.environ["GARMIN_BRIEF_FIXTURE"] = str(SAMPLE_FIXTURE)
            os.environ["WRIST_BRIDGE_URL"] = bridge_url
            os.environ["WRIST_BRIDGE_TOKEN_FILE"] = str(token_file)
            os.environ.pop("WRIST_BRIDGE_TOKEN", None)
            buf2 = io.StringIO()
            with contextlib.redirect_stdout(buf2):
                code2 = brief.main(["check", "--bridge", "--tz", TZ, "--now", "2026-12-01T09:00"])
            out2 = json.loads(buf2.getvalue())
            self.assertEqual((code2, out2["paired"], out2["card_lang"]), (brief.EXIT_OK, True, "zht"))
        finally:
            server.shutdown()
            server.server_close()



@contextlib.contextmanager
def _unset(name):
    saved = os.environ.pop(name, None)
    try:
        yield
    finally:
        if saved is not None:
            os.environ[name] = saved


if __name__ == "__main__":
    unittest.main()
