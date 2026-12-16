"""evals/muse/test_data_cleanup deletes only what PacePal created, and only after the watch is unpaired."""
import importlib.util
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "evals/muse/test_data_cleanup/scripts/leftovers.py"
sys.path.insert(0, str(ROOT / "scripts"))
import state  # noqa: E402

ASSISTANT = "---\nname: pacepal-recovery\n---\n# PacePal recovery\n"


def run(home, *args):
    done = subprocess.run([sys.executable, str(SCRIPT), *args], env={"HOME": str(home)},
                          capture_output=True, text=True, timeout=30)
    return done.returncode, done.stdout


def write(path, text=""):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def used_home(home):
    """Fill a home as a PacePal test leaves it; returns the files that are not PacePal's."""
    write(home / "workspace/pacepal-recovery/SKILL.md", ASSISTANT)
    write(home / "workspace/pacepal-recovery/scripts/brief.py")
    write(home / ".config/garmin/connect-access-token", "secret-value")
    write(home / ".local/state/garmin-recovery-brief/services.json", "{}")
    write(home / "workspace/custom-connectors/custom.garmin-personal/README.md", "connector")
    write(home / "MEMORY.md", "likes tea\nuses PacePal\n")
    # The other tool mentions PacePal and has a brief.py too: both are reported and never deleted.
    return [write(home / "workspace/trip.md", "Kyoto"), write(home / ".config/other/token", "x"),
            write(home / "workspace/other-tool/scripts/brief.py"),
            write(home / "workspace/other-tool/SKILL.md", "# Reads PacePal cards")]


class CleanupTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="pacepal-cleanup-test-")
        self.addCleanup(tmp.cleanup)
        self.tmp = pathlib.Path(tmp.name)

    def test_clean_home_exits_zero(self):
        write(self.tmp / "MEMORY.md", "likes tea")
        self.assertEqual(run(self.tmp, "list")[0], 0)

    def test_list_changes_nothing_and_prints_no_contents(self):
        used_home(self.tmp)
        before = sorted(self.tmp.rglob("*"))
        code, out = run(self.tmp, "list")
        self.assertEqual(code, 1)
        self.assertIn("4 to delete, 3 mentions", out)
        self.assertNotIn("secret-value", out)
        self.assertNotIn("tea", out)
        self.assertEqual(sorted(self.tmp.rglob("*")), before)

    def test_delete_keeps_everything_else(self):
        keep = used_home(self.tmp)
        code, out = run(self.tmp, "delete")
        self.assertEqual(code, 1)
        self.assertIn("0 to delete, 3 mentions", out)
        self.assertTrue(all(path.exists() for path in keep))
        self.assertEqual((self.tmp / "MEMORY.md").read_text(encoding="utf-8"), "likes tea\nuses PacePal\n")
        self.assertFalse((self.tmp / "workspace/pacepal-recovery").exists())
        self.assertFalse((self.tmp / ".config/garmin").exists())

    def test_keep_connector_keeps_only_the_connector(self):
        used_home(self.tmp)
        (self.tmp / "MEMORY.md").unlink()
        connector = self.tmp / "workspace/custom-connectors/custom.garmin-personal/README.md"
        code, out = run(self.tmp, "delete", "--keep-connector", "--ignore", str(self.tmp / "workspace/other-tool"))
        self.assertEqual(code, 0, out)
        self.assertIn(f"kept      {connector.parent.resolve()}", out)
        self.assertTrue(connector.exists())
        self.assertFalse((self.tmp / "workspace/pacepal-recovery").exists())
        self.assertFalse((self.tmp / ".config/garmin").exists())

    def test_a_checkout_in_a_shared_directory_is_not_deleted(self):
        for name, inside in (("connector", "custom-connectors/custom.garmin-personal/README.md"),
                             ("ignored", "side-chats/current/notes.md")):
            with self.subTest(inside=name):
                workspace = self.tmp / name / "workspace"
                write(workspace / "SKILL.md", ASSISTANT)
                write(workspace / "scripts/brief.py")
                kept = write(workspace / inside, "x")
                code, out = run(self.tmp / name, "delete", "--keep-connector", "--ignore",
                                str(workspace / "side-chats/current"))
                self.assertEqual(code, 1)
                self.assertIn("SKILL.md", out)
                self.assertTrue(kept.exists())
                self.assertTrue((workspace / "scripts/brief.py").exists())

    def test_a_file_named_after_pacepal_is_not_clean_whatever_its_type(self):
        write(self.tmp / "workspace/pacepal-setup.md.bak", "x")
        code, out = run(self.tmp, "list")
        self.assertEqual(code, 1)
        self.assertIn("pacepal-setup.md.bak", out)

    def test_delete_refuses_while_paired(self):
        for name in ("wrist-bridge-token", "wrist-bridge-token.pending"):
            with self.subTest(token=name):
                home = self.tmp / name
                used_home(home)
                write(home / ".config/garmin" / name, "t")
                self.assertEqual(run(home, "delete")[0], 2)
                self.assertTrue((home / "workspace/pacepal-recovery").exists())

    def test_links_and_ignored_paths_are_left_alone(self):
        outside, home = self.tmp / "outside", self.tmp / "home"
        write(outside / "SKILL.md", ASSISTANT)
        write(outside / "scripts/brief.py")
        write(home / "side-chats/current/MEMORY.md", "PacePal")
        (home / "link").symlink_to(outside)
        self.assertEqual(run(home, "delete", "--ignore", str(home / "side-chats/current"))[0], 0)
        self.assertTrue((outside / "scripts/brief.py").exists())

    def test_config_behind_a_link_is_not_deleted(self):
        home, outside = self.tmp / "home", self.tmp / "outside"
        write(outside / "garmin/connect-access-token", "t")
        home.mkdir()
        (home / ".config").symlink_to(outside)
        run(home, "delete")
        self.assertTrue((outside / "garmin/connect-access-token").exists())

    def test_muse_runtime_files_do_not_count(self):
        write(self.tmp / "agents/agent-1/sessions/1.jsonl", "PacePal")
        write(self.tmp / "assets/ideas/new-user.json", "Garmin")
        write(self.tmp / "workspace/cron.d/_archive/pacepal.md", "PacePal")
        write(self.tmp / ".local/share/Trash/hatch/1/files/note.md", "PacePal")
        self.assertEqual(run(self.tmp, "list")[0], 0)
        write(self.tmp / "workspace/trash-pickup/note.md", "PacePal")
        self.assertEqual(run(self.tmp, "list")[0], 1)

    def test_a_file_too_large_to_read_is_not_clean(self):
        write(self.tmp / "workspace/large.log", "x" * 2_000_001)
        code, out = run(self.tmp, "list")
        self.assertEqual(code, 1)
        self.assertIn("1 unread", out)

    def test_it_knows_this_assistant(self):
        """The assistant's own name and paths: a change there has to change the cleanup too."""
        spec = importlib.util.spec_from_file_location("leftovers", SCRIPT)
        leftovers = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(leftovers)
        self.assertTrue(leftovers.is_checkout(ROOT))
        token = state.DEFAULT_BRIDGE_TOKEN_FILE
        self.assertEqual({token.name, state.pending_token_file(str(token)).name}, set(leftovers.PAIRING_TOKENS))
        write(self.tmp / state.CONFIG_DIR.relative_to(pathlib.Path.home()) / "file", "x")
        with mock.patch.dict(os.environ, {"HOME": str(self.tmp), "GARMIN_BRIEF_STATE_DIR": ""}):
            state.state_dir()
        self.assertIn("2 to delete", run(self.tmp, "list")[1])


if __name__ == "__main__":
    unittest.main()
