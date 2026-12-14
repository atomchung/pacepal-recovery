"""Tonight's bedtime card: the wake time sources, the need check, the habit cap, and when it is sized again.

All data is synthetic. Saturday 2026-01-10 is the evening being sized, so the wake date is Sunday.
"""
import datetime as dt
import io
import json
import unittest
import urllib.error
from unittest import mock

import support
import cards
import cli
import errors
import evidence
import garmin_client
import services
import state
from support import DAY, TZ, FakeBridge, FakeGarmin, night, workout

SETTINGS_0700 = {"userSleep": {"sleepTime": 82800, "defaultSleepTime": False, "wakeTime": 25200,
                               "defaultWakeTime": False}}


def nights_to(day, *, wake="07:00", count=14, wakes=None, need=450, next_need=460, sleep_hours=7):
    """`count` recorded nights ending on `day` (a date), each waking at `wake` unless `wakes` (date -> HH:MM)
    says otherwise; the need of every night is `need`, and the last night's need for tonight `next_need`."""
    out = []
    for back in range(count):
        date = day - dt.timedelta(days=back)
        end = dt.datetime.combine(date, dt.time.fromisoformat((wakes or {}).get(date.isoformat(), wake)))
        item = night(date.isoformat(), 420, need=need, next_need=next_need,
                     start=(end - dt.timedelta(hours=sleep_hours)).isoformat(), end=end.isoformat())
        item["nextSleepNeed"]["baseline"] = next_need
        out.append(item)
    return sorted(out, key=lambda n: n["calendarDate"])


class SettingsGarmin(FakeGarmin):
    """FakeGarmin that also answers the user-settings read: a payload, or an error to raise."""

    def __init__(self, settings=None, *, error=None, **kwargs):
        super().__init__(**kwargs)
        self.settings, self.error, self.settings_calls = settings, error, 0

    def user_settings(self):
        self.settings_calls += 1
        self.requests += 1
        if self.error is not None:
            raise self.error
        return self.settings


def http_error(code):
    return urllib.error.HTTPError("https://example.invalid/x", code, "x", {}, io.BytesIO(b"{}"))


class Case(support.CliCase):
    def facts(self, garmin, *, wake_arg=None, now=f"{DAY}T09:00", watch=True, override=None, lead=60, buffer=30):
        tz = evidence.timezone(TZ)
        return evidence.bedtime(garmin, tz, evidence.parse_now(now, tz), wake_arg, buffer, lead, watch=watch,
                                wake_override=override)

    def save_setup(self, wake_source, wake="08:30"):
        """The setup a user's host holds: the wake time and where it came from."""
        config = {"schema_version": services.SCHEMA_VERSION, "channel": "watch", "timezone": TZ,
                  "services": ["morning", "bedtime"], "trigger_tier": "none",
                  "schedule": {"wake": wake, "wake_source": wake_source, "buffer_min": 30, "lead_min": 60,
                               "evening_at": "20:00"}}
        services.save_setup(config)

    def evening(self, now, *extra, bridge=None, garmin=None, services_=("bedtime",)):
        return self.call("run", "evening", *support.JOB, "--channel", "watch", "--trigger", "webhook", "--tz", TZ,
                         "--services", *services_, "--now", now, *extra, bridge=bridge, garmin=garmin)

    def card(self, in_bed, *, lead=60, ver=3, day=DAY):
        """A bedtime card on Wrist Bridge that ends at in_bed (local ISO time)."""
        end = support.epoch(in_bed)
        return {"for_date": day, "ver": ver, "state": "bedtime", "tone": "calm", "headline": "IN BED BY",
                "sub": "Need 8h tonight", "detail": "Lights out.", "show_at": end - lead * 60, "expires_at": end}


DAY_DATE = dt.date.fromisoformat(DAY)


class WakeSourceTest(Case):
    def test_garmin_sleep_schedule_beats_the_median_frozen_at_setup(self):
        # Issue 122: setup stored Garmin's 14-day median (08:30) and every scheduled run passed it as --wake.
        self.garmin = SettingsGarmin(SETTINGS_0700, nights=nights_to(DAY_DATE, wake="08:30", sleep_hours=8))
        self.save_setup("garmin_median_14d")
        out = self.facts(self.garmin, wake_arg="08:30")
        self.assertEqual((out["wake"], out["wake_source"]), ("07:00", "garmin_sleep_schedule"))
        # The scheduled morning job sizes the card the same way.
        self.bridge = FakeBridge(cards={"morning": {"for_date": DAY, "ver": 2, "state": "easy", "tone": "good",
                                                     "headline": "X", "sub": "Y", "detail": "Z",
                                                     "expires_at": support.epoch(f"{DAY}T23:59")}})
        code, result = self.call("run", "morning", *support.JOB, "--channel", "watch", "--trigger", "webhook",
                                 "--tz", TZ, "--services", "morning", "bedtime", "--wake", "08:30",
                                 "--now", f"{DAY}T09:00", bridge=self.bridge, garmin=self.garmin)
        self.assertEqual(code, 0, result)
        self.assertIn("for 07:00 wake", self.sent("bedtime")["detail"])

    def test_the_wake_time_the_user_gave_at_setup_beats_garmin_settings(self):
        garmin = SettingsGarmin(SETTINGS_0700, nights=nights_to(DAY_DATE))
        self.save_setup("explicit")
        out = self.facts(garmin, wake_arg="08:30")
        self.assertEqual((out["wake"], out["wake_source"]), ("08:30", "user"))
        self.assertEqual(garmin.settings_calls, 0)

    def test_without_a_saved_setup_the_wake_argument_is_the_users(self):
        garmin = SettingsGarmin(SETTINGS_0700, nights=nights_to(DAY_DATE))
        out = self.facts(garmin, wake_arg="08:30")
        self.assertEqual((out["wake"], out["wake_source"]), ("08:30", "user"))

    def test_a_default_wake_in_the_saved_setup_does_not_size_the_night(self):
        self.save_setup("default", wake="07:30")
        garmin = SettingsGarmin({"userSleep": {"wakeTime": 25200, "defaultWakeTime": True}},
                                nights=nights_to(DAY_DATE, wake="06:45"))
        out = self.facts(garmin, wake_arg="07:30")
        self.assertEqual((out["wake"], out["wake_source"]), ("06:45", "usual_wake"))

    def test_a_one_off_wake_for_tonight_beats_the_saved_one_and_is_ignored_the_next_night(self):
        self.save_setup("explicit")
        garmin = SettingsGarmin(SETTINGS_0700, nights=nights_to(DAY_DATE + dt.timedelta(days=1)))
        out = self.ok("bedtime", "--channel", "watch", "--tz", TZ, "--wake", "06:00", "--now", f"{DAY}T20:00",
                      garmin=garmin)
        self.assertEqual(out["actions_taken"][0]["result"], "published")
        self.assertIn("for 06:00 wake", self.sent("bedtime")["detail"])
        tonight = self.facts(garmin, wake_arg="08:30", now=f"{DAY}T21:00")
        self.assertEqual((tonight["wake"], tonight["wake_source"]), ("06:00", "tonight_override"))
        # The scheduled runs of the same night carry the saved --wake and still get tonight's time.
        again = self.evening(f"{DAY}T21:00", "--wake", "08:30", bridge=self.bridge, garmin=garmin)[1]
        self.assertEqual(again["actions_taken"][0]["result"], "already_published")
        self.assertEqual(len(self.bridge.put_calls), 1)
        next_night = self.facts(garmin, wake_arg="08:30", now="2026-01-11T21:00")
        self.assertEqual((next_night["wake"], next_night["wake_source"]), ("08:30", "user"))

    def test_a_preview_with_a_wake_time_keeps_nothing(self):
        self.save_setup("garmin_median_14d")
        garmin = SettingsGarmin(SETTINGS_0700, nights=nights_to(DAY_DATE))
        out = self.ok("bedtime", "--preview", "--tz", TZ, "--wake", "06:00", "--now", f"{DAY}T20:00", garmin=garmin)
        self.assertEqual((out["wake"], out["wake_source"]), ("06:00", "tonight_override"))
        self.assertFalse((self.root / evidence.WAKE_OVERRIDE_FILE).exists())

    def test_a_weekday_entry_of_a_per_weekday_list_wins_when_it_is_unambiguous(self):
        windows = {"userSleep": {"wakeTime": 25200, "defaultWakeTime": False},
                   "userSleepWindows": [{"sleepWindowFrequency": "SUNDAY", "endSleepTimeSecondsFromMidnight": 30600},
                                        {"sleepWindowFrequency": "MONDAY", "endSleepTimeSecondsFromMidnight": 21600}]}
        garmin = SettingsGarmin(windows, nights=nights_to(DAY_DATE))
        out = self.facts(garmin)
        self.assertEqual((out["wake"], out["wake_source"]), ("08:30", "garmin_sleep_schedule"))  # Sunday
        # Two entries for the same day are ambiguous: the list is ignored.
        twice = dict(windows, userSleepWindows=windows["userSleepWindows"][:1] * 2)
        out = self.facts(SettingsGarmin(twice, nights=nights_to(DAY_DATE)))
        self.assertEqual((out["wake"], out["wake_source"]), ("07:00", "garmin_sleep_schedule"))

    def test_a_failed_settings_read_falls_to_the_usual_wake_and_never_stops_the_run(self):
        failures = {"403": errors.BriefError(errors.AUTH, "refused", http_status=403, report="garmin_key_rejected"),
                    "404": errors.BriefError(errors.TRANSIENT, "Garmin returned HTTP 404", http_status=404),
                    "500": errors.BriefError(errors.TRANSIENT, "Garmin returned HTTP 502"),
                    "not json": ValueError("not json"), "key refused": garmin_client.key_refused(401)}
        for name, error in failures.items():
            with self.subTest(error=name):
                garmin = SettingsGarmin(error=error, nights=nights_to(DAY_DATE, wake="06:45"))
                out = self.facts(garmin, wake_arg=None)
                self.assertEqual((out["wake"], out["wake_source"]), ("06:45", "usual_wake"))
                self.assertEqual(garmin.settings_calls, 1)
        for name, payload in {"text": "oops", "list": [1], "no fields": {}, "string time": {"userSleep": {"wakeTime": "7"}},
                              "out of range": {"userSleep": {"wakeTime": 90000}},
                              "bool": {"userSleep": {"wakeTime": True}}}.items():
            with self.subTest(payload=name):
                out = self.facts(SettingsGarmin(payload, nights=nights_to(DAY_DATE, wake="06:45")))
                self.assertEqual((out["wake"], out["wake_source"]), ("06:45", "usual_wake"))

    def test_a_refused_settings_read_is_not_reported_as_a_refused_key(self):
        # The saved wake time came from Garmin's median, so every scheduled run reads the settings.
        self.save_setup("garmin_median_14d", wake="07:00")
        self.garmin = SettingsGarmin(error=errors.BriefError(errors.AUTH, "refused", http_status=403,
                                                              report="garmin_key_rejected"),
                                     nights=nights_to(DAY_DATE, wake="06:45"))
        with mock.patch.object(cli, "report_failure") as report:
            code, out = self.evening(f"{DAY}T20:00", "--wake", "07:00", garmin=self.garmin)
        self.assertEqual(code, 0, out)
        self.assertEqual(self.garmin.settings_calls, 1)
        self.assertEqual(out["actions_taken"][0]["result"], "published")
        self.assertIn("for 06:45 wake", self.sent("bedtime")["detail"])
        self.assertEqual([a for a in out["actions_taken"] if a["result"] == "error"], [])
        self.assertNotIn("garmin_key_rejected", json.dumps(out))
        report.assert_not_called()

    def test_the_real_client_answers_none_for_any_http_failure_and_counts_one_request(self):
        payload_token = support_jwt()
        for status in (401, 403, 404, 500):
            with self.subTest(status=status):
                def opener(req, timeout=None, _status=status):
                    raise http_error(_status)
                client = garmin_client.Garmin(None, access_token=payload_token, opener=opener, sleep=lambda s: None)
                self.assertIsNone(evidence.garmin_wake_schedule(client, DAY_DATE))
                self.assertEqual(client.requests, 1)

    def test_the_real_client_reads_the_wake_time_from_the_user_settings(self):
        class Reply(io.BytesIO):
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        seen = []

        def opener(req, timeout=None):
            seen.append(req.full_url)
            return Reply(json.dumps(SETTINGS_0700).encode())

        client = garmin_client.Garmin(None, access_token=support_jwt(), opener=opener)
        self.assertEqual(evidence.garmin_wake_schedule(client, DAY_DATE), dt.time(7, 0))
        self.assertEqual(seen, [garmin_client.ORIGIN + "/userprofile-service/userprofile/user-settings"])

    def test_the_fixture_reads_user_settings_from_its_data(self):
        fixture = garmin_client.FixtureGarmin({"user_settings": SETTINGS_0700})
        self.assertEqual(evidence.garmin_wake_schedule(fixture, DAY_DATE), dt.time(7, 0))
        self.assertIsNone(evidence.garmin_wake_schedule(garmin_client.FixtureGarmin({}), DAY_DATE))


def support_jwt(hours=24):
    import base64
    import time
    body = base64.urlsafe_b64encode(json.dumps({"exp": time.time() + hours * 3600}).encode()).decode().rstrip("=")
    return f"h.{body}.s"


class UsualWakeTest(Case):
    def wakes_for(self, weekday="06:30", weekend="09:00", count=14, end=DAY_DATE):
        out = {}
        for back in range(count):
            date = end - dt.timedelta(days=back)
            out[date.isoformat()] = weekend if date.weekday() >= 5 else weekday
        return out

    def test_the_usual_wake_is_the_median_of_the_same_kind_of_day(self):
        wakes = self.wakes_for()
        garmin = FakeGarmin(nights=nights_to(DAY_DATE, wakes=wakes))
        sunday = self.facts(garmin)  # the wake date 2026-01-11 is a Sunday
        self.assertEqual((sunday["wake"], sunday["wake_source"]), ("09:00", "usual_wake"))
        sunday_night = DAY_DATE + dt.timedelta(days=1)  # the wake date 2026-01-12 is a Monday
        garmin = FakeGarmin(nights=nights_to(sunday_night, wakes=self.wakes_for(end=sunday_night)))
        monday = self.facts(garmin, now="2026-01-11T09:00")
        self.assertEqual((monday["wake"], monday["wake_source"]), ("06:30", "usual_wake"))

    def test_fewer_than_three_nights_of_that_kind_use_all_nights(self):
        wakes = self.wakes_for(count=6)  # Mon 5th .. Sat 10th: one weekend night
        nights = nights_to(DAY_DATE, count=6, wakes=wakes)
        tz = evidence.timezone(TZ)
        sunday = DAY_DATE + dt.timedelta(days=1)
        every = evidence.usual_wake_minutes(nights, sunday)
        self.assertEqual(evidence.usual_wake_minutes(nights, sunday, same_kind_as=sunday), every)
        self.assertEqual(evidence.format_minutes_hhmm(every), "06:30")
        out = self.facts(FakeGarmin(nights=nights))
        self.assertEqual((out["wake"], out["wake_source"]), ("06:30", "usual_wake"))
        # Exactly three nights of the kind are enough to use them alone.
        three = nights_to(DAY_DATE, count=14, wakes=self.wakes_for())
        weekend_only = [n for n in three if dt.date.fromisoformat(n["calendarDate"]).weekday() >= 5][:3]
        weekday = [n for n in three if dt.date.fromisoformat(n["calendarDate"]).weekday() < 5][:6]
        picked = evidence.usual_wake_minutes(weekend_only + weekday, sunday + dt.timedelta(days=0),
                                             same_kind_as=sunday)
        self.assertEqual(evidence.format_minutes_hhmm(picked), "09:00")
        self.assertIsNotNone(tz)


class NeedTest(Case):
    def need_for(self, next_need, *, need=480, count=14):
        garmin = FakeGarmin(nights=nights_to(DAY_DATE, need=need, next_need=next_need, count=count))
        return self.facts(garmin, wake_arg="07:00")

    def test_a_need_far_below_the_recent_median_uses_the_median(self):
        out = self.need_for(420)  # 60 below the 480 median
        self.assertEqual((out["need_minutes"], out["need_source"], out["garmin_need_minutes"],
                          out["median_need_minutes"]), (480, "median_14d", 420, 480))

    def test_a_need_within_45_minutes_of_the_median_or_above_it_uses_garmins(self):
        for value, expected in ((435, 435), (440, 440), (520, 520)):
            with self.subTest(need=value):
                out = self.need_for(value)
                self.assertEqual((out["need_minutes"], out["need_source"], out["median_need_minutes"]),
                                 (expected, "garmin", 480))

    def test_the_median_needs_five_nights(self):
        out = self.need_for(300, count=4)
        self.assertEqual((out["need_minutes"], out["need_source"], out["median_need_minutes"]), (300, "garmin", None))


class CapTest(Case):
    def capped(self, lang):
        # Need 510 + 30 min to fall asleep before a 07:00 wake is 22:00, 120 min before the 00:00 habit.
        garmin = FakeGarmin(nights=nights_to(DAY_DATE, need=510, next_need=510, sleep_hours=7))
        bridge = FakeBridge()
        out = self.ok("bedtime", "--channel", "watch", "--tz", TZ, "--wake", "07:00", "--lang", lang,
                      "--now", f"{DAY}T09:00", garmin=garmin, bridge=bridge)
        return out, self.sent("bedtime", bridge)

    def test_the_in_bed_time_stops_60_minutes_before_the_habit(self):
        garmin = FakeGarmin(nights=nights_to(DAY_DATE, need=510, next_need=510, sleep_hours=7))
        facts = self.facts(garmin, wake_arg="07:00")
        self.assertEqual((facts["in_bed_by"], facts["uncapped_in_bed_by"], facts["shortfall_minutes"],
                          facts["usual_sleep_start"], facts["earlier_than_habit_minutes"]),
                         ("23:00", "22:00", 60, "00:00", 60))
        self.assertEqual(facts["remind_at"], "22:00")
        # Exactly 60 minutes earlier is not capped.
        garmin = FakeGarmin(nights=nights_to(DAY_DATE, need=450, next_need=450, sleep_hours=7))
        facts = self.facts(garmin, wake_arg="07:00")
        self.assertEqual((facts["in_bed_by"], facts["uncapped_in_bed_by"], facts["shortfall_minutes"]),
                         ("23:00", None, 0))

    def test_the_card_follows_the_capped_time_and_names_what_is_made_up_tomorrow(self):
        expected = {"en": "Make up the last 60min tomorrow night.", "zht": "今晚補不完的 60分，明晚再補。",
                    "zhs": "今晚补不完的 60分，明晚再补。"}
        for lang, clause in expected.items():
            with self.subTest(lang=lang):
                out, card = self.capped(lang)
                self.assertEqual(out["actions_taken"][0]["in_bed_by"], "23:00")
                self.assertIn(clause, card["detail"])
                self.assertIn("23:00", card["detail"])
                self.assertEqual((card["expires_at"], card["show_at"]),
                                 (support.epoch(f"{DAY}T23:00"), support.epoch(f"{DAY}T22:00")))
                support.assert_card_valid(self, "bedtime", card, now_ts=support.epoch(f"{DAY}T09:00"))


class InBedPastTest(Case):
    def test_an_in_bed_time_that_has_passed_gives_a_go_to_bed_now_card(self):
        # Wake 07:00 and need 460 + 30 is 22:50; the habit is 23:00, so nothing is capped.
        garmin = FakeGarmin(nights=nights_to(DAY_DATE, sleep_hours=8))
        expected = {"en": ("IN BED NOW", "30min short tonight"), "zht": ("現在就寢", "今晚少睡 30分"),
                    "zhs": ("现在就寝", "今晚少睡 30分")}
        for lang, (headline, sub) in expected.items():
            with self.subTest(lang=lang):
                bridge = FakeBridge()
                out = self.ok("bedtime", "--channel", "watch", "--tz", TZ, "--wake", "07:00", "--lang", lang,
                              "--now", f"{DAY}T23:20", garmin=garmin, bridge=bridge)
                card = self.sent("bedtime", bridge)
                now_ts = support.epoch(f"{DAY}T23:20")
                self.assertEqual((card["headline"], card["sub"], card["show_at"], card["expires_at"]),
                                 (headline, sub, now_ts, now_ts + 1800))
                self.assertIn("30", card["detail"])
                self.assertEqual(out["actions_taken"][0]["result"], "published")
                support.assert_card_valid(self, "bedtime", card, now_ts=now_ts)

    def test_the_night_after_midnight_is_over(self):
        garmin = FakeGarmin(nights=nights_to(DAY_DATE, sleep_hours=8))
        code, out = self.call("bedtime", "--channel", "watch", "--tz", TZ, "--wake", "07:00",
                              "--now", "2026-01-11T00:30", garmin=garmin)
        self.assertEqual((code, out["status"]), (errors.exit_code(errors.NOTHING_TO_DO), "expired"))
        self.assertEqual(self.bridge.put_calls, [])

    def test_an_existing_card_whose_in_bed_time_has_passed_is_not_sized_again(self):
        # Bridge drops the ended card and keeps the night's check-in.
        bridge = FakeBridge(cards={"bedtime": self.card(f"{DAY}T23:00")},
                            checkins={"bedtime": {"for_date": DAY, "result": "card"}})
        garmin = FakeGarmin(nights=nights_to(DAY_DATE, sleep_hours=8))
        code, out = self.evening(f"{DAY}T23:30", "--wake", "07:00", bridge=bridge, garmin=garmin)
        self.assertEqual(code, 0, out)
        self.assertEqual([a["result"] for a in out["actions_taken"]], ["already_done"])
        self.assertEqual(bridge.put_calls, [])

    def card(self, in_bed):
        return Case.card(self, in_bed)


class EveningResizeTest(Case):
    def account(self, **kwargs):
        # Wake 09:00 and need 480 + 30 gives 00:30; the habit is 01:00, so nothing is capped.
        return FakeGarmin(nights=nights_to(DAY_DATE, wake="09:00", need=480, next_need=480, sleep_hours=8, **kwargs))

    def bedtime_task(self, out):
        return self.task(out, "bedtime_card")

    def test_a_card_that_is_off_by_15_minutes_or_more_is_replaced_and_handed_to_the_agent(self):
        bridge = FakeBridge(cards={"bedtime": self.card(f"2026-01-11T01:30")})
        code, out = self.evening(f"{DAY}T20:00", "--wake", "09:00", bridge=bridge, garmin=self.account())
        self.assertEqual(code, 0, out)
        slot, sent = bridge.put_calls[-1]
        self.assertEqual((slot, sent.get("replace"), sent["expires_at"]), ("bedtime", True, support.epoch("2026-01-11T00:30")))
        self.assertEqual([(a["step"], a["result"]) for a in out["actions_taken"]],
                         [("bedtime", "published"), ("bedtime", "awaiting_agent")])
        task = self.bedtime_task(out)
        self.assertEqual((task["evidence"]["in_bed_by"], task["evidence"]["current_card"]["ver"]),
                         ("00:30", bridge.cards["bedtime"]["ver"]))

    def test_a_card_within_15_minutes_is_kept_and_handed_to_the_agent_as_it_is(self):
        existing = self.card("2026-01-11T00:40")
        bridge = FakeBridge(cards={"bedtime": existing})
        code, out = self.evening(f"{DAY}T20:00", "--wake", "09:00", bridge=bridge, garmin=self.account())
        self.assertEqual(code, 0, out)
        self.assertEqual(bridge.put_calls, [])
        task = self.bedtime_task(out)
        self.assertEqual((task["evidence"]["in_bed_by"], task["evidence"]["current_card"]["ver"]),
                         ("00:40", existing["ver"]))
        # 15 minutes is enough to replace it.
        bridge = FakeBridge(cards={"bedtime": self.card("2026-01-11T00:45")})
        self.evening(f"{DAY}T20:00", "--wake", "09:00", bridge=bridge, garmin=self.account())
        self.assertEqual(len(bridge.put_calls), 1)

    def test_a_night_without_a_card_gets_one(self):
        bridge = FakeBridge()
        code, out = self.evening(f"{DAY}T20:00", "--wake", "09:00", bridge=bridge, garmin=self.account())
        self.assertEqual(code, 0, out)
        slot, sent = bridge.put_calls[-1]
        self.assertEqual((slot, "replace" in sent, sent["expires_at"]), ("bedtime", False, support.epoch("2026-01-11T00:30")))
        self.assertEqual(self.bedtime_task(out)["evidence"]["in_bed_by"], "00:30")

    def test_a_failed_garmin_read_leaves_the_card_and_still_hands_it_to_the_agent(self):
        class Failing(FakeGarmin):
            def sleep_nights(self, start, end):
                raise errors.BriefError(errors.TRANSIENT, "Garmin returned HTTP 502")

        bridge = FakeBridge(cards={"bedtime": self.card("2026-01-11T01:30")})
        garmin = Failing(nights=self.account()._nights)
        code, out = self.evening(f"{DAY}T20:00", "--wake", "09:00", bridge=bridge, garmin=garmin)
        self.assertEqual(code, 0, out)
        self.assertEqual(bridge.put_calls, [])
        self.assertEqual([(a["step"], a["result"]) for a in out["actions_taken"]],
                         [("bedtime", "error"), ("bedtime", "awaiting_agent")])


class ActivityResizeTest(Case):
    def test_a_workout_review_sizes_tonights_card_again_before_the_task(self):
        garmin = FakeGarmin(nights=nights_to(DAY_DATE, wake="09:00", need=480, next_need=480, sleep_hours=8),
                            acts=[workout(77, "17:00", "running")])
        bridge = FakeBridge(cards={"bedtime": self.card("2026-01-11T02:00")})
        out = self.ok("activity", "--channel", "watch", "--tz", TZ, "--now", f"{DAY}T17:40",
                      garmin=garmin, bridge=bridge)
        self.assertEqual([(a["step"], a["result"]) for a in out["actions_taken"]],
                         [("bedtime", "published"), ("activity", "awaiting_agent")])
        slot, sent = bridge.put_calls[0]
        self.assertEqual((slot, sent["replace"], sent["expires_at"]), ("bedtime", True, support.epoch("2026-01-11T00:30")))
        task = self.task(out, "activity_card")
        context = task["evidence"]["bedtime_context"]
        self.assertEqual((context["ver"], context["headline"]), (bridge.cards["bedtime"]["ver"], sent["headline"]))

    def test_a_workout_review_keeps_a_card_that_still_fits(self):
        garmin = FakeGarmin(nights=nights_to(DAY_DATE, wake="09:00", need=480, next_need=480, sleep_hours=8),
                            acts=[workout(77, "17:00", "running")])
        bridge = FakeBridge(cards={"bedtime": self.card("2026-01-11T00:35")})
        out = self.ok("activity", "--channel", "watch", "--tz", TZ, "--now", f"{DAY}T17:40",
                      garmin=garmin, bridge=bridge)
        self.assertEqual(bridge.put_calls, [])
        self.assertEqual([a["step"] for a in out["actions_taken"]], ["activity"])


class SetupEveningTest(Case):
    def evening_at(self, wake, *extra):
        return self.ok("setup", "--channel", "watch", "--tz", TZ, "--trigger", "webhook", "--wake", wake,
                       *extra)["config"]["schedule"]["evening_at"]

    def test_the_evening_job_is_early_enough_for_an_early_wake(self):
        self.assertEqual(self.evening_at("06:00"), "19:00")

    def test_a_late_wake_keeps_20_00_and_a_very_early_one_stops_at_17_00(self):
        self.assertEqual(self.evening_at("08:30"), "20:00")
        self.assertEqual(self.evening_at("03:00", "--evening-at", "21:15"), "21:15")
        self.assertEqual(services.default_evening_at("03:00"), "17:00")

    def test_a_saved_evening_time_is_kept(self):
        self.assertEqual(self.evening_at("08:30", "--evening-at", "21:15"), "21:15")
        self.assertEqual(self.evening_at("06:00"), "21:15")


class ResizeThresholdTest(Case):
    def account(self):
        # Wake 07:00 and need 460 + 30 is 22:50; the habit is 23:00.
        return FakeGarmin(nights=nights_to(DAY_DATE, sleep_hours=8))

    def test_a_go_to_bed_now_card_is_compared_by_the_time_it_was_sized_to(self):
        bridge, garmin = FakeBridge(), self.account()
        self.ok("bedtime", "--channel", "watch", "--tz", TZ, "--wake", "07:00", "--now", f"{DAY}T23:04",
                garmin=garmin, bridge=bridge)
        self.assertEqual(bridge.cards["bedtime"]["headline"], "IN BED NOW")
        puts = len(bridge.put_calls)
        # The card ends at 23:34, 44 minutes after the 22:50 it was sized to: the same sizing keeps it.
        code, out = self.evening(f"{DAY}T23:20", "--wake", "07:00", bridge=bridge, garmin=garmin)
        self.assertEqual(code, 0, out)
        self.assertEqual(len(bridge.put_calls), puts)
        record = state.bedtime_record(DAY)
        self.assertEqual((record["in_bed_ts"], record["now"]), (support.epoch(f"{DAY}T22:50"), True))

    def test_a_card_that_ended_is_not_published_again_when_bridge_dropped_it(self):
        bridge, garmin = FakeBridge(), self.account()
        self.ok("bedtime", "--channel", "watch", "--tz", TZ, "--wake", "07:00", "--now", f"{DAY}T21:00",
                garmin=garmin, bridge=bridge)
        self.assertEqual(len(bridge.put_calls), 1)
        code, out = self.evening(f"{DAY}T23:40", "--wake", "07:00", bridge=bridge, garmin=garmin)
        self.assertEqual(code, 0, out)
        self.assertIsNone(bridge.cards["bedtime"])  # Bridge dropped the ended card
        self.assertEqual(len(bridge.put_calls), 1)
        self.assertEqual([a["result"] for a in out["actions_taken"]], ["already_done"])

    def test_the_coach_task_names_the_sized_time_and_a_go_to_bed_now_card(self):
        bridge, garmin = FakeBridge(), self.account()
        self.ok("bedtime", "--channel", "watch", "--tz", TZ, "--wake", "07:00", "--now", f"{DAY}T23:04",
                garmin=garmin, bridge=bridge)
        code, out = self.evening(f"{DAY}T23:10", "--wake", "07:00", bridge=bridge, garmin=garmin)
        evidence_ = self.task(out, "bedtime_card")["evidence"]
        self.assertEqual((evidence_["in_bed_by"], evidence_.get("go_to_bed_now")), ("22:50", True))

    def test_the_coach_task_falls_back_to_the_cards_end_without_a_record(self):
        garmin = FakeGarmin(nights=nights_to(DAY_DATE, wake="09:00", need=480, next_need=480, sleep_hours=8))
        bridge = FakeBridge(cards={"bedtime": self.card("2026-01-11T00:30")})
        code, out = self.evening(f"{DAY}T20:00", "--wake", "09:00", bridge=bridge, garmin=garmin)
        evidence_ = self.task(out, "bedtime_card")["evidence"]
        self.assertEqual((evidence_["in_bed_by"], evidence_.get("go_to_bed_now")), ("00:30", None))


class CoachMarkerTest(Case):
    def account(self, wake="09:00"):
        return FakeGarmin(nights=nights_to(DAY_DATE, wake=wake, need=480, next_need=480, sleep_hours=8))

    def run_evening(self, clock, wake, bridge, garmin):
        code, out = self.evening(f"{DAY}T{clock}", "--wake", wake, bridge=bridge, garmin=garmin)
        self.assertEqual(code, 0, out)
        return out

    def test_a_task_for_a_replaced_card_does_not_finish_the_night(self):
        for answer in ({"decision": "skip"}, {"detail": "Easy night."}):
            with self.subTest(answer=answer):
                self.setUp()
                bridge, garmin = FakeBridge(), self.account()
                first = self.task(self.run_evening("20:00", "09:00", bridge, garmin), "bedtime_card")
                # A later wake time moves the in-bed time: the card is replaced before the task is answered.
                second = self.task(self.run_evening("20:30", "08:00", bridge, garmin), "bedtime_card")
                self.assertNotEqual(first["task_id"], second["task_id"])
                bridge.put_answers = [{"disposition": "superseded"}] if "detail" in answer else []
                self.call("submit", "--task", first["task_id"], "--now", f"{DAY}T20:31", stdin=answer, bridge=bridge)
                again = self.task(self.run_evening("20:40", "08:00", bridge, garmin), "bedtime_card")
                self.assertEqual(again["evidence"]["current_card"]["ver"], bridge.cards["bedtime"]["ver"])

    def test_answering_the_current_card_finishes_the_night_until_it_is_replaced(self):
        bridge, garmin = FakeBridge(), self.account()
        task = self.task(self.run_evening("20:00", "09:00", bridge, garmin), "bedtime_card")
        self.ok("submit", "--task", task["task_id"], "--now", f"{DAY}T20:01", stdin={"detail": "Easy night."},
                bridge=bridge)
        out = self.run_evening("20:10", "09:00", bridge, garmin)
        self.assertEqual([t["kind"] for t in out["tasks"]], [])
        # A resize replaces the card: the agent writes its words too.
        out = self.run_evening("20:20", "08:00", bridge, garmin)
        self.assertEqual([t["kind"] for t in out["tasks"]], ["bedtime_card"])

    def test_skipping_the_current_card_finishes_the_night(self):
        bridge, garmin = FakeBridge(), self.account()
        task = self.task(self.run_evening("20:00", "09:00", bridge, garmin), "bedtime_card")
        self.ok("submit", "--task", task["task_id"], "--now", f"{DAY}T20:01", stdin={"decision": "skip"}, bridge=bridge)
        self.assertEqual(self.run_evening("20:10", "09:00", bridge, garmin)["tasks"], [])


class OneRewriteTest(Case):
    def test_a_workout_review_that_carries_the_card_is_the_only_bedtime_task(self):
        garmin = FakeGarmin(nights=nights_to(DAY_DATE, wake="09:00", need=480, next_need=480, sleep_hours=8),
                            acts=[workout(77, "17:00", "running")])
        bridge = FakeBridge(cards={"bedtime": self.card("2026-01-11T00:30")})
        code, out = self.evening(f"{DAY}T20:00", "--wake", "09:00", services_=("bedtime", "activity"),
                                 bridge=bridge, garmin=garmin)
        self.assertEqual(code, 0, out)
        self.assertEqual([t["kind"] for t in out["tasks"]], ["activity_card"])
        self.assertIsNotNone(out["tasks"][0]["evidence"]["bedtime_context"])
        self.assertEqual([a for a in out["actions_taken"] if a.get("task_id") and a["step"] == "bedtime"], [])
        # Without a workout the bedtime task stays.
        garmin = FakeGarmin(nights=nights_to(DAY_DATE, wake="09:00", need=480, next_need=480, sleep_hours=8))
        code, out = self.evening(f"{DAY}T20:00", "--wake", "09:00", services_=("bedtime", "activity"),
                                 bridge=FakeBridge(cards={"bedtime": self.card("2026-01-11T00:30")}), garmin=garmin)
        self.assertEqual([t["kind"] for t in out["tasks"]], ["bedtime_card"])


class SavedChoicesTest(Case):
    def test_every_entry_point_uses_the_saved_explicit_wake_buffer_and_lead(self):
        self.save_setup("explicit", wake="08:30")
        services.save_setup(dict(services.saved_setup(), schedule={
            "wake": "08:30", "wake_source": "explicit", "buffer_min": 20, "lead_min": 45, "evening_at": "20:00"}))
        garmin = SettingsGarmin(SETTINGS_0700, nights=nights_to(DAY_DATE, need=450, next_need=450))
        out = self.ok("bedtime", "--preview", "--tz", TZ, "--now", f"{DAY}T09:00", garmin=garmin)
        self.assertEqual((out["wake"], out["wake_source"], out["fall_asleep_buffer_minutes"]), ("08:30", "user", 20))
        self.assertEqual(out["remind_at"], ev_hhmm(out["in_bed_ts"] - 45 * 60))
        self.assertEqual(garmin.settings_calls, 0)
        # A workout review's resize uses them too.
        garmin = SettingsGarmin(SETTINGS_0700, nights=nights_to(DAY_DATE, wake="08:30", need=450, next_need=450,
                                                              sleep_hours=8),
                                acts=[workout(77, "17:00", "running")])
        bridge = FakeBridge(cards={"bedtime": self.card("2026-01-11T03:00")})
        self.ok("activity", "--channel", "watch", "--tz", TZ, "--now", f"{DAY}T17:40", garmin=garmin, bridge=bridge)
        self.assertEqual(bridge.put_calls[0][1]["expires_at"], support.epoch("2026-01-11T00:40"))
        self.assertEqual(garmin.settings_calls, 0)


def ev_hhmm(ts):
    return dt.datetime.fromtimestamp(ts, evidence.timezone(TZ)).strftime("%H:%M")


class TonightOverrideTest(Case):
    def test_a_chat_wake_time_said_in_the_morning_applies_to_tonight(self):
        garmin = FakeGarmin(nights=nights_to(DAY_DATE, sleep_hours=8))
        code, out = self.call("bedtime", "--channel", "chat", "--tz", TZ, "--wake", "06:00", "--now", f"{DAY}T09:00",
                              garmin=garmin)
        self.assertEqual((code, out["status"]), (errors.exit_code(errors.NOT_READY), "not_due"))
        self.assertEqual(evidence.stored_wake_override(DAY_DATE), dt.time(6, 0))
        task = self.task(self.ok("bedtime", "--channel", "chat", "--tz", TZ, "--now", f"{DAY}T22:30", garmin=garmin))
        self.assertEqual((task["evidence"]["wake"], task["evidence"]["wake_source"]), ("06:00", "tonight_override"))


class DstTest(Case):
    NY = "America/New_York"

    def facts_ny(self, day, wake, now):
        nights = nights_to(dt.date.fromisoformat(day), wake=wake, need=540, next_need=540, sleep_hours=8)
        tz = evidence.timezone(self.NY)
        return evidence.bedtime(FakeGarmin(nights=nights), tz, evidence.parse_now(now, tz), wake, 30, 60, watch=True)

    def test_the_cap_stays_60_minutes_before_the_habit_across_the_spring_change(self):
        # Sunday 2026-03-08: 02:00 -> 03:00. Wake 12:00 EDT, need 9h + 30 min: 01:30 EST. Habit 04:00 EDT.
        out = self.facts_ny("2026-03-07", "12:00", "2026-03-07T10:00-05:00")
        self.assertEqual((out["in_bed_by"], out["uncapped_in_bed_by"], out["shortfall_minutes"],
                          out["usual_sleep_start"]), ("03:00", "01:30", 30, "04:00"))
        self.assertEqual(out["in_bed_ts"], int(dt.datetime(2026, 3, 8, 7, 0, tzinfo=dt.timezone.utc).timestamp()))

    def test_the_cap_stays_60_minutes_before_the_habit_across_the_autumn_change(self):
        # Sunday 2026-11-01: 02:00 -> 01:00. Wake 12:00 EST, need 9h + 30 min: 02:30 EST. Habit 04:00 EST.
        out = self.facts_ny("2026-10-31", "12:00", "2026-10-31T10:00-04:00")
        self.assertEqual((out["in_bed_by"], out["uncapped_in_bed_by"], out["shortfall_minutes"]),
                         ("03:00", "02:30", 30))

    def test_a_habit_after_midnight_is_placed_on_the_next_day(self):
        out = self.facts_ny("2026-01-10", "09:00", "2026-01-10T10:00-05:00")  # habit 01:00, ideal 23:30
        self.assertEqual((out["in_bed_by"], out["uncapped_in_bed_by"], out["shortfall_minutes"]),
                         ("00:00", "23:30", 30))


class MedianNeedTest(Case):
    def test_the_median_is_compared_unrounded(self):
        nights = nights_to(DAY_DATE, need=480, next_need=435)
        for i, item in enumerate(nights):
            for key in ("actual", "baseline"):
                item["sleepNeed"][key] = 481 if i % 2 else 480
        out = Case.facts(self, FakeGarmin(nights=nights), wake_arg="07:00")
        self.assertEqual(out["need_source"], "median_14d")  # 435 is 45.5 below 480.5
        self.assertEqual(out["garmin_need_minutes"], 435)


class SetupEveningSourceTest(Case):
    def setup_at(self, wake, *extra):
        return self.ok("setup", "--channel", "watch", "--tz", TZ, "--trigger", "webhook", "--wake", wake,
                       *extra)["config"]["schedule"]

    def test_a_derived_evening_time_follows_the_wake_time_and_a_chosen_one_stays(self):
        first = self.setup_at("06:00")
        self.assertEqual((first["evening_at"], first["evening_at_source"]), ("19:00", "auto"))
        second = self.setup_at("08:30")
        self.assertEqual((second["evening_at"], second["evening_at_source"]), ("20:00", "auto"))
        chosen = self.setup_at("08:30", "--evening-at", "21:15")
        self.assertEqual((chosen["evening_at"], chosen["evening_at_source"]), ("21:15", "user"))
        kept = self.setup_at("06:00")
        self.assertEqual((kept["evening_at"], kept["evening_at_source"]), ("21:15", "user"))


if __name__ == "__main__":
    unittest.main()
