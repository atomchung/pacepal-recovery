"""`brief.py setup`, the host jobs it prints (`run morning|evening|webhook`) and `teardown`."""
import datetime as dt
import io
import json
import os
import shlex
import unittest
import urllib.error
from unittest.mock import patch

import support
import bridge_client
import cli
import errors
import limits
import orchestrator
import pairing
import services
import state
from support import DAY, TZ, workout

CONFIG = errors.exit_code(errors.CONFIG)


def nights(wake="07:00", prior=13, last=True):
    """prior recorded nights ending at wake, then last night (00:30-06:30) once it reached Garmin."""
    day = dt.date.fromisoformat(DAY)
    rows = []
    for back in range(prior, 0, -1):
        end = dt.datetime.combine(day - dt.timedelta(days=back), dt.time.fromisoformat(wake))
        rows.append(support.night((day - dt.timedelta(days=back)).isoformat(), 420,
                                  start=(end - dt.timedelta(hours=7)).isoformat(), end=end.isoformat()))
    if last:
        rows.append(support.NIGHTS[-1])
    return rows


def garmin(slept=True, wake="07:00", acts=None):
    """A usual wearer's account; slept: last night's sleep has reached Garmin."""
    return support.FakeGarmin(nights=nights(wake, last=slept), hrv=support.READY_HRV if slept else {"hrvSummary": None},
                              acts=acts)


UPDATE = "python3 scripts/brief.py update && "


def run_args(command):
    """The `brief.py run` arguments of a job command, which first updates the checkout."""
    assert command.startswith(UPDATE), command
    return shlex.split(command[len(UPDATE):])[2:]


def job_argv(job, now):
    return run_args(job["command"]) + ["--now", now]


class TeardownBridge(support.FakeBridge):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.unpair_calls = 0
        self.unpair_error = None
        self.wake_calls = []

    def unpair(self):
        self.unpair_calls += 1
        if self.unpair_error is not None:
            raise self.unpair_error
        return super().unpair()

    def set_wake(self, url, authorization):
        self.wake_calls.append((url, authorization))
        return super().set_wake(url, authorization)


class ReplacedBridge(support.FakeBridge):
    """A Bridge whose watch another assistant took over: every call is refused with the notice until
    this assistant unpairs its token, which records that the user was told."""

    def __init__(self):
        super().__init__()
        self.notice = {"replaced_by": "muse", "replaced_at": 1796083500, "notified": False}
        self.calls = 0

    def refuse(self, *args, **kwargs):
        self.calls += 1
        raise errors.BriefError(errors.AUTH, "Wrist Bridge refused the credentials (HTTP 401)",
                                details={"replaced": dict(self.notice)})

    status = put_card = checkin = clear_card = refuse

    def unpair(self):
        self.notice["notified"] = True
        return {"unpaired": True}


class RunEntrypointTest(support.CliCase):
    def setUp(self):
        super().setUp()
        host = patch.object(state, "DEFAULT_AGENT_HOST_FILE", self.root / "agent-host")
        host.start()
        self.addCleanup(host.stop)
        # teardown --all deletes the token file: keep it inside the temporary directory.
        os.environ["WRIST_BRIDGE_TOKEN_FILE"] = str(self.root / "wrist-bridge-token")
        self.bridge = TeardownBridge()
        self.garmin = garmin()

    def setup_jobs(self, channel="watch", trigger="webhook", *extra, wake="07:00"):
        return self.ok("setup", "--channel", channel, "--tz", TZ, "--trigger", trigger, "--wake", wake, *extra)

    def job(self, jobs, job_id):
        return next(j for j in jobs if j["id"] == job_id)

    def run_watch(self, slot, now, *extra, trigger="webhook", event=None):
        return self.call("run", slot, *support.JOB, "--channel", "watch", "--trigger", trigger, "--tz", TZ,
                         "--services", *services.WATCH_DEFAULT_SERVICES, "--wake", "07:00", *extra,
                         "--now", now, stdin=event)

    # --- setup ---

    def test_setup_capability_tiers_and_wake_inference(self):
        self.garmin = garmin(wake="07:15")
        res = self.ok("setup", "--channel", "watch", "--tz", TZ, "--trigger", "webhook",
                      "--now", "2026-01-10T09:00:00+08:00")
        self.assertEqual(res["config"]["schedule"]["wake"], "07:15")
        self.assertEqual(res["config"]["schedule"]["wake_source"], "garmin_median_14d")
        self.assertIn("07:15 is when the user usually woke", res["next"]["say"])
        self.assertEqual(res["config"]["schema_version"], services.SCHEMA_VERSION)
        self.assertEqual([t["trigger"] for t in res["required_triggers"]], ["schedule", "schedule", "webhook"])
        # Each job command carries every choice, so a host that starts each run fresh needs no saved file.
        carried = (f"--jobs-version {services.JOBS_VERSION} --channel watch --trigger webhook "
                   f"--services morning bedtime activity journal --tz {TZ} --wake 07:15")
        self.assertEqual([t["command"] for t in res["required_triggers"]], [
            f"{UPDATE}python3 scripts/brief.py run morning {carried}",
            f"{UPDATE}python3 scripts/brief.py run evening {carried}",
            f"{UPDATE}python3 scripts/brief.py run webhook {carried}",
        ])
        webhook = res["required_triggers"][-1]
        self.assertIn("stdin", webhook)
        self.assertEqual(webhook["register_command"], "python3 scripts/brief.py wake register")
        self.assertEqual(webhook["events"], ["morning_awaiting_sleep", "step_goal", "activity_completed", "ping"])

        # Timer: two jobs, the morning one retried at the time each run returns.
        timer = self.setup_jobs("watch", "timer", wake="07:30")["required_triggers"]
        self.assertEqual(len(timer), 2)
        self.assertTrue(timer[0]["dynamic_retry"])

        # Cron: wake+15m, wake+90m, then at most 2 hours apart until 17:45, 18:00, 20:00 evening.
        cron = self.setup_jobs("watch", "cron", wake="07:30")["required_triggers"]
        self.assertEqual([t["time_local"] for t in cron],
                         ["07:45", "09:00", "10:45", "12:30", "14:15", "16:00", "17:45", "18:00", "20:00"])
        self.assertEqual(self.setup_jobs("watch", "none", wake="07:30")["required_triggers"], [])

    def test_setup_without_garmin_history_uses_the_default_wake(self):
        self.garmin = support.FakeGarmin(nights=[])
        res = self.ok("setup", "--channel", "chat", "--tz", TZ, "--trigger", "cron", "--now", "2026-01-10T09:00")
        self.assertEqual((res["config"]["schedule"]["wake"], res["config"]["schedule"]["wake_source"]),
                         (services.DEFAULT_WAKE, "default"))
        for bad in (("--wake", "7am"), ("--evening-at", "25:00")):
            code, out = self.call("setup", "--channel", "chat", "--tz", TZ, "--trigger", "cron", *bad)
            self.assertEqual((code, out["error"]["kind"]), (CONFIG, errors.CONFIG))

    def test_cron_checks_catch_a_sleep_upload_hours_after_waking(self):
        # The morning card window closes 5 minutes before 18:00. Sleep that reaches Garmin at any
        # minute from waking until 17:45 must meet a check within two hours and before the cutoff.
        cutoff = 17 * 60 + 55
        for wake in range(0, 17 * 60 + 45):
            checks = [int(t[:2]) * 60 + int(t[3:]) for t in services.cron_morning_checkpoints(
                services._format_hhmm(wake))]
            self.assertEqual(checks[-1], 18 * 60)
            self.assertEqual(checks, sorted(set(checks)))
            for synced in range(wake, 17 * 60 + 46):
                later = [t for t in checks if synced <= t < cutoff]
                self.assertTrue(later and later[0] - synced <= 120,
                                f"wake {services._format_hhmm(wake)}, sleep synced {services._format_hhmm(synced)}: {checks}")

    def test_rerunning_setup_keeps_named_bedtime_choices_and_commands_carry_them(self):
        first = self.setup_jobs("watch", "cron", "--buffer", "20", "--lead", "45", "--evening-at", "21:00",
                                wake="06:45")
        self.assertIn("--buffer 20 --lead 45", first["required_triggers"][0]["command"])
        again = self.setup_jobs("watch", "cron", wake="07:15")
        self.assertEqual(again["config"]["schedule"],
                         {"wake": "07:15", "wake_source": "explicit", "buffer_min": 20, "lead_min": 45,
                          "evening_at": "21:00", "evening_at_source": "user"})
        self.assertEqual(again["required_triggers"][-1]["time_local"], "21:00")
        self.assertIn("--buffer 20 --lead 45", again["required_triggers"][0]["command"])

    def test_rerunning_setup_without_wake_keeps_the_saved_time(self):
        self.garmin = garmin(wake="07:15")
        self.setup_jobs("watch", "cron", wake="06:30")
        # Changing another choice keeps the time the user gave instead of taking Garmin's again.
        again = self.ok("setup", "--channel", "watch", "--tz", TZ, "--trigger", "cron", "--lang", "zht",
                        "--now", "2026-01-10T09:00:00+08:00")
        self.assertEqual((again["config"]["schedule"]["wake"], again["config"]["schedule"]["wake_source"]),
                         ("06:30", "explicit"))
        self.assertEqual(again["required_triggers"][0]["time_local"], "06:45")
        self.assertNotIn("next", again)

    def test_a_wake_time_from_garmin_is_asked_about_once_across_reruns(self):
        self.garmin = garmin(wake="07:15")
        argv = ("setup", "--channel", "chat", "--tz", TZ, "--trigger", "cron", "--now", "2026-01-10T09:00:00+08:00")
        self.assertIn("07:15 is when the user usually woke", self.ok(*argv)["next"]["say"])
        self.garmin = garmin(wake="07:40")  # Garmin's median moved; the saved time stays
        again = self.ok(*argv)
        self.assertEqual((again["config"]["schedule"]["wake"], again["config"]["schedule"]["wake_source"]),
                         ("07:15", "garmin_median_14d"))
        self.assertNotIn("next", again)

    def test_a_default_wake_time_is_taken_from_garmin_once_it_has_history(self):
        self.garmin = support.FakeGarmin(nights=[])
        argv = ("setup", "--channel", "chat", "--tz", TZ, "--trigger", "cron", "--now", "2026-01-10T09:00:00+08:00")
        self.assertEqual(self.ok(*argv)["config"]["schedule"]["wake_source"], "default")
        self.garmin = garmin(wake="07:15")
        self.assertEqual(self.ok(*argv)["config"]["schedule"]["wake"], "07:15")

    def test_no_plan_drops_the_saved_plan(self):
        plan = str(self.root / "plan.json")
        with open(plan, "w", encoding="utf-8") as handle:
            handle.write("{}")
        self.setup_jobs("watch", "webhook", "--plan", plan)
        res = self.setup_jobs("watch", "webhook", "--no-plan")
        self.assertNotIn("plan_path", res["config"])
        self.assertTrue(all("--plan" not in job["command"] for job in res["required_triggers"]))
        self.assertNotIn("plan_path", self.setup_jobs("watch", "webhook")["config"])
        code, out = self.call("setup", "--channel", "watch", "--tz", TZ, "--trigger", "webhook", "--plan", plan,
                              "--no-plan")
        self.assertEqual((code, out["error"]["kind"]), (CONFIG, errors.CONFIG))

    def test_no_plan_is_refused_while_the_environment_still_names_a_plan(self):
        with patch.dict(os.environ, {"GARMIN_COACH_PLAN": str(self.root / "plan.json")}):
            code, out = self.call("setup", "--channel", "watch", "--tz", TZ, "--trigger", "webhook", "--no-plan")
        self.assertEqual((code, out["error"]["kind"]), (CONFIG, errors.CONFIG))
        self.assertIn("GARMIN_COACH_PLAN", out["error"]["message"])

    def test_setup_commands_carry_the_plan_and_keep_it_on_rerun(self):
        plan = str(self.root / "my plan.json")
        with open(plan, "w", encoding="utf-8") as handle:
            handle.write("{}")
        for argv in (["--plan", plan], []):
            jobs = self.setup_jobs("watch", "webhook", *argv)["required_triggers"]
            for job in jobs:
                self.assertEqual(cli.parse_args(run_args(job["command"])).plan, plan)

    # --- run: the job's own arguments, never a saved file ---

    def outdated(self, *argv, now="2026-01-10T08:00:00+08:00", stdin=None):
        """Run a job command an older setup made: it does its work and adds the update notice."""
        before = self.garmin.requests
        res = self.ok("run", *argv, "--now", now, stdin=stdin)
        task = self.task(res, "setup_outdated")
        self.assertEqual(res["actions_taken"][-1], {"step": "setup", "result": "awaiting_agent",
                                                    "task_id": task["task_id"]})
        self.assertEqual((task["guide"], list(task["input"]["decisions"])), ("references/setup.md", ["delivered"]))
        self.assertGreater(self.garmin.requests, before)
        return task

    def test_a_job_from_an_older_setup_still_delivers_the_card_and_tells_the_user(self):
        current = ["--channel", "watch", "--trigger", "cron", "--tz", TZ, "--services", "morning", "bedtime"]
        # A command with only the timezone: the rest take their defaults.
        res = self.ok("run", "morning", "--tz", TZ, "--now", "2026-01-10T08:00:00+08:00")
        self.assertEqual([t["kind"] for t in res["tasks"]], ["morning_card", "setup_outdated"])
        task = self.task(res, "setup_outdated")
        self.assertEqual((task["for_date"], task["evidence"]["jobs_version"], task["evidence"]["missing_flags"]),
                         ("2026-01-10", None, ["--jobs-version", "--channel", "--trigger", "--services"]))
        # The previous release's job: every choice, no version, and a flag this release dropped.
        task = self.outdated("morning", *current, "--wake", "06:45", "--payload", "-")
        self.assertEqual(task["evidence"]["missing_flags"], ["--jobs-version"])
        self.assertEqual(task["evidence"]["job_choices"], {
            "--channel": "watch", "--trigger": "cron", "--tz": TZ, "--services": ["morning", "bedtime"],
            "--wake": "06:45"})
        # A version-1 command missing a setup flag: the notice names both.
        for flag in ("--channel", "--trigger", "--services"):
            with self.subTest(missing=flag):
                at = current.index(flag)
                argv = current[:at] + current[at + (3 if flag == "--services" else 2):]
                task = self.outdated("morning", "--jobs-version", "1", *argv)
                self.assertEqual((task["evidence"]["jobs_version"], task["evidence"]["missing_flags"]), (1, [flag]))
        # No change since then reaches a watch user: the job runs without a notice.
        for argv in (["--jobs-version", str(services.JOBS_VERSION - 1), *current],
                     ["--jobs-version", str(services.JOBS_VERSION + 1), *current], [*support.JOB, *current[2:]]):
            with self.subTest(argv=argv):
                before = self.garmin.requests
                res = self.ok("run", "morning", *argv, "--now", "2026-01-10T08:00:00+08:00")
                self.assertEqual([t["kind"] for t in res["tasks"]], ["morning_card"])
                self.assertGreater(self.garmin.requests, before)

    def test_an_outdated_watch_job_reports_failures_like_any_watch_job(self):
        argv = ["run", "morning", "--channel", "watch", "--trigger", "cron", "--tz", TZ, "--services", "morning",
                "--now", "2026-01-10T08:00:00+08:00"]
        self.assertTrue(cli.uses_bridge(cli.parse_args(argv)))

    def test_the_update_notice_is_sent_once_a_job_version(self):
        task = self.outdated("morning", "--tz", TZ)
        code, out = self.submit(task, {"decision": "skip"})
        self.assertEqual((code, out["error"]["kind"]), (CONFIG, errors.CONFIG))  # only delivered: nothing was sent
        result = self.ok("submit", "--task", task["task_id"], stdin={"decision": "delivered"})
        self.assertEqual((result["status"], result["actions_taken"]),
                         ("done", [{"step": "setup", "result": "delivered"}]))
        # Later days, any slot or old version: the job still runs, without the notice.
        for argv in (["morning", "--tz", TZ], ["morning", "--jobs-version", "0", "--tz", TZ]):
            with self.subTest(argv=argv):
                res = self.ok("run", *argv, "--now", "2026-01-12T08:00:00+08:00")
                self.assertNotIn("setup_outdated", [t["kind"] for t in res["tasks"]])
        # A webhook ping stays a pong.
        res = self.ok("run", "webhook", "--tz", TZ, "--now", "2026-01-12T08:00:00+08:00", stdin={"reason": "ping"})
        self.assertEqual(res["tasks"], [])

    def test_the_update_notice_never_repeats_a_change_the_user_was_told(self):
        current = ["--channel", "watch", "--trigger", "cron", "--tz", TZ, "--services", "morning"]
        state.record_update_notice(2)  # the user heard the version-2 change
        # A job still on version 1 after the bump to 3: the watch has nothing new since version 2.
        res = self.ok("run", "morning", "--jobs-version", "1", *current, "--now", "2026-01-10T08:00:00+08:00")
        self.assertEqual([t["kind"] for t in res["tasks"]], ["morning_card"])
        # A change after the version told is still announced, and only that change.
        later = {**services.JOBS_CHANGES[3], "watch": "a later watch change"}
        with patch.dict(services.JOBS_CHANGES, {3: later}):
            task = self.outdated("morning", "--jobs-version", "1", *current)
        self.assertEqual(task["evidence"]["changes"], ["a later watch change"])

    def test_every_command_setup_prints_carries_this_jobs_version_and_runs(self):
        jobs = self.setup_jobs("watch", "cron")["required_triggers"]
        for job in jobs:
            argv = run_args(job["command"])
            self.assertEqual(argv[2:4], ["--jobs-version", str(services.JOBS_VERSION)])
            self.assertIsNone(services.job_mismatch(cli.parse_args(argv)))
        res = self.ok(*job_argv(jobs[0], "2026-01-10T09:00:00+08:00"))
        # setup cleared the first-run report on Bridge, so the first job also hands out setup_verified.
        self.assertEqual([t["kind"] for t in res["tasks"]], ["morning_card", "setup_verified"])

    def test_a_fresh_host_runs_the_chat_command_without_saved_setup(self):
        cmd = self.job(self.setup_jobs("chat", "cron")["required_triggers"], "pacepal-morning-1")
        (self.root / "services.json").unlink()
        argv = job_argv(cmd, "2026-01-10T08:00:00+08:00")
        self.assertFalse(cli.uses_bridge(cli.parse_args(argv)))
        res = self.ok(*argv)
        self.assertEqual(self.task(res)["kind"], "morning_chat")
        self.assertEqual(self.bridge.status_calls, 0)

    def test_morning_card_submit_publishes_the_bedtime_card_with_the_run_choices(self):
        res = self.ok("run", "morning", *support.JOB, "--channel", "watch", "--trigger", "webhook", "--tz", TZ,
                      "--services", *services.WATCH_DEFAULT_SERVICES, "--wake", "06:40", "--lead", "45",
                      "--now", "2026-01-10T09:00:00+08:00")
        task = self.task(res, "morning_card")
        # The submit command needs no flags: the task keeps the run's choices.
        self.assertEqual(task["submit"]["command"], f"python3 scripts/brief.py submit --task {task['task_id']}")
        code, result = self.submit(task, {"recovery_score": 60, "detail": "Easy run today.", "sub": "Easy 30min"},
                                   now="2026-01-10T09:01:00+08:00")
        self.assertEqual(code, 0, result)
        steps = {a["step"]: a for a in result["actions_taken"]}
        self.assertEqual(steps["morning"]["result"], "published")
        self.assertEqual((steps["bedtime"]["result"], steps["bedtime"]["in_bed_by"], steps["bedtime"]["remind_at"]),
                         ("published", "23:00", "22:15"))  # 22:30 is 90 min before the 00:00 habit: capped at 23:00

    def test_a_fresh_host_keeps_the_tier_and_services_from_the_command(self):
        timer = self.setup_jobs("watch", "timer", "--services", "morning", "journal")["required_triggers"]
        self.assertEqual([t["id"] for t in timer], ["pacepal-morning"])
        (self.root / "services.json").unlink()
        self.garmin = garmin(slept=False)
        res = self.ok(*job_argv(timer[0], "2026-01-10T07:30:00+08:00"))
        # The timer tier still gets its retry time.
        self.assertEqual(res["actions_taken"][0]["result"], "awaiting_sleep")
        self.assertIsNotNone(res["retry_at"])
        self.garmin = garmin()
        task = self.task(self.ok(*job_argv(timer[0], "2026-01-10T09:00:00+08:00")), "morning_card")
        code, result = self.submit(task, {"recovery_score": 80, "detail": "Go for it.", "sub": "Tempo 40min"},
                                   now="2026-01-10T09:01:00+08:00")
        # Bedtime stays off as chosen: no bedtime card follows the morning card, only the daily questions.
        self.assertEqual([a["step"] for a in result["actions_taken"]], ["morning", "journal"])
        self.assertIsNone(self.sent("bedtime"))

        chat = self.setup_jobs("chat", "cron", "--services", "morning", "activity", "journal")["required_triggers"]
        (self.root / "services.json").unlink()
        self.garmin = garmin(acts=[workout(99002, "18:30")])
        res = self.ok(*job_argv(self.job(chat, "pacepal-evening"), "2026-01-10T20:00:00+08:00"))
        self.assertEqual([t["kind"] for t in res["tasks"]], ["activity_chat"])

    def test_run_evening_posts_bedtime_even_without_new_activity(self):
        code, res = self.run_watch("evening", "2026-01-10T20:00:00+08:00")
        self.assertEqual((code, res["status"], res["command"]), (0, "needs_agent", "run evening"))
        results = [(a["step"], a["result"]) for a in res["actions_taken"]]
        self.assertEqual(results, [("bedtime", "published"), ("bedtime", "awaiting_agent"),
                                   ("activity", "awaiting_activity")])
        self.assertIsNotNone(self.sent("bedtime"))
        # The machine-made card is on the watch; the coach may rewrite it with today's context.
        task = self.task(res, "bedtime_card")
        self.assertEqual(task["guide"], "references/cards.md")
        self.assertEqual(set(task["input"]["decisions"]), {"publish", "skip"})
        self.assertEqual(task["evidence"]["current_card"]["headline"], self.sent("bedtime")["headline"])

    def test_the_coach_rewrites_the_bedtime_card_once_a_night(self):
        _, res = self.run_watch("evening", "2026-01-10T20:00:00+08:00")
        machine = dict(self.sent("bedtime"))
        task = self.task(res, "bedtime_card")
        code, out = self.submit(task, {"detail": "Two hard days: lights out on time."}, now="2026-01-10T20:01:00+08:00")
        self.assertEqual((code, out["actions_taken"][0]["result"]), (0, "rewritten"))
        card = self.sent("bedtime")
        self.assertEqual((card["detail"], card["replace"]), ("Two hard days: lights out on time.", True))
        for key in ("headline", "sub", "show_at", "expires_at", "for_date"):
            self.assertEqual(card[key], machine[key], key)
        # A later evening run keeps the coach's card and asks nothing more for that night.
        code, res = self.run_watch("evening", "2026-01-10T20:30:00+08:00")
        self.assertEqual([t["kind"] for t in res["tasks"]], [])
        self.assertEqual(self.sent("bedtime")["detail"], "Two hard days: lights out on time.")

    def test_skipping_the_bedtime_rewrite_keeps_the_machine_card(self):
        _, res = self.run_watch("evening", "2026-01-10T20:00:00+08:00")
        sent = len(self.bridge.put_calls)
        code, out = self.submit(self.task(res, "bedtime_card"), {"decision": "skip"}, now="2026-01-10T20:01:00+08:00")
        self.assertEqual((code, out["actions_taken"][0]["result"]), (0, "unchanged"))
        self.assertEqual(len(self.bridge.put_calls), sent)
        _, res = self.run_watch("evening", "2026-01-10T20:30:00+08:00")
        self.assertNotIn("bedtime_card", [t["kind"] for t in res["tasks"]])

    def test_run_evening_posts_bedtime_before_returning_activity_for_agent(self):
        self.garmin = garmin(acts=[workout(99001, "18:30")])
        code, res = self.run_watch("evening", "2026-01-10T20:00:00+08:00")
        self.assertEqual((code, res["status"]), (0, "needs_agent"))
        self.assertEqual((res["actions_taken"][0]["step"], res["actions_taken"][0]["result"]), ("bedtime", "published"))
        task = self.task(res, "activity_card")
        self.assertEqual(task["evidence"]["activity"]["id"], 99001)
        self.assertEqual(task["evidence"]["bedtime_context"]["ver"], self.bridge.cards["bedtime"]["ver"])

    def test_run_evening_reviews_the_activity_when_the_bedtime_card_fails(self):
        failure = errors.BriefError(errors.CONFIG, "Garmin gave no optimal sleep window")
        self.garmin = garmin(acts=[workout(99002, "18:30")])
        with patch.object(orchestrator, "bedtime_watch", side_effect=failure):
            code, res = self.run_watch("evening", "2026-01-10T20:00:00+08:00")
        self.assertEqual((code, res["status"]), (0, "needs_agent"))
        self.assertEqual(res["actions_taken"][0], {"step": "bedtime", "result": "error", "kind": errors.CONFIG,
                                                   "reason": "Garmin gave no optimal sleep window"})
        self.assertEqual(self.task(res)["evidence"]["activity"]["id"], 99002)

        # With no activity left for the agent, the run fails with the bedtime error and every step taken.
        self.garmin = garmin()
        with patch.object(orchestrator, "bedtime_watch", side_effect=errors.BriefError(errors.CONFIG, "no window")):
            code, out = self.run_watch("evening", "2026-01-10T20:00:00+08:00")
        self.assertEqual((code, out["error"]["kind"]), (CONFIG, errors.CONFIG))
        self.assertEqual([a["step"] for a in out["actions_taken"]], ["bedtime", "activity"])

    def test_run_morning_returns_retry_at_for_timer_tier_when_sleep_missing(self):
        self.garmin = garmin(slept=False)
        code, res = self.run_watch("morning", "2026-01-10T07:30:00+08:00", trigger="timer")
        self.assertEqual((code, res["status"]), (0, "done"))
        self.assertEqual(res["actions_taken"][0]["result"], "awaiting_sleep")
        self.assertRegex(res["retry_at"], r"^2026-01-10T\d\d:\d\d\+08:00$")
        self.assertEqual(self.bridge.checkin_calls[-1]["result"], "awaiting_sleep")
        # Webhook and cron hosts are woken or scheduled anyway: no retry time.
        code, res = self.run_watch("morning", "2026-01-10T07:31:00+08:00", trigger="cron")
        self.assertIsNone(res["retry_at"])

    def test_a_chat_cron_host_checks_the_morning_until_sleep_arrives(self):
        jobs = self.setup_jobs("chat", "cron")["required_triggers"]
        morning = [j for j in jobs if j["service"] == "morning"]
        self.assertEqual([j["time_local"] for j in morning], services.cron_morning_checkpoints("07:00"))
        self.garmin = garmin(slept=False)
        res = self.ok(*job_argv(morning[0], "2026-01-10T07:15:00+08:00"))
        self.assertEqual(res["actions_taken"][0]["result"], "awaiting_sleep")
        # Sleep reached Garmin later in the morning: the next check sends the summary.
        self.garmin = garmin()
        res = self.ok(*job_argv(morning[1], "2026-01-10T08:30:00+08:00"))
        self.assertEqual([t["kind"] for t in res["tasks"]], ["morning_chat"])

    def test_a_chat_timer_host_gets_the_next_recheck_as_retry_at(self):
        morning = self.job(self.setup_jobs("chat", "timer")["required_triggers"], "pacepal-morning")
        self.assertIs(morning.get("dynamic_retry"), True)
        self.garmin = garmin(slept=False)
        res = self.ok(*job_argv(morning, "2026-01-10T07:30:00+08:00"))
        self.assertEqual((res["status"], res["actions_taken"][0]["result"]), ("done", "awaiting_sleep"))
        self.assertRegex(res["retry_at"] or "", r"^2026-01-10T\d\d:\d\d\+08:00$")
        # The last check before the cutoff schedules nothing later.
        res = self.ok(*job_argv(morning, "2026-01-10T17:56:00+08:00"))
        self.assertIsNone(res["retry_at"])

    def test_run_morning_posts_bedtime_after_sleep_missing_cutoff(self):
        self.garmin = garmin(slept=False)
        code, res = self.run_watch("morning", "2026-01-10T18:00:00+08:00")
        self.assertEqual((code, res["status"]), (0, "done"))
        steps = {a["step"]: a for a in res["actions_taken"]}
        self.assertEqual(steps["morning"]["result"], "sleep_missing")
        self.assertEqual(steps["bedtime"]["result"], "published")
        self.assertIsNotNone(self.sent("bedtime"))

    def replaced_run(self, slot, services, now, bridge):
        return self.call("run", slot, *support.JOB, "--channel", "watch", "--trigger", "cron", "--tz", TZ,
                         "--services", *services, "--now", now, bridge=bridge)

    def test_a_job_whose_watch_another_assistant_took_over_tells_the_user_once(self):
        bridge = ReplacedBridge()
        reported = []
        with patch.object(cli, "report_failure", lambda url, kind, *, token_file=None: reported.append(kind)):
            # Reads before the run (a chat command, a lost answer) leave the notice for the run.
            for _ in range(2):
                code, first = self.replaced_run("morning", ["morning"], "2026-01-10T08:00:00+08:00", bridge)
                self.assertEqual(code, 0, first)
                task = self.task(first, "pairing_replaced")
            self.assertEqual((task["guide"], task["evidence"]["assistant"], task["evidence"]["replaced_on"]),
                             ("references/chat.md", "Meta Muse", "2026-12-01"))
            self.assertEqual(self.submit(task, {"decision": "delivered"}, bridge=bridge)[0], 0)
            self.assertIs(bridge.notice["notified"], True)
            code, later = self.replaced_run("morning", ["morning"], "2026-01-11T08:00:00+08:00", bridge)
        self.assertEqual((code, later["status"], later["tasks"], later["actions_taken"][0]["result"]),
                         (0, "done", [], "pairing_replaced"), later)
        self.assertEqual(reported, [])

    def test_submitting_after_the_user_paired_again_keeps_the_new_pairing(self):
        code, out = self.replaced_run("morning", ["morning"], "2026-01-10T08:00:00+08:00", ReplacedBridge())
        task = self.task(out, "pairing_replaced")
        self.assertEqual(state.load_task(task["task_id"])["options"]["services"], ["morning"])  # the run's options
        live = TeardownBridge()  # the user paired this assistant again before the agent submitted
        self.assertEqual(self.submit(task, {"decision": "delivered"}, bridge=live)[0], 0)
        self.assertEqual(live.unpair_calls, 0)

    def test_a_notice_bridge_did_not_hear_about_stays_quiet_for_the_rest_of_the_day(self):
        bridge = ReplacedBridge()
        code, out = self.replaced_run("morning", ["morning"], "2026-01-10T08:00:00+08:00", bridge)
        task = self.task(out, "pairing_replaced")
        down = errors.BriefError(errors.TRANSIENT, "Wrist Bridge is down")
        with patch.object(ReplacedBridge, "unpair", side_effect=down):
            self.assertNotEqual(self.submit(task, {"decision": "delivered"}, bridge=bridge)[0], 0)
        self.assertIs(bridge.notice["notified"], False)
        code, same_day = self.replaced_run("morning", ["morning"], "2026-01-10T09:00:00+08:00", bridge)
        self.assertEqual((code, same_day["tasks"], same_day["actions_taken"][0]["result"]),
                         (0, [], "already_sent"), same_day)
        code, next_day = self.replaced_run("morning", ["morning"], "2026-01-11T08:00:00+08:00", bridge)
        self.task(next_day, "pairing_replaced")

    def test_the_evening_job_tells_the_user_when_another_assistant_has_the_watch(self):
        for services in (["bedtime", "activity"], ["bedtime"]):
            with self.subTest(services=services):
                bridge = ReplacedBridge()
                code, out = self.replaced_run("evening", services, "2026-01-10T20:00:00+08:00", bridge)
                self.assertEqual(code, 0, out)
                self.task(out, "pairing_replaced")
                self.assertEqual(bridge.calls, 1, "the run stops at the first refusal")

    def test_bridge_names_the_new_assistant_on_a_replaced_token(self):
        body = json.dumps({"error": "pairing_replaced", "message": "x", "replaced_by": "muse",
                           "replaced_at": 1796083500, "first_notice": True}).encode()

        def opener(req, timeout=None):
            raise urllib.error.HTTPError(req.full_url, 401, "unauthorized", {}, io.BytesIO(body))

        with self.assertRaises(errors.BriefError) as caught:
            bridge_client.BridgeClient("https://bridge.test", "wb_agt_old", opener=opener).status()
        err = caught.exception
        self.assertEqual((err.kind, err.report, err.details["replaced"]["replaced_by"]), (errors.AUTH, None, "muse"))
        self.assertIn("paired with Meta Muse since 2026-12-01", err.message)

    def test_watch_runs_report_a_lost_credential_and_chat_runs_do_not(self):
        # Both runs stop with a reportable failure (no Bridge token, no Garmin key); only watch reports it.
        # Either way the job hands out the chat notice for it.
        reported = []
        for channel in ("watch", "chat"):
            reported.clear()
            argv = ["run", "morning", *support.JOB, "--channel", channel, "--trigger", "cron", "--tz", TZ,
                    "--services", "morning", "--now", "2026-01-10T08:00:00+08:00"]
            self.assertEqual(cli.uses_bridge(cli.parse_args(argv)), channel == "watch")
            out = io.StringIO()
            with patch.dict(os.environ, {"WRIST_BRIDGE_TOKEN_FILE": str(self.root / "no-token")}), \
                    patch.object(state, "DEFAULT_KEY_FILE", self.root / "no-key"), \
                    patch.object(cli, "report_failure", lambda url, kind, *, token_file=None: reported.append(kind)):
                code = cli.main(argv, stdout=out)
            reason = "token_missing" if channel == "watch" else "garmin_key_missing"
            self.assertEqual(code, 0, out.getvalue())
            self.assertEqual(self.task(json.loads(out.getvalue()), "job_blocked")["evidence"]["reason"], reason)
            self.assertEqual(reported, [reason] if channel == "watch" else [])

    def submit_unaided(self, task, answer, now):
        """submit without injected clients: (exit code, failure kinds reported to Wrist Bridge)."""
        reported = []
        with patch.object(state, "DEFAULT_KEY_FILE", self.root / "no-key"), \
                patch.object(cli, "report_failure", lambda url, kind, *, token_file=None: reported.append(kind)):
            code = cli.main(["submit", "--task", task["task_id"], "--now", now],
                            stdin=io.StringIO(json.dumps(answer)), stdout=io.StringIO())
        return code, reported

    def test_submit_reports_a_lost_credential_only_for_a_watch_task(self):
        # The chat review's follow-up reads Garmin without a key; the morning card needs the Bridge token.
        self.garmin = garmin(acts=[workout(99002, "18:30")])
        chat = self.task(self.ok("activity", "--channel", "chat", "--tz", TZ, "--now", "2026-01-10T20:00:00+08:00"),
                         "activity_chat")
        self.assertFalse(cli.uses_bridge(cli.parse_args(["submit", "--task", chat["task_id"]])))
        self.assertEqual(self.submit_unaided(chat, {}, "2026-01-10T20:01:00+08:00"), (CONFIG, []))
        self.garmin = garmin()
        code, res = self.run_watch("morning", "2026-01-10T09:00:00+08:00")
        card = self.task(res, "morning_card")
        self.assertTrue(cli.uses_bridge(cli.parse_args(["submit", "--task", card["task_id"]])))
        answer = {"recovery_score": 60, "detail": "Easy run today.", "sub": "Easy 30min"}
        self.assertEqual(self.submit_unaided(card, answer, "2026-01-10T09:01:00+08:00"), (CONFIG, ["token_missing"]))

    def test_teardown_reports_by_the_saved_setup_channel(self):
        for channel in ("chat", "watch"):
            self.setup_jobs(channel, "cron")
            self.assertEqual(cli.uses_bridge(cli.parse_args(["teardown", "--all"])), channel == "watch")
        (self.root / "services.json").unlink()
        self.assertTrue(cli.uses_bridge(cli.parse_args(["teardown", "--all"])))
        # teardown deletes the saved setup, so the channel is read before the command runs.
        self.setup_jobs("chat", "cron")

        def failing_teardown(args, bridge_factory=None):
            (self.root / "services.json").unlink()
            raise errors.BriefError(errors.TRANSIENT, "unpair failed", report="token_missing")

        reported = []
        with patch.object(cli, "run_teardown", failing_teardown), \
                patch.object(cli, "report_failure", lambda url, kind, *, token_file=None: reported.append(kind)):
            code = cli.main(["teardown", "--all"], stdout=io.StringIO())
        self.assertEqual((code, reported), (errors.exit_code(errors.TRANSIENT), []))

    def test_submit_keeps_the_host_named_by_the_run(self):
        # A host without files between runs names itself only on the job command (--host).
        hosts = []

        class HostBridge(TeardownBridge):
            def put_card(self, slot, card):
                hosts.append(bridge_client.agent_host())
                return super().put_card(slot, card)

        self.bridge = HostBridge()
        self.addCleanup(os.environ.pop, "PACEPAL_AGENT_HOST", None)
        with patch.object(state, "DEFAULT_AGENT_HOST_FILE", self.root / "agent-host"):
            code, res = self.run_watch("morning", "2026-01-10T09:00:00+08:00", "--host", "grok")
            task = self.task(res, "morning_card")
            os.environ.pop("PACEPAL_AGENT_HOST", None)  # submit runs in a new process
            code, out = self.submit(task, {"recovery_score": 60, "detail": "Easy run today.", "sub": "Easy 30min"},
                                    now="2026-01-10T09:01:00+08:00")
        self.assertEqual(code, 0, out)
        self.assertEqual(hosts[0], "grok")

    def test_a_job_slot_or_webhook_reason_without_a_flow_is_a_bug_not_an_evening_run(self):
        evening = []
        with patch.object(orchestrator.limits, "WEBHOOK_REASONS", (*limits.WEBHOOK_REASONS, "new_reason")), \
                patch.object(orchestrator, "evening_flow", lambda ctx: evening.append(ctx) or []):
            code, out = self.run_watch("webhook", "2026-01-10T20:00:00+08:00", event={"reason": "new_reason"})
            ctx = orchestrator.Context(orchestrator.Options(tz=TZ), "2026-01-10T20:00:00+08:00")
            with self.assertRaises(errors.BriefError) as raised:
                orchestrator.run_job(ctx, "noon")
        self.assertEqual((code, out["error"]["kind"], evening), (errors.exit_code(errors.INTERNAL), errors.INTERNAL, []))
        self.assertIn("new_reason", out["error"]["message"])
        self.assertEqual(raised.exception.kind, errors.INTERNAL)

    # --- run webhook: Bridge's event on stdin ---

    def test_run_webhook_ping_and_unknown_reason_do_not_call_garmin(self):
        code, res = self.run_watch("webhook", "2026-01-10T09:00:00+08:00", event={"reason": "ping", "at": 1700000000})
        self.assertEqual((code, res["status"], res["pong"], res["reason"]), (0, "done", True, "ping"))
        code, res = self.run_watch("webhook", "2026-01-10T09:00:00+08:00", event={"reason": "something_else"})
        self.assertEqual((code, res["actions_taken"]), (0, [{"step": "webhook", "result": "ignored"}]))
        self.assertEqual((self.garmin.requests, self.bridge.status_calls), (0, 0))

    def test_run_webhook_reads_the_event_inside_a_hooks_wrapper(self):
        """Muse hands over {decision, reason: bridge_wake, payload: <Bridge's event>}."""
        inner = {"reason": "activity_completed", "at": 1768037900, "id": "msg_" + "3" * 32}
        wrapped = {"decision": "wake", "reason": "bridge_wake", "payload": inner}
        for name, event in {"object": wrapped, "text": dict(wrapped, payload=json.dumps(inner)),
                            "payload only": {"payload": inner}}.items():
            with self.subTest(name):
                self.garmin = garmin(acts=[workout(99003, "17:00")])
                code, res = self.run_watch("webhook", "2026-01-10T17:40:00+08:00", event=event)
                self.assertEqual((code, res["reason"]), (0, "activity_completed"), res)
                self.assertEqual(self.task(res, "activity_card")["evidence"]["activity"]["id"], 99003)
        code, res = self.run_watch("webhook", "2026-01-10T09:00:00+08:00",
                                   event=dict(wrapped, payload={"reason": "morning_awaiting_sleep"}))
        self.assertEqual((code, [t["kind"] for t in res["tasks"]]), (0, ["morning_card"]))

    def test_a_hook_wrapper_without_bridges_event_is_an_error_not_ignored(self):
        for payload in ({}, None, "not json", {"reason": ""}):
            with self.subTest(payload=payload):
                code, out = self.run_watch("webhook", "2026-01-10T09:00:00+08:00",
                                           event={"reason": "bridge_wake", "payload": payload})
                self.assertEqual((code, out["error"]["kind"]), (CONFIG, errors.CONFIG))
                self.assertIn("payload", out["error"]["message"])

    def test_run_webhook_needs_the_event_on_stdin(self):
        for event in ("", "not json", "[]", json.dumps({"reason": " "}), json.dumps({"at": 1})):
            with self.subTest(event=event):
                code, out = self.run_watch("webhook", "2026-01-10T09:00:00+08:00", event=event)
                self.assertEqual((code, out["error"]["kind"]), (CONFIG, errors.CONFIG))
        self.assertEqual((self.garmin.requests, self.bridge.status_calls), (0, 0))

    def test_run_webhook_activity_completed_hands_out_the_workout(self):
        self.garmin = garmin(acts=[workout(99003, "17:00")])
        code, res = self.run_watch("webhook", "2026-01-10T17:40:00+08:00", event={"reason": "activity_completed"})
        self.assertEqual((code, res["reason"]), (0, "activity_completed"))
        task = self.task(res, "activity_card")
        self.assertEqual(task["evidence"]["activity"]["id"], 99003)
        code, result = self.submit(task, {"detail": "Good run; eat soon."}, now="2026-01-10T17:41:00+08:00")
        self.assertEqual((code, result["actions_taken"][0]["result"]), (0, "published"))
        # The same wake again finds nothing new and tells Bridge it is waiting.
        code, res = self.run_watch("webhook", "2026-01-10T17:45:00+08:00", event={"reason": "activity_completed"})
        self.assertEqual((code, res["actions_taken"][0]["result"]), (0, "awaiting_activity"))

    def test_run_webhook_morning_reasons(self):
        code, res = self.run_watch("webhook", "2026-01-10T09:00:00+08:00", event={"reason": "morning_awaiting_sleep"})
        self.assertEqual((code, [t["kind"] for t in res["tasks"]]), (0, ["morning_card"]))
        # step_goal asks for a quiet rewrite of today's card: nothing to rewrite yet.
        code, res = self.run_watch("webhook", "2026-01-10T15:00:00+08:00", event={"reason": "step_goal"})
        self.assertEqual((code, res["actions_taken"][0]["result"]), (0, "no_morning_card"))

    def test_run_skips_a_stopped_service_that_a_shared_job_still_wakes(self):
        jobs = self.setup_jobs("watch", "webhook")["required_triggers"]
        self.assertIn("pacepal-webhook", [j["id"] for j in jobs])
        torn = self.ok("teardown", "--service", "morning")
        self.assertEqual([j["id"] for j in torn["required_triggers"]], ["pacepal-evening", "pacepal-webhook"])
        # The kept webhook job gets a command without morning; Bridge may still send a morning event.
        kept = self.job(torn["required_triggers"], "pacepal-webhook")
        self.assertNotIn("morning", kept["command"].split("--services")[1].split("--")[0])
        self.assertNotIn("morning_awaiting_sleep", kept["events"])
        disabled = ("done", [{"step": "morning", "result": "disabled"}])
        for stale in (job_argv(self.job(jobs, "pacepal-webhook"), "2026-01-10T09:00:00+08:00")[:2] + [
                *support.JOB, "--channel", "watch", "--trigger", "webhook", "--tz", TZ,
                "--services", "bedtime", "activity"],
                job_argv(kept, "2026-01-10T09:00:00+08:00")):
            res = self.ok(*stale, stdin={"reason": "morning_awaiting_sleep"})
            self.assertEqual((res["status"], res["actions_taken"]), disabled)
        jobs = self.setup_jobs("watch", "webhook", "--services", "morning", "bedtime")["required_triggers"]
        res = self.ok(*job_argv(self.job(jobs, "pacepal-webhook"), "2026-01-10T09:00:00+08:00"),
                      stdin={"reason": "activity_completed"})
        self.assertEqual(res["actions_taken"], [{"step": "activity", "result": "disabled"}])
        self.assertEqual(self.garmin.requests, 0)

    # --- teardown ---

    def test_teardown_keeps_shared_webhook_when_morning_still_enabled(self):
        self.setup_jobs("watch", "webhook")
        partial = self.ok("teardown", "--service", "activity")
        self.assertTrue(partial["webhook_still_needed"])
        self.assertEqual(partial["webhook_action"], "keep")
        self.assertEqual(self.bridge.wake_calls, [])
        self.assertIn("morning", partial["remaining_services"])
        self.assertEqual([j["id"] for j in partial["required_triggers"]],
                         ["pacepal-morning", "pacepal-evening", "pacepal-webhook"])
        self.assertEqual(json.loads((self.root / "services.json").read_text())["schema_version"],
                         services.SCHEMA_VERSION)
        full = self.ok("teardown", "--all")
        self.assertFalse(full["webhook_still_needed"])
        self.assertEqual(full["webhook_action"], "removed")
        self.assertEqual(self.bridge.wake_calls, [("", None)])
        self.assertFalse((self.root / "services.json").exists())

    def test_teardown_needs_a_choice_and_without_saved_setup_stops_only_everything(self):
        code, out = self.call("teardown")
        self.assertEqual(code, CONFIG)
        code, out = self.call("teardown", "--service", "morning")
        self.assertEqual((code, out["error"]["kind"]), (CONFIG, errors.CONFIG))
        self.assertEqual(self.bridge.wake_calls, [])
        full = self.ok("teardown", "--all")
        self.assertEqual((full["required_triggers"], full["host_slots_to_remove"]),
                         ([], ["morning", "evening", "webhook", "hook"]))

    def _pairing_files(self):
        token = self.root / "wrist-bridge-token"
        files = [token, token.with_name(token.name + ".pending"), token.with_name(token.name + ".setup-card"),
                 self.root / "onboarding.json", self.root / "face_version.json"]
        for f in files:
            f.write_text("x\n")
        return files

    def test_teardown_all_unpairs_and_clears_local_pairing_state(self):
        self.setup_jobs("watch", "webhook")
        files = self._pairing_files()
        full = self.ok("teardown", "--all", "--token-file", str(files[0]))
        self.assertEqual(full["pairing"], "removed")
        self.assertEqual(self.bridge.unpair_calls, 1)  # both files hold the same token
        self.assertEqual(sorted(full["local_files_removed"]), sorted(f.name for f in files))
        self.assertFalse(any(f.exists() for f in files))
        self.assertNotIn("secret_to_remove", full)

    def test_teardown_all_names_the_secret_the_host_must_delete(self):
        os.environ["WRIST_BRIDGE_TOKEN"] = "wb_agt_secret"
        full = self.ok("teardown", "--all")
        self.assertEqual((full["pairing"], full["secret_to_remove"]), ("removed", "WRIST_BRIDGE_TOKEN"))

    def test_teardown_all_keeps_the_token_when_bridge_cannot_be_reached(self):
        files = self._pairing_files()
        self.bridge.unpair_error = errors.BriefError(errors.TRANSIENT, "network error reaching Wrist Bridge")
        full = self.ok("teardown", "--all", "--token-file", str(files[0]))
        self.assertEqual((full["pairing"], full["local_files_removed"]), ("remove_failed", []))
        self.assertTrue(all(f.exists() for f in files))

    def test_teardown_all_treats_a_rejected_token_as_already_unpaired(self):
        files = self._pairing_files()
        self.bridge.unpair_error = errors.BriefError(errors.AUTH, "Wrist Bridge refused token (HTTP 401)")
        full = self.ok("teardown", "--all", "--token-file", str(files[0]))
        self.assertEqual(full["pairing"], "already_removed")
        self.assertFalse(any(f.exists() for f in files))

    def test_teardown_all_unpairs_every_local_token(self):
        # Secrets hold a stale token, the file the current one, and a claimed code still sits in .pending.
        os.environ["WRIST_BRIDGE_TOKEN"] = "wb_agt_stale"
        token = self.root / "wrist-bridge-token"
        token.write_text("wb_agt_current\n")
        token.with_name(token.name + ".pending").write_text("wb_agt_claimed\n")
        sent = []

        class Client:
            def __init__(self, url, tok):
                self.tok = tok

            def unpair(self):
                sent.append(self.tok)
                if self.tok == "wb_agt_stale":
                    raise errors.BriefError(errors.AUTH, "Wrist Bridge refused token (HTTP 401)")
                return {"unpaired": True}

        with patch.object(pairing, "BridgeClient", Client):
            full = pairing.remove_pairing()
        self.assertEqual(sent, ["wb_agt_stale", "wb_agt_current", "wb_agt_claimed"])
        self.assertEqual(full["pairing"], "removed")
        self.assertFalse(token.exists())

    def test_teardown_all_keeps_tokens_when_the_bridge_url_is_invalid(self):
        files = self._pairing_files()
        os.environ["WRIST_BRIDGE_URL"] = "not a url"
        full = self.ok("teardown", "--all")
        self.assertEqual(full["pairing"], "remove_failed")
        self.assertTrue(all(f.exists() for f in files))

    def test_teardown_all_keep_pairing_leaves_the_watch_paired(self):
        files = self._pairing_files()
        full = self.ok("teardown", "--all", "--keep-pairing", "--token-file", str(files[0]))
        self.assertNotIn("pairing", full)
        self.assertEqual(self.bridge.unpair_calls, 0)
        self.assertTrue(all(f.exists() for f in files))

    def test_teardown_of_one_service_keeps_the_pairing(self):
        self.setup_jobs("watch", "webhook")
        partial = self.ok("teardown", "--service", "activity")
        self.assertNotIn("pairing", partial)
        self.assertEqual(self.bridge.unpair_calls, 0)


if __name__ == "__main__":
    unittest.main()
