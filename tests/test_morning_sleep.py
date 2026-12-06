"""Morning card published before last night's sleep arrived: wait until local 12:00 and
update the card once. Synthetic Garmin data and an in-memory Bridge; no network."""
import contextlib
import datetime as dt
import io
import json
import os
import tempfile
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo

import test_brief as fixtures

brief = fixtures.brief
TZ = fixtures.TZ
LOCAL = ZoneInfo(TZ)
DAY = "2026-01-10"
NOON = int(dt.datetime(2026, 1, 10, 12, tzinfo=LOCAL).timestamp())
ADVICE = "RHR 50, near usual. Keep today easy, 40min."
UPDATED = "Sleep 6h, 1h short. Keep today easy, 30min."
CAUSE_WORDS = ("not synced", "didn't sync", "未同步", "沒同步", "没同步", "沒有同步")


def at(clock):
    return f"{DAY}T{clock}"


class MarkBridge(fixtures.FakeBridge):
    """In-memory Bridge with slot revisions and the awaiting-sleep mark, like the Wrist Bridge."""

    def __init__(self, *, supports_mark=True, webhook=True, **kwargs):
        super().__init__(**kwargs)
        self.supports_mark = supports_mark
        self.webhook = webhook
        self.rev = {"morning": 0, "day": 0, "bedtime": 0}
        self.payloads = []  # every request body, including refused ones

    def status(self):
        data = super().status()
        data["slot_revisions"] = dict(self.rev)
        if self.supports_mark:
            data["webhook_configured"] = self.webhook
            data["webhook_delivery"] = None
            data["morning_wake_delivery"] = None
        return data

    def put_card(self, slot, card):
        self.payloads.append((slot, card))
        current = self.cards.get(slot)
        if card.get("expected_slot_ver") != self.rev[slot]:
            return {"disposition": "superseded", "duplicate": False}
        if not card.get("replace") and current and current.get("for_date") == card["for_date"]:
            return {"ver": current["ver"], "duplicate": True}
        stored = {k: v for k, v in card.items() if k not in ("expected_slot_ver", "replace")}
        if not self.supports_mark:
            stored.pop("awaiting_sleep_until", None)
        stored.setdefault("awaiting_sleep_until", None)
        saved = super().put_card(slot, stored)
        self.rev[slot] = self.ver
        return saved

    def awaiting(self, now_ts):
        card = self.cards["morning"]
        until = card and card.get("awaiting_sleep_until")
        return bool(until and until > now_ts)


class GarminDay:
    """Synthetic Garmin account whose last-night sleep appears at a given local time.

    `prior` is how many of the 7 nights before last night have recorded sleep; `history=False`
    makes Garmin return no sleep history at all."""

    def __init__(self, sleep_at=None, *, prior=7, history=True):
        self.sleep_at = sleep_at
        self.prior = prior
        self.history = history
        self.now = None

    def __call__(self):
        arrived = self.sleep_at is not None and self.now >= self.sleep_at
        earlier = fixtures.NIGHTS_BEFORE_SYNC[len(fixtures.NIGHTS_BEFORE_SYNC) - self.prior:]
        garmin = fixtures.FullFakeGarmin(nights=earlier + (fixtures.NIGHTS[-1:] if arrived else []))
        if not self.history:
            garmin.sleep_nights = lambda start, end: None
        return garmin


class MorningSleepTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = patch.dict(os.environ, {"GARMIN_BRIEF_STATE_DIR": tmp.name})
        env.start()
        self.addCleanup(env.stop)
        for name in ("GARMIN_BRIEF_TZ", "GARMIN_BRIEF_FIXTURE", "WRIST_BRIDGE_URL", "WRIST_BRIDGE_TOKEN",
                     "GARMIN_BRIEF_LANG"):
            os.environ.pop(name, None)

    def run_brief(self, bridge, garmin, clock, *extra):
        garmin.now = clock
        out = io.StringIO()
        argv = ["morning", "--post", "--tz", TZ, "--now", at(clock), *extra]
        with contextlib.redirect_stdout(out):
            code = brief.main(argv, garmin_factory=garmin, bridge_factory=lambda: bridge)
        return code, json.loads(out.getvalue())

    def host_run(self, bridge, garmin, clock, advice):
        """One scheduled or webhook-started run: read, then publish the reviewed sentence if asked."""
        code, out = self.run_brief(bridge, garmin, clock)
        if out.get("status") != "awaiting_agent":
            return code, out
        text = UPDATED if "sleep_update" in out else advice
        return self.run_brief(bridge, garmin, clock, "--coach-detail", text)

    # --- publish -------------------------------------------------------------------

    def test_sleep_missing_at_publish_marks_card_and_names_no_cause(self):
        bridge, garmin = MarkBridge(), GarminDay()
        code, out = self.run_brief(bridge, garmin, "07:15")
        self.assertEqual((code, out["status"]), (0, "awaiting_agent"))
        pending = out["sleep_pending"]
        self.assertEqual(pending["update_until"], "2026-01-10T12:00:00+08:00")
        self.assertEqual(pending["card_note"], brief.SLEEP_PENDING_NOTE["en"])
        self.assertEqual(pending["coach_detail_max_chars"], 45)
        self.assertFalse(bridge.put_calls)

        code, out = self.run_brief(bridge, garmin, "07:15", "--coach-detail", ADVICE)
        self.assertEqual(code, 0)
        card = out["bridge"]["card"]
        self.assertEqual(card["awaiting_sleep_until"], NOON)
        self.assertEqual(card["detail"], ADVICE + " " + brief.SLEEP_PENDING_NOTE["en"])
        self.assertEqual(card["sub"], brief.ascii_clean(ADVICE, brief.MAX_SUB))
        fixtures.assert_card_valid(self, "morning", card)
        for word in CAUSE_WORDS:
            self.assertNotIn(word, card["detail"].lower())

    def test_card_note_in_each_watch_language_fits_the_watch(self):
        for lang, advice in (("zht", "靜息心率50，接近平常。今天輕鬆動40分鐘"), ("zhs", "静息心率50，接近平常。今天轻松动40分钟。")):
            with self.subTest(lang=lang):
                bridge = MarkBridge()
                bridge.watch_lang = lang
                code, out = self.run_brief(bridge, GarminDay(), "07:15", "--coach-detail", advice)
                detail = out["bridge"]["card"]["detail"]
                self.assertEqual(code, 0)
                self.assertTrue(detail.startswith(advice.rstrip("。") + "。"))
                self.assertTrue(detail.endswith(brief.SLEEP_PENDING_NOTE[lang]))
                for word in CAUSE_WORDS:
                    self.assertNotIn(word, detail)
                fixtures.assert_card_valid(self, "morning", out["bridge"]["card"])

    def test_sentence_too_long_for_the_note_is_rejected_before_publishing(self):
        bridge = MarkBridge()
        code, out = self.run_brief(bridge, GarminDay(), "07:15", "--coach-detail", "x" * 46)
        self.assertEqual((code, out["status"]), (brief.EXIT_CONFIG, "error"))
        self.assertIn("45 characters", out["reason"])
        self.assertFalse(bridge.put_calls)

    def test_no_mark_when_sleep_is_present_after_noon_or_on_an_older_bridge(self):
        for label, bridge, garmin, clock in (
            ("sleep present", MarkBridge(), GarminDay(sleep_at="00:00"), "07:15"),
            ("after noon", MarkBridge(), GarminDay(), "12:00"),
            ("older bridge", MarkBridge(supports_mark=False), GarminDay(), "07:15"),
        ):
            with self.subTest(label):
                code, out = self.run_brief(bridge, garmin, clock)
                self.assertNotIn("sleep_pending", out)
                code, out = self.run_brief(bridge, garmin, clock, "--coach-detail", ADVICE)
                card = out["bridge"]["card"]
                self.assertEqual((code, card["detail"]), (0, ADVICE))
                self.assertNotIn("awaiting_sleep_until", card)

    def test_other_overnight_gaps_publish_without_the_mark(self):
        stale_hrv = {"hrvSummary": {**fixtures.READY_HRV["hrvSummary"], "calendarDate": "2026-01-09",
                                    "createTimeStamp": "2026-01-09T00:30:00.0"}}
        for label, garmin_kwargs in (
            ("no overnight HRV", {"hrv": {}}),
            ("stale HRV record", {"hrv": stale_hrv}),
            ("no resting HR", {"rhr": {}}),
        ):
            with self.subTest(label):
                bridge = MarkBridge()

                def garmin():
                    return fixtures.FullFakeGarmin(**garmin_kwargs)

                code, out = self.run_brief(bridge, garmin, "07:15")
                self.assertEqual((code, out["status"]), (0, "awaiting_agent"))
                self.assertNotIn("sleep_pending", out)
                code, out = self.run_brief(bridge, garmin, "07:15", "--coach-detail", ADVICE)
                card = out["bridge"]["card"]
                self.assertEqual((code, card["detail"]), (0, ADVICE))
                self.assertNotIn("awaiting_sleep_until", card)
                code, out = self.run_brief(bridge, garmin, "08:15")
                self.assertEqual((code, out["status"]), (0, "published"))

    def test_mark_only_for_a_usual_wearer(self):
        for label, garmin, marked in (
            ("4 of the previous 7 nights", GarminDay(prior=4), True),
            ("3 of the previous 7 nights", GarminDay(prior=3), False),
            ("no sleep history from Garmin", GarminDay(history=False), True),
        ):
            with self.subTest(label):
                bridge = MarkBridge()
                code, out = self.run_brief(bridge, garmin, "07:15")
                self.assertEqual("sleep_pending" in out, marked)
                code, out = self.run_brief(bridge, garmin, "07:15", "--coach-detail", ADVICE)
                card = out["bridge"]["card"]
                self.assertEqual(code, 0)
                self.assertEqual("awaiting_sleep_until" in card, marked)
                self.assertEqual(card["detail"].endswith(brief.SLEEP_PENDING_NOTE["en"]), marked)

    def test_non_wearer_gets_one_plain_card_on_both_host_types(self):
        for webhook in (True, False):
            with self.subTest(webhook=webhook):
                code, out = self.run_brief(MarkBridge(webhook=webhook), GarminDay(prior=0), "07:15")
                self.assertEqual(out["sleep"]["recorded_prev_7"], 0)
                self.assertNotIn("sleep_pending", out)
                bridge, runs = self.simulate(webhook=webhook, sleep_at=None, prior=0)
                self.assertEqual([card["detail"] for _, card in bridge.put_calls], [ADVICE])
                self.assertIsNone(bridge.cards["morning"]["awaiting_sleep_until"])
                if webhook:
                    self.assertEqual(runs, [])  # no mark, so watch syncs wake nobody
                else:
                    self.assertTrue(runs and all(status == "published" for _, status in runs))

    # --- waiting and the one update -----------------------------------------------

    def test_runs_while_waiting_read_garmin_and_end_quietly(self):
        bridge, garmin = MarkBridge(), GarminDay()
        self.run_brief(bridge, garmin, "07:15", "--coach-detail", ADVICE)
        for clock in ("07:45", "11:59"):
            code, out = self.run_brief(bridge, garmin, clock)
            self.assertEqual((code, out["status"]), (brief.EXIT_LATER, "awaiting_sleep"))
            for word in CAUSE_WORDS:
                self.assertNotIn(word, out["reason"])
            code, out = self.run_brief(bridge, garmin, clock, "--coach-detail", ADVICE)
            self.assertEqual((code, out["status"]), (brief.EXIT_DONE, "already_sent"))
        self.assertEqual(len(bridge.put_calls), 1)
        code, out = self.run_brief(bridge, garmin, "12:00")
        self.assertEqual((code, out["status"], out["bridge"]["ver"]), (0, "published", bridge.cards["morning"]["ver"]))

    def test_sleep_arriving_before_noon_updates_the_same_card_once(self):
        bridge, garmin = MarkBridge(), GarminDay(sleep_at="08:30")
        self.run_brief(bridge, garmin, "07:15", "--coach-detail", ADVICE)
        first = dict(bridge.cards["morning"])
        code, out = self.run_brief(bridge, garmin, "08:30")
        self.assertEqual((code, out["status"]), (0, "awaiting_agent"))
        update = out["sleep_update"]
        self.assertEqual(update["previous_card"]["detail"], first["detail"])
        self.assertEqual((update["card_note"], update["coach_detail_max_chars"]), ("Sleep added.", 107))
        self.assertEqual(out["sleep"]["minutes"], 360)

        code, out = self.run_brief(bridge, garmin, "08:31", "--coach-detail", UPDATED)
        self.assertEqual((code, out["bridge"]["action"], out["bridge"]["sleep_update"]), (0, "set_card", True))
        slot, payload = bridge.payloads[-1]
        self.assertEqual((slot, payload["replace"], payload["expected_slot_ver"]), ("morning", True, first["ver"]))
        self.assertEqual(payload["detail"], "Sleep added. " + UPDATED)
        self.assertNotIn("awaiting_sleep_until", payload)
        self.assertFalse(bridge.awaiting(NOON - 1))
        fixtures.assert_card_valid(self, "morning", payload)

        # Later wakes and schedules keep the updated card.
        self.assertEqual(self.run_brief(bridge, garmin, "09:00")[1]["status"], "published")
        self.assertEqual(self.run_brief(bridge, garmin, "09:00", "--coach-detail", UPDATED)[0], brief.EXIT_DONE)
        self.assertEqual(len(bridge.put_calls), 2)

    def test_concurrent_update_runs_publish_once(self):
        bridge, garmin = MarkBridge(), GarminDay(sleep_at="08:30")
        self.run_brief(bridge, garmin, "07:15", "--coach-detail", ADVICE)
        stale = bridge.status()
        bridge.status = lambda: stale  # Both runs read the Bridge before either publishes.
        first = self.run_brief(bridge, garmin, "08:40", "--coach-detail", UPDATED)
        second = self.run_brief(bridge, garmin, "08:40", "--coach-detail", UPDATED)
        self.assertEqual((first[0], second[0], second[1]["status"]), (0, brief.EXIT_DONE, "superseded"))
        self.assertEqual(len(bridge.put_calls), 2)

    def test_hold_withdraws_the_waiting_card(self):
        bridge, garmin = MarkBridge(), GarminDay(sleep_at="08:30")
        self.run_brief(bridge, garmin, "07:15", "--coach-detail", ADVICE)
        self.assertEqual(self.run_brief(bridge, garmin, "08:00", "--hold")[1]["status"], "held")
        code, out = self.run_brief(bridge, garmin, "09:00")
        self.assertEqual((code, out["status"]), (brief.EXIT_DONE, "already_sent"))

    # --- whole mornings on both host types --------------------------------------------

    def simulate(self, *, webhook, sleep_at, prior=7):
        """Run one synthetic morning. Webhook hosts are woken by watch syncs every 20 minutes
        (at most once per 30 minutes while the mark is set); schedule-only hosts run hourly."""
        bridge, garmin = MarkBridge(webhook=webhook), GarminDay(sleep_at=sleep_at, prior=prior)
        start = dt.datetime(2026, 1, 10, 7, 15, tzinfo=LOCAL)
        self.host_run(bridge, garmin, "07:15", ADVICE)  # the host's morning schedule
        runs, last_wake = [], None
        for minutes in range(20, 6 * 60, 20):
            when = start + dt.timedelta(minutes=minutes)
            clock = when.strftime("%H:%M")
            if webhook:
                due = bridge.awaiting(when.timestamp()) and (last_wake is None or when - last_wake >= dt.timedelta(minutes=30))
                if not due:
                    continue
                last_wake = when
            elif when.minute != 15:
                continue
            runs.append((clock, self.host_run(bridge, garmin, clock, ADVICE)[1]["status"]))
        return bridge, runs

    def test_both_host_types_give_one_card_and_at_most_one_update(self):
        for webhook in (True, False):
            for sleep_at, updates in (("00:00", 0), ("08:30", 1), (None, 0)):
                with self.subTest(webhook=webhook, sleep_at=sleep_at):
                    bridge, runs = self.simulate(webhook=webhook, sleep_at=sleep_at)
                    details = [card["detail"] for _, card in bridge.put_calls]
                    self.assertEqual(len(details), 1 + updates, runs)
                    self.assertEqual(len({c["for_date"] for _, c in bridge.put_calls}), 1)
                    if sleep_at == "00:00":
                        self.assertEqual(details, [ADVICE])
                        if webhook:
                            self.assertEqual(runs, [])  # no mark, so syncs wake nobody
                        else:
                            self.assertTrue(runs and all(status == "published" for _, status in runs))
                    elif sleep_at == "08:30":
                        self.assertEqual(details[1], "Sleep added. " + UPDATED)
                        updated_at = next(clock for clock, status in runs if status == "ready")
                        self.assertLess(updated_at, "12:00")
                        if webhook:
                            self.assertLessEqual(updated_at, "08:55")
                    else:
                        self.assertTrue(details[0].endswith(brief.SLEEP_PENDING_NOTE["en"]))
                        statuses = {status for clock, status in runs if clock < "12:00"}
                        self.assertEqual(statuses, {"awaiting_sleep"})
                        self.assertTrue(all(status == "published" for clock, status in runs if clock >= "12:00"))

    # --- status and services -----------------------------------------------------------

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
