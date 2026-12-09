"""This repository is public: only the assistant and its guide may be tracked.

A new top-level path must be added here on purpose. Keys, databases, watch builds and
private records belong in the private Bridge repository or outside git.
"""
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ALLOWED_TOP = {
    ".github", ".gitignore", "AGENTS.md", "CLAUDE.md", "COPY_AND_TYPOGRAPHY_SPEC.md",
    "README.en.md", "README.md", "SKILL.md", "_config.yml", "bridge", "en.html", "evals", "index.html",
    "journal", "scripts", "tests", "workflows",
}
ALLOWED_BRIDGE = {"bridge/LICENSE", "bridge/contracts/limits.json"}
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
        unexpected = sorted({f.split("/")[0] for f in files} - ALLOWED_TOP)
        self.assertEqual(unexpected, [], "new top-level path in the public repo")
        bridge = sorted(f for f in files if f.startswith("bridge/") and f not in ALLOWED_BRIDGE)
        self.assertEqual(bridge, [], "only the Bridge contract copy and its licence belong here")

    def test_no_secret_or_data_files(self):
        bad = [f for f in tracked()
               if f.lower().endswith(FORBIDDEN_SUFFIXES) or Path(f).name.startswith(".env")]
        self.assertEqual(bad, [])


if __name__ == "__main__":
    unittest.main()
