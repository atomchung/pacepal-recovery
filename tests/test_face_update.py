"""A one-line chat reminder when the watch runs an older PacePal face than the latest store release."""
from unittest import mock

import support
import face_update
import jsonschema_lite
import protocol
import state
from support import TZ
from test_run_entrypoint import garmin, job_argv

LATEST = "1.1.14"
OLD = "1.1.10"
MORNING = "2026-01-10T09:00:00+08:00"
ANSWER = {"recovery_score": 72, "detail": "Slept well; a steady run fits today.", "sub": "Easy 40min"}


def reminder(lang="en", current=OLD, latest=LATEST):
    return face_update.TEXT[lang].format(current=current, latest=latest)


class FaceUpdateTest(support.CliCase):
    def setUp(self):
        super().setUp()
        self.garmin = garmin()
        self.ok("setup", "--channel", "watch", "--tz", TZ, "--trigger", "webhook", "--wake", "07:00")

    def morning_job(self, *setup):
        """`setup --channel watch`, then the morning job and its card; returns the submit result."""
        jobs = self.ok("setup", "--channel", "watch", "--tz", TZ, "--trigger", "webhook", "--wake", "07:00",
                       *setup)["required_triggers"]
        job = next(j for j in jobs if j["id"] == "pacepal-morning")
        task = self.task(self.ok(*job_argv(job, MORNING)), "morning_card")
        code, result = self.submit(task, ANSWER, now="2026-01-10T09:01:00+08:00")
        self.assertEqual(code, 0, result)
        return result

    def preview(self):
        return self.ok("morning", "--preview", "--tz", TZ, "--now", MORNING)

    def watch_reports(self, version, lang=None, latest=LATEST):
        face_update.remember({"app_version": version, "latest_face_version": latest, "watch_lang": lang})

    def test_the_first_chat_copy_of_the_day_ends_with_it_once(self):
        self.bridge.app_version = OLD
        result = self.morning_job()
        paragraphs = result["chat_mirror"].split("\n\n")
        self.assertEqual(paragraphs[-1], reminder())
        self.assertTrue(paragraphs[0].startswith("Today | "), paragraphs)
        # Told once for this release: not in the conversation that follows, nor in a later job's copy.
        self.assertNotIn("face_update", self.preview())
        self.assertNotIn("face_update", self.ok("watch-status", "--tz", TZ))
        self.assertIsNone(face_update.notice())

    def test_a_current_or_newer_face_or_an_unknown_version_gets_none(self):
        for version in (LATEST, "9.9.0", None, "beta"):
            with self.subTest(version=version):
                (state.state_dir() / face_update.FILE).unlink(missing_ok=True)
                self.watch_reports(version)
                self.bridge.app_version = version
                self.assertNotIn("face_update", self.ok("watch-status", "--tz", TZ))
                self.assertNotIn("face_update", self.preview())
                self.assertIsNone(face_update.notice())
        self.bridge.app_version = LATEST
        self.assertNotIn("PacePal", self.morning_job()["chat_mirror"].split("\n\n")[-1])

    def test_a_new_release_is_mentioned_again(self):
        self.watch_reports(OLD)
        self.assertEqual(face_update.notice(), reminder())
        self.assertIsNone(face_update.notice())
        self.watch_reports(OLD, latest="1.1.20")
        self.assertEqual(face_update.notice(), reminder(latest="1.1.20"))
        self.assertIsNone(face_update.notice())

    def test_missing_or_null_latest_face_version_from_bridge_gets_none(self):
        # Older Bridge without the latest_face_version key at all.
        (state.state_dir() / face_update.FILE).unlink(missing_ok=True)
        face_update.remember({"app_version": OLD, "watch_lang": "eng"})
        self.assertIsNone(face_update.notice())
        for latest in (None, "beta", "", f"{'9' * 5000}.1.1"):
            with self.subTest(latest=latest):
                (state.state_dir() / face_update.FILE).unlink(missing_ok=True)
                self.watch_reports(OLD, latest=latest)
                self.assertIsNone(face_update.notice())
        # When Bridge later fails to report latest_face_version (None), keep the last known good value.
        self.watch_reports(OLD, latest="1.1.14")
        self.watch_reports(OLD, latest=None)
        self.assertEqual(face_update.notice(), reminder(latest="1.1.14"))

    def test_with_the_chat_copy_off_the_next_conversation_carries_it(self):
        self.bridge.app_version = OLD
        result = self.morning_job("--no-mirror-chat")
        self.assertNotIn("chat_mirror", result)
        self.assertEqual(self.preview()["face_update"], reminder())
        self.assertNotIn("face_update", self.preview())

    def test_a_conversation_submit_carries_it_for_the_reply(self):
        self.watch_reports(OLD)
        out = face_update.attach("submit", {"status": "done", "reply": "Run 19:00 recorded."})
        self.assertEqual((out["reply"], out["face_update"]), ("Run 19:00 recorded.", reminder()))

    def test_without_a_saved_watch_setup_it_waits(self):
        # A run on a fresh machine could not keep the mark, and a chat-path user has no face to update.
        self.watch_reports(OLD)
        self.ok("setup", "--channel", "chat", "--tz", TZ, "--trigger", "cron", "--wake", "07:00")
        self.assertIsNone(face_update.notice())
        (state.state_dir() / "setup.json").unlink(missing_ok=True)
        with mock.patch.object(face_update.services, "saved_setup", return_value=None):
            self.assertIsNone(face_update.notice())

    def test_a_version_not_seen_lately_is_not_trusted(self):
        self.watch_reports(OLD)
        later = face_update.time.time() + face_update.FRESH_SECONDS + 60
        with mock.patch.object(face_update.time, "time", return_value=later):
            self.assertIsNone(face_update.notice())
        self.assertEqual(face_update.notice(), reminder())

    def test_a_mark_that_cannot_be_saved_keeps_it_out(self):
        self.watch_reports(OLD)
        with mock.patch.object(face_update.state, "write_private_json", side_effect=OSError("read-only")):
            self.assertIsNone(face_update.notice())
        self.assertEqual(face_update.notice(), reminder())

    def test_a_job_copy_follows_the_run_language(self):
        self.watch_reports(OLD, "eng")
        out = face_update.attach("run", {"command": "run morning", "chat_mirror": "今日建議"}, "zht")
        self.assertEqual(out["chat_mirror"], "今日建議\n\n" + reminder("zht"))

    def test_messages_that_cannot_carry_it_leave_it_for_later(self):
        self.watch_reports(OLD)
        # A job's chat task submit has no text of its own, and setup or pairing replies are not the chat.
        self.assertEqual(face_update.attach("submit", {"status": "done"}), {"status": "done"})
        self.assertEqual(face_update.attach("run", {"status": "done"}), {"status": "done"})
        self.assertEqual(face_update.attach("setup", {"kind": "setup"}), {"kind": "setup"})
        self.assertEqual(face_update.attach("watch-status", {"kind": "watch_status"})["face_update"], reminder())

    def test_only_the_morning_chat_carries_it(self):
        self.watch_reports(OLD)
        for result in ({"command": "run webhook", "reason": "step_goal", "chat_mirror": "copy"},
                       {"command": "run webhook", "reason": "activity_completed", "chat_mirror": "copy",
                        "actions_taken": [{"step": "morning", "result": "awaiting_agent"}]},
                       {"command": "run evening", "chat_mirror": "copy"},
                       {"command": "submit", "chat_mirror": "copy", "actions_taken": [{"step": "activity"}]}):
            with self.subTest(result=result):
                self.assertEqual(face_update.attach(result["command"].split()[0], dict(result)), result)
        out = face_update.attach("run", {"command": "run webhook", "reason": "morning_awaiting_sleep",
                                         "chat_mirror": "copy"})
        self.assertEqual(out["chat_mirror"], "copy\n\n" + reminder())

    def test_a_run_result_carrying_it_still_matches_its_schema(self):
        self.watch_reports(OLD)
        result = face_update.attach("morning", protocol.run_result("morning --refresh", []))
        self.assertEqual(result["face_update"], reminder())
        jsonschema_lite.validate(result, "run_result")

    def test_it_is_in_the_card_language(self):
        self.watch_reports(OLD, "zht")
        self.assertEqual(face_update.notice(), reminder("zht"))
        self.assertEqual(reminder("zht"), "你的 PacePal 錶面還是 1.1.10，最新是 1.1.14。在手錶上換到別的錶面再換回 "
                                          "PacePal，就會更新。")
        self.watch_reports(OLD, "eng", latest="1.1.20")
        self.ok("setup", "--channel", "watch", "--tz", TZ, "--trigger", "cron", "--wake", "07:00", "--lang", "zhs")
        self.assertEqual(face_update.notice(), reminder("zhs", latest="1.1.20"))
