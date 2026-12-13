"""Regression tests for card edge-case bugs (#69, #70, #71, #72, #73)."""
import datetime as dt
import json
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo

import support
from support import TZ

import cards  # noqa: E402  (support puts scripts/ on the path)
import coach  # noqa: E402
import errors  # noqa: E402
import evidence  # noqa: E402
import limits  # noqa: E402

NOW = "2026-01-10T08:00:00+08:00"
CONFIG = errors.exit_code(errors.CONFIG)


class CardEdgeCaseTest(support.CliCase):
    # ---- #73: --lead 0 rejected with clear message ----
    def test_bedtime_rejects_zero_lead_with_clear_error(self):
        for mode in (("--preview",), ("--channel", "watch")):
            with self.subTest(mode=mode):
                code, out = self.call("bedtime", *mode, "--tz", TZ, "--wake", "07:00", "--lead", "0",
                                      "--now", "2026-01-10T20:00:00+08:00")
                self.assertEqual((code, out["error"]["kind"]), (CONFIG, "config"))
                self.assertIn("visible window", out["error"]["message"])
        self.assertEqual(self.bridge.put_calls, [])

    # ---- #71: DST spring-forward and fall-back nights ----
    def test_bedtime_schedule_preserves_real_duration_across_dst(self):
        ny = ZoneInfo("America/New_York")
        # Spring forward night (2026-03-07 -> 2026-03-08): 8h need + 0 buffer, wake 07:30 EDT -> 22:30 EST
        wake, in_bed, remind = evidence.bedtime_schedule(
            dt.date(2026, 3, 7), dt.time(7, 30), need=480, buffer_min=0, lead_min=60, tz=ny
        )
        self.assertEqual(evidence.hhmm(in_bed), "22:30")
        self.assertEqual(evidence.hhmm(remind), "21:30")
        self.assertEqual(int((wake.timestamp() - in_bed.timestamp()) // 60), 480)

        # Spring forward nonexistent 02:30 wall time cannot be emitted: 09:30 EDT - 7h = 01:30 EST
        wake2, in_bed2, _ = evidence.bedtime_schedule(
            dt.date(2026, 3, 7), dt.time(9, 30), need=420, buffer_min=0, lead_min=60, tz=ny
        )
        self.assertEqual(evidence.hhmm(in_bed2), "01:30")
        self.assertEqual(int((wake2.timestamp() - in_bed2.timestamp()) // 60), 420)

        # Fall back night (2026-10-31 -> 2026-11-01): 8h need + 0 buffer, wake 07:30 EST -> 00:30 EDT
        wake3, in_bed3, _ = evidence.bedtime_schedule(
            dt.date(2026, 10, 31), dt.time(7, 30), need=480, buffer_min=0, lead_min=60, tz=ny
        )
        self.assertEqual(evidence.hhmm(in_bed3), "00:30")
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
        en_card = cards.build_activity_card(facts, lang="en")
        self.assertNotIn("0min", en_card["sub"])
        self.assertNotIn("avg HR 0", en_card["detail"])
        self.assertNotIn("load 0", en_card["detail"])

        zht_card = cards.build_activity_card(facts, lang="zht")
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

    def test_an_invalid_plan_is_a_config_error(self):
        bad_plan = self.root / "bad-plan.json"
        bad_plan.write_text(json.dumps({"version": 1, "sessions": [{"date": "2026-01-10", "sport": "run",
                                                                    "title": ""}]}))
        with self.assertRaises(errors.BriefError) as err:
            evidence.load_plan(str(bad_plan))
        self.assertEqual((err.exception.code, err.exception.kind), (CONFIG, "config"))
        self.assertIn("invalid plan", err.exception.message)
        self.assertTrue(err.exception.details["plan_errors"])
        # The same plan stops a morning card before any task is handed out.
        code, out = self.call("morning", "--channel", "watch", "--plan", str(bad_plan), "--tz", TZ, "--now", NOW)
        self.assertEqual((code, out["error"]["kind"]), (CONFIG, "config"))
        self.assertTrue(out["plan_errors"])

    # ---- #70: oversized CJK card refused before calling Bridge ----
    def test_morning_card_over_the_sync_size_limit_is_refused_with_exit_2(self):
        bridge = support.FakeBridge(lang="zht")
        task = self.task(self.ok("morning", "--channel", "watch", "--tz", TZ, "--now", NOW, bridge=bridge))
        small = dict(support.load_limits(), max_sync_response_bytes=200)
        path = self.root / "limits.json"
        path.write_text(json.dumps(small), encoding="utf-8")
        answer = {"headline": "恢復分數偏低建議今天"[:coach.FACE_HEADLINE_CHINESE],
                  "sub": "今天建議輕鬆恢復跑三十分鐘並提早"[:coach.FACE_SUB_CHINESE],
                  "detail": ("昨夜睡眠不足且心率偏高建議今天改為輕鬆恢復跑並提早休息保持身體狀態穩定" * 2)[:41]}
        with patch.object(limits, "PATH", path):
            code, out = self.submit(task, answer, now=NOW, bridge=bridge)
        self.assertEqual((code, out["error"]["kind"]), (CONFIG, "config"))
        self.assertIn("bytes", out["error"]["message"])
        self.assertIsNone(bridge.cards["morning"])
        self.assertEqual(bridge.put_calls, [])
        # The task stays open: a shorter answer under the shipped limit publishes.
        code, out = self.submit(task, dict(answer, detail="今天輕鬆跑"), now=NOW, bridge=bridge)
        self.assertEqual((code, out["actions_taken"][0]["result"]), (0, "published"))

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


class FaceLineTest(support.CliCase):
    """Headline and sub lines must say something and fit the main watch face at full size."""

    def post(self, answer, detail="昨晚睡了 7小時，肌力課照練，今晚 23:00 前睡。"):
        """Prepare a Chinese morning card and submit answer; returns (code, output, bridge)."""
        bridge = support.FakeBridge(lang="zht")
        task = self.task(self.ok("morning", "--channel", "watch", "--tz", TZ, "--now", NOW, bridge=bridge))
        code, out = self.submit(task, dict({"detail": detail}, **answer), now=NOW, bridge=bridge)
        return code, out, bridge

    def refused(self, answer, message):
        code, out, bridge = self.post(answer)
        self.assertEqual(code, CONFIG, out)
        self.assertIn(message, out["error"]["message"])
        self.assertEqual(bridge.put_calls, [])
        return out

    def test_headline_naming_only_the_day_is_rejected(self):
        for empty in ("今日", "今天", "Today"):
            with self.subTest(empty=empty):
                out = self.refused({"headline": empty, "sub": "23:00 前睡"}, "without a conclusion")
                self.assertEqual(out["field"], "headline")

    def test_chinese_lines_longer_than_the_face_shows_are_rejected(self):
        self.refused({"headline": "今天輕鬆練", "sub": "強度穩定，昨日已睡完，今晚睡"}, "rewrite it shorter")
        self.refused({"headline": "練完肌力今晚記得早點睡", "sub": "23:00 前睡"}, "rewrite it shorter")
        # English keeps the wire limits from limits.json.
        self.assertIsNone(coach.face_line_error("sub", "Recharged, go for quality", limits.MAX_SUB))
        self.assertEqual(limits.MAX_SUB, support.load_limits()["max_lengths"]["sub"])

    def test_agent_lines_fit_and_carry_a_conclusion(self):
        code, out, bridge = self.post({"headline": "今天輕鬆練", "sub": "23:00 前睡"})
        self.assertEqual(code, 0, out)
        card = bridge.cards["morning"]
        self.assertEqual((card["headline"], card["sub"]), ("今天輕鬆練", "23:00 前睡"))
        self.assertLessEqual(len(card["headline"]), coach.FACE_HEADLINE_CHINESE)
        self.assertLessEqual(len(card["sub"]), coach.FACE_SUB_CHINESE)
        self.assertNotIn(card["headline"].upper(), coach.EMPTY_HEADLINES)

    def test_a_morning_card_without_its_face_lines_is_refused(self):
        self.pin_score(None)  # with a score, the face's first line defaults to it
        for answer, field, message in (({}, "sub", "the face needs its second line"),
                                       ({"headline": "今天輕鬆練"}, "sub", "the face needs its second line"),
                                       ({"sub": "23:00 前睡"}, "headline", "publish needs headline")):
            with self.subTest(answer=answer):
                self.assertEqual(self.refused(answer, message)["field"], field)

    def test_detail_is_required(self):
        bridge = support.FakeBridge(lang="zht")
        task = self.task(self.ok("morning", "--channel", "watch", "--tz", TZ, "--now", NOW, bridge=bridge))
        code, out = self.submit(task, {"headline": "今天輕鬆練", "sub": "23:00 前睡"}, now=NOW, bridge=bridge)
        self.assertEqual((code, out["field"]), (CONFIG, "detail"))

    def test_lines_are_measured_as_sent(self):
        # Spaces go in around Z2 and 30, so 9 typed characters become 12 on the card.
        self.refused({"headline": "今天Z2慢跑30分", "sub": "散步 20分鐘"}, "rewrite it shorter")
        # An English activity on a Chinese watch gets the Chinese unit and the Chinese limit.
        self.refused({"headline": "今天輕鬆跑", "suggest": {"activity": "Easy run", "minutes": "30-45"}},
                     "rewrite it shorter")


if __name__ == "__main__":
    unittest.main()
