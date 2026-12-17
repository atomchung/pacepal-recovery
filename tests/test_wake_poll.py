"""Poll delivery for hosts with no inbound address: `wake register --poll`, `wake poll` and the Muse hook.

An in-memory Bridge transport records each request; nothing reaches the network.
"""
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
import urllib.error
from unittest.mock import patch

import support
import cli
import commands
import errors
import services
from bridge_client import BridgeClient

BRIDGE = "https://bridge.example.net"
TOKEN = "synthetic-bridge-token"
PING = {"id": "msg_" + "1" * 32, "reason": "ping", "at": 1796083200}
MORNING = {"id": "msg_" + "2" * 32, "reason": "morning_awaiting_sleep", "at": 1796083500}
WORKOUT = {"id": "msg_" + "3" * 32, "reason": "activity_completed", "at": 1796083400}
ROOT = Path(__file__).resolve().parents[1]


class Transport:
    """Answers each request with `reply` (or the HTTP error `status`) and records it."""

    def __init__(self):
        self.requests, self.reply, self.status = [], {"wakes": []}, None

    def __call__(self, req, timeout):
        self.requests.append(req)
        body = json.dumps(self.reply).encode()
        if self.status is not None:
            raise urllib.error.HTTPError(req.full_url, self.status, "fixture", {}, io.BytesIO(body))
        return io.BytesIO(body)

    def client(self):
        return BridgeClient(BRIDGE, TOKEN, opener=self, sleep=lambda seconds: None)


class PollRegistrationTest(support.CliCase):
    def setUp(self):
        super().setUp()
        self.http = Transport()

    def wake(self, *argv):
        code, out = self.call(*argv, bridge=self.http.client)
        self.assertNotIn(TOKEN, json.dumps(out))
        return code, out

    def test_register_poll_sends_no_url_and_reads_no_wake_secrets(self):
        self.http.reply = {"configured": True, "delivery": "poll"}
        with patch.dict(os.environ, {"PACEPAL_WAKE_URL": "https://ignored.example", "PACEPAL_WAKE_AUTHORIZATION": "x"}):
            code, out = self.wake("wake", "register", "--poll")
        self.assertEqual(code, 0)
        self.assertEqual((out["webhook_configured"], out["delivery"], out["test"]), (True, "poll", "queued"))
        self.assertIn("hooks.dry_run", out["next"]["say"])
        (req,) = self.http.requests
        self.assertEqual((req.method, req.full_url), ("PUT", BRIDGE + "/v1/agent/webhook"))
        self.assertEqual(json.loads(req.data), {"delivery": "poll"})

    def test_bridge_must_confirm_the_delivery_it_was_asked_for(self):
        self.http.reply = {"configured": True, "delivery": "push", "url": "https://x.example", "signing_secret": "s",
                           "test": {"result": "http_accepted", "http_status": 204}}
        self.assertEqual(self.wake("wake", "register", "--poll")[0], errors.exit_code(errors.TRANSIENT))
        self.assertEqual(self.wake("wake", "remove", "--poll")[0], errors.exit_code(errors.CONFIG))

    def test_push_reports_the_test_wake_and_counts_only_2xx_as_working(self):
        os.environ.update(PACEPAL_WAKE_URL="https://wake.example.net/x", PACEPAL_WAKE_AUTHORIZATION="Bearer abc")
        self.addCleanup(os.environ.pop, "PACEPAL_WAKE_URL", None)
        self.addCleanup(os.environ.pop, "PACEPAL_WAKE_AUTHORIZATION", None)
        base = {"configured": True, "delivery": "push", "url": "https://wake.example.net/x", "signing_secret": "s"}
        for test, working in (({"result": "http_accepted", "http_status": 202}, True),
                              ({"result": "http_error", "http_status": 401}, False),
                              ({"result": "network_error"}, False), ({"result": "blocked"}, False)):
            self.http.reply = dict(base, test=test)
            with self.subTest(result=test["result"]):
                code, out = self.wake("wake", "register")
                self.assertEqual((code, out["test"], out["webhook_working"]), (0, test, working))
                self.assertEqual("next" in out, not working)
        self.http.reply = base  # no test result: Bridge always sends one
        self.assertEqual(self.wake("wake", "register")[0], errors.exit_code(errors.TRANSIENT))

    def test_watch_status_reports_the_delivery_and_poll_receipts(self):
        status = {"paired": True, "contract_version": 3, "cards": {}, "checkins": {}, "slot_revisions": {},
                  "activity_receipts": [], "webhook_configured": True, "wake_delivery": "poll",
                  "webhook_delivery": {"at": 100, "result": "fetched"},
                  "morning_wake_delivery": {"at": 90, "result": "awaiting_fetch"}}
        self.http.reply = status
        code, out = self.wake("watch-status")
        self.assertEqual(code, 0)
        self.assertEqual((out["wake_delivery"], out["webhook_delivery"], out["morning_wake_delivery"]),
                         ("poll", {"at": 100, "result": "fetched"}, {"at": 90, "result": "awaiting_fetch"}))
        self.http.reply = dict(status, wake_delivery="pull")
        self.assertEqual(self.wake("watch-status")[0], errors.exit_code(errors.TRANSIENT))


class WakePollTest(support.CliCase):
    """`wake poll` prints exactly one plain line and exits 0, whatever happens."""

    def setUp(self):
        super().setUp()
        self.http = Transport()
        self.token_file = self.root / "wrist-bridge-token"
        self.token_file.write_text(TOKEN + "\n")
        os.environ["WRIST_BRIDGE_TOKEN_FILE"] = str(self.token_file)

    def poll(self, *, real_client=False, now=None):
        out = io.StringIO()
        if real_client:
            # The command builds its own client from the token file; only the transport is replaced.
            with patch("commands.BridgeClient", lambda url, token: BridgeClient(url, token, opener=self.http)):
                code = cli.main(["wake", "poll", "--bridge-url", BRIDGE], stdout=out)
        elif now is not None:
            with patch("commands.time.time", lambda: now):
                code = cli.main(["wake", "poll"], bridge_factory=self.http.client, stdout=out)
        else:
            code = cli.main(["wake", "poll"], bridge_factory=self.http.client, stdout=out)
        text = out.getvalue()
        self.assertEqual(code, 0)
        self.assertEqual(text.count("\n"), 1, text)
        self.assertNotIn(TOKEN, text)
        return text.strip()

    def test_each_new_wake_is_handed_over_once_oldest_first(self):
        self.http.reply = {"wakes": [MORNING, PING, WORKOUT]}
        lines = [self.poll() for _ in range(4)]
        handed = [json.loads(line.split(" ", 1)[1]) for line in lines[:3]]
        self.assertEqual([w["id"] for w in handed], [PING["id"], WORKOUT["id"], MORNING["id"]])
        self.assertEqual(handed[1], WORKOUT)  # identifiers only: reason, at, id
        self.assertEqual(lines[3], "silent no_new_wake")
        # A newer wake of the same kind has a new id and is handed over.
        newer = dict(MORNING, id="msg_" + "4" * 32, at=MORNING["at"] + 600)
        self.http.reply = {"wakes": [newer]}
        self.assertEqual(json.loads(self.poll().split(" ", 1)[1])["id"], newer["id"])
        self.assertTrue(all(r.get_method() == "GET" and r.full_url.endswith("/v1/agent/wakes")
                            for r in self.http.requests))

    def run_wake(self, event, **kwargs):
        return self.call("run", "webhook", *support.JOB, "--channel", "watch", "--trigger", "hook", "--tz", support.TZ,
                         "--services", "morning", "activity", "--now", "2026-01-10T09:00:00+08:00", stdin=event, **kwargs)

    def test_a_wake_no_run_finished_is_handed_over_once_more(self):
        self.http.reply = {"wakes": [WORKOUT]}
        now, later = 1796083500, 1796083500 + commands.WAKE_POLL_RETRY_SECONDS
        first = self.poll(now=now)
        self.assertEqual(self.poll(now=later - 1), "silent no_new_wake")
        self.assertEqual(self.poll(now=later), first)
        self.assertEqual(self.poll(now=later * 2), "silent no_new_wake")

    def test_a_finished_run_ends_the_wake_however_the_event_is_wrapped(self):
        wrapped = {"decision": "wake", "reason": "bridge_wake", "payload": MORNING}
        for name, event in {"bare": MORNING, "wrapped": wrapped}.items():
            with self.subTest(name):
                (self.root / commands.WAKE_POLL_STATE).unlink(missing_ok=True)
                self.http.reply = {"wakes": [MORNING]}
                self.assertTrue(self.poll(now=1796083500).startswith("wake {"))
                code, out = self.run_wake(event, bridge=support.FakeBridge(checkins={"morning": {
                    "for_date": "2026-01-10", "result": "quiet"}}))
                self.assertEqual(code, 0, out)
                self.assertEqual(self.poll(now=1796083500 + commands.WAKE_POLL_RETRY_SECONDS), "silent no_new_wake")

    def test_a_failed_run_leaves_the_wake_for_the_retry(self):
        self.http.reply = {"wakes": [WORKOUT]}
        self.poll(now=1796083500)
        code, _ = self.run_wake({"reason": "bridge_wake"})
        self.assertNotEqual(code, 0)
        self.assertTrue(self.poll(now=1796083500 + commands.WAKE_POLL_RETRY_SECONDS).startswith("wake {"))

    def test_a_card_never_submitted_leaves_the_wake_for_the_retry(self):
        """The run answered with a card task; until that card is submitted the user has nothing."""
        retry = 1796083500 + commands.WAKE_POLL_RETRY_SECONDS
        for submitted in (False, True):
            with self.subTest(submitted=submitted):
                (self.root / commands.WAKE_POLL_STATE).unlink(missing_ok=True)
                self.http.reply = {"wakes": [MORNING]}
                self.poll(now=1796083500)
                bridge = support.FakeBridge()
                code, out = self.run_wake(MORNING, garmin=support.FakeGarmin(), bridge=bridge)
                self.assertEqual((code, out["status"]), (0, "needs_agent"), out)
                if submitted:
                    code, out = self.submit(self.task(out, "morning_card"), {"detail": "Keep today easy.",
                                            "headline": "EASY DAY", "sub": "Easy 30min"}, now="2026-01-10T09:01:00+08:00",
                                            garmin=support.FakeGarmin(), bridge=bridge)
                    self.assertEqual(code, 0, out)
                self.http.reply = {"wakes": []}
                self.assertEqual(self.poll(now=retry).startswith("wake {"), not submitted)

    def test_the_retry_survives_bridge_dropping_the_wake_but_not_a_newer_one(self):
        now, retry = 1796083500, 1796083500 + commands.WAKE_POLL_RETRY_SECONDS
        newer = dict(WORKOUT, id="msg_" + "5" * 32, at=WORKOUT["at"] + 600)
        for name, kept, then in (("expired", [], "wake"), ("replaced", [newer], "silent")):
            with self.subTest(name):
                (self.root / commands.WAKE_POLL_STATE).unlink(missing_ok=True)
                self.http.reply = {"wakes": [WORKOUT]}
                first = self.poll(now=now)
                self.http.reply = {"wakes": kept}
                if kept:
                    self.assertIn(newer["id"], self.poll(now=retry - 1))
                again = self.poll(now=retry)
                self.assertEqual(again.split()[0], then)
                if then == "wake":
                    self.assertEqual(again, first)
                self.assertEqual(self.poll(now=retry + 60), "silent no_new_wake")

    def test_an_event_without_id_or_a_second_submit_ends_no_wake(self):
        self.http.reply = {"wakes": [WORKOUT]}
        self.poll(now=1796083500)
        card = {"tasks": [{"task_id": "a", "kind": "activity_card"}]}
        commands.finish_wake({"reason": WORKOUT["reason"]}, {"tasks": []})
        commands.finish_wake(WORKOUT, card)
        commands.finish_wake_task("a", errors.done("already_submitted", "fixture"))
        retry = 1796083500 + commands.WAKE_POLL_RETRY_SECONDS
        commands.finish_wake_task("a", {"tasks": [{"task_id": "b", "kind": "activity_card"}]})
        self.assertTrue(self.poll(now=retry).startswith("wake {"))  # the second workout's card is still to come

    def test_a_new_pairing_does_not_repeat_the_old_ones_wake(self):
        self.http.reply = {"wakes": [WORKOUT]}
        self.poll(now=1796083500)
        self.token_file.write_text("synthetic-new-token\n")
        self.http.reply = {"wakes": []}
        self.assertEqual(self.poll(now=1796083500 + commands.WAKE_POLL_RETRY_SECONDS), "silent no_new_wake")

    def test_the_test_wake_is_never_repeated(self):
        self.http.reply = {"wakes": [PING]}
        self.poll(now=1796083500)
        self.assertEqual(self.poll(now=1796083500 + commands.WAKE_POLL_RETRY_SECONDS), "silent no_new_wake")

    def test_the_token_comes_from_the_token_file_and_never_reaches_the_output(self):
        self.http.reply = {"wakes": [PING]}
        self.assertTrue(self.poll(real_client=True).startswith("wake {"))
        (req,) = self.http.requests
        self.assertEqual((req.full_url, req.get_header("Authorization")), (BRIDGE + "/v1/agent/wakes", "Bearer " + TOKEN))
        self.token_file.unlink()
        self.assertEqual(self.poll(real_client=True), "silent no_token")
        self.assertEqual(len(self.http.requests), 1)

    def test_failures_are_silent_and_not_repeated(self):
        for status, line in ((429, "silent rate_limited"), (503, "silent bridge_unreachable")):
            self.http.status = status
            with self.subTest(status=status):
                before = len(self.http.requests)
                self.assertEqual(self.poll(), line)
                self.assertEqual(len(self.http.requests), before + 1)  # the hook asks again next run
        self.http.status = None
        self.http.reply = {"wakes": [{"id": "x", "reason": "ping"}]}
        self.assertEqual(self.poll(), "silent bridge_unreachable")

    def test_a_refused_token_pauses_polling_for_an_hour(self):
        self.http.status = 401
        now = 1796083200
        self.assertEqual(self.poll(now=now), "silent token_refused")
        self.assertEqual(self.poll(now=now + commands.WAKE_POLL_REFUSED_PAUSE_SECONDS - 1), "silent token_refused")
        self.assertEqual(len(self.http.requests), 1)
        self.assertNotIn(TOKEN, (self.root / commands.WAKE_POLL_STATE).read_text())
        self.http.status = None
        self.http.reply = {"wakes": [PING]}
        self.assertTrue(self.poll(now=now + commands.WAKE_POLL_REFUSED_PAUSE_SECONDS).startswith("wake {"))
        self.assertEqual(len(self.http.requests), 2)

    def test_pairing_again_ends_the_pause_at_once(self):
        """The pause belongs to the refused token: a new pairing's token is asked with right away,
        so a dry run 10 minutes after a re-pair is not stuck on `token_refused`."""
        self.http.status = 401
        now = 1796083200
        self.assertEqual(self.poll(now=now), "silent token_refused")
        self.token_file.write_text("synthetic-new-token\n")
        self.http.status = None
        self.http.reply = {"wakes": [PING]}
        self.assertTrue(self.poll(now=now + 600).startswith("wake {"))
        self.assertEqual(len(self.http.requests), 2)

    def test_pair_and_wake_register_end_the_pause(self):
        now = 1796083200
        for argv in (("wake", "register", "--poll"), ("pair", "--wait", "1")):
            with self.subTest(command=argv[:2]):
                self.http.status, self.http.reply = 401, {}
                self.assertEqual(self.poll(now=now), "silent token_refused")
                self.http.status, self.http.reply = None, {"configured": True, "delivery": "poll"}
                with patch("pairing.wait", return_value={"kind": "pair"}):
                    self.call(*argv, bridge=self.http.client)
                self.http.reply = {"wakes": []}
                before = len(self.http.requests)
                self.assertEqual(self.poll(now=now + 60), "silent no_new_wake")
                self.assertEqual(len(self.http.requests), before + 1)

    def test_an_overlapping_run_is_busy_and_asks_bridge_nothing(self):
        import fcntl
        self.http.reply = {"wakes": [PING]}
        lock = os.open(self.root / commands.WAKE_POLL_LOCK, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.assertEqual(self.poll(), "silent busy")
            self.assertEqual(self.http.requests, [])
        finally:
            os.close(lock)
        self.assertTrue(self.poll().startswith("wake {"))
        self.assertEqual(self.poll(), "silent no_new_wake")

    def test_an_unwritable_state_still_prints_one_line_and_hands_nothing_over(self):
        self.http.reply = {"wakes": [PING]}
        with patch("state.write_private_json", side_effect=OSError("read-only")):
            self.assertEqual(self.poll(), "silent internal")
        self.assertTrue(self.poll().startswith("wake {"))

    def test_teardown_forgets_the_handed_over_wakes(self):
        self.http.reply = {"wakes": [PING]}
        self.poll()
        state_file = self.root / commands.WAKE_POLL_STATE
        self.assertTrue(state_file.exists())
        self.http.reply = {"configured": False}
        code, _ = self.call("teardown", "--all", "--keep-pairing", bridge=self.http.client)
        self.assertEqual(code, 0)
        self.assertFalse(state_file.exists())


class MuseHookScriptTest(unittest.TestCase):
    """scripts/muse_hook.sh maps the poll line to the hook runtime's `wake` or `silent`."""

    def run_hook(self, brief_output, *, brief_exit=0):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            runtime = tmp / "runtime.sh"
            runtime.write_text('silent() { echo "SILENT|$1|$2"; }\nwake() { echo "WAKE|$1|$2"; }\n')
            fake = tmp / "checkout" / "scripts"
            fake.mkdir(parents=True)
            (fake / "brief.py").write_text(
                "import sys\n"
                f"assert sys.argv[1:] == ['wake', 'poll'], sys.argv\n"
                f"sys.stdout.write({brief_output!r})\n"
                f"sys.exit({brief_exit})\n")
            env = {"PATH": os.environ["PATH"], "HATCH_HOOK_RUNTIME": str(runtime), "PACEPAL_DIR": str(tmp / "checkout")}
            done = subprocess.run(["bash", str(ROOT / "scripts" / "muse_hook.sh")], env=env, capture_output=True,
                                  text=True, timeout=30)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout.strip()

    def test_a_wake_line_wakes_with_the_event_json(self):
        event = json.dumps(PING, separators=(",", ":"))
        self.assertEqual(self.run_hook(f"wake {event}\n"), f"WAKE|bridge_wake|{event}")

    def test_everything_else_is_silent(self):
        self.assertEqual(self.run_hook("silent no_new_wake\n"), "SILENT|no_new_wake|{}")
        self.assertEqual(self.run_hook(""), "SILENT|poll_failed|{}")
        self.assertEqual(self.run_hook('{"status": "error"}\n', brief_exit=2), "SILENT|poll_failed|{}")

    def test_the_script_is_executable_and_names_the_runtime_variable(self):
        script = ROOT / "scripts" / "muse_hook.sh"
        self.assertTrue(os.access(script, os.X_OK))
        text = script.read_text()
        self.assertIn('. "${HATCH_HOOK_RUNTIME:?', text)
        self.assertNotIn("wrist-bridge-token", text)


class HookTierTest(unittest.TestCase):
    def test_a_hook_host_gets_two_schedules_and_one_hook(self):
        plan = services.build_trigger_plan("watch", ["morning", "bedtime", "activity"], "hook", wake="07:00")
        self.assertEqual([t["id"] for t in plan], ["pacepal-morning", "pacepal-evening", "pacepal-wake-hook"])
        hook = plan[-1]
        self.assertEqual((hook["trigger"], hook["interval_seconds"]), ("hook", 300))
        self.assertEqual(hook["poll_command"], "python3 scripts/brief.py wake poll")
        self.assertEqual(hook["register_command"], "python3 scripts/brief.py wake register --poll")
        self.assertEqual(hook["hook_script"], "scripts/muse_hook.sh")
        self.assertTrue((ROOT / hook["hook_script"]).is_file())
        self.assertIn("run webhook", hook["command"])
        self.assertIn("--trigger hook", hook["command"])
        self.assertEqual(hook["events"], ["morning_awaiting_sleep", "step_goal", "activity_completed", "ping"])
        # The cron tier this replaces needs a fixed morning check every two hours.
        cron = services.build_trigger_plan("watch", ["morning", "bedtime", "activity"], "cron", wake="07:00")
        self.assertGreater(len(cron), len(plan) + 3)

    def test_chat_or_no_wake_service_gets_no_hook(self):
        self.assertNotIn("pacepal-wake-hook",
                         [t["id"] for t in services.build_trigger_plan("chat", ["morning"], "hook")])
        self.assertNotIn("pacepal-wake-hook",
                         [t["id"] for t in services.build_trigger_plan("watch", ["bedtime"], "hook")])

    def test_teardown_names_the_hook_slot(self):
        saved = {"channel": "watch", "services": ["morning", "activity"], "trigger_tier": "hook"}
        self.assertIn("hook", services.teardown_selection(saved, remove_all=True)["slots_to_remove"])
        self.assertNotIn("webhook", services.teardown_selection(saved, remove_all=True)["slots_to_remove"])


class HookTierStatusTest(support.CliCase):
    def test_a_hook_host_needs_an_enabled_hook_and_a_scheduled_morning(self):
        self.ok("setup", "--channel", "watch", "--trigger", "hook", "--tz", support.TZ, "--wake", "07:00",
                "--host", "muse", "--services", "morning", "activity", "--now", "2026-01-10T09:00")
        hook = {"id": "pacepal-wake-hook", "service": "morning", "channel": "watch", "trigger": "hook",
                "enabled": True}
        morning = {"id": "pacepal-morning", "service": "morning", "channel": "watch", "trigger": "schedule",
                   "enabled": True, "next_run": "2030-01-02T07:00:00+08:00"}
        path = self.root / "jobs.json"
        for rows, gaps in (([morning, hook], []), ([morning], [{"service": "morning", "channel": "watch",
                                                                "missing": "hook"}])):
            path.write_text(json.dumps(rows))
            out = self.ok("services", "status", "--jobs", str(path))
            with self.subTest(rows=[r["id"] for r in rows]):
                self.assertEqual(out["gaps"], gaps)
        expected = {j["id"]: j for j in out["expected_jobs"]}
        self.assertEqual(expected["pacepal-wake-hook"]["interval_seconds"], 300)


if __name__ == "__main__":
    unittest.main()
