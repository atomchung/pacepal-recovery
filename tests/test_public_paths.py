"""This repository is public: only the assistant and its guide may be tracked.

A new top-level path must be added here on purpose. Keys, databases, watch builds and
private records belong in the private Bridge repository or outside git.
"""
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import pairing  # noqa: E402
import protocol  # noqa: E402

ALLOWED_TOP = {
    ".github", ".gitignore", "AGENTS.md", "CLAUDE.md", "COPY_AND_TYPOGRAPHY_SPEC.md",
    "README.en.md", "README.md", "SKILL.md", "_config.yml", "bridge", "en.html", "evals", "index.html",
    "journal", "references", "schemas", "scripts", "tests", "workflows",
}
ALLOWED_BRIDGE = {"bridge/contracts/limits.json"}
FORBIDDEN_SUFFIXES = (".env", ".pem", ".der", ".key", ".p12", ".sqlite", ".sqlite3", ".db",
                      ".jsonl", ".iq", ".prg")


def tracked():
    out = subprocess.run(["git", "-C", str(ROOT), "ls-files"], capture_output=True, text=True,
                         timeout=30, check=True).stdout
    return [line for line in out.splitlines() if line]


class PublicPathTests(unittest.TestCase):
    def test_only_allowed_paths_are_tracked(self):
        files = tracked()
        self.assertTrue(files)
        unexpected = sorted({f.split("/")[0] for f in files if f != "assets/weekly-review/index.html"} - ALLOWED_TOP)
        self.assertEqual(unexpected, [], "new top-level path in the public repo")
        bridge = sorted(f for f in files if f.startswith("bridge/") and f not in ALLOWED_BRIDGE)
        self.assertEqual(bridge, [], "only the Bridge contract copy and its licence belong here")

    def test_no_secret_or_data_files(self):
        bad = [f for f in tracked()
               if f.lower().endswith(FORBIDDEN_SUFFIXES) or Path(f).name.startswith(".env")]
        self.assertEqual(bad, [])


class GuidePathTests(unittest.TestCase):
    """Every guide a task or setup step names is a file the agent can open."""

    GUIDES = (protocol.CARDS_GUIDE, protocol.CHAT_GUIDE, protocol.JOURNAL_GUIDE, protocol.SETUP_GUIDE)

    def test_every_guide_exists(self):
        for guide in self.GUIDES:
            with self.subTest(guide=guide):
                self.assertTrue((ROOT / guide).is_file(), guide)

    def test_every_task_kind_and_setup_step_names_a_known_guide(self):
        for kind, (guide, _, _) in protocol.TASK_KINDS.items():
            with self.subTest(kind=kind):
                self.assertIn(guide, self.GUIDES)
        self.assertIn(pairing.nxt("say")["guide"], self.GUIDES)


if __name__ == "__main__":
    unittest.main()
