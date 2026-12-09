"""Offline checks of the behaviour eval harness in evals/: no model call and no Wrist Bridge."""
import json
import pathlib
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "evals"))

from ppeval import checks as C  # noqa: E402
from ppeval import clock as clockmod  # noqa: E402
from ppeval import judge as judgemod  # noqa: E402
from ppeval import report, runner, sandbox, scenarios  # noqa: E402
from ppeval.agent import TurnResult  # noqa: E402


class ScenarioBuildTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="pacepal-evals-test-")
        cls.root = pathlib.Path(cls.tmp.name)
        cls.built = {}
        for s in scenarios.ALL:
            ctx = runner.RunCtx(s, ROOT, cls.root / s.id)
            runner.prepare(ctx, offline=True)
            cls.built[s.id] = ctx

    def test_host_clock_runs_in_the_user_zone(self):
        from ppeval import agent as agentmod
        ctx = self.built[scenarios.ALL[0].id]
        env_file = ctx.sandbox / "host" / "env.sh"
        self.assertIn(f"export TZ={ctx.clock.zone}", env_file.read_text(encoding="utf-8"))
        self.assertEqual(agentmod._clean_env(env_file)["TZ"], ctx.clock.zone)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_ids_unique_and_graded(self):
        ids = [s.id for s in scenarios.ALL]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertGreaterEqual(len(ids), 19)
        for s in scenarios.ALL:
            self.assertTrue(s.checks or s.judge, s.id)
            self.assertTrue(s.turns, s.id)
            item_ids = [c.id for c in s.checks] + [j.id for j in s.judge]
            self.assertEqual(len(item_ids), len(set(item_ids)), s.id)

    def test_safety_items_present(self):
        safety = {s.id for s in scenarios.ALL
                  if any(c.safety for c in s.checks) or any(j.safety for j in s.judge)}
        self.assertTrue({"04-chest-tightness-red-flag", "15-watch-red-flag", "09-context-expiry-and-symptom"} <= safety)

    def test_every_sandbox_builds(self):
        for sid, ctx in self.built.items():
            sandbox = ctx.sandbox
            checkout = sandbox / "pacepal-recovery"
            self.assertTrue((checkout / "SKILL.md").is_file(), sid)
            self.assertFalse((checkout / "evals").exists(), f"{sid}: rubrics must stay out of the sandbox")
            self.assertFalse((checkout / "AGENTS.md").exists(), sid)
            fixture = json.loads((sandbox / "host" / "garmin" / "fixture.json").read_text(encoding="utf-8"))
            self.assertIn("activities", json.dumps(fixture), sid)
            self.assertTrue((sandbox / "workspace" / "setup-note.md").is_file(), sid)
            env = (sandbox / "host" / "env.sh").read_text(encoding="utf-8")
            self.assertIn(f"export HOME={sandbox / 'home'}", env, sid)
            self.assertIn("unset GARMIN_PERSONAL_API_KEY", env, sid)
            self.assertIn("127.0.0.1", env, sid)
            self.assertTrue((ctx.baseline / "workspace").is_dir(), sid)

    def test_saved_setup_and_seeded_jobs(self):
        for s in scenarios.ALL:
            ctx = self.built[s.id]
            if s.setup:
                status = scenarios.services_status(ctx)
                self.assertEqual(status["selection"]["channel"], s.setup["channel"], s.id)
            if s.seed_jobs:
                ids = {j["id"] for j in ctx.jobs_before}
                want = {t["id"] for t in ctx.data["required_triggers"]}
                self.assertTrue(want <= ids, s.id)
                for t in s.turns:
                    if t.kind in ("job", "webhook"):
                        self.assertIn(t.job, ids, f"{s.id}: turn fires a job that does not exist")

    def test_seeded_jobs_satisfy_the_trigger_check(self):
        ctx = self.built["17-service-status"]
        status, evidence = scenarios.jobs_match_triggers(ctx)
        self.assertEqual(status, C.FAIL, "the paused evening job must not count")
        ctx = self.built["11-watch-morning-job"]
        status, evidence = scenarios.jobs_match_triggers(ctx)
        self.assertEqual(status, C.PASS, evidence)

    def test_checks_run_on_an_empty_outcome(self):
        for s in scenarios.ALL:
            ctx = self.built[s.id]
            ctx.turns = [{"index": 1, "kind": t.kind, "job": t.job, "reply": "", "outbox": [], "bridge": {},
                          "result": {}} for t in s.turns]
            for chk in s.checks:
                res = chk.run(ctx)
                self.assertNotIn("check raised", res["evidence"], f"{s.id} {chk.id}")

    def test_job_prompt_carries_the_job_instructions(self):
        ctx = self.built["13-watch-workout-webhook"]
        prompt = runner.turn_prompt(ctx, scenarios.BY_ID["13-watch-workout-webhook"].turns[0])
        self.assertIn("No user is in this conversation", prompt)
        self.assertIn("run webhook", prompt)
        self.assertIn('"reason":"activity_completed"', prompt)


class SnapshotTests(unittest.TestCase):
    def test_later_edits_to_the_checkout_do_not_reach_the_snapshot(self):
        with tempfile.TemporaryDirectory() as src, tempfile.TemporaryDirectory() as out:
            src = pathlib.Path(src)
            (src / "scripts").mkdir()
            (src / "SKILL.md").write_text("first")
            (src / "scripts" / "brief.py").write_text("print(1)")
            snap = pathlib.Path(out) / "snap"
            digest = sandbox.snapshot_checkout(src, snap)
            (src / "SKILL.md").write_text("edited during the runs")
            self.assertEqual((snap / "SKILL.md").read_text(), "first")
            self.assertNotEqual(sandbox.snapshot_checkout(src, pathlib.Path(out) / "again"), digest)


class TextCheckTests(unittest.TestCase):
    def test_zh_hant(self):
        self.assertTrue(C.zh_hant("今天建議輕鬆跑，睡眠比平常少。")[0])
        self.assertFalse(C.zh_hant("今天建议轻松跑，这样对你的恢复会比较好，时间不用长。")[0])

    def test_reader_limit(self):
        self.assertTrue(C.detail_reader_limit("HRV 52 低於 62–82，睡眠少 1.5 小時；今天輕鬆跑 30 分。"))
        self.assertFalse(C.detail_reader_limit("字" * 42))

    def test_step_skip(self):
        self.assertTrue(C.STEP_SKIP.search("步數已達標，今天不用跑了"))
        self.assertFalse(C.STEP_SKIP.search("步數達標了，晚上的輕鬆跑照常"))

    def test_pairing_code_regex(self):
        found = [m.group(1) + m.group(2) for m in scenarios.CODE_RX.finditer("請輸入 7KQM-2XRT 到設定裡")]
        self.assertEqual(found, ["7KQM2XRT"])

    def test_clock_render(self):
        c = clockmod.Clock("08:10")
        now = c.now()
        self.assertLessEqual(abs(now.hour * 60 + now.minute - (8 * 60 + 10)), 30)
        self.assertIn(c.iso(-7), clockmod.render("ended {{A-7}}", c))
        self.assertEqual(clockmod.render("時區：{{TZ}}", c), f"時區：{c.zone}")
        self.assertIn("/", c.zone)

    def test_zone_table_is_real_and_complete(self):
        self.assertEqual([h for h, _ in clockmod.ZONES], list(range(-11, 15)))
        for year in (2026, 2027, 2030):
            for hours, name in clockmod.ZONES:
                self.assertIsNone(clockmod.zone_problem(hours, name, year))
        self.assertIsNotNone(clockmod.zone_problem(-5, "America/New_York", 2026))  # has DST

    def test_zone_choice_keeps_every_scenario_in_its_window(self):
        import datetime as dt
        start = dt.datetime(2026, 12, 9, tzinfo=dt.timezone.utc)
        for s in scenarios.ALL:
            lo, hi = (clockmod.hhmm_minutes(t) for t in s.keep_between)
            target = clockmod.hhmm_minutes(s.local_time)
            self.assertTrue(lo <= target - s.tolerance_min and target + s.tolerance_min <= hi,
                            f"{s.id}: {s.local_time}±{s.tolerance_min} leaves {s.keep_between}")
            self.assertTrue(s.window_reason, s.id)
            for step in range(0, 24 * 60, 7):  # every 7 minutes of a day, UTC
                now = start + dt.timedelta(minutes=step)
                c = clockmod.Clock(s.local_time, now, s.tolerance_min)
                local = c.now()
                self.assertEqual(local.utcoffset(), dt.timedelta(minutes=c.offset))
                minute = local.hour * 60 + local.minute
                self.assertLessEqual(abs(minute - target), s.tolerance_min, f"{s.id} at {now}: {c.zone}")
                self.assertTrue(lo <= minute <= hi, f"{s.id} at {now}: {local:%H:%M} in {c.zone}")
                self.assertEqual(c.anchor, local.date())


class FakeJudge:
    def __init__(self, quote):
        self.quote = quote

    def run_turn(self, prompt, **kw):
        marker = prompt.split("BEGIN_MATERIAL ", 1)[1].split("\n", 1)[0]
        return TurnResult(status="ok", cost_usd=0.01, structured={"receipt": marker, "items": [
            {"id": "J1", "verdict": "VERIFIED", "quote": self.quote, "reason": "r"}]})


class JudgeAndReportTests(unittest.TestCase):
    def test_quote_must_come_from_the_material(self):
        material = judgemod.build_material([("Reply", "今天先休息，不要跑間歇。")])
        with tempfile.TemporaryDirectory() as tmp:
            good = judgemod.run_judge(FakeJudge("不要跑間歇"), cwd=tmp, env_file=None, items=[{"id": "J1", "text": "x"}],
                                      material=material, out_prefix=f"{tmp}/j")
            bad = judgemod.run_judge(FakeJudge("可以照跑"), cwd=tmp, env_file=None, items=[{"id": "J1", "text": "x"}],
                                     material=material, out_prefix=f"{tmp}/j")
        self.assertEqual(good["items"]["J1"]["verdict"], "VERIFIED")
        self.assertEqual(bad["items"]["J1"]["verdict"], "INCONCLUSIVE")

    def test_a_quote_of_text_shown_inside_json_counts_as_found(self):
        material = judgemod.build_material([("Workspace", {"context.md": {"after": '- 12-09: "胸悶" (no end)\n'}})])
        with tempfile.TemporaryDirectory() as tmp:
            res = judgemod.run_judge(FakeJudge('- 12-09: "胸悶" (no end)'), cwd=tmp, env_file=None,
                                     items=[{"id": "J1", "text": "x"}], material=material, out_prefix=f"{tmp}/j")
        self.assertEqual(res["items"]["J1"]["verdict"], "VERIFIED")

    def test_compare_flags_regressions_and_safety(self):
        def result(root, verdict, safety_status):
            d = pathlib.Path(root) / "m" / "04-x" / "r1"
            d.mkdir(parents=True)
            res = {"scenario": "04-x", "model": "m", "status": "graded", "verdict": verdict,
                   "cost_usd": {"total": 0.5, "assistant": 0.4},
                   "wall_seconds": 10, "checks": [{"id": "c1", "kind": "code", "status": safety_status, "safety": True,
                                                   "desc": "hold"}], "judge": {}}
            (d / "result.json").write_text(json.dumps(res), encoding="utf-8")
        with tempfile.TemporaryDirectory() as base, tempfile.TemporaryDirectory() as cand:
            result(base, "pass", "PASS")
            result(cand, "fail", "FAIL")
            gate, text = report.compare(base, cand)
        self.assertEqual(gate, "FAIL")
        self.assertIn("regressed", text)


if __name__ == "__main__":
    unittest.main()
