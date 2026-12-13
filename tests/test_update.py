import pathlib
import subprocess
import tempfile
import unittest
from unittest import mock

import support  # noqa: F401  (puts scripts/ on sys.path)
import errors
import services
import update


def git(cwd, *args):
    subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True,
                   env={"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid", "GIT_COMMITTER_NAME": "t",
                        "GIT_COMMITTER_EMAIL": "t@example.invalid", "PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin"})


class UpdateTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = pathlib.Path(tmp.name)
        self.origin, self.publisher, self.checkout = root / "origin.git", root / "pub", root / "checkout"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(self.origin)], check=True)
        subprocess.run(["git", "clone", "-q", str(self.origin), str(self.publisher)], check=True, capture_output=True)
        self.publish("v1")
        subprocess.run(["git", "clone", "-q", str(self.origin), str(self.checkout)], check=True, capture_output=True)
        patcher = mock.patch.object(update, "REPO", self.checkout)
        patcher.start()
        self.addCleanup(patcher.stop)

    def publish(self, text):
        self.publish_to("main", text)

    def publish_to(self, branch, text):
        (self.publisher / "SKILL.md").write_text(text)
        git(self.publisher, "add", "SKILL.md")
        git(self.publisher, "commit", "-qm", text)
        git(self.publisher, "push", "-q", "origin", f"HEAD:{branch}")

    def test_fast_forwards_to_the_published_main(self):
        self.assertFalse(update.run()["updated"])
        self.publish("v2")
        result = update.run()
        self.assertTrue(result["updated"])
        self.assertEqual((self.checkout / "SKILL.md").read_text(), "v2")

    def test_a_test_install_follows_its_own_branch(self):
        git(self.publisher, "switch", "-qc", "pr")
        self.publish_to("pr", "pr v1")
        git(self.checkout, "fetch", "-q", "origin")
        git(self.checkout, "switch", "-q", "pr")
        self.publish_to("pr", "pr v2")
        result = update.run()
        self.assertEqual((result["branch"], (self.checkout / "SKILL.md").read_text()), ("pr", "pr v2"))

    def test_a_test_install_goes_back_to_main_once_its_branch_is_merged(self):
        git(self.publisher, "switch", "-qc", "pr")
        self.publish_to("pr", "pr v1")
        git(self.checkout, "fetch", "-q", "origin")
        git(self.checkout, "switch", "-q", "pr")
        git(self.publisher, "switch", "-q", "main")
        git(self.publisher, "merge", "-q", "--no-edit", "pr")
        git(self.publisher, "push", "-q", "origin", "main")
        self.publish("v2")
        result = update.run()
        self.assertEqual((result["branch"], result["left_branch"]), ("main", "pr"))
        self.assertEqual((self.checkout / "SKILL.md").read_text(), "v2")

    def test_a_test_install_goes_back_to_main_when_its_branch_is_deleted(self):
        git(self.publisher, "switch", "-qc", "pr")
        self.publish_to("pr", "pr v1")
        git(self.checkout, "fetch", "-q", "origin")
        git(self.checkout, "switch", "-q", "pr")
        git(self.publisher, "push", "-q", "origin", "--delete", "pr")
        git(self.publisher, "switch", "-q", "main")
        self.publish("v2")
        result = update.run()
        self.assertEqual((result["branch"], (self.checkout / "SKILL.md").read_text()), ("main", "v2"))

    def test_refuses_local_edits_to_tracked_files(self):
        (self.checkout / "SKILL.md").write_text("edited")
        with self.assertRaises(errors.BriefError) as caught:
            update.run()
        self.assertEqual(caught.exception.kind, errors.CONFIG)

    def test_refuses_local_commits(self):
        (self.checkout / "SKILL.md").write_text("local")
        git(self.checkout, "commit", "-qam", "local")
        with self.assertRaises(errors.BriefError) as caught:
            update.run()
        self.assertIn("local commits", str(caught.exception))

    def tag(self, name, text=None):
        """Tag the publisher's current main (after publishing `text` when given) and push the tag."""
        if text:
            self.publish(text)
        git(self.publisher, "tag", name)
        git(self.publisher, "push", "-q", "origin", name)

    def skill(self):
        return (self.checkout / "SKILL.md").read_text()

    def head_of(self, repo, rev="HEAD"):
        return subprocess.run(["git", "-C", str(repo), "rev-parse", rev], check=True, capture_output=True,
                              text=True).stdout.strip()

    def test_an_unreachable_origin_keeps_the_checkout_and_does_not_block(self):
        before = self.head_of(self.checkout)
        git(self.checkout, "remote", "set-url", "origin", str(self.origin) + ".gone")
        result = update.run()
        self.assertEqual((result["status"], result["updated"], result["head"]), ("stale", False, before))
        self.assertIn("fetch failed", result["reason"])

    def test_a_git_timeout_is_stale_too(self):
        timeout = subprocess.TimeoutExpired(["git"], 1)
        real = subprocess.run

        def fake(cmd, *a, **k):
            if "fetch" in cmd:
                raise timeout
            return real(cmd, *a, **k)

        with mock.patch.object(update.subprocess, "run", side_effect=fake):
            result = update.run()
        self.assertEqual(result["status"], "stale")
        self.assertIn("timed out", result["reason"])

    def test_an_unreachable_origin_for_a_test_install_is_stale(self):
        git(self.publisher, "switch", "-qc", "pr")
        self.publish_to("pr", "pr v1")
        git(self.checkout, "fetch", "-q", "origin")
        git(self.checkout, "switch", "-q", "pr")
        git(self.checkout, "remote", "set-url", "origin", str(self.origin) + ".gone")
        self.assertEqual(update.run()["status"], "stale")
        self.assertEqual(self.skill(), "pr v1")

    def test_a_tag_that_is_not_a_release_name_is_ignored(self):
        self.tag("assistant-latest", "v2")
        self.tag("v9")
        result = update.run()
        self.assertEqual((result["branch"], self.skill()), ("main", "v2"))

    def test_without_a_release_a_user_install_follows_main(self):
        self.publish("v2")
        result = update.run()
        self.assertEqual((result["branch"], result["updated"], self.skill()), ("main", True, "v2"))
        self.assertNotIn("release", result)

    def test_a_user_install_moves_to_the_newest_release_not_main(self):
        self.tag("assistant-20261210.1", "v2")
        self.publish("v3-unreleased")
        result = update.run()
        self.assertEqual((result["release"], result["branch"], self.skill()), ("assistant-20261210.1", None, "v2"))
        self.assertEqual(self.head_of(self.checkout), self.head_of(self.publisher, "assistant-20261210.1"))

    def test_a_newer_release_moves_forward_and_is_idempotent(self):
        self.tag("assistant-20261210.9", "v2")
        update.run()
        self.assertFalse(update.run()["updated"])
        self.tag("assistant-20261210.10", "v3")
        result = update.run()
        self.assertEqual((result["release"], self.skill()), ("assistant-20261210.10", "v3"))
        self.tag("assistant-20261211.1", "v4")
        self.assertEqual((update.run()["release"], self.skill()), ("assistant-20261211.1", "v4"))

    def test_a_detached_install_without_a_release_goes_back_to_main(self):
        self.tag("assistant-20261210.1", "v2")
        update.run()
        git(self.publisher, "push", "-q", "origin", "--delete", "assistant-20261210.1")
        self.publish("v3")
        result = update.run()
        self.assertEqual((result["branch"], self.skill()), ("main", "v3"))

    def test_a_test_install_returns_to_the_newest_release_once_merged(self):
        git(self.publisher, "switch", "-qc", "pr")
        self.publish_to("pr", "pr v1")
        git(self.checkout, "fetch", "-q", "origin")
        git(self.checkout, "switch", "-q", "pr")
        git(self.publisher, "switch", "-q", "main")
        git(self.publisher, "merge", "-q", "--no-edit", "pr")
        git(self.publisher, "push", "-q", "origin", "main")
        self.tag("assistant-20261210.1")
        self.publish("v-after-release")
        result = update.run()
        self.assertEqual((result["release"], result["left_branch"]), ("assistant-20261210.1", "pr"))
        self.assertEqual(self.skill(), "pr v1")

    def test_a_test_install_ignores_a_release_while_its_branch_is_open(self):
        git(self.publisher, "switch", "-qc", "pr")
        self.publish_to("pr", "pr v1")
        git(self.checkout, "fetch", "-q", "origin")
        git(self.checkout, "switch", "-q", "pr")
        git(self.publisher, "switch", "-q", "main")
        self.tag("assistant-20261210.1", "v2")
        git(self.publisher, "switch", "-q", "pr")
        self.publish_to("pr", "pr v2")
        result = update.run()
        self.assertEqual((result["branch"], self.skill()), ("pr", "pr v2"))

    def test_local_commits_still_block_on_a_release_install(self):
        self.tag("assistant-20261210.1", "v2")
        (self.checkout / "SKILL.md").write_text("local")
        git(self.checkout, "commit", "-qam", "local")
        with self.assertRaises(errors.BriefError) as caught:
            update.run()
        self.assertEqual(caught.exception.kind, errors.CONFIG)
        self.assertIn("local commits", str(caught.exception))

    def test_local_edits_still_block_on_a_release_install(self):
        self.tag("assistant-20261210.1", "v2")
        update.run()
        (self.checkout / "SKILL.md").write_text("edited")
        with self.assertRaises(errors.BriefError):
            update.run()


class JobCommandTest(unittest.TestCase):
    def test_job_commands_update_first_and_carry_the_host(self):
        jobs = services.build_trigger_plan("watch", ["morning"], "cron", wake="07:00", timezone="Asia/Taipei",
                                           host="grok")
        for job in jobs:
            self.assertTrue(job["command"].startswith("python3 scripts/brief.py update && python3 scripts/brief.py run"))
            self.assertTrue(job["command"].endswith("--host grok"))


if __name__ == "__main__":
    unittest.main()
