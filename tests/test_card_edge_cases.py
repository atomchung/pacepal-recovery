"""Regression tests for card edge-case bugs (#69, #70, #71, #72, #73)."""
import datetime as dt
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo

import test_brief as fixtures
import test_morning_sleep as morning_fixtures
import cards  # noqa: E402
import orchestrator  # noqa: E402

brief = fixtures.brief
coach = brief.coach


class FakeBridge:
    def __init__(self, *, lang="zht"):
        self.token = "test-bridge-token"
        self.lang = lang
        self.cards = {}
        self.ver = 1

    def __call__(self):
        return self

    def status(self):
        return {
            "paired": True,
            "card_contract": 2,
            "watch_lang": self.lang,
            "slot_revisions": {"morning": 0, "bedtime": 0, "day": 0},
            "cards": dict(self.cards),
            "activity_receipts": [],
        }

    def put_card(self, slot, card):
        self.ver += 1
        self.cards[slot] = dict(card, ver=self.ver)
        return {"ver": self.ver, "card": self.cards[slot]}

    def check_in(self, slot, for_date, result, reason=None, **kwargs):
        return {"ok": True}


class CardEdgeCaseTest(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.root = Path(root.name)
        env = patch.dict(os.environ, {"GARMIN_BRIEF_STATE_DIR": root.name}, clear=True)
        env.start()
        self.addCleanup(env.stop)

    # ---- #73: --lead 0 rejected with clear message ----
    def test_bedtime_rejects_zero_lead_with_clear_error(self):
        garmin = morning_fixtures.WaitGarmin(sleep_at="06:30")
        garmin.now = "20:00"
        with self.assertRaises(brief.Outcome) as err:
            brief.run(
                brief.parse_args(["bedtime", "--preview", "--tz", fixtures.TZ, "--wake", "07:00",
                                  "--lead", "0", "--now", "2026-01-10T20:00:00+08:00"]),
                garmin_factory=garmin,
            )
        self.assertEqual(err.exception.code, brief.EXIT_CONFIG)
        self.assertIn("visible window", err.exception.reason)

    # ---- #71: DST spring-forward and fall-back nights ----
    def test_bedtime_schedule_preserves_real_duration_across_dst(self):
        ny = ZoneInfo("America/New_York")
        # Spring forward night (2026-03-07 -> 2026-03-08): 8h need + 0 buffer, wake 07:30 EDT -> 22:30 EST
        wake, in_bed, remind = brief.bedtime_schedule(
            dt.date(2026, 3, 7), dt.time(7, 30), need=480, buffer_min=0, lead_min=60, tz=ny
        )
        self.assertEqual(brief.hhmm(in_bed), "22:30")
        self.assertEqual(brief.hhmm(remind), "21:30")
        self.assertEqual(int((wake.timestamp() - in_bed.timestamp()) // 60), 480)

        # Spring forward nonexistent 02:30 wall time cannot be emitted: 09:30 EDT - 7h = 01:30 EST
        wake2, in_bed2, _ = brief.bedtime_schedule(
            dt.date(2026, 3, 7), dt.time(9, 30), need=420, buffer_min=0, lead_min=60, tz=ny
        )
        self.assertEqual(brief.hhmm(in_bed2), "01:30")
        self.assertEqual(int((wake2.timestamp() - in_bed2.timestamp()) // 60), 420)

        # Fall back night (2026-10-31 -> 2026-11-01): 8h need + 0 buffer, wake 07:30 EST -> 00:30 EDT
        wake3, in_bed3, _ = brief.bedtime_schedule(
            dt.date(2026, 10, 31), dt.time(7, 30), need=480, buffer_min=0, lead_min=60, tz=ny
        )
        self.assertEqual(brief.hhmm(in_bed3), "00:30")
        self.assertEqual(int((wake3.timestamp() - in_bed3.timestamp()) // 60), 480)

    # ---- #72: zero/missing data omitted, integer minutes, blank title omitted ----
    def test_activity_cards_omit_zero_metrics_and_blank_titles_and_round_minutes(self):
        facts = {
            "date": "2026-01-10",
            "activity": {
                "id": 1001,
                "type": "other",
                "minutes": 0,
                "avg_hr": 0,
                "training_load": 0,
            },
        }
        en_card = brief.build_activity_card(facts, lang="en")
        self.assertNotIn("0min", en_card["sub"])
        self.assertNotIn("avg HR 0", en_card["detail"])
        self.assertNotIn("load 0", en_card["detail"])

        zht_card = brief.build_activity_card(facts, lang="zht")
        self.assertNotIn("0分", zht_card["sub"])
        self.assertNotIn("均心率 0", zht_card["detail"])

        plan = {
            "sessions": [{
                "date": "2026-01-10",
                "sport": "run",
                "intensity": "easy",
                "title": "",
                "duration_min": 45.0,
            }]
        }
        run_facts = {
            "date": "2026-01-10",
            "activity": {"id": 1002, "type": "running", "minutes": 45.0, "avg_hr": 0, "training_load": None},
        }
        planned_en = coach.build_planned_activity_card(run_facts, plan, lang="en")
        self.assertEqual(planned_en["sub"], "45min vs 45min plan")
        self.assertNotIn("45.0", planned_en["sub"])
        self.assertNotIn("Planned: .", planned_en["detail"])
        self.assertNotIn("avg HR 0", planned_en["detail"])

        planned_zht = coach.build_planned_activity_card(run_facts, plan, lang="zht")
        self.assertNotIn("45.0", planned_zht["sub"])
        self.assertNotIn("原訂：。", planned_zht["detail"])

    def test_load_optional_plan_rejects_invalid_plan(self):
        bad_plan = self.root / "bad-plan.json"
        bad_plan.write_text(json.dumps({"sessions": [{"date": "2026-01-10", "sport": "run", "title": ""}]}))
        args = brief.parse_args(["activity", "--post", "--preview", "--tz", fixtures.TZ, "--plan", str(bad_plan)])
        with self.assertRaises(brief.Outcome) as err:
            brief.load_optional_plan(args)
        self.assertEqual(err.exception.code, brief.EXIT_CONFIG)
        self.assertEqual(err.exception.status, "invalid_plan")

    # ---- #70: CLI rejects oversized CJK card before calling Bridge ----
    def test_morning_post_rejects_oversized_utf8_payload_with_exit_2(self):
        garmin = morning_fixtures.WaitGarmin(sleep_at="06:30")
        garmin.now = "08:00"
        bridge = FakeBridge(lang="zht")
        # 120 CJK chars (360 bytes) + 26 CJK sub (78 bytes) + 18 CJK headline (54 bytes) + envelope
        # exceeds 768 bytes on a small limit; test against actual Bridge limit via monkeypatched limit if needed
        # or a maximal 120-char CJK detail + 26-char CJK sub + 18-char CJK headline.
        long_detail = "昨夜睡眠不足且心率偏高建議今天改為輕鬆恢復跑並提早休息保持身體狀態穩定" * 3
        long_detail = long_detail[:41]
        long_sub = "今天建議輕鬆恢復跑三十分鐘並提早休息調整節奏避免過勞"[:coach.FACE_SUB_CHINESE]
        long_headline = "恢復分數偏低建議今天輕鬆活動休息調整"[:coach.FACE_HEADLINE_CHINESE]
        with patch.object(cards, "bridge_limits", return_value=200), \
                patch.object(orchestrator, "bridge_limits", return_value=200):
            with self.assertRaises(brief.Outcome) as err:
                brief.run(
                    brief.parse_args([
                        "morning", "--post", "--tz", fixtures.TZ,
                        "--now", "2026-01-10T08:00:00+08:00",
                        "--headline", long_headline,
                        "--sub", long_sub,
                        "--coach-detail", long_detail,
                    ]),
                    garmin_factory=garmin,
                    bridge_factory=bridge,
                )
        self.assertEqual(err.exception.code, brief.EXIT_CONFIG)
        self.assertIn("bytes", err.exception.reason)
        self.assertNotIn("morning", bridge.cards)

    # ---- #69: fallback sub truncation never slices numbers or times ----
    def test_truncate_watch_text_never_slices_numbers_or_times(self):
        # "...HRV 58..." where char 26 would land between '5' and '8'
        s1 = "Recovery looks solid, HRV 58 vs 65-85 baseline today."
        t1 = coach.truncate_watch_text(s1, 27)
        self.assertNotIn("HRV 5", t1)
        self.assertLessEqual(len(t1), 27)

        # "...22:30..." where char 26 would slice time into "22:3"
        s2 = "昨夜睡眠偏少建議今晚 22:30 前關燈上床休息。"
        t2 = coach.truncate_watch_text(s2, 15)
        self.assertNotIn("22:3", t2)
        self.assertLessEqual(len(t2), 15)

        # "...30分鐘..." where cut would leave "30分"
        s3 = "今天恢復不錯可以輕鬆跑 30分鐘就好。"
        t3 = coach.truncate_watch_text(s3, 15)
        self.assertNotRegex(t3, r"30分$")

    def test_truncate_watch_text_keeps_cjk_content_and_drops_orphan_labels(self):
        # CJK text has no spaces between words; the cut must not fall back to the last space.
        t1 = coach.truncate_watch_text("昨晚睡得不錯HRV回到平常範圍可以照計畫跑間歇但注意心率", 26)
        self.assertEqual(t1, "昨晚睡得不錯 HRV 回到平常範圍可以照計畫跑間歇但")
        # A cut inside a reading drops the reading and its label, not just the digits.
        t2 = coach.truncate_watch_text("Recovery looks solid, HRV 58 vs 65-85 baseline today.", 27)
        self.assertEqual(t2, "Recovery looks solid")
        # A clause mark in the last few characters beats ending on one stray character.
        t3 = coach.truncate_watch_text("今天 HRV 偏低，靜息心率 +5bpm，建議休息", 22)
        self.assertEqual(t3, "今天 HRV 偏低，靜息心率 +5bpm")
        # ASCII colons inside times are not clause marks.
        t4 = coach.truncate_watch_text("Tempo 5x1km at 4:30 then easy", 20)
        self.assertEqual(t4, "Tempo 5x1km at 4:30")


if __name__ == "__main__":
    unittest.main()


class FaceLineTest(unittest.TestCase):
    """Headline and sub lines must say something and fit the main watch face at full size."""

    def post(self, *extra, detail="昨晚睡了 7小時，肌力課照練，今晚 23:00 前睡。"):
        bridge = FakeBridge(lang="zht")
        return brief.run(
            brief.parse_args(["morning", "--post", "--tz", fixtures.TZ, "--now", "2026-01-10T08:00:00+08:00",
                              "--coach-detail", detail, *extra]),
            garmin_factory=fixtures.FullFakeGarmin, bridge_factory=bridge), bridge

    def test_headline_naming_only_the_day_is_rejected(self):
        for empty in ("今日", "今天", "Today"):
            with self.assertRaises(brief.Outcome) as err:
                self.post("--headline", empty)
            self.assertEqual(err.exception.code, brief.EXIT_CONFIG)
            self.assertIn("without a conclusion", err.exception.reason)

    def test_chinese_lines_longer_than_the_face_shows_are_rejected(self):
        with self.assertRaises(brief.Outcome) as err:
            self.post("--sub", "強度穩定，昨日已睡完，今晚睡")
        self.assertIn("rewrite it shorter", err.exception.reason)
        with self.assertRaises(brief.Outcome) as err:
            self.post("--headline", "練完肌力今晚記得早點睡")
        self.assertIn("rewrite it shorter", err.exception.reason)
        # English keeps the wire limits.
        self.assertIsNone(coach.face_line_error("--sub", "Recharged, go for quality", brief.MAX_SUB))

    def test_agent_lines_fit_and_carry_a_conclusion(self):
        _, bridge = self.post("--headline", "今天輕鬆練", "--sub", "23:00 前睡")
        card = bridge.cards["morning"]
        self.assertEqual((card["headline"], card["sub"]), ("今天輕鬆練", "23:00 前睡"))
        self.assertLessEqual(len(card["headline"]), coach.FACE_HEADLINE_CHINESE)
        self.assertLessEqual(len(card["sub"]), coach.FACE_SUB_CHINESE)
        self.assertNotIn(card["headline"].upper(), coach.EMPTY_HEADLINES)

    def test_a_morning_post_without_its_face_lines_is_refused(self):
        for extra, message in (((), "needs the face's second line"),
                               (("--headline", "今天輕鬆練"), "needs the face's second line"),
                               (("--sub", "23:00 前睡"), "needs the face headline")):
            with self.subTest(extra=extra):
                with self.assertRaises(brief.Outcome) as err:
                    self.post(*extra)
                self.assertEqual(err.exception.code, brief.EXIT_CONFIG)
                self.assertIn(message, err.exception.reason)

    def test_lines_are_measured_as_sent(self):
        # Spaces go in around Z2 and 30, so 9 typed characters become 12 on the card.
        with self.assertRaises(brief.Outcome) as err:
            self.post("--headline", "今天Z2慢跑30分", "--sub", "散步 20分鐘")
        self.assertIn("rewrite it shorter", err.exception.reason)
        # An English activity on a Chinese watch gets the Chinese unit and the Chinese limit.
        with self.assertRaises(brief.Outcome) as err:
            self.post("--headline", "今天輕鬆跑", "--suggest", "Easy run", "30-45")
        self.assertIn("rewrite it shorter", err.exception.reason)
