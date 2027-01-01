"""The last setup test: the first watch job that ran on its own reports to the user, once.

Wrist Bridge keeps whether the user heard it (`setup_verified_at`), so a run on a fresh machine knows;
a run that read the Bridge token only from a file, on a host whose runs start on fresh machines,
leaves setup unverified. Synthetic data only.
"""
import os
import stat
import unittest
from unittest.mock import patch

import support
from support import TZ
import onboarding  # noqa: E402  (support puts scripts/ on the path)
import services  # noqa: E402
import state  # noqa: E402
import test_run_entrypoint

NOW = "2026-01-10T09:00:00+08:00"
LATER = "2026-01-10T20:00:00+08:00"


class SetupVerifiedTest(support.CliCase):
    def setUp(self):
        super().setUp()
        self.bridge.setup_verified_at = None  # a pairing whose first scheduled run has not reported yet

    def run_job(self, slot="morning", now=NOW, channel="watch", host=None, stdin=None, trigger="webhook"):
        argv = ["run", slot, *support.JOB, "--channel", channel, "--trigger", trigger, "--tz", TZ,
                "--services", *services.WATCH_DEFAULT_SERVICES, "--now", now]
        if host:
            argv += ["--host", host]
        return self.ok(*argv, stdin=stdin)

    def report(self, result):
        tasks = [t for t in result["tasks"] if t["kind"] == "setup_verified"]
        self.assertLessEqual(len(tasks), 1, result)
        return tasks[0] if tasks else None

    def test_the_first_run_reports_after_its_card_task(self):
        result = self.run_job()
        kinds = [t["kind"] for t in result["tasks"]]
        self.assertEqual(kinds, ["morning_card", "setup_verified"])
        evidence = self.report(result)["evidence"]
        self.assertEqual(evidence["job"], "morning")
        self.assertEqual(evidence["ran_at"], "2026-01-10T09:00+08:00")
        self.assertEqual(evidence["card_tasks"], [result["tasks"][0]["task_id"]])
        self.assertEqual(evidence["token"], {"read_from": "file", "kept": True})
        self.assertEqual(self.report(result)["guide"], "references/setup.md")
        instructions = str(self.report(result)["input"])
        self.assertIn("published the card for watch sync", instructions)
        self.assertIn("receipt is unconfirmed", instructions)
        self.assertIn("Skip connection checks", instructions)
        self.assertEqual(self.bridge.status_calls, 1)  # the report reuses the run's status read

    def test_telling_the_user_verifies_setup_on_bridge_and_later_runs_stay_quiet(self):
        task = self.report(self.run_job())
        code, out = self.submit(task, {})
        self.assertEqual(code, 0, out)
        self.assertEqual(out["actions_taken"], [{"step": "setup", "result": "delivered", "verified": True}])
        self.assertEqual(self.bridge.setup_calls, [True])
        self.assertTrue(onboarding.load_marks(state.state_dir()).get("setup_verified_at"))
        # Another machine has no chat ledger: Bridge's record keeps it quiet.
        (self.root / state.CHAT_LEDGER).unlink()
        self.assertIsNone(self.report(self.run_job(slot="evening", now=LATER)))

    def test_a_token_read_from_a_file_on_a_fresh_machine_host_is_not_kept(self):
        task = self.report(self.run_job(host="grok"))
        self.assertEqual(task["evidence"]["token"], {"read_from": "file", "kept": False})
        code, out = self.submit(task, {})
        self.assertEqual(code, 0, out)
        self.assertEqual(out["actions_taken"][0]["verified"], False)
        self.assertEqual(self.bridge.setup_calls, [])
        self.assertIsNone(self.bridge.setup_verified_at)
        # Told today: the rest of the day stays quiet on this machine; tomorrow's run reports again.
        self.assertIsNone(self.report(self.run_job(slot="evening", now=LATER, host="grok")))
        self.assertIsNotNone(self.report(self.run_job(now="2026-01-11T09:00:00+08:00", host="grok")))

    def test_a_token_from_secrets_is_kept_on_every_host(self):
        os.environ["WRIST_BRIDGE_TOKEN"] = "synthetic-local-only"
        for host in ("grok", "dot", "muse", None):
            with self.subTest(host=host):
                (self.root / state.CHAT_LEDGER).unlink(missing_ok=True)
                task = self.report(self.run_job(host=host))
                self.assertEqual(task["evidence"]["token"], {"read_from": "secrets", "kept": True})

    def test_a_file_token_is_kept_where_runs_share_the_machine(self):
        for host in ("muse", "claude", None):
            with self.subTest(host=host):
                (self.root / state.CHAT_LEDGER).unlink(missing_ok=True)
                self.assertTrue(self.report(self.run_job(host=host))["evidence"]["token"]["kept"])

    def test_a_verified_setup_reports_nothing(self):
        self.bridge.setup_verified_at = 1767000000
        self.assertEqual([t["kind"] for t in self.run_job()["tasks"]], ["morning_card"])

    def test_chat_channel_ping_and_a_disabled_service_do_not_report(self):
        chat = self.run_job(channel="chat")
        self.assertEqual([t["kind"] for t in chat["tasks"]], ["morning_chat"])
        self.assertEqual(self.bridge.status_calls, 0)
        ping = self.run_job(slot="webhook", stdin={"reason": "ping", "at": 1767000000})
        self.assertEqual((ping["status"], ping["tasks"]), ("done", []))
        disabled = self.ok("run", "webhook", *support.JOB, "--channel", "watch", "--trigger", "webhook", "--tz", TZ,
                           "--services", "morning", "--now", NOW,
                           stdin={"reason": "activity_completed", "at": 1767000000})
        self.assertEqual((disabled["status"], disabled["tasks"]), ("done", []))

    def test_a_run_that_only_waits_for_sleep_reports_the_wait(self):
        self.garmin = test_run_entrypoint.garmin(slept=False)
        result = self.run_job(now="2026-01-10T07:30:00+08:00", trigger="timer")
        task = self.report(result)
        self.assertEqual(task["evidence"]["card_tasks"], [])
        self.assertIn("awaiting_sleep", [a["result"] for a in task["evidence"]["outcome"]])
        # A timer host schedules the next check from the result that ends with status done.
        self.assertTrue(result["retry_at"])
        self.assertEqual(task["evidence"]["retry_at"], result["retry_at"])
        code, out = self.submit(task, {})
        self.assertEqual(code, 0, out)
        self.assertEqual((out["status"], out["retry_at"]), ("done", result["retry_at"]))

    def test_setting_up_jobs_again_starts_a_new_report(self):
        self.bridge.setup_verified_at = 1767000000
        state.mark_onboarding(setup_verified_at=1767000000)
        self.ok("setup", "--channel", "watch", "--trigger", "webhook", "--tz", TZ, "--wake", "07:00", "--now", NOW)
        self.assertEqual(self.bridge.setup_calls, [False])
        self.assertIsNone(onboarding.load_marks(state.state_dir()).get("setup_verified_at"))
        self.assertIsNotNone(self.report(self.run_job(now=LATER, slot="evening")))

    def test_chat_setup_leaves_bridge_alone(self):
        self.ok("setup", "--channel", "chat", "--trigger", "cron", "--tz", TZ, "--wake", "07:00", "--now", NOW)
        self.assertEqual(self.bridge.setup_calls, [])

    def setup_note(self, path, *, wake="07:00"):
        return self.ok("setup", "--channel", "chat", "--trigger", "cron", "--tz", TZ,
                       "--wake", wake, "--now", NOW, "--services", "morning", "--note", str(path))

    def test_setup_note_records_only_saved_settings_and_required_jobs(self):
        path = self.context_file.with_name("setup-note.md")
        previous = "  # 使用者筆記\n\n從官網開始設定。\n"
        path.write_text(previous, encoding="utf-8")
        result = self.setup_note(path)
        self.assertEqual(result["kind"], "setup_jobs")
        self.assertIs(result["setup_note_saved"], True)
        self.assertNotIn("plan_path", result["config"])
        saved = path.read_text(encoding="utf-8")
        self.assertTrue(saved.startswith(previous))
        self.assertIn("Channel: chat", saved)
        self.assertIn("Services: morning", saved)
        self.assertIn("Next step: check these jobs in the host.", saved)
        self.assertIn(", ".join(job["id"] for job in result["required_triggers"]), saved)
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual(self.bridge.setup_calls, [])

        path.chmod(0o644)
        self.assertIs(self.setup_note(path)["setup_note_saved"], True)
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual(path.read_text(encoding="utf-8"), saved)
        self.setup_note(path, wake="08:00")
        updated = path.read_text(encoding="utf-8")
        self.assertTrue(updated.startswith(previous))
        self.assertIn("Wake time: 08:00", updated)
        self.assertNotIn("Wake time: 07:00", updated)
        self.assertEqual(updated.count("<!-- pacepal-setup -->"), 1)

    def test_setup_note_can_create_a_private_markdown_note(self):
        path = self.context_file.with_name("setup-note.md")
        self.assertIs(self.setup_note(path)["setup_note_saved"], True)
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)

    def test_setup_note_does_not_follow_symlinks_or_write_outside_the_note(self):
        plan = self.context_file.with_name("plan.json")
        plan.write_text("original", encoding="utf-8")
        link = plan.with_name("setup-note.md")
        link.symlink_to(plan)
        checkout_doc = support.ROOT / "setup-note.md"
        for path in (plan, link, checkout_doc, self.context_file):
            with self.subTest(path=path.name):
                self.assertIs(self.setup_note(path)["setup_note_saved"], False)
        self.assertEqual(plan.read_text(encoding="utf-8"), "original")
        self.assertTrue(link.is_symlink())
        self.assertFalse(checkout_doc.exists())

    def test_ambiguous_receipt_markers_leave_the_original_note_untouched(self):
        path = self.context_file.with_name("setup-note.md")
        for original in ("<!-- pacepal-setup -->", "<!-- /pacepal-setup -->",
                         "<!-- pacepal-setup -->\nuser text\n<!-- pacepal-setup -->\n<!-- /pacepal-setup -->"):
            path.write_text(original)
            self.assertFalse(self.setup_note(path)["setup_note_saved"])
            self.assertEqual(path.read_text(), original)

    def test_setup_note_is_not_claimed_when_settings_cannot_be_saved(self):
        path = self.context_file.with_name("setup-note.md")
        with patch.object(services, "save_setup", side_effect=OSError):
            result = self.setup_note(path)
        self.assertIs(result["setup_note_saved"], False)
        self.assertFalse(path.exists())

    def test_setup_without_a_claimed_pairing_still_saves(self):
        res = self.ok("setup", "--channel", "watch", "--trigger", "cron", "--tz", TZ, "--wake", "07:00", "--now", NOW,
                      factories=False)
        self.assertEqual(res["status"], "ok")

    def test_watch_status_says_whether_setup_was_verified(self):
        self.assertFalse(self.ok("watch-status")["setup_verified"])
        self.bridge.setup_verified_at = 1767000000
        self.assertTrue(self.ok("watch-status")["setup_verified"])


if __name__ == "__main__":
    unittest.main()
