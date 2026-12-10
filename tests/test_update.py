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


class JobCommandTest(unittest.TestCase):
    def test_job_commands_update_first_and_carry_the_host(self):
        jobs = services.build_trigger_plan("watch", ["morning"], "cron", wake="07:00", timezone="Asia/Taipei",
                                           host="grok")
        for job in jobs:
            self.assertTrue(job["command"].startswith("python3 scripts/brief.py update && python3 scripts/brief.py run"))
            self.assertTrue(job["command"].endswith("--host grok"))


if __name__ == "__main__":
    unittest.main()
