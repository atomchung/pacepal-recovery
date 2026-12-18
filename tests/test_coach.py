import datetime as dt
import io
import json
import os
import unittest
from unittest import mock

import support
import cli
import coach
import errors
import evidence

ROOT = support.ROOT

LIMITS = json.loads((ROOT / "bridge/contracts/limits.json").read_text(encoding="utf-8"))


def make_sample_plan():
    return {
        "version": 1,
        "athlete": {
            "goal": "10K PB + maintain strength",
            "threshold_pace_sec_per_km": 270,
            "easy_hr_cap_bpm": 142,
        },
        "week_start": "2026-11-30",
        "sessions": [
            {
                "date": "2026-11-30",
                "sport": "run",
                "intensity": "easy",
                "title": "Easy Run",
                "duration_min": 35,
                "steps": [
                    {"kind": "work", "name": "Easy", "duration_min": 35, "target": {"kind": "hr_ceiling", "bpm": 142}}
                ],
            },
            {
                "date": "2026-12-01",
                "sport": "strength",
                "intensity": "moderate",
                "title": "Upper Lift",
                "duration_min": 40,
                "watch_plan": "Pull-up 4x6, Bench 4x8, Row 3x10",
            },
            {
                "date": "2026-12-02",
                "sport": "run",
                "intensity": "quality",
                "title": "Tempo 20m",
                "duration_min": 40,
                "easy_fallback": "35m easy <142 bpm",
                "steps": [
                    {"kind": "work", "name": "WU", "duration_min": 10, "target": {"kind": "open"}},
                    {
                        "kind": "work",
                        "name": "Tempo",
                        "duration_min": 20,
                        "target": {"kind": "pace", "low_sec_per_km": 280, "high_sec_per_km": 290},
                    },
                    {"kind": "work", "name": "CD", "duration_min": 10, "target": {"kind": "open"}},
                ],
            },
            {
                "date": "2026-12-03",
                "sport": "rest",
                "intensity": "rest",
                "title": "Rest Day",
                "watch_plan": "Off today. Walk or mobility 15m",
            },
            {
                "date": "2026-12-04",
                "sport": "run",
                "intensity": "quality",
                "title": "4x1k Intervals",
                "duration_min": 45,
                "easy_fallback": "30m easy <142 bpm",
                "steps": [
                    {"kind": "work", "name": "WU", "duration_min": 10, "target": {"kind": "open"}},
                    {
                        "kind": "repeat",
                        "repetitions": 4,
                        "steps": [
                            {"kind": "work", "name": "Run", "distance_m": 1000, "target": {"kind": "pace", "low_sec_per_km": 265}},
                            {"kind": "work", "name": "jog", "duration_min": 2, "target": {"kind": "open"}},
                        ],
                    },
                    {"kind": "work", "name": "CD", "duration_min": 5, "target": {"kind": "open"}},
                ],
            },
        ],
    }


def assert_card_matches_contract(tc: unittest.TestCase, card: dict):
    ml = LIMITS["max_lengths"]
    tc.assertIn(card["state"], LIMITS["states"])
    tc.assertIn(card["tone"], LIMITS["tones"])
    tc.assertNotIn("decay", card)
    tc.assertNotIn("notify", card)
    tc.assertLessEqual(len(card["headline"]), ml["headline"])
    tc.assertEqual(card["headline"], card["headline"].upper())
    tc.assertLessEqual(len(card["sub"]), ml["sub"])
    tc.assertLessEqual(len(card["detail"]), ml["detail"])
    if card.get("plan") is not None:
        tc.assertGreater(len(card["plan"]), 0)
        tc.assertLessEqual(len(card["plan"]), ml["plan"])
        tc.assertTrue(coach.is_printable_watch_text(card["plan"]), f"invalid plan text: {card['plan']!r}")
    for key in ("headline", "sub", "detail"):
        tc.assertTrue(coach.is_printable_watch_text(card[key]), f"invalid {key}: {card[key]!r}")
    # Worst-case wire sync envelope <= max_sync_response_bytes
    wire_card = {
        "ver": 999999,
        "state": card["state"],
        "tone": card["tone"],
        "headline": card["headline"],
        "sub": card["sub"],
        "detail": card["detail"],
        "decay": "seen",
        "show_at": 1796083200,
        "expires_at": 1796140800,
    }
    if card.get("plan") is not None:
        wire_card["plan"] = card["plan"]
    envelope = {"ver": 999999, "card": wire_card, "next_at": 1999999999, "agent_seen_at": 1999999999}
    raw = json.dumps(envelope, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    tc.assertLessEqual(len(raw), LIMITS["max_sync_response_bytes"], f"wire payload too large: {len(raw)} bytes")


class CoachCoreTests(unittest.TestCase):
    def test_step_rendering_and_plan_validation_ok(self):
        plan = make_sample_plan()
        res = coach.validate_plan(plan)
        self.assertTrue(res["valid"], res["errors"])
        by_date = {s["date"]: s["watch_plan"] for s in res["sessions"]}
        self.assertEqual(by_date["2026-11-30"], "35min easy <142bpm")
        self.assertEqual(by_date["2026-12-01"], "Pull-up 4x6, Bench 4x8, Row 3x10")
        self.assertEqual(by_date["2026-12-02"], "10min WU + 20min @ 4:40-4:50 + 10min CD")
        self.assertEqual(by_date["2026-12-04"], "10min WU + 4x1k @ 4:25 (2min jog) + 5min CD")

    def test_compact_watch_units_distinguish_minutes_and_distance(self):
        self.assertEqual(coach.watch_duration(360), "6h")
        self.assertEqual(coach.watch_duration(10), "10min")
        self.assertEqual(coach.watch_duration(370), "6h10min")
        self.assertEqual(coach.watch_duration(370, "zht"), "6小時10分鐘")
        self.assertEqual(coach.watch_duration(10, "zhs"), "10分钟")
        self.assertEqual(coach._render_step_duration({"distance_m": 400}), "400m")

    def test_guardrails_reject_back_to_back_quality_runs_and_bad_watch_plan(self):
        plan = make_sample_plan()
        # Make 12-03 a quality run (back-to-back with 12-02 and 12-04) with invalid control char
        plan["sessions"][3] = {
            "date": "2026-12-03",
            "sport": "run",
            "intensity": "quality",
            "title": "Track 800s",
            "watch_plan": "10分暖\n20分節奏跑",
        }
        res = coach.validate_plan(plan)
        self.assertFalse(res["valid"])
        joined = "\n".join(res["errors"])
        self.assertNotIn("back-to-back quality runs", joined)
        self.assertIn("printable UTF-8 BMP", joined)

        # Valid Traditional Chinese watch_plan & title pass validation cleanly
        zht_plan = {
            "version": 1,
            "sessions": [
                {
                    "date": "2026-12-02",
                    "sport": "run",
                    "intensity": "quality",
                    "title": "節奏跑 20分",
                    "watch_plan": "10分暖 + 20分@4:40-4:50 + 10分收",
                    "easy_fallback": "35分輕鬆跑 <142心率",
                },
                {
                    "date": "2026-12-03",
                    "sport": "rest",
                    "intensity": "rest",
                    "title": "休息日",
                },
            ],
        }
        zht_res = coach.validate_plan(zht_plan)
        self.assertTrue(zht_res["valid"], zht_res["errors"])

    def test_agent_can_prescribe_a_personal_training_week(self):
        # 7 consecutive days of moderate/quality (4 quality, 0 rest/easy)
        sessions = []
        for i in range(7):
            day = (dt.date(2026, 12, 1) + dt.timedelta(days=i)).isoformat()
            is_q = i in (0, 2, 4, 6)
            sessions.append({
                "date": day,
                "sport": "run" if is_q else "strength",
                "intensity": "quality" if is_q else "moderate",
                "title": f"Day {i + 1}",
                "watch_plan": f"Workout day {i + 1}",
            })
        res = coach.validate_plan({"version": 1, "sessions": sessions})
        self.assertTrue(res["valid"], res["errors"])

    def test_adjacent_quality_sessions_use_normalized_sport_and_intensity(self):
        sessions = [
            {"date": f"2026-12-0{i}", "sport": " Run ", "intensity": " Quality ", "title": "Tempo"}
            for i in (1, 2, 4, 6)
        ]
        sessions.extend(
            {"date": f"2026-12-0{i}", "sport": "strength", "intensity": " Easy ", "title": "Lift"}
            for i in (3, 5, 7)
        )
        result = coach.validate_plan({"sessions": sessions})
        self.assertTrue(result["valid"], result["errors"])

        quality = sessions[0]
        lift = dict(sessions[-1], date=quality["date"], intensity="moderate")
        plan = {"sessions": [lift, quality]}
        self.assertTrue(coach.validate_plan(plan)["valid"])
    def test_activity_cards_only_use_plans_for_the_recorded_sport(self):
        plan = make_sample_plan()
        date = "2026-12-02"
        walk = {"date": date, "activity": {"type": "walking", "minutes": 5}}
        for lang in ("en", "zht", "zhs"):
            with self.subTest(lang=lang):
                self.assertIsNone(coach.build_planned_activity_card(walk, plan, lang=lang))

        lift = dict(plan["sessions"][1], date=date)
        plan["sessions"].append(lift)
        facts = {"date": date, "activity": {"type": "strength_training", "minutes": 40}}
        for lang, expected in (("en", "STRENGTH LOGGED"), ("zht", "肌力已記錄"), ("zhs", "力量已记录")):
            with self.subTest(lang=lang):
                card = coach.build_planned_activity_card(facts, plan, lang=lang)
                self.assertEqual(card["headline"], expected)
                assert_card_matches_contract(self, card)

    def test_next_plan_requires_complete_unambiguous_activity_evidence(self):
        date = "2026-12-02"
        plan = make_sample_plan()
        lift = dict(plan["sessions"][1], date=date)
        plan["sessions"].append(lift)
        first = {"type": "strength_training", "minutes": 22, "id": 10}
        second = {"type": "running", "minutes": 43, "id": 11}
        facts = {"date": date, "activity": first, "activities_complete": True, "today_activities": [first]}
        morning = {"state": "easy", "tone": "caution", "for_date": date}
        self.assertNotIn("plan", coach.build_planned_activity_card(facts, plan, morning_card=morning))
        card = coach.build_planned_activity_card(facts, plan, lang="zht", coach_plan="輕鬆跑", morning_card=morning)
        self.assertIn("今日另排", card["plan"])
        self.assertIn("輕鬆跑", card["plan"])
        self.assertIn("22分肌力", card["detail"])
        self.assertIn("原訂：", card["detail"])
        self.assertNotIn("完成", card["headline"])
        for snapshot in (dict(facts, activities_complete=False), dict(facts, today_activities=[first, second])):
            self.assertNotIn("plan", coach.build_planned_activity_card(snapshot, plan, coach_plan="輕鬆跑", morning_card=morning))
        self.assertIsNone(coach.build_planned_activity_card(dict(facts, today_activities=[first, dict(first, id=12)]), plan))
        self.assertIsNone(coach.build_planned_activity_card(dict(facts, activity={"type": "indoor_cardio"}), plan))

        self.assertNotIn("plan", coach.build_planned_activity_card(facts, plan, coach_plan="輕鬆跑", morning_card=dict(morning, state="rest")))
        self.assertNotIn("plan", coach.build_planned_activity_card(facts, plan))
        run = next(s for s in plan["sessions"] if s["date"] == date and s["sport"] == "run")
        run["start_time"] = "19:00"
        lift["start_time"] = "08:00"
        self.assertIs(coach.pick_primary_session([run, lift]), lift)
        timed = dict(facts, checked_at="18:30", timezone="Asia/Taipei")
        offset = evidence.timezone("+08:00")
        card = coach.build_planned_activity_card(timed, plan, lang="zht", coach_plan="輕鬆跑", morning_card=morning, timezone=offset)
        self.assertIn("下一堂 19:00", card["plan"])
        self.assertEqual(card["next_plan_until"], int(dt.datetime.fromisoformat(date + "T19:00:00+08:00").timestamp()))
        self.assertNotIn("plan", coach.build_planned_activity_card(dict(timed, checked_at="19:00"), plan, coach_plan="輕鬆跑", morning_card=morning, timezone=offset))
        agent_today = dict(morning, tone="neutral", detail="Walk during lunch.")
        later = coach.build_planned_activity_card(timed, plan, lang="en", coach_plan="Easy jog", morning_card=agent_today, timezone=offset)
        self.assertIn("Next: 19:00", later["plan"])
        self.assertNotIn("follow morning advice", later["plan"])
        self.assertEqual(later["next_plan_until"], card["next_plan_until"])
        run["start_time"] = "7pm"
        self.assertFalse(coach.validate_plan(plan)["valid"])

    def test_summarize_training_history_28d_buckets(self):
        acts = [
            {"activityId": 1, "startTimeLocal": "2026-12-02 07:00:00", "activityType": {"typeKey": "running"}, "duration": 2400, "distance": 8000, "averageHR": 152, "activityTrainingLoad": 95},
            {"activityId": 2, "startTimeLocal": "2026-12-01 18:00:00", "activityType": {"typeKey": "strength_training"}, "duration": 2400, "averageHR": 115, "activityTrainingLoad": 35},
            {"activityId": 3, "startTimeLocal": "2026-11-30 07:00:00", "activityType": {"typeKey": "running"}, "duration": 2100, "distance": 6000, "averageHR": 136, "activityTrainingLoad": 45},
            {"activityId": 4, "startTimeLocal": "2026-11-24 07:00:00", "activityType": {"typeKey": "running"}, "duration": 3000, "distance": 10000, "averageHR": 148, "activityTrainingLoad": 110},
        ]
        summary = coach.summarize_training_history(acts, dt.date(2026, 12, 2), days=28)
        self.assertEqual(len(summary["weeks"]), 4)
        self.assertEqual(summary["weeks"][0]["run_km"], 14.0)
        self.assertEqual(summary["weeks"][0]["strength_count"], 1)
        self.assertEqual(summary["weeks"][1]["run_km"], 10.0)
        self.assertEqual(summary["run_volume_delta_pct"], 40.0)
        self.assertEqual(summary["consecutive_active_days"], 3)
        self.assertEqual(summary["days_since_last_run"], 0)
        self.assertEqual(summary["days_since_last_strength"], 1)

    def test_reconcile_plan_statuses(self):
        plan = make_sample_plan()
        acts = [
            {"activityId": 10, "startTimeLocal": "2026-11-30 07:15:00", "activityType": {"typeKey": "running"}, "duration": 2100, "distance": 6000},
            # 2026-12-01 planned strength, missed!
            # 2026-12-02 pending today
        ]
        rec = coach.reconcile_plan(plan, acts, dt.date(2026, 12, 2))
        by_date = {s["date"]: s for s in rec["sessions"]}
        self.assertEqual(by_date["2026-11-30"]["status"], "completed")
        self.assertEqual(by_date["2026-11-30"]["duration_ratio"], 1.0)
        self.assertEqual(by_date["2026-12-01"]["status"], "missed")
        self.assertEqual(by_date["2026-12-02"]["status"], "pending_today")
        self.assertEqual(by_date["2026-12-03"]["status"], "upcoming")
        self.assertEqual(rec["summary"]["completed"], 1)
        self.assertEqual(rec["summary"]["missed"], 1)

    def test_zht_and_zhs_step_rendering_and_plan_adaptation(self):
        plan = make_sample_plan()
        tempo_sess = plan["sessions"][2]
        self.assertEqual(
            coach.render_session_watch_plan(tempo_sess, lang="zht"),
            "暖身 10分鐘 + 20分鐘 配速 4:40-4:50 + 收操 10分鐘",
        )
        self.assertEqual(
            coach.render_session_watch_plan(plan["sessions"][4], lang="zhs"),
            "热身 10分钟 + 4x1k 配速 4:25（慢跑 2分钟） + 放松 5分钟",
        )

        act_facts = {
            "date": "2026-12-02",
            "activity": {"type": "running", "minutes": 42, "avg_hr": 162, "training_load": 96},
        }
        act_card_zht = coach.build_planned_activity_card(act_facts, plan, lang="zht")
        self.assertEqual(act_card_zht["state"], "payoff")
        self.assertEqual("跑步已記錄", act_card_zht["headline"])
        assert_card_matches_contract(self, act_card_zht)


class ReaderLimitTests(unittest.TestCase):
    def session(self, **extra):
        return dict({"date": "2026-12-01", "sport": "run", "title": "Run", "intensity": "easy"}, **extra)

    def test_reader_limit_by_language(self):
        for text, expected in (("字" * 41, 41), ("a" * 80, 80), ("睡了7" + "7" * 39, 41), ("easy，go", 41)):
            with self.subTest(text=text):
                self.assertEqual(coach.reader_limit(text), expected)
        self.assertIsNone(coach.reader_limit_error("x", "字" * 41))
        self.assertIsNone(coach.reader_limit_error("x", "a" * 80))
        self.assertIn("x has 42 characters; text with Chinese fits one watch page at 41 characters, rewrite it shorter",
                      coach.reader_limit_error("x", "字" * 42))
        self.assertIn("text without Chinese fits one watch page at 80 characters", coach.reader_limit_error("x", "a" * 81))

    def test_validate_rejects_an_explicit_watch_plan_over_the_limit(self):
        for text, ok in (("字" * 41, True), ("字" * 42, False), ("a" * 80, True), ("a" * 81, False)):
            with self.subTest(length=len(text), text=text[:1]):
                res = coach.validate_plan({"sessions": [self.session(watch_plan=text)]})
                self.assertEqual(res["valid"], ok)
                if not ok:
                    self.assertIn("sessions[0].watch_plan has", res["errors"][0])

    def test_validate_rejects_a_plan_rendered_from_steps_over_the_limit(self):
        steps = [{"duration_min": 10, "target": {"kind": "pace", "low_sec_per_km": 280, "high_sec_per_km": 290}}] * 3
        res = coach.validate_plan({"sessions": [self.session(steps=steps)]})
        self.assertFalse(res["valid"])
        self.assertIn("rendered watch_plan", res["errors"][0])
        short = coach.validate_plan({"sessions": [self.session(steps=steps[:1])]})
        self.assertTrue(short["valid"], short)
        self.assertLessEqual(len(short["sessions"][0]["watch_plan"]), 80)

    def test_translations_keep_saved_plans_valid_and_steps_whole(self):
        steps = [dict(name=k, duration_sec=d) for k, d in zip(
            ["wu", "easy", "jog", "cd", "rest"], [30, 30, 5, 30, 5])]
        self.assertTrue(coach.validate_plan({"sessions": [self.session(steps=steps)]})["valid"])
        kana = self.session(watch_plan="ランニング" * 10)
        self.assertTrue(coach.validate_plan({"sessions": [kana]})["valid"])
        self.assertLessEqual(len(coach.render_session_watch_plan(kana, "ja")), 41)
        japanese = coach.render_steps_watch_plan(steps, "ja")
        self.assertLessEqual(len(japanese), 41)
        self.assertTrue(japanese.endswith("30秒…"), japanese)
        french = coach.render_steps_watch_plan([dict(name=k, duration_min=10) for k in
                                               ["wu", "easy", "jog", "cd"]] + [dict(duration_min=1)], "fr")
        self.assertTrue(french.endswith("retour au calme…"), french)

    def test_rendered_preview_is_shortened_when_not_validating(self):
        sess = self.session(watch_plan="字" * 60)
        self.assertLessEqual(len(coach.render_session_watch_plan(sess)), 41)
        self.assertEqual(len(coach.render_session_watch_plan(sess, fit_reader=False)), 60)


class CjkSpacingTests(unittest.TestCase):
    def test_spaces_chinese_from_latin_and_digits(self):
        cases = {
            "睡7.5h、靜息心率穩定": "睡 7.5h、靜息心率穩定",
            "昨晚睡了6小時，比平常少1小時。": "昨晚睡了 6小時，比平常少 1小時。",
            "HRV 58偏低": "HRV 58 偏低",
            "到Garmin Connect app同步": "到 Garmin Connect app 同步",
            "輕鬆跑 <142": "輕鬆跑 <142",
            "今晚要睡8小時10分鐘": "今晚要睡 8小時 10分鐘",
            "（改自5x1k）": "（改自 5x1k）",
            "HRV 80, sleep 7h30min.": "HRV 80, sleep 7h30min.",
            "已經 2 小時沒怎麼動": "已經 2小時沒怎麼動",
            "睡了 7.5 小時": "睡了 7.5小時",
            "第 2 組改慢跑": "第 2 組改慢跑",
            "第3圈": "第 3 圈",
        }
        for raw, want in cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(coach.cjk_spacing(raw), want)

    def test_watch_text_is_spaced_before_trimming(self):
        self.assertEqual(coach.clean_watch_text("睡6小時，HRV偏低", 26), "睡 6小時，HRV 偏低")
        self.assertLessEqual(len(coach.clean_watch_text("睡6小時" * 10, 26)), 26)


class CoachCliIntegrationTests(support.CliCase):
    def _run_cli(self, argv, env_overrides=None, bridge=None):
        with mock.patch.dict(os.environ, env_overrides or {}):
            return self.call(*argv, bridge=bridge, factories=False) if bridge is None else \
                self._with_bridge(argv, bridge)

    def _with_bridge(self, argv, bridge):
        """Garmin from GARMIN_BRIEF_FIXTURE, Wrist Bridge from the fake."""
        bridge.clock = support.epoch(argv[argv.index("--now") + 1][:19]) if "--now" in argv else None
        out = io.StringIO()
        code = cli.main(list(argv), bridge_factory=bridge, stdout=out, stdin=io.StringIO(""))
        return code, json.loads(out.getvalue())

    def _submit(self, task, answer, env_overrides, bridge, now):
        bridge.clock = support.epoch(now[:19])
        out = io.StringIO()
        with mock.patch.dict(os.environ, env_overrides):
            code = cli.main(["submit", "--task", task["task_id"], "--now", now], bridge_factory=bridge, stdout=out,
                            stdin=io.StringIO(json.dumps(answer)))
        return code, json.loads(out.getvalue())

    def test_cli_validate_reports_malformed_steps(self):
        path = self.root / "plan.json"
        for step, field in (
            ({"duration_min": "ten"}, "duration_min"),
            ({"kind": "repeat", "repetitions": "two", "steps": [{"duration_sec": 30}]}, "repetitions"),
            ({"distance_m": 400, "target": {"kind": "pace", "low_sec_per_km": "fast", "high_sec_per_km": 300}}, "target.low_sec_per_km"),
        ):
            with self.subTest(step=step):
                session = {"date": "2026-12-01", "sport": "run", "title": "Run", "intensity": "easy", "steps": [step]}
                path.write_text(json.dumps({"schema_version": 1, "sessions": [session]}), encoding="utf-8")
                code, out = self._run_cli(["coach", "validate", "--plan", str(path)])
                self.assertEqual((code, out["error"]["kind"]), (errors.exit_code(errors.CONFIG), errors.CONFIG))
                self.assertIn(f"sessions[0].steps[0].{field}", out["error"]["message"])
                self.assertTrue(any(f"sessions[0].steps[0].{field}" in e for e in out["plan_errors"]))

    def test_plan_without_schema_version_is_versioned_once_with_backup(self):
        path = self.root / "plan.json"
        raw = json.dumps(make_sample_plan())
        path.write_text(raw, encoding="utf-8")
        code, out = self._run_cli(["coach", "validate", "--plan", str(path)])
        self.assertEqual((code, out["status"]), (0, "ok"))
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")),
                         {"schema_version": coach.PLAN_SCHEMA_VERSION, **make_sample_plan()})
        backup = path.with_name("plan.json.bak")
        self.assertEqual(backup.read_text(encoding="utf-8"), raw)
        path.write_text(json.dumps({"sessions": []}), encoding="utf-8")
        self._run_cli(["coach", "validate", "--plan", str(path)])
        self.assertEqual(backup.read_text(encoding="utf-8"), raw, "the first backup is never overwritten")

    def test_plan_with_an_unknown_schema_version_is_a_config_error(self):
        path = self.root / "plan.json"
        path.write_text(json.dumps(dict(make_sample_plan(), schema_version=2)), encoding="utf-8")
        sample_date = json.loads(support.SAMPLE_FIXTURE.read_text(encoding="utf-8"))["hrv"]["hrvSummary"]["calendarDate"]
        for argv in (["coach", "validate", "--plan", str(path)],
                     ["morning", "--channel", "watch", "--plan", str(path), "--tz", support.TZ,
                      "--now", f"{sample_date}T08:00:00"]):
            with self.subTest(command=argv[0]):
                code, out = self._run_cli(argv, {"GARMIN_BRIEF_FIXTURE": str(support.SAMPLE_FIXTURE)}, bridge=support.FakeBridge())
                self.assertEqual((code, out["error"]["kind"]), (errors.exit_code(errors.CONFIG), errors.CONFIG))
                self.assertIn("schema_version", out["error"]["message"])
        self.assertFalse(path.with_name("plan.json.bak").exists())

    def test_cli_coach_validate_history_and_reconcile(self):
        plan_path = self.root / "plan.json"
        plan_path.write_text(json.dumps(make_sample_plan()), encoding="utf-8")

        # Offline validate needs no Garmin key or TZ
        code, out = self._run_cli(["coach", "validate", "--plan", str(plan_path)])
        self.assertEqual(code, 0)
        self.assertEqual(out["status"], "ok")
        self.assertEqual(len(out["sessions"]), 5)

        # History + reconcile using FixtureGarmin
        fixture_path = self.root / "fixture.json"
        fixture_path.write_text(json.dumps({
            "activities": [
                {"activityId": 1, "startTimeLocal": "2026-11-30 07:00:00", "activityType": {"typeKey": "running"}, "duration": 2100, "distance": 6000, "averageHR": 138, "activityTrainingLoad": 48},
                {"activityId": 2, "startTimeLocal": "2026-12-01 19:00:00", "activityType": {"typeKey": "strength_training"}, "duration": 2400, "averageHR": 118, "activityTrainingLoad": 40},
            ]
        }), encoding="utf-8")

        code_h, out_h = self._run_cli(
            ["coach", "history", "--days", "14", "--tz", "Asia/Taipei", "--now", "2026-12-02T08:00:00+08:00"],
            env_overrides={"GARMIN_BRIEF_FIXTURE": str(fixture_path)},
        )
        self.assertEqual(code_h, 0)
        self.assertEqual(out_h["kind"], "coach_history")
        self.assertEqual(out_h["weeks"][0]["run_km"], 6.0)
        self.assertEqual(out_h["weeks"][0]["strength_count"], 1)

        code_r, out_r = self._run_cli(
            ["coach", "reconcile", "--plan", str(plan_path), "--tz", "Asia/Taipei", "--now", "2026-12-02T08:00:00+08:00"],
            env_overrides={"GARMIN_BRIEF_FIXTURE": str(fixture_path)},
        )
        self.assertEqual(code_r, 0)
        self.assertEqual(out_r["kind"], "coach_reconcile")
        self.assertEqual(out_r["summary"]["completed"], 2)
        self.assertEqual(out_r["summary"]["missed"], 0)

    def test_morning_card_with_and_without_plan(self):
        fixture = support.SAMPLE_FIXTURE
        sample_data = json.loads(fixture.read_text(encoding="utf-8"))
        sample_date = sample_data["hrv"]["hrvSummary"]["calendarDate"]
        plan = make_sample_plan()
        plan["sessions"] = [{
            "date": sample_date, "sport": "run", "intensity": "quality", "title": "Tempo 20m",
            "duration_min": 40, "watch_plan": "10m WU + 20m @ 4:40-4:50 + 10m CD", "easy_fallback": "35m easy <142 bpm",
        }]
        plan_path = self.root / "plan.json"
        plan_path.write_text(json.dumps(plan), encoding="utf-8")
        env = {"GARMIN_BRIEF_FIXTURE": str(fixture)}
        now = f"{sample_date}T08:00:00"

        # 1. With --plan: the task shows today's sessions and the card carries the plan line.
        fb1 = support.FakeBridge()
        code, out = self._run_cli(["morning", "--channel", "watch", "--plan", str(plan_path), "--tz", "Asia/Taipei",
                                   "--now", now], env, bridge=fb1)
        self.assertEqual(code, 0, out)
        task = self.task(out, "morning_card")
        self.assertEqual(task["evidence"]["planned_sessions"], plan["sessions"])
        answer = {"detail": "Run easy today.", "sub": "Easy 35min", "headline": "RUN EASY", "plan": "35m easy"}
        code, res = self._submit(task, answer, env, fb1, now)
        self.assertEqual(code, 0, res)
        self.assertEqual(len([c for s, c in fb1.put_calls if s == "morning"]), 1)
        card = self.sent("morning", fb1)
        self.assertIn("plan", card)
        assert_card_matches_contract(self, card)

        # 2. Without a plan (GARMIN_COACH_PLAN names a missing file): no sessions, and a plan line is refused.
        fb2 = support.FakeBridge()
        env2 = dict(env, GARMIN_COACH_PLAN=str(self.root / "missing.json"))
        code, out = self._run_cli(["morning", "--channel", "watch", "--tz", "Asia/Taipei", "--now", now], env2, bridge=fb2)
        task = self.task(out, "morning_card")
        self.assertFalse(task["evidence"]["planned_sessions"])
        code, res = self._submit(task, dict(answer, plan="35m easy"), env2, fb2, now)
        self.assertEqual((code, res["field"]), (errors.exit_code(errors.CONFIG), "plan"))
        self.assertEqual(fb2.put_calls, [])
        code, res = self._submit(task, {"detail": "Walk after lunch.", "sub": "Walk 20min", "headline": "WALK TODAY"},
                                 env2, fb2, now)
        self.assertEqual(code, 0, res)
        self.assertNotIn("plan", self.sent("morning", fb2))

        # 3. A workout with --plan gets the planned post-workout card.
        fb3 = support.FakeBridge()
        act_fixture = self.root / "act_fixture.json"
        act_fixture.write_text(json.dumps({"activities": [{
            "activityId": 99, "activityName": "Tempo Run", "startTimeLocal": f"{sample_date} 18:30:00",
            "activityType": {"typeKey": "running"}, "duration": 2520, "elapsedDuration": 2520, "distance": 8200,
            "averageHR": 164, "activityTrainingLoad": 98,
        }]}), encoding="utf-8")
        env3 = {"GARMIN_BRIEF_FIXTURE": str(act_fixture)}
        later = f"{sample_date}T19:20:00"
        code, out = self._run_cli(["activity", "--channel", "watch", "--activity-id", "99", "--plan", str(plan_path),
                                   "--tz", "Asia/Taipei", "--now", later], env3, bridge=fb3)
        self.assertEqual(code, 0, out)
        task = self.task(out, "activity_card")
        code, res = self._submit(task, {"detail": "Cool down."}, env3, fb3, later)
        self.assertEqual(code, 0, res)
        card = self.sent("day", fb3)
        self.assertEqual(card["headline"], "RUN LOGGED")
        self.assertIn("42min vs 40min plan", card["sub"])
        assert_card_matches_contract(self, card)


if __name__ == "__main__":
    unittest.main()
