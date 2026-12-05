import contextlib
import datetime as dt
import io
import json
import os
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import brief  # noqa: E402
import coach  # noqa: E402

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


def make_morning_facts(level="green", reasons=None, hrv_last=80, rhr_today=48, rhr_avg=48, sleep_min=450, need_min=460, debt=20, y_mins=30, y_load=50, date="2026-12-02"):
    return {
        "kind": "morning",
        "status": "ready",
        "date": date,
        "timezone": "Asia/Taipei",
        "hint": {
            "level": level,
            "reasons": reasons or [],
            "coverage": {"hrv": True, "resting_hr": True, "sleep": True, "respiration": True},
        },
        "sleep": {"minutes": sleep_min, "need_minutes": need_min},
        "sleep_debt_7d_minutes": debt,
        "hrv": {"last_night": hrv_last, "balanced_low": 65, "balanced_high": 85, "status": "BALANCED"},
        "resting_hr": {"today": rhr_today, "avg_7d": rhr_avg},
        "respiration": {"last_night": 13.5, "avg_prev_7": 13.4, "valid_days": 7},
        "yesterday_activities": [{"type": "strength_training", "minutes": y_mins, "training_load": y_load}] if y_mins else [],
        "yesterday_workout_minutes": y_mins,
    }


def assert_card_matches_contract(tc: unittest.TestCase, card: dict):
    ml = LIMITS["max_lengths"]
    tc.assertIn(card["state"], LIMITS["states"])
    tc.assertIn(card["tone"], LIMITS["tones"])
    tc.assertIn(card["decay"], LIMITS["decays"])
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
    # Worst-case wire sync envelope <= max_sync_response_bytes (768 UTF-8 bytes)
    wire_card = {
        "ver": 999999,
        "state": card["state"],
        "tone": card["tone"],
        "headline": card["headline"],
        "sub": card["sub"],
        "detail": card["detail"],
        "decay": card["decay"],
        "show_at": 1796083200,
        "expires_at": 1796140800,
        "notify": card.get("notify"),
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
        self.assertIn("back-to-back quality runs", joined)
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

    def test_guardrails_reject_too_many_quality_and_missing_recovery_day(self):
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
        self.assertFalse(res["valid"])
        joined = "\n".join(res["errors"])
        self.assertIn("max 3", joined)
        self.assertIn("no rest or easy day", joined)

    def test_guardrails_and_scheduling_use_normalized_sport_and_intensity(self):
        sessions = [
            {"date": f"2026-12-0{i}", "sport": " Run ", "intensity": " Quality ", "title": "Tempo"}
            for i in (1, 2, 4, 6)
        ]
        sessions.extend(
            {"date": f"2026-12-0{i}", "sport": "strength", "intensity": " Easy ", "title": "Lift"}
            for i in (3, 5, 7)
        )
        result = coach.validate_plan({"sessions": sessions})
        self.assertFalse(result["valid"])
        errors = "\n".join(result["errors"])
        self.assertIn("back-to-back quality runs on 2026-12-01 and 2026-12-02", errors)
        self.assertIn("4 quality sessions (max 3)", errors)
        self.assertNotIn("no rest or easy day", errors)

        quality = sessions[0]
        lift = dict(sessions[-1], date=quality["date"], intensity="moderate")
        plan = {"sessions": [lift, quality]}
        self.assertTrue(coach.validate_plan(plan)["valid"])
        _, card = coach.adapt_today_plan(plan, make_morning_facts(date=quality["date"]))
        self.assertEqual(card["headline"], "TEMPO")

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

    def test_morning_recovery_evidence_is_shared_with_optional_plan(self):
        facts = make_morning_facts(debt=125, y_mins=62)
        for lang, yesterday in (("zht", "昨練62分"), ("zhs", "昨练62分"), ("en", "62min workout yesterday")):
            with self.subTest(lang=lang):
                _, planned = coach.adapt_today_plan(make_sample_plan(), facts, lang=lang)
                recovery_only = brief.build_morning_card(facts, lang=lang)
                prefix = coach.recovery_summary_prefix(facts, lang)
                self.assertIn(yesterday, prefix)
                self.assertIn("HRV 80", prefix)
                self.assertIn(prefix, planned["detail"])
                self.assertIn(prefix, recovery_only["detail"])
                self.assertTrue(planned["plan"])
                self.assertNotIn("plan", recovery_only)
                assert_card_matches_contract(self, planned)

    def test_next_plan_requires_complete_unambiguous_activity_evidence(self):
        date = "2026-12-02"
        plan = make_sample_plan()
        lift = dict(plan["sessions"][1], date=date)
        plan["sessions"].append(lift)
        first = {"type": "strength_training", "minutes": 22, "id": 10}
        second = {"type": "running", "minutes": 43, "id": 11}
        facts = {"date": date, "activity": first, "activities_complete": True, "today_activities": [first]}
        morning = {"state": "easy", "tone": "caution", "for_date": date}
        card = coach.build_planned_activity_card(facts, plan, lang="zht", morning_card=morning)
        self.assertIn("今日另排", card["plan"])
        self.assertIn("強度依晨間建議", card["plan"])
        self.assertIn("22分肌力", card["detail"])
        self.assertIn("原訂：", card["detail"])
        self.assertNotIn("完成", card["headline"])
        for snapshot in (dict(facts, activities_complete=False), dict(facts, today_activities=[first, second])):
            self.assertNotIn("plan", coach.build_planned_activity_card(snapshot, plan, morning_card=morning))
        self.assertIsNone(coach.build_planned_activity_card(dict(facts, today_activities=[first, dict(first, id=12)]), plan))
        self.assertIsNone(coach.build_planned_activity_card(dict(facts, activity={"type": "indoor_cardio"}), plan))

        self.assertNotIn("plan", coach.build_planned_activity_card(facts, plan, morning_card=dict(morning, state="rest")))
        self.assertNotIn("plan", coach.build_planned_activity_card(facts, plan))
        run = next(s for s in plan["sessions"] if s["date"] == date and s["sport"] == "run")
        run["start_time"] = "19:00"
        lift["start_time"] = "08:00"
        self.assertIs(coach.pick_primary_session([run, lift]), lift)
        timed = dict(facts, checked_at="18:30", timezone="Asia/Taipei")
        offset = brief.timezone(brief.parse_args(["activity", "--tz", "+08:00"]))
        card = coach.build_planned_activity_card(timed, plan, lang="zht", morning_card=morning, timezone=offset)
        self.assertIn("下一堂（原訂）19:00", card["plan"])
        self.assertEqual(card["next_plan_until"], int(dt.datetime.fromisoformat(date + "T19:00:00+08:00").timestamp()))
        self.assertNotIn("plan", coach.build_planned_activity_card(dict(timed, checked_at="19:00"), plan, morning_card=morning, timezone=offset))
        agent_today = dict(morning, tone="neutral", detail="Walk during lunch.")
        later = coach.build_planned_activity_card(timed, plan, lang="en", morning_card=agent_today, timezone=offset)
        self.assertIn("Next planned: 19:00", later["plan"])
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

    def test_adapt_today_plan_all_decisions_and_contract_compliance(self):
        plan = make_sample_plan()

        # 1. Green + quality -> execute with push & plan & 16h TTL
        meta_go, card_go = coach.adapt_today_plan(plan, make_morning_facts(level="green", date="2026-12-02"))
        self.assertEqual(meta_go["decision"], "execute")
        self.assertEqual(card_go["state"], "push")
        self.assertEqual(card_go["headline"], "TEMPO 20M")
        self.assertEqual(card_go["plan"], "10min WU + 20min @ 4:40-4:50 + 10min CD")
        self.assertEqual(card_go["expires_in_min"], 960)
        assert_card_matches_contract(self, card_go)

        # 2. Yellow + quality -> downgrade to easy_fallback
        meta_swap, card_swap = coach.adapt_today_plan(
            plan,
            make_morning_facts(
                level="yellow",
                reasons=[{"signal": "sleep_below_need", "level": "yellow", "ratio": 0.8}],
                sleep_min=370,
                date="2026-12-02",
            ),
        )
        self.assertEqual(meta_swap["decision"], "downgrade")
        self.assertEqual(card_swap["state"], "easy")
        self.assertEqual(card_swap["headline"], "SWAP TO EASY")
        self.assertIn("35m easy <142 bpm", card_swap["plan"])
        assert_card_matches_contract(self, card_swap)

        # 3. Red + multiple signals (is_rest) + quality -> skip & rest with notify
        meta_skip, card_skip = coach.adapt_today_plan(
            plan,
            make_morning_facts(
                level="red",
                reasons=[
                    {"signal": "hrv_below_balanced_range", "level": "red", "value": 55, "balanced_low": 65},
                    {"signal": "resting_hr_above_7d_avg", "level": "red", "diff": 6},
                ],
                hrv_last=55,
                rhr_today=54,
                date="2026-12-02",
            ),
        )
        self.assertEqual(meta_skip["decision"], "skip")
        self.assertEqual(card_skip["state"], "rest")
        self.assertEqual(card_skip["headline"], "SKIP & REST")
        self.assertIsNotNone(card_skip.get("notify"))
        assert_card_matches_contract(self, card_skip)

        # 4. Planned rest day
        meta_rest, card_rest = coach.adapt_today_plan(plan, make_morning_facts(level="green", date="2026-12-03"))
        self.assertEqual(meta_rest["decision"], "rest_day")
        self.assertEqual(card_rest["headline"], "REST DAY")
        self.assertEqual(card_rest["plan"], "Off today. Walk or mobility 15m")
        assert_card_matches_contract(self, card_rest)

        # 5. Date not in plan -> returns None (pure recovery fallback)
        self.assertIsNone(coach.adapt_today_plan(plan, make_morning_facts(level="green", date="2026-12-10")))

    def test_zht_and_zhs_step_rendering_and_plan_adaptation(self):
        plan = make_sample_plan()
        tempo_sess = plan["sessions"][2]
        self.assertEqual(
            coach.render_session_watch_plan(tempo_sess, lang="zht"),
            "10分暖 + 20分@4:40-4:50 + 10分收",
        )
        self.assertEqual(
            coach.render_session_watch_plan(plan["sessions"][4], lang="zhs"),
            "10分暖 + 4x1k@4:25(2分慢跑) + 5分收",
        )

        # Traditional Chinese execute, downgrade, skip, rest_day, and planned activity
        _, card_zht_go = coach.adapt_today_plan(plan, make_morning_facts(level="green", date="2026-12-02"), lang="zht")
        self.assertEqual(card_zht_go["plan"], "10分暖 + 20分@4:40-4:50 + 10分收")
        self.assertIn("綠燈", card_zht_go["sub"])
        assert_card_matches_contract(self, card_zht_go)

        _, card_zht_swap = coach.adapt_today_plan(
            plan,
            make_morning_facts(level="yellow", reasons=[{"signal": "sleep_below_need", "level": "yellow", "ratio": 0.8}], sleep_min=360, date="2026-12-02"),
            lang="zht",
        )
        self.assertEqual(card_zht_swap["headline"], "改輕鬆跑")
        assert_card_matches_contract(self, card_zht_swap)

        _, card_zhs_skip = coach.adapt_today_plan(
            plan,
            make_morning_facts(
                level="red",
                reasons=[
                    {"signal": "hrv_below_balanced_range", "level": "red", "value": 55, "balanced_low": 65},
                    {"signal": "resting_hr_above_7d_avg", "level": "red", "diff": 6},
                ],
                hrv_last=55,
                rhr_today=54,
                date="2026-12-02",
            ),
            lang="zhs",
        )
        self.assertEqual(card_zhs_skip["headline"], "停练休息")
        self.assertIsNotNone(card_zhs_skip.get("notify"))
        assert_card_matches_contract(self, card_zhs_skip)

        _, card_zht_rest = coach.adapt_today_plan(plan, make_morning_facts(level="green", date="2026-12-03"), lang="zht")
        self.assertEqual(card_zht_rest["headline"], "休息日")
        assert_card_matches_contract(self, card_zht_rest)

        act_facts = {
            "date": "2026-12-02",
            "activity": {"type": "running", "minutes": 42, "avg_hr": 162, "training_load": 96},
        }
        act_card_zht = coach.build_planned_activity_card(act_facts, plan, lang="zht")
        self.assertEqual(act_card_zht["state"], "payoff")
        self.assertEqual("跑步已記錄", act_card_zht["headline"])
        assert_card_matches_contract(self, act_card_zht)


class CoachCliIntegrationTests(unittest.TestCase):
    def _run_cli(self, argv, env_overrides=None, garmin_factory=None, bridge_factory=None):
        buf = io.StringIO()
        env = dict(os.environ)
        env.pop("GARMIN_COACH_PLAN", None)
        if env_overrides:
            env.update(env_overrides)
        with mock.patch.dict(os.environ, env, clear=True), contextlib.redirect_stdout(buf):
            code = brief.main(argv, garmin_factory=garmin_factory, bridge_factory=bridge_factory)
        return code, json.loads(buf.getvalue())

    def test_cli_validate_reports_malformed_steps(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp) / "plan.json"
            for step, field in (
                ({"duration_min": "ten"}, "duration_min"),
                ({"kind": "repeat", "repetitions": "two", "steps": [{"duration_sec": 30}]}, "repetitions"),
                ({"distance_m": 400, "target": {"kind": "pace", "low_sec_per_km": "fast", "high_sec_per_km": 300}}, "target.low_sec_per_km"),
            ):
                with self.subTest(step=step):
                    session = {"date": "2026-12-01", "sport": "run", "title": "Run", "intensity": "easy", "steps": [step]}
                    path.write_text(json.dumps({"sessions": [session]}), encoding="utf-8")
                    code, out = self._run_cli(["coach", "validate", "--plan", str(path)])
                    self.assertEqual(code, 2)
                    self.assertEqual(out["status"], "invalid_plan")
                    self.assertIn(f"sessions[0].steps[0].{field}", out["reason"])

    def test_cli_coach_validate_history_and_reconcile(self):
        with tempfile.TemporaryDirectory() as tmp:
            plan_path = pathlib.Path(tmp) / "plan.json"
            plan_path.write_text(json.dumps(make_sample_plan()), encoding="utf-8")

            # Offline validate needs no Garmin key or TZ
            code, out = self._run_cli(["coach", "validate", "--plan", str(plan_path)])
            self.assertEqual(code, 0)
            self.assertEqual(out["status"], "ok")
            self.assertEqual(len(out["sessions"]), 5)

            # History + reconcile using FixtureGarmin
            fixture_path = pathlib.Path(tmp) / "fixture.json"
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

    def test_morning_post_with_and_without_plan(self):
        class FakeBridge:
            token = "synthetic"

            def __init__(self):
                self.posted = []

            def status(self):
                return {"slot_revisions": {"day": 0, "morning": 0, "bedtime": 0}, "card_contract": 2, "activity_receipts": [], "paired": True, "cards": {}, "checkins": {}}

            def put_card(self, slot, card):
                self.posted.append((slot, card))
                return {"ver": len(self.posted)}

            def check_in(self, slot, for_date, result, reason=None):
                return {"ok": True}

        fixture = ROOT / "tests/fixture_sample.json"
        with tempfile.TemporaryDirectory() as tmp:
            # Build a plan matching fixture_sample.json's morning date
            sample_data = json.loads(fixture.read_text(encoding="utf-8"))
            sample_date = sample_data["hrv"]["hrvSummary"]["calendarDate"]
            plan = make_sample_plan()
            plan["sessions"] = [
                {
                    "date": sample_date,
                    "sport": "run",
                    "intensity": "quality",
                    "title": "Tempo 20m",
                    "duration_min": 40,
                    "watch_plan": "10m WU + 20m @ 4:40-4:50 + 10m CD",
                    "easy_fallback": "35m easy <142 bpm",
                }
            ]
            plan_path = pathlib.Path(tmp) / "plan.json"
            plan_path.write_text(json.dumps(plan), encoding="utf-8")

            # 1. With --plan -> card carries 'plan' and today_plan is attached
            fb1 = FakeBridge()
            code1, out1 = self._run_cli(
                ["morning", "--post", "--coach-detail", "Run easy today.", "--coach-plan", "35m easy", "--plan", str(plan_path), "--tz", "Asia/Taipei", "--now", f"{sample_date}T08:00:00+08:00"],
                env_overrides={"GARMIN_BRIEF_FIXTURE": str(fixture)},
                bridge_factory=lambda: fb1,
            )
            self.assertEqual(code1, 0)
            self.assertEqual(out1["planned_sessions"], plan["sessions"])
            self.assertEqual(len(fb1.posted), 1)
            self.assertIn("plan", fb1.posted[0][1])
            assert_card_matches_contract(self, fb1.posted[0][1])

            # 2. Without --plan (and GARMIN_COACH_PLAN pointing to non-existent file) -> recovery-only card, no 'plan'
            fb2 = FakeBridge()
            code2, out2 = self._run_cli(
                ["morning", "--post", "--coach-detail", "Walk after lunch.", "--tz", "Asia/Taipei", "--now", f"{sample_date}T08:00:00+08:00"],
                env_overrides={
                    "GARMIN_BRIEF_FIXTURE": str(fixture),
                    "GARMIN_COACH_PLAN": str(pathlib.Path(tmp) / "missing.json"),
                },
                bridge_factory=lambda: fb2,
            )
            self.assertEqual(code2, 0)
            self.assertNotIn("today_plan", out2)
            self.assertNotIn("plan", fb2.posted[0][1])

            # 3. Activity --post --plan produces planned post-workout card
            fb3 = FakeBridge()
            act_fixture = pathlib.Path(tmp) / "act_fixture.json"
            act_fixture.write_text(json.dumps({
                "activities": [
                    {
                        "activityId": 99,
                        "activityName": "Tempo Run",
                        "startTimeLocal": f"{sample_date} 18:30:00",
                        "activityType": {"typeKey": "running"},
                        "duration": 2520,
                        "elapsedDuration": 2520,
                        "distance": 8200,
                        "averageHR": 164,
                        "activityTrainingLoad": 98,
                    }
                ]
            }), encoding="utf-8")
            code3, out3 = self._run_cli(
                ["activity", "--post", "--activity-id", "99", "--coach-detail", "Cool down.", "--plan", str(plan_path), "--tz", "Asia/Taipei", "--now", f"{sample_date}T19:20:00+08:00"],
                env_overrides={"GARMIN_BRIEF_FIXTURE": str(act_fixture)},
                bridge_factory=lambda: fb3,
            )
            self.assertEqual(code3, 0)
            self.assertIn("planned_session", out3)
            self.assertEqual(fb3.posted[0][1]["headline"], "RUN LOGGED")
            self.assertIn("42min vs 40min plan", fb3.posted[0][1]["sub"])
            assert_card_matches_contract(self, fb3.posted[0][1])


if __name__ == "__main__":
    unittest.main()
