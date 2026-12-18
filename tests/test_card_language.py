"""Card language, activity names on Chinese cards, and the user's timezone (synthetic data only)."""
import contextlib
import datetime as dt
import os
import shlex
import time
import unittest
from unittest.mock import patch

import support
from support import DAY, TZ, FakeBridge, FakeGarmin, assert_card_valid, workout

import cards  # noqa: E402
import cli  # noqa: E402
import coach  # noqa: E402
import errors  # noqa: E402
import evidence  # noqa: E402
import orchestrator as orch  # noqa: E402
import services  # noqa: E402
import state  # noqa: E402
import submit  # noqa: E402

CONFIG = errors.exit_code(errors.CONFIG)
AT_9 = f"{DAY}T09:00"


@contextlib.contextmanager
def host_clock(zone):
    """The host machine's clock in another zone, as after a reset to UTC."""
    before = os.environ.get("TZ")
    os.environ["TZ"] = zone
    time.tzset()
    try:
        yield
    finally:
        if before is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = before
        time.tzset()


def save_setup(timezone=TZ):
    services.save_setup({"schema_version": services.SCHEMA_VERSION, "channel": "watch", "timezone": timezone,
                         "services": ["morning", "bedtime", "activity"], "trigger_tier": "cron"})


class Case(support.CliCase):
    def morning_task(self, *extra, bridge, garmin=None):
        out = self.ok("morning", "--channel", "watch", "--tz", TZ, "--now", AT_9, *extra, bridge=bridge,
                      garmin=garmin)
        return self.task(out, "morning_card")

    def publish(self, answer, *, lang, garmin=None):
        bridge = FakeBridge(lang=lang)
        task = self.morning_task(bridge=bridge, garmin=garmin)
        code, out = self.submit(task, {"detail": "Keep today easy.", "recovery_score": 60, **answer}, now=AT_9,
                                bridge=bridge, garmin=garmin)
        return code, out, bridge


class ActivityNamesOnChineseCardsTest(Case):
    """A Chinese card names activities in Chinese, never with a Garmin type key such as `running`."""

    def test_type_keys_on_the_face_become_the_activity_name(self):
        cases = [
            ("zht", {"suggest": {"activity": "running", "minutes": "30-45"}}, "跑步 30-45分鐘"),
            ("zht", {"sub": "running 30分鐘"}, "跑步 30分鐘"),
            ("zht", {"sub": "Trail Running 40分鐘"}, "越野跑 40分鐘"),
            ("zhs", {"suggest": {"activity": "strength_training", "minutes": "20"}}, "力量 20分钟"),
            ("zhs", {"sub": "walking 20分钟"}, "步行 20分钟"),
        ]
        for lang, answer, sub in cases:
            with self.subTest(lang=lang, answer=answer):
                code, out, bridge = self.publish(answer, lang=lang)
                self.assertEqual(code, 0, out)
                card = self.sent("morning", bridge)
                self.assertEqual(card["sub"], sub)
                assert_card_valid(self, "morning", card)

    def test_type_keys_in_the_detail_and_headline_become_names_too(self):
        code, out, bridge = self.publish({"headline": "cycling 放輕", "detail": "昨天 cycling 90分鐘，今天輕鬆。",
                                          "sub": "yoga 20分鐘"}, lang="zht")
        self.assertEqual(code, 0, out)
        card = self.sent("morning", bridge)
        self.assertEqual((card["headline"], card["sub"]), ("騎車放輕", "瑜珈 20分鐘"))
        self.assertEqual(card["detail"], "昨天騎車 90分鐘，今天輕鬆。")

    def test_an_english_card_keeps_the_agents_words(self):
        code, out, bridge = self.publish({"suggest": {"activity": "running", "minutes": "30"}}, lang="eng")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.sent("morning", bridge)["sub"], "running 30min")

    def test_a_type_key_without_a_chinese_name_is_refused(self):
        garmin = FakeGarmin(acts=[workout(7, "07:00", kind="breathwork", day="2026-01-08")])
        for answer, field in [({"sub": "breathwork 10分鐘"}, "sub"),
                              ({"suggest": {"activity": "floor_climbing", "minutes": "15"}}, "suggest")]:
            with self.subTest(answer=answer):
                code, out, bridge = self.publish(answer, lang="zht", garmin=garmin)
                self.assertEqual((code, out["field"]), (CONFIG, field), out)
                self.assertIn("Garmin activity code", out["error"]["message"])
                self.assertIsNone(self.sent("morning", bridge))

    def test_rewrites_inside_a_workout_answer_are_named_too(self):
        task = {"snapshot": {"card_lang": "zht"}, "evidence": {"activity": {"type": "running"}}}
        named = submit.in_card_language({"detail": "running 40分鐘完成。",
                                         "bedtime": {"detail": "今晚早睡。", "sub": "hiking 後早睡"}}, task)
        self.assertEqual((named["detail"], named["bedtime"]["sub"]), ("跑步 40分鐘完成。", "健行後早睡"))
        with self.assertRaises(errors.BriefError) as caught:
            submit.in_card_language({"bedtime": {"sub": "indoor_climbing 20分鐘"}}, task)
        self.assertEqual(caught.exception.field, "bedtime.sub")

    def test_every_type_key_coach_knows_has_a_name_in_both_scripts(self):
        known = coach._RUN_TYPES | coach._STRENGTH_TYPES | coach._CROSS_TYPES
        self.assertEqual(set(cards._ACTIVITY_LABELS_ZHT), set(cards._ACTIVITY_LABELS_ZHS))
        self.assertLessEqual(known, set(cards._ACTIVITY_LABELS_ZHT))
        for key in known:
            self.assertEqual(cards.name_activities(key, "zht"), cards._ACTIVITY_LABELS_ZHT[key])


class CardLanguageTest(Case):
    """Cards follow the watch's language unless the user chose another (--lang, `setup --lang`,
    GARMIN_BRIEF_LANG)."""

    def card_lang(self, *extra, watch):
        task = self.morning_task(*extra, bridge=FakeBridge(lang=watch))
        snapshot = state.load_task(task["task_id"])["snapshot"]["card_lang"]
        self.assertEqual(task["evidence"]["card_lang"], snapshot)  # the agent reads the language it writes in
        return snapshot

    def setup(self, *extra):
        return self.ok("setup", "--channel", "watch", "--trigger", "cron", "--tz", TZ, "--wake", "07:00", *extra)

    def test_cards_follow_the_watch_without_a_choice(self):
        for watch, lang in (("zht", "zht"), ("zhs", "zhs"), ("eng", "en"), ("fre", "fr"), ("jpn", "ja"), ("other", "en"), (None, "en")):
            with self.subTest(watch=watch):
                self.assertEqual(self.card_lang(watch=watch), lang)

    def test_french_setup_activity_and_mirror(self):
        self.assertEqual(self.setup("--lang", "fr")["config"]["lang"], "fr")
        self.assertEqual(self.card_lang(watch="eng"), "fr")
        self.assertEqual(coach.truncate_watch_text("Votre récupération est bonne", 11), "Votre")
        self.assertEqual(coach.truncate_watch_text("Le cœur au repos", 6), "Le")
        self.assertEqual(cards.setup_card_headline("fre"), "CONNECTÉ")
        card = cards.build_activity_card({"date": DAY, "activity": {"type": "cycling", "minutes": 42}}, lang="fre")
        self.assertEqual(card["sub"], "Vélo 42 min")
        self.assertIn("Bilan de séance", orch.mirror_text("day", card, 3, "fr"))
        self.assertEqual(cards.name_activities("20 min de strength_training", "fr"), "20 min de musculation")
        self.assertEqual(cards.bedtime_now_copy("fr", 10)[0], "AU LIT")

    def test_japanese_planned_workout_fits_the_whole_sub_line(self):
        plan = {"sessions": [{"date": DAY, "sport": "run", "duration_min": 120}]}
        facts = {"date": DAY, "activity": {"type": "running", "minutes": 120}}
        card = coach.build_planned_activity_card(facts, plan, lang="ja")
        self.assertEqual(card["sub"], "120分／予定 120分")
        self.assertLessEqual(len(card["sub"]), coach.FACE_SUB_CHINESE)

    def test_japanese_setup_activity_and_mirror(self):
        self.assertEqual(self.setup("--lang", "ja")["config"]["lang"], "ja")
        self.assertEqual(self.card_lang(watch="eng"), "ja")
        self.assertEqual(cards.default_morning_headline("push", "ja", 100), "回復 100点")
        self.assertEqual(cards.setup_card_headline("jpn"), "接続完了")
        card = cards.build_activity_card({"date": DAY, "activity": {"type": "cycling", "minutes": 42}}, lang="jpn")
        self.assertEqual(card["sub"], "自転車 42分")
        self.assertIn("運動の振り返り", orch.mirror_text("day", card, 3, "ja"))
        self.assertEqual(cards.name_activities("strength_training をします", "ja"), "筋トレをします")
        self.assertEqual(cards.bedtime_now_copy("ja", 10)[0], "今すぐ就寝")
        self.assertEqual(coach.reader_limit("ランニング"), 41)
        self.assertEqual(coach.face_limit("ゆっくり", 18), 9)
        self.assertEqual(coach.watch_duration(435, "ja"), "7時間15分")

    def test_the_users_choice_wins_over_the_watch(self):
        self.assertEqual(self.card_lang("--lang", "zht", watch="eng"), "zht")
        with patch.dict(os.environ, {"GARMIN_BRIEF_LANG": "zhs"}):
            self.assertEqual(self.card_lang(watch="eng"), "zhs")

    def test_setup_keeps_the_choice_until_the_user_follows_the_watch_again(self):
        res = self.setup("--lang", "zht")
        self.assertEqual(res["config"]["lang"], "zht")
        for job in res["required_triggers"]:
            argv = shlex.split(job["command"].split("python3 scripts/brief.py ")[-1])
            self.assertEqual(cli.parse_args(argv).lang, "zht", job["id"])  # every job writes Chinese cards
        self.assertEqual(self.card_lang(watch="eng"), "zht")  # so does a command run in the conversation
        self.assertEqual(self.setup()["config"]["lang"], "zht")  # setup again without --lang keeps it
        res = self.setup("--lang", "watch")
        self.assertNotIn("lang", res["config"])
        self.assertFalse([job["id"] for job in res["required_triggers"] if "--lang" in job["command"]])
        self.assertEqual(self.card_lang(watch="eng"), "en")

    def test_an_unsupported_language_is_a_config_error(self):
        code, out = self.call("morning", "--channel", "watch", "--lang", "klingon", "--tz", TZ, "--now", AT_9,
                              bridge=FakeBridge(lang="zht"))
        self.assertEqual((code, out["error"]["kind"]), (CONFIG, errors.CONFIG))
        code, out = self.call("setup", "--channel", "watch", "--trigger", "cron", "--tz", TZ, "--lang", "klingon")
        self.assertEqual(code, CONFIG)

    def test_the_workout_task_carries_the_card_language(self):
        garmin = FakeGarmin(acts=[workout(55, "12:15", minutes=40)])
        out = self.ok("activity", "--channel", "watch", "--activity-id", "55", "--tz", TZ,
                      "--now", f"{DAY}T13:30", garmin=garmin, bridge=FakeBridge(lang="zhs"))
        self.assertEqual(self.task(out, "activity_card")["evidence"]["card_lang"], "zhs")


class TimezoneTest(Case):
    """Dates and times follow the user's configured timezone, never the host clock's."""

    def test_the_saved_setup_gives_the_timezone_without_tz_flags(self):
        save_setup("Asia/Taipei")
        with patch.dict(os.environ, {"GARMIN_BRIEF_TZ": "UTC"}):
            self.assertEqual(str(evidence.timezone()), "Asia/Taipei")
            self.assertEqual(str(evidence.timezone("Europe/London")), "Europe/London")  # --tz still wins

    def test_the_environment_counts_only_without_a_saved_setup(self):
        with patch.dict(os.environ, {"GARMIN_BRIEF_TZ": "Asia/Tokyo"}):
            self.assertEqual(str(evidence.timezone()), "Asia/Tokyo")
        code, out = self.call("morning", "--preview", "--now", AT_9)
        self.assertEqual(code, CONFIG)
        self.assertIn("setup --tz", out["error"]["message"])

    def test_a_host_clock_in_utc_does_not_move_the_date(self):
        save_setup("Asia/Taipei")
        before = (dt.date.fromisoformat(DAY) - dt.timedelta(days=1)).isoformat()
        with host_clock("UTC"):
            # 23:30 UTC the day before is 07:30 on DAY in Taipei.
            preview = self.ok("morning", "--preview", "--now", f"{before}T23:30:00+00:00")
            self.assertEqual((preview["date"], preview["timezone"]), (DAY, "Asia/Taipei"))

    def test_watch_status_shows_the_last_sync_in_the_saved_timezone(self):
        save_setup("Asia/Taipei")
        bridge = FakeBridge(last_sync_at=support.epoch(f"{DAY}T07:00"))
        with host_clock("UTC"):
            out = self.ok("watch-status", bridge=bridge)
        self.assertEqual(out["last_sync_local"], f"{DAY}T07:00:00+08:00")


if __name__ == "__main__":
    unittest.main()
