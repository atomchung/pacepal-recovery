"""Morning card waits for last night's sleep: a usual wearer gets no card until sleep reaches Garmin,
at the latest local 18:00. Synthetic Garmin data and an in-memory Bridge; no network."""
import contextlib
import datetime as dt
import io
import json
import os
import pathlib
import tempfile
import sys
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo

import test_brief as fixtures

brief = fixtures.brief
TZ = fixtures.TZ
DAY = dt.date(2026, 1, 10)
ADVICE = "Sleep 6h, 1h short. Keep today easy, 30min."
ADVICE_FLAGS = ("--coach-detail", ADVICE, "--sub", "Easy 30min", "--headline", "KEEP IT EASY")
CAUSE_WORDS = ("not synced", "didn't sync", "未同步", "沒同步", "没同步", "沒有同步")
LAGS = (20, 30, 40, 50, 60, 90, 120)  # p50 50, p75 75, p90 102 minutes after sleep end
WAIT_LIMITS = fixtures.load_limits()["morning_wait"]


def ts(clock, day=DAY, tz=TZ):
    """Unix seconds for a local wall-clock time."""
    return int(dt.datetime.combine(day, dt.time.fromisoformat(clock), tzinfo=ZoneInfo(tz)).timestamp())


class WaitGarmin:
    """Synthetic Garmin account. Last night's sleep appears at `sleep_at` (local HH:MM, or never).

    `prior` recorded nights precede last night, each ending at `wake`; the i-th most recent one has
    its HRV record `lags[i]` minutes after its sleep end (None: no HRV for that night).
    `history=False` makes Garmin return no sleep history at all."""

    def __init__(self, sleep_at=None, *, day=DAY, tz=TZ, prior=13, wake="07:00", lags=LAGS, history=True):
        self.day, self.tz, self.sleep_at, self.history = day, ZoneInfo(tz), sleep_at, history
        self.now = None
        self.calls = []
        self.requests = 0
        self.nights, self.hrv_by_day = [], {}
        for back in range(1, prior + 1):
            date = day - dt.timedelta(days=back)
            end = dt.datetime.combine(date, dt.time.fromisoformat(wake))
            self.nights.append(fixtures.night(date.isoformat(), 420, start=(end - dt.timedelta(hours=7)).isoformat(),
                                              end=end.isoformat()))
            lag = lags[back - 1] if back - 1 < len(lags) else None
            if lag is not None:
                created = (end.replace(tzinfo=self.tz) + dt.timedelta(minutes=lag)).astimezone(dt.timezone.utc)
                self.hrv_by_day[date.isoformat()] = {"hrvSummary": {
                    "calendarDate": date.isoformat(), "lastNightAvg": 70,
                    "createTimeStamp": created.strftime("%Y-%m-%dT%H:%M:%S.0")}}
        start = dt.datetime.combine(day, dt.time(0, 30))
        self.last = fixtures.night(day.isoformat(), 360, start=start.isoformat(),
                                   end=(start + dt.timedelta(hours=6)).isoformat())

    def __call__(self):
        return self

    def arrived(self):
        return self.sleep_at is not None and self.now >= self.sleep_at

    def _count(self, name, day, value):
        self.calls.append((name, day))
        self.requests += 1
        return value

    def hrv(self, day):
        if day == self.day.isoformat():
            hrv = dict(fixtures.READY_HRV["hrvSummary"], calendarDate=day)
            return self._count("hrv", day, {"hrvSummary": hrv} if self.arrived() else {})
        return self._count("hrv", day, self.hrv_by_day.get(day))

    def sleep_nights(self, start, end):
        nights = self.nights + ([self.last] if self.arrived() else [])
        listed = [n for n in nights if start <= n["calendarDate"] <= end] if self.history else None
        return self._count("sleep", (start, end), listed)

    def heart_rate(self, day):
        return self._count("heart_rate", day, {"restingHeartRate": 50, "lastSevenDaysAvgRestingHeartRate": 48})

    def spo2(self, day):
        return self._count("spo2", day, {"avgSleepSpO2": None})

    def summary(self, day):
        return self._count("summary", day, {"data": [{"bodyBattery": {"latestValue": 30, "chargedValue": 5}}]})

    def activities(self, start_date, end_date, start=0, limit=20):
        return self._count("activities", (start_date, end_date), [])

    def lag_reads(self):
        return [day for name, day in self.calls if name == "hrv" and day != self.day.isoformat()]


class WaitBridge(fixtures.FakeBridge):
    """In-memory Wrist Bridge with slot revisions and the morning wait record of the contract."""

    def __init__(self, *, supports_wait=True, **kwargs):
        super().__init__(**kwargs)
        self.rev = {"morning": 0, "day": 0, "bedtime": 0}
        self.wait = None
        self.now_ts = None
        self.checkin_bodies = []
        self.supports_wait = supports_wait

    def status(self):
        data = super().status()
        data["slot_revisions"] = dict(self.rev)
        data.update(webhook_configured=True, webhook_delivery=None, morning_wake_delivery=None)
        data["morning_wait"] = (None if self.wait is None else
                                {k: self.wait[k] for k in ("for_date", "until", "recheck_at", "raise_at", "wakes_used")})
        if not self.supports_wait:
            del data["morning_wait"]  # a Bridge released before the morning wait
        return data

    def morning_raise(self, when, for_date):
        """Today's first wrist raise: recorded on the wait record and counted as one morning wake."""
        if self.wait is None or self.wait["for_date"] != for_date:
            self.wait = {"for_date": for_date, "until": None, "recheck_at": [], "raise_at": None, "wakes_used": 0}
        self.wait["raise_at"] = when
        self.wait["wakes_used"] += 1

    def check_in(self, slot, for_date, result, reason=None, *, until=None, recheck_at=None, host_next_run_at=None):
        body = {"slot": slot, "for_date": for_date, "result": result}
        if reason:
            body["reason"] = reason
        if until is not None:
            body["until"] = until
        if recheck_at:
            body["recheck_at"] = list(recheck_at)
        if host_next_run_at is not None:
            assert result == "awaiting_sleep" and type(host_next_run_at) is int, body
            assert self.now_ts < host_next_run_at < until, body
            body["host_next_run_at"] = host_next_run_at
        self.checkin_bodies.append(body)
        if result == "awaiting_sleep":  # section 3 of the contract
            assert slot == "morning", body
            assert self.supports_wait, body
            assert type(until) is int and self.now_ts < until <= self.now_ts + WAIT_LIMITS["max_until_ahead_seconds"], body
            times = body.get("recheck_at", [])
            assert len(times) <= WAIT_LIMITS["max_rechecks"] and times == sorted(set(times)), body
            assert all(type(t) is int and self.now_ts < t < until for t in times), body
            if self.wait is None or self.wait["for_date"] != for_date:
                self.wait = {"for_date": for_date, "raise_at": None, "wakes_used": 0}
            self.wait.update(until=until, recheck_at=times, fired=set())
        return super().check_in(slot, for_date, result, reason)

    def put_card(self, slot, card):
        assert "awaiting_sleep_until" not in card, card
        current = self.cards.get(slot)
        if card.get("expected_slot_ver") != self.rev[slot]:
            return {"disposition": "superseded", "duplicate": False}
        if not card.get("replace") and current and current.get("for_date") == card["for_date"]:
            return {"ver": current["ver"], "duplicate": True}
        saved = super().put_card(slot, {k: v for k, v in card.items() if k not in ("expected_slot_ver", "replace")})
        self.rev[slot] = self.ver
        if slot == "morning" and self.wait and self.wait["for_date"] == card["for_date"]:
            self.wait = None  # a morning card ends the wait
        return saved

    def due_recheck(self, now_ts):
        """The sweeper: a passed, not-yet-fired recheck time while waiting, within the daily cap."""
        wait = self.wait
        if (not wait or not wait.get("until") or now_ts >= wait["until"]
                or wait["wakes_used"] >= WAIT_LIMITS["max_wakes_per_date"]):
            return False
        due = [t for t in wait["recheck_at"] if t <= now_ts and t not in wait["fired"]]
        wait["fired"].update(due)
        if due:
            wait["wakes_used"] += 1
        return bool(due)

    def cutoff_wake(self, now_ts):
        """The last morning wake, at `until` and outside the daily cap; the wait record ends with it."""
        if not self.wait or not self.wait.get("until") or now_ts < self.wait["until"]:
            return False
        self.wait = None
        return True


class MorningWaitTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = pathlib.Path(tmp.name)
        env = patch.dict(os.environ, {"GARMIN_BRIEF_STATE_DIR": tmp.name})
        env.start()
        self.addCleanup(env.stop)
        for name in ("GARMIN_BRIEF_TZ", "GARMIN_BRIEF_FIXTURE", "WRIST_BRIDGE_URL", "WRIST_BRIDGE_TOKEN",
                     "GARMIN_BRIEF_LANG"):
            os.environ.pop(name, None)

    def run_brief(self, bridge, garmin, clock, *extra, day=DAY, tz=TZ):
        garmin.now = clock
        if bridge is not None:
            bridge.now_ts = ts(clock, day, tz)
        out = io.StringIO()
        argv = ["morning", "--post", "--tz", tz, "--now", f"{day.isoformat()}T{clock}", *extra]
        with contextlib.redirect_stdout(out):
            code = brief.main(argv, garmin_factory=garmin, bridge_factory=lambda: bridge)
        return code, json.loads(out.getvalue())

    def host_run(self, bridge, garmin, clock):
        """One scheduled or webhook-started run: read, then publish the reviewed sentence if asked."""
        code, out = self.run_brief(bridge, garmin, clock)
        if out.get("status") != "awaiting_agent":
            return code, out
        return self.run_brief(bridge, garmin, clock, *ADVICE_FLAGS)

    # --- the four cases of a morning run ------------------------------------------------

    def test_sleep_present_publishes_the_normal_card(self):
        bridge, garmin = WaitBridge(), WaitGarmin(sleep_at="00:00")
        code, out = self.run_brief(bridge, garmin, "07:20")
        self.assertEqual((code, out["status"], out["overnight_upload_pending"]), (0, "awaiting_agent", False))
        self.assertEqual((out["resting_hr"]["today"], out["body_battery"]["now"]), (50, 30))
        self.assertNotIn("sleep_pending", out)
        code, out = self.run_brief(bridge, garmin, "07:20", *ADVICE_FLAGS)
        card = out["bridge"]["card"]
        self.assertEqual((code, out["bridge"]["action"], card["detail"]), (0, "set_card", ADVICE))
        fixtures.assert_card_valid(self, "morning", card)
        self.assertEqual((bridge.checkin_bodies, garmin.lag_reads()), ([], []))

    def test_usual_wearer_without_sleep_gets_no_card_and_reports_the_wait(self):
        bridge, garmin = WaitBridge(), WaitGarmin()
        code, out = self.run_brief(bridge, garmin, "07:20")
        self.assertEqual((code, out["status"]), (brief.EXIT_LATER, "awaiting_sleep"))
        expected = {"slot": "morning", "for_date": "2026-01-10", "result": "awaiting_sleep", "until": ts("18:00"),
                    "recheck_at": [ts("07:50"), ts("08:15"), ts("08:42"), ts("09:20")]}
        self.assertEqual(bridge.checkin_bodies, [expected])
        self.assertEqual(out["bridge"], {"action": "checkin", **{k: v for k, v in expected.items() if k != "for_date"}})
        self.assertEqual((out["until_local"], out["recheck_local"]),
                         ("2026-01-10T18:00:00+08:00", ["07:50", "08:15", "08:42", "09:20"]))
        self.assertFalse(bridge.put_calls)
        for word in CAUSE_WORDS:
            self.assertNotIn(word, out["reason"])
        # The wait reads only the sleep history and the lag history; nothing for a card.
        self.assertEqual({name for name, _ in garmin.calls}, {"sleep", "hrv"})

        # A final post with the agent's sentence cannot publish either.
        code, out = self.run_brief(bridge, garmin, "07:50", *ADVICE_FLAGS)
        self.assertEqual((code, out["status"], bridge.put_calls), (brief.EXIT_LATER, "awaiting_sleep", []))
        self.assertEqual(len(bridge.checkin_bodies), 2)

    def test_after_the_cutoff_the_wait_ends_quietly_without_a_card(self):
        bridge, garmin = WaitBridge(), WaitGarmin()
        self.run_brief(bridge, garmin, "17:00")
        code, out = self.run_brief(bridge, garmin, "18:00")
        self.assertEqual((code, out["status"]), (brief.EXIT_DONE, "sleep_missing"))
        self.assertEqual(bridge.checkin_bodies[-1],
                         {"slot": "morning", "for_date": "2026-01-10", "result": "quiet", "reason": "sleep_missing"})
        self.assertFalse(bridge.put_calls)
        # Later runs end before reading Garmin, even once sleep arrives.
        garmin.sleep_at, reads = "18:30", len(garmin.calls)
        code, out = self.run_brief(bridge, garmin, "19:00")
        self.assertEqual((code, out["status"], len(garmin.calls)), (brief.EXIT_DONE, "already_sent", reads))

    def test_five_minutes_before_the_cutoff_the_morning_window_closes(self):
        bridge, garmin = WaitBridge(), WaitGarmin()
        code, out = self.run_brief(bridge, garmin, "17:54:59")
        self.assertEqual((code, out["status"]), (brief.EXIT_LATER, "awaiting_sleep"))
        self.assertEqual(bridge.checkin_bodies[-1], {"slot": "morning", "for_date": "2026-01-10",
                                                     "result": "awaiting_sleep", "until": ts("18:00")})
        code, out = self.run_brief(bridge, garmin, "17:55")
        self.assertEqual((code, out["status"], bridge.checkin_bodies[-1]["result"]),
                         (brief.EXIT_DONE, "sleep_missing", "quiet"))
        # Bedtime from 17:55 does not wait for today's sleep either.
        code, out = self.run_bedtime(WaitBridge(), WaitGarmin(), "17:55")
        self.assertEqual((code, out["status"], out["sleep_basis"]), (0, "due", "usual"))

    def host_jobs_file(self, *rows):
        path = self.state / "host-jobs.json"
        path.write_text(json.dumps(list(rows)), encoding="utf-8")
        return str(path)

    @staticmethod
    def job(trigger="schedule", next_run="2026-01-10T10:00:00+08:00", *, service="morning", channel="watch", enabled=True):
        row = {"id": f"{service}-{trigger}", "service": service, "channel": channel, "trigger": trigger, "enabled": enabled}
        if trigger == "schedule":
            row["next_run"] = next_run
        return row

    def test_wait_reports_the_next_scheduled_host_run_before_the_cutoff(self):
        jobs = self.host_jobs_file(self.job("webhook"), self.job(next_run="2026-01-10T12:00:00+08:00"),
                                   self.job(next_run="2026-01-10T10:00:00+08:00"),
                                   self.job(next_run="2026-01-11T07:00:00+08:00"))
        bridge, garmin = WaitBridge(), WaitGarmin()
        code, out = self.run_brief(bridge, garmin, "08:00", "--host-jobs", jobs)
        self.assertEqual((code, out["status"]), (brief.EXIT_LATER, "awaiting_sleep"))
        self.assertEqual(bridge.checkin_bodies[-1]["host_next_run_at"], ts("10:00"))
        self.assertEqual(out["bridge"]["host_next_run_at"], ts("10:00"))

    def test_wait_sends_no_host_run_time_it_does_not_know(self):
        cases = {
            "no listing": (),
            "only a webhook job": (self.job("webhook"),),
            "only a disabled schedule": (self.job(enabled=False),),
            "run after the cutoff": (self.job(next_run="2026-01-10T18:00:00+08:00"),),
            "run already past": (self.job(next_run="2026-01-10T07:00:00+08:00"),),
            "other service or channel": (self.job(service="bedtime"), self.job(channel="chat")),
        }
        for label, rows in cases.items():
            with self.subTest(label):
                bridge, garmin = WaitBridge(), WaitGarmin()
                extra = ("--host-jobs", self.host_jobs_file(*rows)) if label != "no listing" else ()
                code, out = self.run_brief(bridge, garmin, "08:00", *extra)
                self.assertEqual((code, out["status"]), (brief.EXIT_LATER, "awaiting_sleep"))
                self.assertNotIn("host_next_run_at", bridge.checkin_bodies[-1])
                self.assertNotIn("host_next_run_at", out["bridge"])

    def test_unreadable_host_job_listing_is_a_config_error(self):
        bridge, garmin = WaitBridge(), WaitGarmin()
        code, out = self.run_brief(bridge, garmin, "08:00", "--host-jobs", str(self.state / "missing.json"))
        self.assertEqual(code, brief.EXIT_CONFIG)
        self.assertEqual(bridge.checkin_bodies, [])

    def test_sleep_that_arrives_after_the_cutoff_gives_no_morning_card(self):
        bridge, garmin = WaitBridge(), WaitGarmin(sleep_at="17:56")
        code, out = self.run_brief(bridge, garmin, "17:58", *ADVICE_FLAGS)
        self.assertEqual((code, out["status"], bridge.put_calls), (brief.EXIT_DONE, "sleep_missing", []))
        self.assertEqual(bridge.checkin_bodies[-1]["reason"], "sleep_missing")
        # The workflow's bedtime step then sizes tonight from today's sleep.
        code, out = self.run_bedtime(bridge, garmin, "17:58")
        self.assertEqual((code, out["status"], out["sleep_basis"]), (0, "due", "last_night"))
        # Someone who rarely records sleep still gets the morning card in the evening.
        code, out = self.run_brief(WaitBridge(), WaitGarmin(prior=3), "19:00")
        self.assertEqual((code, out["status"]), (0, "awaiting_agent"))

    def test_bridge_without_the_wait_gets_the_card_without_sleep_at_once(self):
        for clock in ("07:20", "19:00"):
            with self.subTest(clock=clock):
                bridge, garmin = WaitBridge(supports_wait=False), WaitGarmin()
                code, out = self.run_brief(bridge, garmin, clock)
                self.assertEqual((code, out["status"], out["overnight_upload_pending"]), (0, "awaiting_agent", True))
                self.assertEqual((out["resting_hr"]["today"], out["body_battery"]),
                                 (None, {"now": None, "charged_today": None}))
                code, out = self.run_brief(bridge, garmin, clock, *ADVICE_FLAGS)
                self.assertEqual((code, out["bridge"]["action"]), (0, "set_card"))
                self.assertEqual((bridge.checkin_bodies, garmin.lag_reads()), ([], []))

    def test_non_usual_wearer_gets_the_card_without_sleep_and_without_partial_readings(self):
        bridge, garmin = WaitBridge(), WaitGarmin(prior=3)
        code, out = self.run_brief(bridge, garmin, "07:20")
        self.assertEqual((code, out["status"]), (0, "awaiting_agent"))
        self.assertEqual((out["sleep"]["minutes"], out["sleep"]["recorded_prev_7"]), (None, 3))
        self.assertTrue(out["overnight_upload_pending"])
        self.assertEqual(out["resting_hr"], {"today": None, "avg_7d": 48})
        self.assertEqual(out["body_battery"], {"now": None, "charged_today": None})
        self.assertFalse(out["coverage"]["resting_hr"])
        self.assertNotIn("summary", {name for name, _ in garmin.calls})  # Body Battery is not read
        code, out = self.run_brief(bridge, garmin, "07:20", *ADVICE_FLAGS)
        self.assertEqual((code, out["bridge"]["card"]["detail"]), (0, ADVICE))
        self.assertEqual((bridge.checkin_bodies, garmin.lag_reads()), ([], []))

    def test_an_empty_sleep_history_is_not_a_usual_wearer(self):
        for garmin in (WaitGarmin(history=False), WaitGarmin(prior=0)):  # empty body and []
            with self.subTest(history=garmin.history):
                bridge = WaitBridge()
                code, out = self.run_brief(bridge, garmin, "07:20")
                self.assertEqual((code, out["status"], out["sleep"]["recorded_prev_7"]), (0, "awaiting_agent", 0))
                self.assertEqual((bridge.checkin_bodies, garmin.lag_reads()), ([], []))

    def test_garmin_empty_body_or_204_is_an_empty_history_and_an_error_still_stops(self):
        class Response(io.BytesIO):
            status = 200

        def opener_for(body=None, code=None):
            def opener(request, timeout):
                if code:
                    raise brief.urllib.error.HTTPError(request.full_url, code, "error", {}, None)
                return Response(body)
            return opener

        for body in (b"", b"[]", b'{"data": []}'):
            with self.subTest(body=body):
                history = brief.sleep_history(brief.Garmin("t", opener=opener_for(body)), DAY)
                self.assertEqual((history["recorded_prev_7"], brief.usual_wearer(history["recorded_prev_7"])), (0, False))
        with self.assertRaises(brief.Outcome) as err:
            brief.sleep_history(brief.Garmin("t", opener=opener_for(code=503)), DAY)
        self.assertEqual(err.exception.code, brief.EXIT_NETWORK)

    def test_four_of_seven_nights_waits_and_three_does_not(self):
        for prior, waits in ((4, True), (3, False)):
            with self.subTest(prior=prior):
                code, out = self.run_brief(WaitBridge(), WaitGarmin(prior=prior), "07:20")
                self.assertEqual(out["status"], "awaiting_sleep" if waits else "awaiting_agent")

    def test_preview_withholds_partial_readings_for_everyone(self):
        for prior in (13, 0):
            with self.subTest(prior=prior):
                garmin = WaitGarmin(prior=prior)
                garmin.now = "07:20"
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    code = brief.main(["morning", "--preview", "--tz", TZ, "--now", "2026-01-10T07:20"],
                                      garmin_factory=garmin)
                preview = json.loads(out.getvalue())
                self.assertEqual((code, preview["resting_hr"]["today"], preview["body_battery"]["now"],
                                  preview["overnight_upload_pending"]), (0, None, None, True))
                # --full stays a compatibility alias for the same full preview.
                with contextlib.redirect_stdout(io.StringIO()) as full_out:
                    brief.main(["morning", "--preview", "--full", "--tz", TZ, "--now", "2026-01-10T07:20"],
                               garmin_factory=garmin)
                full = json.loads(full_out.getvalue())
                self.assertEqual((full["resting_hr"]["today"], full["body_battery"]["now"]), (None, None))

    def test_card_written_after_a_workout_sees_todays_finished_activities(self):
        garmin = WaitGarmin(sleep_at="10:00")
        garmin.activities = lambda start_date, end_date, start=0, limit=20: garmin._count("activities", None, [
            {"activityId": 7, "activityType": {"typeKey": "running"}, "startTimeLocal": "2026-01-10 07:30:00",
             "duration": 2700, "elapsedDuration": 3000},
            {"activityId": 8, "activityType": {"typeKey": "walking"}, "startTimeLocal": "2026-01-10 10:00:00",
             "duration": 1800},
            {"activityId": 6, "activityType": {"typeKey": "cycling"}, "startTimeLocal": "2026-01-09 18:00:00",
             "duration": 3600},
        ][start:start + limit])
        code, out = self.run_brief(WaitBridge(), garmin, "10:15")
        self.assertEqual((code, out["status"]), (0, "awaiting_agent"))
        self.assertEqual(out["today_activities"],
                         [{"id": 7, "type": "running", "start_local": "2026-01-10 07:30:00", "minutes": 45}])
        self.assertEqual([a["type"] for a in out["yesterday_activities"]], ["cycling"])
        self.assertEqual(sum(1 for name, _ in garmin.calls if name == "activities"), 2)  # plus the 28-day history

    # --- recheck times --------------------------------------------------------------------

    def test_recheck_uses_default_lags_with_fewer_than_four_valid_nights_and_keeps_four(self):
        bridge, garmin = WaitBridge(), WaitGarmin(lags=(40, None, 50, None, None, 2000, 70))
        code, out = self.run_brief(bridge, garmin, "07:20")
        # Lags 30/60/120 from 07:00 plus 08:20 and 09:20; the fifth (09:20) is dropped.
        self.assertEqual(out["recheck_local"], ["07:30", "08:00", "08:20", "09:00"])

    def test_recheck_after_the_usual_wake_candidates_have_passed(self):
        bridge, garmin = WaitBridge(), WaitGarmin()
        # Usual wake 07:00 + 50/75/102 min have passed: back off to one check two hours out.
        self.assertEqual(self.run_brief(bridge, garmin, "10:00")[1]["recheck_local"], ["12:00"])
        self.assertEqual(self.run_brief(bridge, garmin, "15:30")[1]["recheck_local"], ["17:30"])
        # 08:30: 08:42 is still ahead, so the hourly checks stay.
        self.assertEqual(self.run_brief(bridge, garmin, "08:30")[1]["recheck_local"], ["08:42", "09:30", "10:30"])
        code, out = self.run_brief(bridge, garmin, "16:30")
        self.assertEqual((code, out["recheck_local"]), (brief.EXIT_LATER, []))
        self.assertNotIn("recheck_at", bridge.checkin_bodies[-1])
        self.assertEqual(bridge.checkin_bodies[-1]["until"], ts("18:00"))

    def test_recheck_anchors_on_todays_first_wrist_raise(self):
        bridge, garmin = WaitBridge(), WaitGarmin()
        bridge.morning_raise(ts("06:10"), "2026-01-10")
        # 06:10 + 50/75/102 min, and 08:10; 07:10 merges into 07:00.
        self.assertEqual(self.run_brief(bridge, garmin, "06:10")[1]["recheck_local"], ["07:00", "07:25", "07:52", "08:10"])
        # A record for another day is ignored, whatever its raise time; the usual wake anchors instead.
        other = WaitBridge()
        other.morning_raise(ts("06:10"), "2026-01-09")
        self.assertEqual(self.run_brief(other, WaitGarmin(), "06:10")[1]["recheck_local"], ["07:10", "07:50", "08:10", "08:42"])

    def test_recheck_times_merge_within_ten_minutes_and_cap_at_four(self):
        now, until = 1_000_000, 1_100_000
        # anchor + 30/60/120 min = +1800, +3600, +7200; later checks at +3600 and +7200 merge into them.
        self.assertEqual(brief.recheck_times(now, until, now, [1, 2], 4), [now + 1800, now + 3600, now + 7200])
        # Exactly 10 minutes apart merges; 11 minutes apart does not.
        self.assertEqual(brief.recheck_times(now, until, now + 3000, [10, 10, 10, 10], 4), [now + 3600, now + 7200])
        self.assertEqual(brief.recheck_times(now, until, now + 2940, [11, 11, 11, 11], 4), [now + 3600, now + 7200])
        self.assertEqual(brief.recheck_times(now, until, now + 3600, [10, 10, 10, 10], 4), [now + 3600, now + 7200])
        self.assertEqual(brief.recheck_times(now, until, now + 3600, [11, 11, 11, 11], 4),
                         [now + 3600, now + 4260, now + 7200])
        # p50/p75/p90 = 20/40/82 min: five distinct times, the latest (now + 2 h) is dropped.
        spread = brief.recheck_times(now, until, now, [10, 20, 20, 40, 110], 4)
        self.assertEqual(spread, [now + 1200, now + 2400, now + 3600, now + 4920])
        self.assertEqual(len(brief.recheck_times(now, until, now - 3000, [80, 81, 82, 100, 130], 4)), 4)
        # Nothing at or before now + 5 minutes, nothing at or after until.
        self.assertEqual(brief.recheck_times(now, now + 3600, now - 3300, [60, 60, 60, 60], 4), [])
        # Anchored times all passed: only now + 2 h. No anchor at all backs off the same way.
        self.assertEqual(brief.recheck_times(now, until, now - 7200, [60, 60, 60, 60], 4), [now + 7200])
        self.assertEqual(brief.recheck_times(now, until, None, [], 4), [now + 7200])
        self.assertEqual(brief.recheck_times(now, until, now, [1, 2], 2), [now + 1800, now + 3600])

    def test_recheck_count_and_cutoff_bound_come_from_the_bridge_limits(self):
        limits = fixtures.load_limits()
        limits["morning_wait"].update(max_rechecks=2, max_until_ahead_seconds=10 * 3600)
        path = self.state / "limits.json"
        path.write_text(json.dumps(limits))
        with patch.object(sys.modules["cards"], "LIMITS_PATH", path):
            bridge = WaitBridge()
            code, out = self.run_brief(bridge, WaitGarmin(), "07:20")
            self.assertEqual((code, out["recheck_local"], out["bridge"]["action"]), (brief.EXIT_LATER, ["07:50", "08:15"], "none"))
            self.assertEqual(bridge.checkin_bodies, [])  # 18:00 is more than 10 h away
            code, out = self.run_brief(bridge, WaitGarmin(), "08:30")
            self.assertEqual(bridge.checkin_bodies[-1]["recheck_at"], [ts("08:42"), ts("09:30")])
            del limits["morning_wait"]
            path.write_text(json.dumps(limits))
            code, out = self.run_brief(WaitBridge(), WaitGarmin(), "07:20")
            self.assertEqual((code, out["status"]), (brief.EXIT_CONFIG, "error"))

    def test_lag_history_is_read_once_per_morning(self):
        bridge, garmin = WaitBridge(), WaitGarmin()
        self.run_brief(bridge, garmin, "07:20")
        self.assertEqual(len(garmin.lag_reads()), 7)
        for clock in ("07:50", "08:15", "09:20"):
            code, out = self.run_brief(bridge, garmin, clock)
            self.assertEqual(code, brief.EXIT_LATER)
        self.assertEqual(len(garmin.lag_reads()), 7)
        self.assertEqual(len(set(garmin.lag_reads())), 7)
        cache = json.loads((self.state / "morning-wait.json").read_text())
        self.assertEqual(cache["for_date"], "2026-01-10")
        # The next local date reads its own history again.
        tomorrow = WaitGarmin(day=DAY + dt.timedelta(days=1))
        self.run_brief(WaitBridge(), tomorrow, "07:20", day=DAY + dt.timedelta(days=1))
        self.assertEqual(len(tomorrow.lag_reads()), 7)

    def test_unwritable_state_dir_recomputes_the_same_wait(self):
        blocker = self.state / "not-a-directory"
        blocker.write_text("x")
        with patch.dict(os.environ, {"GARMIN_BRIEF_STATE_DIR": str(blocker / "state")}):
            bridge, garmin = WaitBridge(), WaitGarmin()
            first = self.run_brief(bridge, garmin, "07:20")[1]["bridge"]
            second = self.run_brief(bridge, garmin, "07:20")[1]["bridge"]
        self.assertEqual(first, second)
        self.assertEqual(len(garmin.lag_reads()), 14)

    # --- timezone and DST ------------------------------------------------------------------

    def test_until_is_local_cutoff_of_the_local_date(self):
        cases = (
            # Taipei 07:20 is the previous UTC day.
            ("Asia/Taipei", DAY, "07:20", dt.datetime(2026, 1, 10, 10, tzinfo=dt.timezone.utc)),
            # New York's clocks spring forward at 02:00: 18:00 is EDT.
            ("America/New_York", dt.date(2026, 3, 8), "01:30", dt.datetime(2026, 3, 8, 22, tzinfo=dt.timezone.utc)),
            # Los Angeles 17:30 is the next UTC day.
            ("America/Los_Angeles", DAY, "17:30", dt.datetime(2026, 1, 11, 2, tzinfo=dt.timezone.utc)),
        )
        for tz, day, clock, expected in cases:
            with self.subTest(tz=tz):
                bridge = WaitBridge()
                code, out = self.run_brief(bridge, WaitGarmin(day=day, tz=tz), clock, day=day, tz=tz)
                self.assertEqual((code, bridge.checkin_bodies[-1]["for_date"]), (brief.EXIT_LATER, day.isoformat()))
                self.assertEqual(bridge.checkin_bodies[-1]["until"], int(expected.timestamp()))

    def test_cutoff_beyond_eighteen_hours_on_a_fall_back_night_is_not_reported(self):
        day, tz = dt.date(2026, 11, 1), "America/New_York"
        bridge, garmin = WaitBridge(), WaitGarmin(day=day, tz=tz)
        code, out = self.run_brief(bridge, garmin, "00:30", day=day, tz=tz)
        self.assertEqual((code, out["status"], out["bridge"]["action"]), (brief.EXIT_LATER, "awaiting_sleep", "none"))
        self.assertEqual(bridge.checkin_bodies, [])
        code, out = self.run_brief(bridge, garmin, "05:00", day=day, tz=tz)
        self.assertEqual(bridge.checkin_bodies[-1]["until"],
                         int(dt.datetime(2026, 11, 1, 23, tzinfo=dt.timezone.utc).timestamp()))

    # --- whole mornings ------------------------------------------------------------------

    def simulate(self, *, sleep_at, webhook, schedule=("07:20",), bedtime_job=None):
        """Run one synthetic day minute by minute. With a webhook, the first wrist raise at 06:50, each
        passed recheck time (within Bridge's daily cap) and the 18:00 cutoff wake the assistant; the host also runs
        its morning schedule. With `bedtime_job`, the host runs bedtime at that time, and each morning run
        that finds the card or ends with sleep_missing runs bedtime, as the morning sleep workflow says."""
        bridge, garmin = WaitBridge(), WaitGarmin(sleep_at=sleep_at)
        runs, bedtime, start = [], [], dt.datetime(2026, 1, 10, 5, 0, tzinfo=ZoneInfo(TZ))
        for minute in range(0, 14 * 60):
            clock = (start + dt.timedelta(minutes=minute)).strftime("%H:%M")
            now_ts = ts(clock)
            woken = False
            if webhook and clock == "06:50" and bridge.cards["morning"] is None:
                bridge.morning_raise(now_ts, "2026-01-10")
                woken = True
            elif webhook:
                woken = bridge.due_recheck(now_ts) or bridge.cutoff_wake(now_ts)
            if woken or clock in schedule:
                status = self.host_run(bridge, garmin, clock)[1]["status"]
                runs.append((clock, status))
                if bedtime_job and status in ("ready", "published", "sleep_missing"):
                    bedtime.append((clock, *self.bedtime_job(bridge, garmin, clock)))
            if clock == bedtime_job:
                bedtime.append((clock, *self.bedtime_job(bridge, garmin, clock)))
        return bridge, runs, bedtime

    def bedtime_job(self, bridge, garmin, clock):
        code, out = self.run_bedtime(bridge, garmin, clock, "--wake", "06:30", "--lead", "45")
        return out["status"], out.get("sleep_basis")

    def test_webhook_host_publishes_soon_after_sleep_arrives(self):
        bridge, runs, _ = self.simulate(sleep_at="08:30", webhook=True)
        published = [clock for clock, status in runs if status == "ready"]
        self.assertEqual(len(bridge.put_calls), 1)
        self.assertEqual(len(published), 1)
        self.assertTrue("08:30" <= published[0] <= "08:45", runs)
        self.assertTrue(all(status == "awaiting_sleep" for clock, status in runs if clock < published[0]))
        self.assertIsNone(bridge.wait)

    def test_sleep_that_never_arrives_gives_no_card_and_bounded_wakes(self):
        for webhook in (True, False):
            with self.subTest(webhook=webhook):
                bridge, runs, _ = self.simulate(sleep_at=None, webhook=webhook, schedule=("07:20", "18:15"))
                self.assertEqual(bridge.put_calls, [])
                self.assertTrue(all(status == "awaiting_sleep" for clock, status in runs if clock < "18:00"))
                ended = [run for run in runs if run[0] >= "18:00"]
                if webhook:
                    self.assertEqual(ended, [("18:00", "sleep_missing"), ("18:15", "already_sent")])
                    wakes = len(runs) - 3  # without the two scheduled runs and the cutoff wake
                    self.assertLessEqual(wakes, WAIT_LIMITS["max_wakes_per_date"])
                    self.assertGreater(wakes, 3)  # checks continue past the usual-wake window
                    self.assertIsNone(bridge.wait)
                else:
                    self.assertEqual(ended, [("18:15", "sleep_missing")])

    def test_schedule_only_host_publishes_on_its_first_run_after_sleep(self):
        bridge, runs, _ = self.simulate(sleep_at="08:30", webhook=False, schedule=("07:20", "09:30"))
        self.assertEqual(runs, [("07:20", "awaiting_sleep"), ("09:30", "ready")])
        bridge, runs, _ = self.simulate(sleep_at="08:30", webhook=False, schedule=("07:20",))
        self.assertEqual((runs, bridge.put_calls), ([("07:20", "awaiting_sleep")], []))

    # --- bedtime does not wait on the morning ---------------------------------------------------

    def run_bedtime(self, bridge, garmin, clock, *extra, day=DAY):
        garmin.now = clock
        out = io.StringIO()
        argv = ["bedtime", "--post", "--tz", TZ, "--now", f"{day.isoformat()}T{clock}", *extra]
        with contextlib.redirect_stdout(out):
            code = brief.main(argv, garmin_factory=garmin, bridge_factory=lambda: bridge)
        return code, json.loads(out.getvalue())

    def test_bedtime_uses_the_usual_need_once_todays_sleep_will_not_arrive(self):
        garmin = WaitGarmin(wake="06:40")
        garmin.nights[0] = dict(garmin.nights[0], nextSleepNeed={"baseline": 480, "actual": 510})
        bridge = WaitBridge()
        # A usual wearer before the morning cutoff: today's summary may still arrive.
        code, out = self.run_bedtime(bridge, garmin, "17:30")
        self.assertEqual((code, out["status"], bridge.put_calls), (brief.EXIT_LATER, "later", []))
        self.assertEqual(bridge.checkin_calls[-1]["result"], "not_synced")
        code, out = self.run_bedtime(bridge, garmin, "18:00")
        self.assertEqual((code, out["status"], out["sleep_basis"]), (0, "due", "usual"))
        # Most recent recorded night's baseline need; median usual sleep end as the wake time.
        self.assertEqual((out["need_minutes"], out["actual_need_minutes"], out["delta_need_minutes"]), (480, None, None))
        self.assertEqual((out["wake"], out["wake_source"], out["in_bed_by"]), ("06:40", "usual_wake", "22:10"))
        card = out["bridge"]["card"]
        self.assertEqual(card["detail"], "Need 8h tonight. Lights out by 22:10 for 06:40 wake.")
        fixtures.assert_card_valid(self, "bedtime", card)
        # --wake still wins.
        code, out = self.run_bedtime(WaitBridge(), garmin, "18:00", "--wake", "07:30")
        self.assertEqual((out["wake"], out["wake_source"], out["in_bed_by"]), ("07:30", "user", "23:00"))

    def test_bedtime_for_a_non_usual_wearer_does_not_wait(self):
        code, out = self.run_bedtime(WaitBridge(), WaitGarmin(prior=3), "16:00")
        self.assertEqual((code, out["status"], out["sleep_basis"], out["need_minutes"]), (0, "due", "usual", 450))

    def test_bedtime_with_todays_sleep_keeps_last_nights_need(self):
        code, out = self.run_bedtime(WaitBridge(), WaitGarmin(sleep_at="00:00"), "16:00", "--wake", "07:30")
        self.assertEqual((code, out["sleep_basis"], out["need_minutes"]), (0, "last_night", 460))

    def test_hourly_host_without_a_webhook_ends_the_day_at_18_with_a_bedtime_card(self):
        hourly = tuple(f"{hour:02d}:00" for hour in range(6, 19))  # 06:00 to 18:00, both included
        bridge, runs, bedtime = self.simulate(sleep_at=None, webhook=False, schedule=hourly, bedtime_job="07:30")
        self.assertEqual(len(runs), 13)
        self.assertTrue(all(status == "awaiting_sleep" for clock, status in runs[:-1]))
        self.assertEqual(runs[-1], ("18:00", "sleep_missing"))
        self.assertEqual(bedtime, [("07:30", "later", None), ("18:00", "due", "usual")])
        self.assertEqual((bridge.cards["morning"], bridge.cards["bedtime"]["for_date"]), (None, "2026-01-10"))
        # Sleep at 08:30: the 09:00 run publishes both cards; later runs find them and change nothing.
        bridge, runs, bedtime = self.simulate(sleep_at="08:30", webhook=False, schedule=hourly, bedtime_job="07:30")
        self.assertEqual(runs[:4], [("06:00", "awaiting_sleep"), ("07:00", "awaiting_sleep"),
                                    ("08:00", "awaiting_sleep"), ("09:00", "ready")])
        self.assertEqual({status for clock, status in runs[4:]}, {"published"})
        self.assertEqual(bedtime[:2], [("07:30", "later", None), ("09:00", "due", "last_night")])
        self.assertEqual({entry[1] for entry in bedtime[2:]}, {"already_sent"})
        self.assertEqual([slot for slot, card in bridge.put_calls], ["morning", "bedtime"])

    def test_morning_runs_publish_the_bedtime_card_an_early_bedtime_job_could_not(self):
        # The host's bedtime job runs at 07:30, before last night's sleep, and exits 10 without a card.
        bridge, runs, bedtime = self.simulate(sleep_at="08:30", webhook=True, bedtime_job="07:30")
        published = next(clock for clock, status in runs if status == "ready")
        self.assertEqual(bedtime, [("07:30", "later", None), (published, "due", "last_night")])
        # The bedtime job's own options stay: wake 06:30, need 460 + 30 min buffer, 45 min lead.
        card = bridge.cards["bedtime"]
        self.assertEqual((card["for_date"], card["show_at"]), ("2026-01-10", ts("21:35")))
        self.assertIn("for 06:30 wake", card["detail"])
        # Sleep never arrives: the 18:00 wake ends the morning and sizes tonight from the usual values.
        bridge, runs, bedtime = self.simulate(sleep_at=None, webhook=True, bedtime_job="07:30")
        self.assertIn(("18:00", "sleep_missing"), runs)
        self.assertEqual(bedtime, [("07:30", "later", None), ("18:00", "due", "usual")])
        card = bridge.cards["bedtime"]
        self.assertEqual((bridge.cards["morning"], card["for_date"], card["show_at"]), (None, "2026-01-10", ts("21:45")))
        # A bedtime job that already published leaves the morning runs nothing to do.
        bridge, runs, bedtime = self.simulate(sleep_at="05:30", webhook=True, bedtime_job="06:00")
        self.assertEqual(bedtime, [("06:00", "due", "last_night"), ("06:50", "already_sent", None),
                                   ("07:20", "already_sent", None)])
        self.assertEqual(len([slot for slot, card in bridge.put_calls if slot == "bedtime"]), 1)

    def test_bedtime_without_a_recorded_night_in_14_days_waits(self):
        for garmin in (WaitGarmin(prior=0), WaitGarmin(history=False)):
            with self.subTest(history=garmin.history):
                code, out = self.run_bedtime(WaitBridge(), garmin, "20:00", "--wake", "07:30")
                self.assertEqual((code, out["status"]), (brief.EXIT_LATER, "later"))

    # --- other paths -----------------------------------------------------------------------

    def test_concurrent_runs_after_sleep_arrives_publish_once(self):
        bridge, garmin = WaitBridge(), WaitGarmin(sleep_at="08:30")
        self.run_brief(bridge, garmin, "07:20")
        stale = bridge.status()
        bridge.status = lambda: stale  # Both runs read the Bridge before either publishes.
        first = self.run_brief(bridge, garmin, "08:40", *ADVICE_FLAGS)
        second = self.run_brief(bridge, garmin, "08:40", *ADVICE_FLAGS)
        self.assertEqual((first[0], second[0], second[1]["status"]), (0, brief.EXIT_DONE, "superseded"))
        self.assertEqual(len(bridge.put_calls), 1)

    def test_hold_during_the_wait_ends_it(self):
        bridge, garmin = WaitBridge(), WaitGarmin(sleep_at="08:30")
        self.run_brief(bridge, garmin, "07:20")
        self.assertEqual(self.run_brief(bridge, garmin, "08:00", "--hold")[1]["status"], "held")
        code, out = self.run_brief(bridge, garmin, "09:00")
        self.assertEqual((code, out["status"], bridge.put_calls), (brief.EXIT_DONE, "already_sent", []))

    def test_provisional_card_pieces_are_gone(self):
        for name in ("SLEEP_PENDING_NOTE", "SLEEP_ADDED_NOTE", "awaiting_sleep_card", "with_sleep_note"):
            self.assertFalse(hasattr(brief, name), name)

    def test_checkin_wire_format(self):
        sent = []

        def transport(req, timeout):
            sent.append(json.loads(req.data))
            return io.BytesIO(b"{}")

        client = brief.BridgeClient("https://bridge.example.net", "synthetic-token", opener=transport)
        client.check_in("morning", "2026-01-10", "awaiting_sleep", until=1768039200, recheck_at=[1768010000])
        client.check_in("morning", "2026-01-10", "awaiting_sleep", until=1768039200, recheck_at=[])
        client.check_in("morning", "2026-01-10", "quiet", "sleep_missing")
        self.assertEqual(sent, [
            {"slot": "morning", "for_date": "2026-01-10", "result": "awaiting_sleep",
             "until": 1768039200, "recheck_at": [1768010000]},
            {"slot": "morning", "for_date": "2026-01-10", "result": "awaiting_sleep", "until": 1768039200},
            {"slot": "morning", "for_date": "2026-01-10", "result": "quiet", "reason": "sleep_missing"},
        ])

    # --- status and services ---------------------------------------------------------------

    def test_watch_status_reports_morning_wake_and_deferred_workout_wake(self):
        status = {"webhook_configured": True, "webhook_delivery": None, "webhook_deferred_at": 1796083800,
                  "morning_wake_delivery": {"at": 1796083200, "result": "http_accepted", "http_status": 204}}
        fields = brief.wake_status_fields(status)
        self.assertEqual(fields["morning_wake_delivery"], status["morning_wake_delivery"])
        self.assertEqual(fields["webhook_deferred_at"], 1796083800)
        self.assertNotIn("morning_wake_delivery", brief.wake_status_fields({"webhook_configured": True}))
        for bad in ({"morning_wake_delivery": {"at": 1, "result": "sent"}}, {"webhook_deferred_at": "soon"}):
            with self.assertRaises(brief.Outcome):
                brief.wake_status_fields({"webhook_configured": True, **bad})

    def test_morning_webhook_job_is_a_valid_host_row(self):
        row = {"id": "morning-wake", "service": "morning", "channel": "watch", "trigger": "webhook", "enabled": True}
        self.assertEqual(brief.services.host_job(row)["trigger"], "webhook")
        with self.assertRaises(ValueError):
            brief.services.host_job(dict(row, service="bedtime"))


if __name__ == "__main__":
    unittest.main()
