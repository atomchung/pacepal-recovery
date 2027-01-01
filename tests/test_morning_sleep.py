"""Morning card waits for last night's sleep: a usual wearer gets no card until sleep reaches Garmin,
at the latest five minutes before local 18:00. Synthetic Garmin data and an in-memory Bridge; no network."""
import base64
import datetime as dt
import io
import json
import os
import time
import unittest
import urllib.error
from unittest.mock import patch
from zoneinfo import ZoneInfo

import support
from support import TZ

import bridge_client  # noqa: E402  (support puts scripts/ on the path)
import commands  # noqa: E402
import errors  # noqa: E402
import evidence  # noqa: E402
import garmin_client  # noqa: E402
import limits  # noqa: E402
import services  # noqa: E402

DAY = dt.date(2026, 1, 10)
ADVICE = "Sleep 6h, 1h short. Keep today easy, 30min."
ANSWER = {"detail": ADVICE, "sub": "Easy 30min", "headline": "KEEP IT EASY"}
CAUSE_WORDS = ("not synced", "didn't sync", "未同步", "沒同步", "没同步", "沒有同步")
LAGS = (20, 30, 40, 50, 60, 90, 120)  # p50 50, p75 75, p90 102 minutes after sleep end
WAIT_LIMITS = support.load_limits()["morning_wait"]
LATER = errors.exit_code(errors.NOT_READY)
NOTHING = errors.exit_code(errors.NOTHING_TO_DO)
CONFIG = errors.exit_code(errors.CONFIG)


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
            self.nights.append(support.night(date.isoformat(), 420, start=(end - dt.timedelta(hours=7)).isoformat(),
                                             end=end.isoformat()))
            lag = lags[back - 1] if back - 1 < len(lags) else None
            if lag is not None:
                created = (end.replace(tzinfo=self.tz) + dt.timedelta(minutes=lag)).astimezone(dt.timezone.utc)
                self.hrv_by_day[date.isoformat()] = {"hrvSummary": {
                    "calendarDate": date.isoformat(), "lastNightAvg": 70,
                    "createTimeStamp": created.strftime("%Y-%m-%dT%H:%M:%S.0")}}
        start = dt.datetime.combine(day, dt.time(0, 30))
        self.last = support.night(day.isoformat(), 360, start=start.isoformat(),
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
            hrv = dict(support.READY_HRV["hrvSummary"], calendarDate=day)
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


class WaitBridge(support.FakeBridge):
    """In-memory Wrist Bridge with slot revisions and the morning wait record of the contract."""

    def __init__(self, **kwargs):
        self.pinned = None
        super().__init__(**kwargs)
        self.wait = None
        self.recheck = None  # the recheck times the morning card carries
        self.card_rechecks = True  # False: a Bridge from before morning cards took them
        self.checkin_bodies = []
        self.superseded = []

    # The test pins the clock in the run's own timezone; the harness would read --now as Taipei time.
    @property
    def clock(self):
        return self.pinned if self.pinned is not None else self._clock

    @clock.setter
    def clock(self, value):
        self._clock = value

    def status(self):
        data = super().status()
        data.update(webhook_configured=True, webhook_delivery=None, morning_wake_delivery=None)
        data["morning_wait"] = (None if self.wait is None else
                                {**{k: self.wait[k] for k in ("for_date", "until", "recheck_at", "raise_at", "wakes_used")},
                                 "night_worn": self.wait.get("night_worn")})
        if self.card_rechecks:
            shown = self.recheck and data["cards"].get("morning")
            data["morning_recheck"] = ({"for_date": self.recheck["for_date"],
                                        "recheck_at": [t for t in self.recheck["recheck_at"] if t > self.now()]}
                                       if shown else None)
        return data

    def watch_says(self, worn, for_date="2026-01-10"):
        """A morning sync that carries night_worn."""
        self.wait = {"for_date": for_date, "until": None, "recheck_at": [], "raise_at": None, "wakes_used": 1,
                     "night_worn": worn}

    def morning_raise(self, when, for_date):
        """Today's first wrist raise: recorded on the wait record and counted as one morning wake."""
        if self.wait is None or self.wait["for_date"] != for_date:
            self.wait = {"for_date": for_date, "until": None, "recheck_at": [], "raise_at": None, "wakes_used": 0}
        self.wait["raise_at"] = when
        self.wait["wakes_used"] += 1

    def check_in(self, slot, for_date, result, reason=None, *, until=None, recheck_at=None, host_next_run_at=None):
        now = self.now()
        body = {"slot": slot, "for_date": for_date, "result": result}
        if reason:
            body["reason"] = reason
        if until is not None:
            body["until"] = until
        if recheck_at:
            body["recheck_at"] = list(recheck_at)
        if host_next_run_at is not None:
            assert result == "awaiting_sleep" and type(host_next_run_at) is int, body
            assert now < host_next_run_at < until, body
            body["host_next_run_at"] = host_next_run_at
        self.checkin_bodies.append(body)
        if result == "awaiting_sleep":  # section 3 of the contract
            assert slot == "morning", body
            assert type(until) is int and now < until <= now + WAIT_LIMITS["max_until_ahead_seconds"], body
            times = body.get("recheck_at", [])
            assert len(times) <= WAIT_LIMITS["max_rechecks"] and times == sorted(set(times)), body
            assert all(type(t) is int and now < t < until for t in times), body
            if self.wait is None or self.wait["for_date"] != for_date:
                self.wait = {"for_date": for_date, "raise_at": None, "wakes_used": 0}
            self.wait.update(until=until, recheck_at=times, fired=set())
        return super().check_in(slot, for_date, result, reason)

    def put_card(self, slot, card):
        assert "awaiting_sleep_until" not in card, card
        current = self.cards.get(slot)
        if "expected_slot_ver" in card and card["expected_slot_ver"] != self.revisions[slot]:
            self.superseded.append((slot, card))
            return {"disposition": "superseded", "duplicate": False}
        if not card.get("replace") and current and current.get("for_date") == card["for_date"]:
            return {"ver": current["ver"], "duplicate": True}
        times = card.get("recheck_at")
        if times is not None:
            assert self.card_rechecks and slot == "morning", card
            assert len(times) <= WAIT_LIMITS["max_rechecks"] and times == sorted(set(times)), card
            assert all(type(t) is int and self.now() < t < card["expires_at"] for t in times), card
        saved = super().put_card(slot, card)
        if slot == "morning":
            kept = self.recheck if self.recheck and self.recheck["for_date"] == card["for_date"] else None
            self.recheck = (kept if times is None else
                            {"for_date": card["for_date"], "recheck_at": times} if times else None)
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

    def morning_checkins(self):
        return [b for b in self.checkin_bodies if b["slot"] == "morning"]


class MorningWaitTest(support.CliCase):
    def at(self, bridge, garmin, clock, day=DAY, tz=TZ):
        garmin.now = clock
        if bridge is not None:
            bridge.pinned = ts(clock, day, tz)
        return f"{day.isoformat()}T{clock}"

    def prepare(self, bridge, garmin, clock, *extra, day=DAY, tz=TZ):
        """`morning --channel watch`: a morning_card task, or the Stop that ended it."""
        now = self.at(bridge, garmin, clock, day, tz)
        return self.call("morning", "--channel", "watch", "--tz", tz, "--now", now, *extra,
                         garmin=garmin, bridge=bridge)

    def job(self, bridge, garmin, clock, *extra, slot="morning", services_=("morning",), trigger="webhook",
            day=DAY, tz=TZ):
        """A host job: `run morning` or `run evening`."""
        now = self.at(bridge, garmin, clock, day, tz)
        return self.call("run", slot, *support.JOB, "--channel", "watch", "--trigger", trigger, "--tz", tz,
                         "--services", *services_, "--now", now, *extra, garmin=garmin, bridge=bridge)

    def host_run(self, bridge, garmin, clock, *extra, services_=("morning",)):
        """One scheduled or webhook-started morning job, with the agent answering its task.

        Returns the result of each step by name (morning, bedtime)."""
        code, out = self.job(bridge, garmin, clock, *extra, services_=services_)
        self.assertEqual(code, 0, out)
        results = {a["step"]: a["result"] for a in out["actions_taken"]}
        for task in out["tasks"]:
            self.assertEqual(task["kind"], "morning_card")
            code, done = self.submit(task, ANSWER, now=self.at(bridge, garmin, clock), garmin=garmin, bridge=bridge)
            self.assertEqual(code, 0, done)
            results.update({a["step"]: a["result"] for a in done["actions_taken"]})
        return results

    def bedtime(self, bridge, garmin, clock, *extra, mode=("--channel", "watch"), day=DAY):
        now = self.at(bridge, garmin, clock, day)
        return self.call("bedtime", *mode, "--tz", TZ, "--now", now, *extra, garmin=garmin, bridge=bridge)

    def bedtime_facts(self, garmin, clock, *extra):
        return self.bedtime(None, garmin, clock, *extra, mode=("--preview",))

    # --- the four cases of a morning run ------------------------------------------------

    def test_sleep_present_hands_out_the_normal_card_task(self):
        bridge, garmin = WaitBridge(), WaitGarmin(sleep_at="00:00")
        code, out = self.prepare(bridge, garmin, "07:20")
        task = self.task(out, "morning_card")
        facts = task["evidence"]
        self.assertEqual((code, out["status"]), (0, "needs_agent"))
        self.assertEqual((facts["resting_hr"]["today"], facts["body_battery"]["now"]), (50, 30))
        self.assertNotIn("sleep_pending", facts)
        self.assertNotIn("overnight_upload_pending", facts)
        self.assertEqual((task["guide"], task["for_date"]), ("references/cards.md", "2026-01-10"))
        code, out = self.submit(task, ANSWER, now="2026-01-10T07:20", garmin=garmin, bridge=bridge)
        action = out["actions_taken"][0]
        self.assertEqual((code, action["step"], action["result"], action["card"]["detail"]),
                         (0, "morning", "published", ADVICE))
        support.assert_card_valid(self, "morning", self.sent("morning", bridge))
        self.assertEqual((bridge.morning_checkins(), garmin.lag_reads()), ([], []))

    def test_usual_wearer_without_sleep_gets_no_card_and_reports_the_wait(self):
        bridge, garmin = WaitBridge(), WaitGarmin()
        code, out = self.prepare(bridge, garmin, "07:20")
        self.assertEqual((code, out["status"], out["error"]["kind"]), (LATER, "awaiting_sleep", "not_ready"))
        self.assertTrue(out["error"]["retryable"])
        expected = {"slot": "morning", "for_date": "2026-01-10", "result": "awaiting_sleep", "until": ts("18:00"),
                    "recheck_at": [ts("07:50"), ts("08:15"), ts("08:42"), ts("09:20")]}
        self.assertEqual(bridge.checkin_bodies, [expected])
        self.assertEqual(out["checkin"], {k: v for k, v in expected.items() if k not in ("slot", "for_date")})
        self.assertEqual((out["date"], out["until_local"], out["recheck_local"]),
                         ("2026-01-10", "2026-01-10T18:00+08:00", ["07:50", "08:15", "08:42", "09:20"]))
        self.assertFalse(bridge.put_calls)
        for word in CAUSE_WORDS:
            self.assertNotIn(word, out["error"]["message"])
        # The wait reads the sleep history, the lag history and, the watch having said nothing, today's
        # heart rate; nothing for a card.
        self.assertEqual({name for name, _ in garmin.calls}, {"sleep", "hrv", "heart_rate"})
        self.assertEqual(list((self.root / "tasks").glob("*.json")) if (self.root / "tasks").exists() else [], [])

        code, out = self.prepare(bridge, garmin, "07:50")
        self.assertEqual((code, out["status"], bridge.put_calls), (LATER, "awaiting_sleep", []))
        self.assertEqual(len(bridge.checkin_bodies), 2)

    def test_from_five_minutes_before_the_cutoff_the_wait_ends_quietly_without_a_card(self):
        bridge, garmin = WaitBridge(), WaitGarmin()
        code, out = self.prepare(bridge, garmin, "17:54:59")
        self.assertEqual((code, out["status"]), (LATER, "awaiting_sleep"))
        self.assertEqual(bridge.checkin_bodies[-1], {"slot": "morning", "for_date": "2026-01-10",
                                                     "result": "awaiting_sleep", "until": ts("18:00")})
        code, out = self.prepare(bridge, garmin, "17:55")
        self.assertEqual((code, out["status"], out["error"]["kind"]), (NOTHING, "sleep_missing", "nothing_to_do"))
        self.assertEqual(bridge.checkin_bodies[-1],
                         {"slot": "morning", "for_date": "2026-01-10", "result": "quiet", "reason": "sleep_missing"})
        self.assertFalse(bridge.put_calls)
        # Later runs end before reading Garmin, even once sleep arrives.
        garmin.sleep_at, reads = "18:30", len(garmin.calls)
        code, out = self.prepare(bridge, garmin, "19:00")
        self.assertEqual((code, out["status"], len(garmin.calls)), (NOTHING, "already_done", reads))
        # Bedtime from 17:55 does not wait for today's sleep either.
        code, out = self.bedtime_facts(WaitGarmin(), "17:55")
        self.assertEqual((code, out["status"], out["sleep_basis"]), (0, "due", "usual"))

    def test_the_morning_job_after_the_cutoff_continues_to_the_bedtime_card(self):
        bridge, garmin = WaitBridge(), WaitGarmin()
        code, out = self.job(bridge, garmin, "17:55", services_=("morning", "bedtime"))
        self.assertEqual((code, out["status"]), (0, "done"))
        self.assertEqual([(a["step"], a["result"]) for a in out["actions_taken"]],
                         [("morning", "sleep_missing"), ("bedtime", "published")])
        self.assertEqual([slot for slot, _ in bridge.put_calls], ["bedtime"])
        # Without the bedtime service the job stops at the morning.
        code, out = self.job(WaitBridge(), WaitGarmin(), "17:55")
        self.assertEqual([a["step"] for a in out["actions_taken"]], ["morning"])

    def test_the_morning_job_runs_bedtime_once_the_morning_is_settled(self):
        both = ("morning", "bedtime")
        published = WaitBridge(cards={"morning": {"for_date": "2026-01-10", "ver": 4, "state": "easy",
                                                  "headline": "KEEP IT EASY", "expires_at": ts("23:59")}})
        closed = WaitBridge(checkins={"morning": {"for_date": "2026-01-10", "result": "quiet"}})
        for bridge, morning in ((published, "already_published"), (closed, "already_done")):
            with self.subTest(morning=morning):
                garmin = WaitGarmin(sleep_at="00:00")
                code, out = self.job(bridge, garmin, "09:00", services_=both)
                self.assertEqual([(a["step"], a["result"]) for a in out["actions_taken"]],
                                 [("morning", morning), ("bedtime", "published")])
                code, out = self.job(bridge, garmin, "10:00", services_=both)
                self.assertEqual([(a["step"], a["result"]) for a in out["actions_taken"]],
                                 [("morning", morning), ("bedtime", "already_published")])
        # While the morning still waits, bedtime is left to its own job.
        code, out = self.job(WaitBridge(), WaitGarmin(), "07:20", services_=both)
        self.assertEqual([(a["step"], a["result"]) for a in out["actions_taken"]], [("morning", "awaiting_sleep")])

    def test_a_timer_host_gets_the_next_recheck_as_retry_at(self):
        code, out = self.job(WaitBridge(), WaitGarmin(), "07:20", trigger="timer")
        self.assertEqual((code, out["retry_at"]), (0, "2026-01-10T07:50+08:00"))
        code, out = self.job(WaitBridge(), WaitGarmin(), "07:20", trigger="webhook")
        self.assertIsNone(out["retry_at"])
        code, out = self.job(WaitBridge(), WaitGarmin(sleep_at="00:00"), "07:20", trigger="timer")
        self.assertEqual((out["status"], out["retry_at"]), ("needs_agent", None))

    def host_jobs_file(self, *rows):
        path = self.root / "host-jobs.json"
        path.write_text(json.dumps(list(rows)), encoding="utf-8")
        return str(path)

    @staticmethod
    def host_job(trigger="schedule", next_run="2026-01-10T10:00:00+08:00", *, service="morning", channel="watch",
                 enabled=True):
        row = {"id": f"{service}-{trigger}", "service": service, "channel": channel, "trigger": trigger,
               "enabled": enabled}
        if trigger == "schedule":
            row["next_run"] = next_run
        return row

    def test_wait_reports_the_next_scheduled_host_run_before_the_cutoff(self):
        jobs = self.host_jobs_file(self.host_job("webhook"), self.host_job(next_run="2026-01-10T12:00:00+08:00"),
                                   self.host_job(next_run="2026-01-10T10:00:00+08:00"),
                                   self.host_job(next_run="2026-01-11T07:00:00+08:00"))
        bridge, garmin = WaitBridge(), WaitGarmin()
        code, out = self.job(bridge, garmin, "08:00", "--host-jobs", jobs)
        self.assertEqual((code, out["actions_taken"][0]["result"]), (0, "awaiting_sleep"))
        self.assertEqual(bridge.checkin_bodies[-1]["host_next_run_at"], ts("10:00"))

    def test_wait_sends_no_host_run_time_it_does_not_know(self):
        cases = {
            "no listing": (),
            "only a webhook job": (self.host_job("webhook"),),
            "only a disabled schedule": (self.host_job(enabled=False),),
            "run after the cutoff": (self.host_job(next_run="2026-01-10T18:00:00+08:00"),),
            "run already past": (self.host_job(next_run="2026-01-10T07:00:00+08:00"),),
            "other service or channel": (self.host_job(service="bedtime"), self.host_job(channel="chat")),
        }
        for label, rows in cases.items():
            with self.subTest(label):
                bridge, garmin = WaitBridge(), WaitGarmin()
                extra = ("--host-jobs", self.host_jobs_file(*rows)) if label != "no listing" else ()
                code, out = self.job(bridge, garmin, "08:00", *extra)
                self.assertEqual((code, out["actions_taken"][0]["result"]), (0, "awaiting_sleep"))
                self.assertNotIn("host_next_run_at", bridge.checkin_bodies[-1])

    def test_unreadable_host_job_listing_is_a_config_error(self):
        bridge, garmin = WaitBridge(), WaitGarmin()
        code, out = self.job(bridge, garmin, "08:00", "--host-jobs", str(self.root / "missing.json"))
        self.assertEqual((code, out["error"]["kind"]), (CONFIG, "config"))
        self.assertEqual(bridge.checkin_bodies, [])

    def test_sleep_that_arrives_after_the_cutoff_gives_no_morning_card(self):
        bridge, garmin = WaitBridge(), WaitGarmin(sleep_at="17:56")
        code, out = self.prepare(bridge, garmin, "17:58")
        self.assertEqual((code, out["status"], bridge.put_calls), (NOTHING, "sleep_missing", []))
        self.assertEqual(bridge.checkin_bodies[-1]["reason"], "sleep_missing")
        # Bedtime then sizes tonight from today's sleep.
        code, out = self.bedtime_facts(garmin, "17:58")
        self.assertEqual((code, out["status"], out["sleep_basis"]), (0, "due", "last_night"))
        # Someone who rarely records sleep still gets the morning card task in the evening.
        code, out = self.prepare(WaitBridge(), WaitGarmin(prior=3), "19:00")
        self.assertEqual((code, out["tasks"][0]["kind"]), (0, "morning_card"))

    def test_non_usual_wearer_gets_the_card_without_sleep_and_without_partial_readings(self):
        bridge, garmin = WaitBridge(), WaitGarmin(prior=3)
        code, out = self.prepare(bridge, garmin, "07:20")
        task = self.task(out, "morning_card")
        facts = task["evidence"]
        self.assertEqual((facts["sleep"]["minutes"], facts["sleep"]["recorded_prev_7"]), (None, 3))
        self.assertNotIn("overnight_upload_pending", facts)
        self.assertEqual(facts["resting_hr"], {"today": None, "avg_7d": 48})
        self.assertEqual(facts["body_battery"], {"now": None, "charged_today": None})
        self.assertFalse(facts["coverage"]["resting_hr"])
        self.assertNotIn("summary", {name for name, _ in garmin.calls})  # Body Battery is not read
        code, out = self.submit(task, ANSWER, now="2026-01-10T07:20", garmin=garmin, bridge=bridge)
        self.assertEqual((code, out["actions_taken"][0]["card"]["detail"]), (0, ADVICE))
        # Without the night's numbers the card carries no sleep minutes.
        self.assertNotIn("sleep_min", self.sent("morning", bridge).get("recovery_data", {}))
        self.assertEqual((bridge.morning_checkins(), garmin.lag_reads()), ([], []))

    def test_an_empty_sleep_history_is_not_a_usual_wearer(self):
        for garmin in (WaitGarmin(history=False), WaitGarmin(prior=0)):  # empty body and []
            with self.subTest(history=garmin.history):
                bridge = WaitBridge()
                code, out = self.prepare(bridge, garmin, "07:20")
                facts = self.task(out, "morning_card")["evidence"]
                self.assertEqual((code, facts["sleep"]["recorded_prev_7"]), (0, 0))
                self.assertEqual((bridge.checkin_bodies, garmin.lag_reads()), ([], []))

    def test_garmin_empty_body_or_204_is_an_empty_history_and_an_error_still_stops(self):
        payload = base64.urlsafe_b64encode(json.dumps({"exp": time.time() + 86400}).encode()).decode().rstrip("=")

        class Response(io.BytesIO):
            status = 200

        def opener_for(body=None, code=None):
            def opener(request, timeout):
                if request.get_method() == "POST":
                    return Response(f"h.{payload}.s".encode())
                if code:
                    raise urllib.error.HTTPError(request.full_url, code, "error", {}, None)
                return Response(body)
            return opener

        def client(**kwargs):
            return garmin_client.Garmin("t", opener=opener_for(**kwargs), sleep=lambda s: None, cache=False)

        for body in (b"", b"[]", b'{"data": []}'):
            with self.subTest(body=body):
                history = evidence.sleep_history(client(body=body), DAY)
                self.assertEqual((history["recorded_prev_7"], evidence.usual_wearer(history["recorded_prev_7"])),
                                 (0, False))
        with self.assertRaises(errors.BriefError) as err:
            evidence.sleep_history(client(code=503), DAY)
        self.assertEqual((err.exception.code, err.exception.kind), (errors.exit_code(errors.TRANSIENT), "transient"))

    def test_four_of_seven_nights_waits_and_three_does_not(self):
        for prior, waits in ((4, True), (3, False)):
            with self.subTest(prior=prior):
                code, out = self.prepare(WaitBridge(), WaitGarmin(prior=prior), "07:20")
                self.assertEqual(out["status"], "awaiting_sleep" if waits else "needs_agent")

    def test_preview_withholds_partial_readings_for_everyone(self):
        for prior in (13, 0):
            with self.subTest(prior=prior):
                garmin = WaitGarmin(prior=prior)
                garmin.now = "07:20"
                code, preview = self.call("morning", "--preview", "--tz", TZ, "--now", "2026-01-10T07:20",
                                          garmin=garmin)
                self.assertEqual((code, preview["resting_hr"]["today"], preview["body_battery"]["now"],
                                  preview["overnight_upload_pending"]), (0, None, None, True))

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
        code, out = self.prepare(WaitBridge(), garmin, "10:15")
        facts = self.task(out, "morning_card")["evidence"]
        self.assertEqual(facts["today_activities"],
                         [{"id": 7, "type": "running", "start_local": "2026-01-10 07:30:00", "minutes": 45}])
        self.assertEqual([a["type"] for a in facts["yesterday_activities"]], ["cycling"])
        self.assertEqual(sum(1 for name, _ in garmin.calls if name == "activities"), 2)  # plus the 28-day history

    # --- recheck times --------------------------------------------------------------------

    def test_recheck_uses_default_lags_with_fewer_than_four_valid_nights_and_keeps_four(self):
        bridge, garmin = WaitBridge(), WaitGarmin(lags=(40, None, 50, None, None, 2000, 70))
        code, out = self.prepare(bridge, garmin, "07:20")
        # Lags 30/60/120 from 07:00 plus 08:20 and 09:20; the fifth (09:20) is dropped.
        self.assertEqual(out["recheck_local"], ["07:30", "08:00", "08:20", "09:00"])

    def test_recheck_after_the_usual_wake_candidates_have_passed(self):
        bridge, garmin = WaitBridge(), WaitGarmin()
        # Usual wake 07:00 + 50/75/102 min have passed: back off to one check two hours out.
        self.assertEqual(self.prepare(bridge, garmin, "10:00")[1]["recheck_local"], ["12:00"])
        self.assertEqual(self.prepare(bridge, garmin, "15:30")[1]["recheck_local"], ["17:30"])
        # 08:30: 08:42 is still ahead, so the hourly checks stay.
        self.assertEqual(self.prepare(bridge, garmin, "08:30")[1]["recheck_local"], ["08:42", "09:30", "10:30"])
        code, out = self.prepare(bridge, garmin, "16:30")
        self.assertEqual((code, out["recheck_local"]), (LATER, []))
        self.assertNotIn("recheck_at", bridge.checkin_bodies[-1])
        self.assertEqual(bridge.checkin_bodies[-1]["until"], ts("18:00"))

    def test_recheck_anchors_on_todays_first_wrist_raise(self):
        bridge, garmin = WaitBridge(), WaitGarmin()
        bridge.morning_raise(ts("06:10"), "2026-01-10")
        # 06:10 + 50/75/102 min, and 08:10; 07:10 merges into 07:00.
        self.assertEqual(self.prepare(bridge, garmin, "06:10")[1]["recheck_local"],
                         ["07:00", "07:25", "07:52", "08:10"])
        # A record for another day is ignored, whatever its raise time; the usual wake anchors instead.
        other = WaitBridge()
        other.morning_raise(ts("06:10"), "2026-01-09")
        self.assertEqual(self.prepare(other, WaitGarmin(), "06:10")[1]["recheck_local"],
                         ["07:10", "07:50", "08:10", "08:42"])

    def test_recheck_times_merge_within_ten_minutes_and_cap_at_four(self):
        recheck_times = evidence.recheck_times
        now, until = 1_000_000, 1_100_000
        # anchor + 30/60/120 min = +1800, +3600, +7200; later checks at +3600 and +7200 merge into them.
        self.assertEqual(recheck_times(now, until, now, [1, 2], 4), [now + 1800, now + 3600, now + 7200])
        # Exactly 10 minutes apart merges; 11 minutes apart does not.
        self.assertEqual(recheck_times(now, until, now + 3000, [10, 10, 10, 10], 4), [now + 3600, now + 7200])
        self.assertEqual(recheck_times(now, until, now + 2940, [11, 11, 11, 11], 4), [now + 3600, now + 7200])
        self.assertEqual(recheck_times(now, until, now + 3600, [10, 10, 10, 10], 4), [now + 3600, now + 7200])
        self.assertEqual(recheck_times(now, until, now + 3600, [11, 11, 11, 11], 4),
                         [now + 3600, now + 4260, now + 7200])
        # p50/p75/p90 = 20/40/82 min: five distinct times, the latest (now + 2 h) is dropped.
        spread = recheck_times(now, until, now, [10, 20, 20, 40, 110], 4)
        self.assertEqual(spread, [now + 1200, now + 2400, now + 3600, now + 4920])
        self.assertEqual(len(recheck_times(now, until, now - 3000, [80, 81, 82, 100, 130], 4)), 4)
        # Nothing at or before now + 5 minutes, nothing at or after until.
        self.assertEqual(recheck_times(now, now + 3600, now - 3300, [60, 60, 60, 60], 4), [])
        # Anchored times all passed: only now + 2 h. No anchor at all backs off the same way.
        self.assertEqual(recheck_times(now, until, now - 7200, [60, 60, 60, 60], 4), [now + 7200])
        self.assertEqual(recheck_times(now, until, None, [], 4), [now + 7200])
        self.assertEqual(recheck_times(now, until, now, [1, 2], 2), [now + 1800, now + 3600])

    def test_recheck_count_and_cutoff_bound_come_from_the_bridge_limits(self):
        data = support.load_limits()
        data["morning_wait"].update(max_rechecks=2, max_until_ahead_seconds=10 * 3600)
        path = self.root / "limits.json"
        path.write_text(json.dumps(data))
        with patch.object(limits, "PATH", path):
            bridge = WaitBridge()
            code, out = self.prepare(bridge, WaitGarmin(), "07:20")
            self.assertEqual((code, out["recheck_local"]), (LATER, ["07:50", "08:15"]))
            self.assertNotIn("checkin", out)
            self.assertEqual(bridge.checkin_bodies, [])  # 18:00 is more than 10 h away
            code, out = self.prepare(bridge, WaitGarmin(), "08:30")
            self.assertEqual(bridge.checkin_bodies[-1]["recheck_at"], [ts("08:42"), ts("09:30")])
            del data["morning_wait"]
            path.write_text(json.dumps(data))
            code, out = self.prepare(WaitBridge(), WaitGarmin(), "07:20")
            self.assertEqual((code, out["error"]["kind"]), (CONFIG, "config"))

    def test_lag_history_is_read_once_per_morning(self):
        bridge, garmin = WaitBridge(), WaitGarmin()
        self.prepare(bridge, garmin, "07:20")
        self.assertEqual(len(garmin.lag_reads()), 7)
        for clock in ("07:50", "08:15", "09:20"):
            code, out = self.prepare(bridge, garmin, clock)
            self.assertEqual(code, LATER)
        self.assertEqual(len(garmin.lag_reads()), 7)
        self.assertEqual(len(set(garmin.lag_reads())), 7)
        cache = json.loads((self.root / "cache" / "hrv-lag.json").read_text())
        self.assertEqual(cache["for_date"], "2026-01-10")
        # The next local date reads its own history again.
        tomorrow = DAY + dt.timedelta(days=1)
        garmin = WaitGarmin(day=tomorrow)
        self.prepare(WaitBridge(), garmin, "07:20", day=tomorrow)
        self.assertEqual(len(garmin.lag_reads()), 7)

    def test_unwritable_cache_recomputes_the_same_wait(self):
        blocker = self.root / "not-a-directory"
        blocker.write_text("x")
        with patch.dict(os.environ, {"GARMIN_BRIEF_STATE_DIR": str(blocker / "state")}):
            bridge, garmin = WaitBridge(), WaitGarmin()
            first = self.prepare(bridge, garmin, "07:20")[1]
            second = self.prepare(bridge, garmin, "07:20")[1]
        self.assertEqual((first["status"], first["checkin"]), ("awaiting_sleep", second["checkin"]))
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
                code, out = self.prepare(bridge, WaitGarmin(day=day, tz=tz), clock, day=day, tz=tz)
                self.assertEqual((code, bridge.checkin_bodies[-1]["for_date"]), (LATER, day.isoformat()))
                self.assertEqual(bridge.checkin_bodies[-1]["until"], int(expected.timestamp()))

    def test_cutoff_beyond_eighteen_hours_on_a_fall_back_night_is_not_reported(self):
        day, tz = dt.date(2026, 11, 1), "America/New_York"
        bridge, garmin = WaitBridge(), WaitGarmin(day=day, tz=tz)
        code, out = self.prepare(bridge, garmin, "00:30", day=day, tz=tz)
        self.assertEqual((code, out["status"]), (LATER, "awaiting_sleep"))
        self.assertNotIn("checkin", out)
        self.assertEqual(bridge.checkin_bodies, [])
        code, out = self.prepare(bridge, garmin, "05:00", day=day, tz=tz)
        self.assertEqual(bridge.checkin_bodies[-1]["until"],
                         int(dt.datetime(2026, 11, 1, 23, tzinfo=dt.timezone.utc).timestamp()))

    # --- whole mornings ------------------------------------------------------------------

    def simulate(self, *, sleep_at, webhook, schedule=("07:20",), bedtime_job=None):
        """Run one synthetic day minute by minute. With a webhook, the first wrist raise at 06:50, each
        passed recheck time (within Bridge's daily cap) and the 18:00 cutoff wake the assistant; the host
        also runs its morning schedule. With `bedtime_job`, the host runs `run evening` at that time, and
        every job carries the bedtime service and the same options (wake 06:30, lead 45 minutes)."""
        bridge, garmin = WaitBridge(), WaitGarmin(sleep_at=sleep_at)
        both = ("morning", "bedtime") if bedtime_job else ("morning",)
        options = ("--wake", "06:30", "--lead", "45") if bedtime_job else ()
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
                results = self.host_run(bridge, garmin, clock, *options, services_=both)
                runs.append((clock, results["morning"]))
                if "bedtime" in results:
                    bedtime.append((clock, results["bedtime"]))
            if clock == bedtime_job:
                code, out = self.job(bridge, garmin, clock, *options, slot="evening", services_=both)
                self.assertEqual(code, 0, out)
                bedtime.append((clock, out["actions_taken"][0]["result"]))
        return bridge, runs, bedtime

    def test_webhook_host_publishes_soon_after_sleep_arrives(self):
        bridge, runs, _ = self.simulate(sleep_at="08:30", webhook=True)
        published = [clock for clock, status in runs if status == "published"]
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
                    self.assertEqual(ended, [("18:00", "sleep_missing"), ("18:15", "already_done")])
                    wakes = len(runs) - 3  # without the two scheduled runs and the cutoff wake
                    self.assertLessEqual(wakes, WAIT_LIMITS["max_wakes_per_date"])
                    self.assertGreater(wakes, 3)  # checks continue past the usual-wake window
                    self.assertIsNone(bridge.wait)
                else:
                    self.assertEqual(ended, [("18:15", "sleep_missing")])

    def test_schedule_only_host_publishes_on_its_first_run_after_sleep(self):
        bridge, runs, _ = self.simulate(sleep_at="08:30", webhook=False, schedule=("07:20", "09:30"))
        self.assertEqual(runs, [("07:20", "awaiting_sleep"), ("09:30", "published")])
        bridge, runs, _ = self.simulate(sleep_at="08:30", webhook=False, schedule=("07:20",))
        self.assertEqual((runs, bridge.put_calls), ([("07:20", "awaiting_sleep")], []))

    def test_hourly_host_without_a_webhook_ends_the_day_at_18_with_a_bedtime_card(self):
        hourly = tuple(f"{hour:02d}:00" for hour in range(6, 19))  # 06:00 to 18:00, both included
        bridge, runs, bedtime = self.simulate(sleep_at=None, webhook=False, schedule=hourly, bedtime_job="07:30")
        self.assertEqual(len(runs), 13)
        self.assertTrue(all(status == "awaiting_sleep" for clock, status in runs[:-1]))
        self.assertEqual(runs[-1], ("18:00", "sleep_missing"))
        self.assertEqual(bedtime, [("07:30", "not_synced"), ("18:00", "published")])
        self.assertEqual((bridge.cards["morning"], bridge.cards["bedtime"]["for_date"]), (None, "2026-01-10"))
        # Sleep at 08:30: the 09:00 run publishes both cards; later runs find them and change nothing.
        bridge, runs, bedtime = self.simulate(sleep_at="08:30", webhook=False, schedule=hourly, bedtime_job="07:30")
        self.assertEqual(runs[:4], [("06:00", "awaiting_sleep"), ("07:00", "awaiting_sleep"),
                                    ("08:00", "awaiting_sleep"), ("09:00", "published")])
        self.assertEqual({status for clock, status in runs[4:]}, {"already_published"})
        self.assertEqual(bedtime[:2], [("07:30", "not_synced"), ("09:00", "published")])
        self.assertEqual({entry[1] for entry in bedtime[2:]}, {"already_published"})
        self.assertEqual([slot for slot, card in bridge.put_calls], ["morning", "bedtime"])

    def test_morning_runs_publish_the_bedtime_card_an_early_bedtime_job_could_not(self):
        # The host's evening job runs at 07:30, before last night's sleep, and publishes no card.
        bridge, runs, bedtime = self.simulate(sleep_at="08:30", webhook=True, bedtime_job="07:30")
        published = next(clock for clock, status in runs if status == "published")
        self.assertEqual(bedtime, [("07:30", "not_synced"), (published, "published")])
        # The job options stay: wake 06:30, need 460 + 30 min buffer, 45 min lead. The habit is to sleep
        # at 00:00, so in-bed stops 60 min before it (23:00) instead of 22:20.
        card = bridge.cards["bedtime"]
        self.assertEqual((card["for_date"], card["show_at"]), ("2026-01-10", ts("22:15")))
        self.assertIn("for 06:30 wake", card["detail"])
        # Sleep never arrives: the 18:00 wake ends the morning and sizes tonight from the usual values.
        bridge, runs, bedtime = self.simulate(sleep_at=None, webhook=True, bedtime_job="07:30")
        self.assertIn(("18:00", "sleep_missing"), runs)
        self.assertEqual(bedtime, [("07:30", "not_synced"), ("18:00", "published")])
        card = bridge.cards["bedtime"]
        self.assertEqual((bridge.cards["morning"], card["for_date"], card["show_at"]), (None, "2026-01-10", ts("22:15")))
        # An evening job that already published leaves the morning runs nothing to do for bedtime.
        bridge, runs, bedtime = self.simulate(sleep_at="05:30", webhook=True, bedtime_job="06:00")
        self.assertEqual(bedtime, [("06:00", "published"), ("06:50", "already_published"),
                                   ("07:20", "already_published")])
        self.assertEqual(len([slot for slot, card in bridge.put_calls if slot == "bedtime"]), 1)

    # --- bedtime does not wait on the morning ---------------------------------------------------

    def test_bedtime_uses_the_usual_need_once_todays_sleep_will_not_arrive(self):
        garmin = WaitGarmin(wake="06:40")
        garmin.nights[0] = dict(garmin.nights[0], nextSleepNeed={"baseline": 480, "actual": 510})
        bridge = WaitBridge()
        # A usual wearer before the morning cutoff: today's summary may still arrive.
        code, out = self.bedtime(bridge, garmin, "17:30")
        self.assertEqual((code, out["status"], bridge.put_calls), (LATER, "not_synced", []))
        self.assertEqual(bridge.checkin_calls[-1]["result"], "not_synced")
        code, out = self.bedtime_facts(garmin, "18:00")
        self.assertEqual((code, out["status"], out["sleep_basis"]), (0, "due", "usual"))
        # Most recent recorded night's baseline need; median usual sleep end as the wake time.
        self.assertEqual((out["need_minutes"], out["actual_need_minutes"], out["delta_need_minutes"]), (480, None, None))
        self.assertEqual((out["wake"], out["wake_source"], out["in_bed_by"]), ("06:40", "usual_wake", "22:40"))
        # 22:10 would be 90 min before the 23:40 habit: in bed 60 min before it, 30 min short.
        self.assertEqual((out["uncapped_in_bed_by"], out["shortfall_minutes"]), ("22:10", 30))
        code, out = self.bedtime(bridge, garmin, "18:00")
        self.assertEqual((code, out["actions_taken"][0]["result"], out["actions_taken"][0]["in_bed_by"]),
                         (0, "published", "22:40"))
        card = self.sent("bedtime", bridge)
        self.assertEqual(card["detail"], "In bed by 22:40 for 06:40 wake. Make up the last 30min tomorrow night.")
        support.assert_card_valid(self, "bedtime", card)
        # --wake still wins.
        code, out = self.bedtime_facts(garmin, "18:00", "--wake", "07:30")
        self.assertEqual((out["wake"], out["wake_source"], out["in_bed_by"]), ("07:30", "user", "23:00"))

    def test_bedtime_for_a_non_usual_wearer_does_not_wait(self):
        code, out = self.bedtime_facts(WaitGarmin(prior=3), "16:00")
        self.assertEqual((code, out["status"], out["sleep_basis"], out["need_minutes"]), (0, "due", "usual", 450))

    def test_bedtime_with_todays_sleep_keeps_last_nights_need(self):
        code, out = self.bedtime_facts(WaitGarmin(sleep_at="00:00"), "16:00", "--wake", "07:30")
        self.assertEqual((code, out["sleep_basis"], out["need_minutes"]), (0, "last_night", 460))

    def test_bedtime_without_a_recorded_night_in_14_days_waits(self):
        for garmin in (WaitGarmin(prior=0), WaitGarmin(history=False)):
            with self.subTest(history=garmin.history):
                bridge = WaitBridge()
                code, out = self.bedtime(bridge, garmin, "20:00", "--wake", "07:30")
                self.assertEqual((code, out["status"], bridge.put_calls), (LATER, "not_synced", []))
                self.assertEqual(bridge.checkin_calls[-1]["result"], "not_synced")

    # --- answers to the morning task ---------------------------------------------------------

    def test_concurrent_tasks_after_sleep_arrives_publish_once(self):
        bridge, garmin = WaitBridge(), WaitGarmin(sleep_at="08:30")
        self.prepare(bridge, garmin, "07:20")
        first = self.task(self.prepare(bridge, garmin, "08:40")[1])
        second = self.task(self.prepare(bridge, garmin, "08:40")[1])  # both read Bridge before either publishes
        self.assertEqual(self.submit(first, ANSWER, now="2026-01-10T08:40", garmin=garmin, bridge=bridge)[0], 0)
        code, out = self.submit(second, ANSWER, now="2026-01-10T08:40", garmin=garmin, bridge=bridge)
        self.assertEqual((code, out["status"]), (NOTHING, "superseded"))
        self.assertEqual(out["run_result"]["actions_taken"][0], {
            "step": "morning", "result": "superseded", "reason": out["error"]["message"]})
        self.assertEqual(len([s for s, _ in bridge.put_calls if s == "morning"]), 1)
        self.assertEqual(len(bridge.superseded), 1)

    def test_a_retried_write_answered_superseded_reports_published_when_the_live_card_is_ours(self):
        bridge, garmin = WaitBridge(), WaitGarmin(sleep_at="00:00")
        task = self.task(self.prepare(bridge, garmin, "07:20")[1])
        stored = WaitBridge.put_card

        def lost_answer(slot, card):
            stored(bridge, slot, card)  # the first attempt landed; its answer was lost
            bridge.last_attempts = 2
            return {"disposition": "superseded", "duplicate": False}

        with patch.object(bridge, "put_card", side_effect=lost_answer):
            code, out = self.submit(task, ANSWER, now="2026-01-10T07:20", garmin=garmin, bridge=bridge)
        action = out["actions_taken"][0]
        self.assertEqual((code, action["result"], action["ver"]), (0, "published", bridge.cards["morning"]["ver"]))
        # A superseded answer to a single attempt is someone else's newer card.
        other = WaitBridge()
        task = self.task(self.prepare(other, WaitGarmin(sleep_at="00:00"), "07:20")[1])
        with patch.object(other, "put_card", return_value={"disposition": "superseded", "duplicate": False}):
            code, out = self.submit(task, ANSWER, now="2026-01-10T07:20", garmin=garmin, bridge=other)
        self.assertEqual((code, out["status"]), (NOTHING, "superseded"))

    def test_a_skip_answer_closes_the_day_without_a_card(self):
        bridge, garmin = WaitBridge(), WaitGarmin(sleep_at="00:00")
        task = self.task(self.prepare(bridge, garmin, "07:20")[1])
        code, out = self.submit(task, {"decision": "skip"}, now="2026-01-10T07:20", garmin=garmin, bridge=bridge)
        self.assertEqual((code, out["actions_taken"][0]["result"]), (0, "skipped"))
        self.assertEqual(bridge.clear_calls, [])
        self.assertEqual(bridge.morning_checkins()[-1]["result"], "quiet")
        self.assertEqual([s for s, _ in bridge.put_calls if s == "morning"], [])
        code, out = self.prepare(bridge, garmin, "09:00")
        self.assertEqual((code, out["status"]), (NOTHING, "already_done"))
        # A hold is no longer an answer.
        code, out = self.submit(self.task(self.prepare(WaitBridge(), garmin, "07:20")[1]), {"decision": "hold"},
                                now="2026-01-10T07:20", bridge=WaitBridge())
        self.assertEqual(code, CONFIG)
        # A decision takes no card fields.
        bridge, garmin = WaitBridge(), WaitGarmin(sleep_at="00:00")
        task = self.task(self.prepare(bridge, garmin, "07:20")[1])
        code, out = self.submit(task, {"decision": "skip", "detail": "x"}, now="2026-01-10T07:20", bridge=bridge)
        self.assertEqual((code, out["field"]), (CONFIG, "detail"))
        code, out = self.submit(task, {"decision": "record_only"}, now="2026-01-10T07:20", bridge=bridge)
        self.assertEqual((code, out["field"]), (CONFIG, "decision"))

    def test_a_morning_task_from_yesterday_is_expired(self):
        bridge, garmin = WaitBridge(), WaitGarmin(sleep_at="00:00")
        task = self.task(self.prepare(bridge, garmin, "07:20")[1])
        bridge.pinned = ts("07:20", DAY + dt.timedelta(days=1))
        code, out = self.submit(task, ANSWER, now="2026-01-11T07:20", garmin=garmin, bridge=bridge)
        self.assertEqual((code, out["status"], bridge.put_calls), (NOTHING, "expired", []))
        self.assertEqual(out["task_id"] if "task_id" in out else out["run_result"]["task_id"], task["task_id"])

    def test_checkin_wire_format(self):
        sent = []

        def transport(req, timeout):
            sent.append(json.loads(req.data))
            return io.BytesIO(b"{}")

        client = bridge_client.BridgeClient("https://bridge.example.net", "synthetic-token", opener=transport,
                                            sleep=lambda s: None)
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
        fields = commands.wake_status_fields(status)
        self.assertEqual(fields["morning_wake_delivery"], status["morning_wake_delivery"])
        self.assertEqual(fields["webhook_deferred_at"], 1796083800)
        self.assertNotIn("morning_wake_delivery", commands.wake_status_fields({"webhook_configured": True}))
        for bad in ({"morning_wake_delivery": {"at": 1, "result": "sent"}}, {"webhook_deferred_at": "soon"}):
            with self.assertRaises(errors.BriefError):
                commands.wake_status_fields({"webhook_configured": True, **bad})

    def test_morning_webhook_job_is_a_valid_host_row(self):
        row = {"id": "morning-wake", "service": "morning", "channel": "watch", "trigger": "webhook", "enabled": True}
        self.assertEqual(services.host_job(row)["trigger"], "webhook")
        with self.assertRaises(ValueError):
            services.host_job(dict(row, service="bedtime"))


class SeriesGarmin(WaitGarmin):
    """WaitGarmin whose heart rate series for today has readings at the given local times."""

    def __init__(self, *readings, **kwargs):
        super().__init__(**kwargs)
        self.readings = readings

    def heart_rate(self, day):
        return dict(super().heart_rate(day), heartRateValues=[[ts(clock) * 1000, bpm] for clock, bpm in self.readings])


class BrokenHeartGarmin(WaitGarmin):
    def heart_rate(self, day):
        raise errors.BriefError(errors.RATE_LIMIT, "Garmin asked to slow down")


# Off the wrist all night, on at 06:40.
UNWORN_NIGHT = (("00:30", None), ("03:00", None), ("06:40", 62), ("07:00", 70))
ADVICE_ONLY = {"detail": "Hard session yesterday. Easy 30min.", "headline": "KEEP IT EASY"}


class NoOvernightDataTest(MorningWaitTest.__bases__[0]):
    """A usual wearer whose night stays empty in Garmin gets today's card after 90 minutes, labelled."""

    at = MorningWaitTest.at
    prepare = MorningWaitTest.prepare

    def card_for(self, bridge, garmin, answer=ADVICE_ONLY, clock=None, extra=()):
        if clock is None:
            self.wait_then(bridge, garmin)
            clock = "08:50"
        code, out = self.prepare(bridge, garmin, clock, *extra)
        self.assertEqual((code, out["status"]), (0, "needs_agent"), out)
        task = self.task(out, "morning_card")
        self.assertIs(task["evidence"]["no_overnight_data"], True)
        return task, self.submit(task, answer, now=self.at(bridge, garmin, clock), garmin=garmin, bridge=bridge)

    def test_the_watch_saying_it_was_not_worn_does_not_end_the_wait(self):
        """The night may be on another Garmin device, such as a band, that has not synced yet."""
        for garmin in (WaitGarmin(), SeriesGarmin(*UNWORN_NIGHT)):
            self.tearDown_state()
            bridge = WaitBridge()
            bridge.watch_says(False)
            self.wait_then(bridge, garmin)

    def test_the_other_device_syncing_within_90_minutes_gives_the_normal_card(self):
        bridge, garmin = WaitBridge(), SeriesGarmin(*UNWORN_NIGHT, sleep_at="08:10")
        bridge.watch_says(False)
        self.wait_then(bridge, garmin)
        _, out = self.prepare(bridge, garmin, "08:15")
        self.assertNotIn("no_overnight_data", self.task(out, "morning_card")["evidence"])

    def test_card_is_labelled_and_claims_no_reading(self):
        bridge, garmin = WaitBridge(), SeriesGarmin(*UNWORN_NIGHT)
        task, (code, out) = self.card_for(bridge, garmin)
        self.assertEqual((task["evidence"]["body_battery"]["now"], task["evidence"]["resting_hr"]["today"]),
                         (None, None))
        self.assertNotIn("sub or suggest", task["input"]["decisions"]["publish"]["required"])
        self.assertEqual(code, 0, out)
        card = self.sent("morning", bridge)
        self.assertEqual((card["sub"], card["detail"]),
                         ("No sleep data yet", "No sleep data yet. Hard session yesterday. Easy 30min."))
        self.assertNotIn("recovery_data", card)
        support.assert_card_valid(self, "morning", card)

    def test_chinese_card_is_labelled_in_chinese(self):
        bridge, garmin = WaitBridge(), SeriesGarmin(*UNWORN_NIGHT)
        answer = {"detail": "昨天練得重，今天輕鬆跑 30分鐘。", "headline": "輕鬆跑日"}
        _, (code, out) = self.card_for(bridge, garmin, answer, extra=("--lang", "zht"))
        self.assertEqual(code, 0, out)
        card = self.sent("morning", bridge)
        self.assertEqual((card["sub"], card["detail"]), ("尚未收到睡眠", "尚未收到睡眠。昨天練得重，今天輕鬆跑 30分鐘。"))

    def test_detail_must_leave_room_for_the_label(self):
        bridge, garmin = WaitBridge(), SeriesGarmin(*UNWORN_NIGHT)
        _, (code, out) = self.card_for(bridge, garmin, {"detail": "a" * 62, "headline": "KEEP IT EASY"})
        self.assertEqual((code, out["field"], bridge.put_calls), (CONFIG, "detail", []))

    def test_bedtime_follows_without_waiting_for_the_cutoff(self):
        bridge, garmin = WaitBridge(), SeriesGarmin(*UNWORN_NIGHT)
        self.wait_then(bridge, garmin)
        code, out = self.call("run", "morning", *support.JOB, "--channel", "watch", "--trigger", "webhook", "--tz", TZ,
                              "--services", "morning", "bedtime", "--now", self.at(bridge, garmin, "08:50"),
                              garmin=garmin, bridge=bridge)
        task = self.task(out, "morning_card")
        code, out = self.submit(task, ADVICE_ONLY, now=self.at(bridge, garmin, "08:50"), garmin=garmin, bridge=bridge)
        self.assertEqual([(a["step"], a["result"]) for a in out["actions_taken"]],
                         [("morning", "published"), ("bedtime", "published")])

    def test_watch_says_it_was_worn_so_the_card_waits_whatever_garmin_shows(self):
        bridge, garmin = WaitBridge(), SeriesGarmin(*UNWORN_NIGHT)
        bridge.watch_says(True)
        code, out = self.prepare(bridge, garmin, "07:20")
        self.assertEqual((code, out["status"], bridge.put_calls), (LATER, "awaiting_sleep", []))

    def test_an_answer_for_another_day_is_ignored(self):
        bridge, garmin = WaitBridge(), WaitGarmin()
        bridge.watch_says(False, for_date="2026-01-09")
        code, out = self.prepare(bridge, garmin, "07:20")
        self.assertEqual((code, out["status"]), (LATER, "awaiting_sleep"))

    def test_sleep_that_arrived_wins_over_the_watch(self):
        bridge, garmin = WaitBridge(), WaitGarmin(sleep_at="00:00")
        bridge.watch_says(False)
        code, out = self.prepare(bridge, garmin, "07:20")
        self.assertNotIn("no_overnight_data", self.task(out, "morning_card")["evidence"])

    def wait_then(self, bridge, garmin, clock="07:20"):
        """The first run that finds Garmin's empty night: no card yet, and the recheck that settles it."""
        code, out = self.prepare(bridge, garmin, clock)
        self.assertEqual((code, out["status"], bridge.put_calls), (LATER, "awaiting_sleep", []), out)
        return out

    def test_silent_watch_and_an_empty_night_in_garmin_is_labelled_after_90_minutes(self):
        bridge, garmin = WaitBridge(), SeriesGarmin(*UNWORN_NIGHT)
        self.wait_then(bridge, garmin)
        (checkin,) = bridge.morning_checkins()
        self.assertIn(ts("08:50"), checkin["recheck_at"])
        self.assertLessEqual(len(checkin["recheck_at"]), WAIT_LIMITS["max_rechecks"])
        self.wait_then(bridge, garmin, "08:20")  # a wake in between does not start the 90 minutes again
        self.assertIn(ts("08:50"), bridge.morning_checkins()[-1]["recheck_at"])
        _, (code, out) = self.card_for(bridge, garmin, clock="08:50")
        self.assertEqual(code, 0, out)

    def test_a_partial_sync_waits_and_the_sleep_gives_the_normal_card(self):
        """Garmin had the morning's heart rate before the night's: the sleep came 23 and 54 minutes later."""
        for arrives in ("07:43", "08:14"):
            with self.subTest(arrives):
                self.tearDown_state()
                bridge, garmin = WaitBridge(), SeriesGarmin(*UNWORN_NIGHT, sleep_at=arrives)
                self.wait_then(bridge, garmin)
                code, out = self.prepare(bridge, garmin, "08:20")
                self.assertEqual((code, out["status"]), (0, "needs_agent"), out)
                self.assertNotIn("no_overnight_data", self.task(out, "morning_card")["evidence"])

    def test_night_readings_that_arrive_later_keep_the_card_waiting(self):
        bridge = WaitBridge()
        self.wait_then(bridge, SeriesGarmin(*UNWORN_NIGHT))
        self.wait_then(bridge, SeriesGarmin(("03:00", 48), ("06:40", 62)), "09:30")

    def test_a_cron_host_settles_at_its_next_fixed_check(self):
        bridge, garmin = WaitBridge(), SeriesGarmin(*UNWORN_NIGHT)
        self.wait_then(bridge, garmin, "07:15")
        _, (code, out) = self.card_for(bridge, garmin, clock="08:30")
        self.assertEqual(code, 0, out)

    def test_a_fresh_machine_for_each_run_keeps_the_same_90_minutes(self):
        bridge, garmin = WaitBridge(), SeriesGarmin(*UNWORN_NIGHT)
        self.wait_then(bridge, garmin, "07:15")
        self.tearDown_state()
        self.wait_then(bridge, garmin, "08:00")
        self.assertEqual(len(bridge.morning_checkins()), 1)
        self.tearDown_state()
        _, (code, out) = self.card_for(bridge, garmin, clock="08:45")
        self.assertEqual(code, 0, out)

    def test_one_failed_heart_rate_read_does_not_start_the_90_minutes_again(self):
        bridge, garmin = WaitBridge(), SeriesGarmin(*UNWORN_NIGHT)
        self.wait_then(bridge, garmin, "07:15")
        self.tearDown_state()
        with patch.object(garmin, "heart_rate", side_effect=errors.BriefError(errors.TRANSIENT, "fixture")):
            self.wait_then(bridge, garmin, "08:00")
        self.tearDown_state()
        _, (code, out) = self.card_for(bridge, garmin, clock="08:45")
        self.assertEqual(code, 0, out)

    def test_a_wait_that_could_not_settle_before_the_window_closes_is_not_started(self):
        for clock, waits in (("15:55", True), ("15:56", False), ("16:24", False)):
            with self.subTest(clock):
                self.tearDown_state()
                code, out = self.prepare(WaitBridge(), SeriesGarmin(*UNWORN_NIGHT), clock)
                self.assertEqual(out["status"], "awaiting_sleep" if waits else "needs_agent", out)

    def test_an_empty_night_found_too_late_for_the_wait_gets_its_card_at_once(self):
        _, (code, out) = self.card_for(WaitBridge(), SeriesGarmin(*UNWORN_NIGHT), clock="16:40")
        self.assertEqual(code, 0, out)

    def test_the_first_card_of_a_new_pairing_does_not_wait(self):
        import orchestrator as orch
        bridge, garmin = WaitBridge(), SeriesGarmin(*UNWORN_NIGHT)
        now = self.at(bridge, garmin, "07:20")
        ctx = orch.Context(orch.Options(tz=TZ, services=("morning",)), now, garmin_factory=garmin, bridge_factory=bridge)
        (step,) = orch.first_cards(ctx)
        self.assertIs(step.tasks[0]["evidence"]["no_overnight_data"], True)

    def test_yesterdays_empty_night_does_not_settle_today(self):
        import state
        state.write_private_json(state.state_dir() / "empty-night.json",
                                 {"for_date": "2026-01-09", "first_seen_at": ts("07:00") - 86400})
        self.wait_then(WaitBridge(), SeriesGarmin(*UNWORN_NIGHT))

    def test_the_run_names_what_settled_the_night(self):
        bridge, garmin = WaitBridge(), SeriesGarmin(*UNWORN_NIGHT)
        self.wait_then(bridge, garmin)
        _, out = self.prepare(bridge, garmin, "08:50")
        self.assertEqual(out["actions_taken"][0]["night_off_wrist"], "garmin")

    def tearDown_state(self):
        (self.root / "empty-night.json").unlink(missing_ok=True)

    def test_silent_watch_and_garmin_that_does_not_prove_it_keeps_waiting(self):
        cases = {
            "worn: readings during the night": (("03:00", 48), ("06:40", 62)),
            "not synced since last evening": (("00:10", None), ("00:40", None)),
            "synced only up to before five": (("04:50", None),),
            "synced only up to just after midnight": (("00:30", 60),),
            "no series at all": (),
        }
        for name, readings in cases.items():
            with self.subTest(name):
                bridge = WaitBridge()
                code, out = self.prepare(bridge, SeriesGarmin(*readings), "07:20")
                self.assertEqual((code, out["status"], bridge.put_calls), (LATER, "awaiting_sleep", []))

    def test_after_the_cutoff_there_is_still_no_card(self):
        bridge, garmin = WaitBridge(), WaitGarmin()
        bridge.watch_says(False)
        code, out = self.prepare(bridge, garmin, "17:55")
        self.assertEqual((code, out["status"]), (NOTHING, "sleep_missing"))

    def test_chat_summary_waits_the_same_90_minutes(self):
        garmin = SeriesGarmin(*UNWORN_NIGHT)
        chat = lambda clock: self.call("morning", "--channel", "chat", "--tz", TZ, "--now",
                                       self.at(None, garmin, clock), garmin=garmin)
        code, out = chat("07:20")
        self.assertEqual((code, out["status"]), (LATER, "awaiting_sleep"))
        code, out = chat("08:50")
        self.assertEqual(code, 0, out)
        evidence = self.task(out, "morning_chat")["evidence"]
        self.assertIs(evidence["no_overnight_data"], True)
        self.assertNotIn("overnight_upload_pending", evidence)  # nothing to sync

    def test_preview_asks_for_no_sync_either(self):
        garmin = SeriesGarmin(*UNWORN_NIGHT)
        code, preview = self.call("morning", "--preview", "--tz", TZ, "--now", self.at(None, garmin, "07:20"),
                                  garmin=garmin)
        self.assertEqual((code, preview["no_overnight_data"]), (0, True))
        self.assertNotIn("overnight_upload_pending", preview)

    def test_first_card_from_a_chat_refresh_is_labelled_too(self):
        bridge, garmin = WaitBridge(), SeriesGarmin(*UNWORN_NIGHT)
        code, out = self.call("morning", "--refresh", "--tz", TZ, "--now", self.at(bridge, garmin, "07:20"),
                              garmin=garmin, bridge=bridge)
        self.assertIs(self.task(out, "morning_card")["evidence"]["no_overnight_data"], True)

    def test_a_score_alone_is_not_a_face_line_without_last_night(self):
        bridge, garmin = WaitBridge(), SeriesGarmin(*UNWORN_NIGHT)
        _, (code, out) = self.card_for(bridge, garmin, {"detail": "Easy 30min.", "recovery_score": 72})
        self.assertEqual((code, out["field"], bridge.put_calls), (CONFIG, "headline", []))

    def test_a_failed_heart_rate_read_still_reports_the_wait(self):
        bridge = WaitBridge()
        code, out = self.prepare(bridge, BrokenHeartGarmin(), "07:20")
        self.assertEqual((code, out["status"]), (LATER, "awaiting_sleep"))
        self.assertEqual(len(bridge.morning_checkins()), 1)


if __name__ == "__main__":
    unittest.main()
