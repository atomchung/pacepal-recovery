"""Checks that keep SKILL.md and references/ lean, linked and in step with brief.py.

The rules these enforce are in AGENTS.md. Raise a budget only after deleting what a host model
does not need; the budget exists because every host loads SKILL.md on each run.
"""
import re
import shlex
import unittest
from pathlib import Path

import support  # noqa: F401  (puts scripts/ on sys.path)
import cli
import errors
import protocol

ROOT = Path(__file__).resolve().parent.parent
SKILL = ROOT / "SKILL.md"
REFERENCES = sorted((ROOT / "references").glob("*.md"))
DOCS = [SKILL, *REFERENCES]
SKILL_BUDGET_BYTES = 8000
REFERENCE_BUDGET_BYTES = 8000
PRESSURE = re.compile(r"\b(MUST|NEVER|ALWAYS|CRITICAL|IMPORTANT)\b")
LINK = re.compile(r"\]\(([^)#]+)(#[^)]*)?\)")
CODE = re.compile(r"`([^`\n]+)`")
SUBCOMMANDS = {"setup", "run", "submit", "update", "morning", "bedtime", "activity", "teardown", "services",
               "wake", "watch-status", "check", "onboarding", "pair", "coach", "journal", "context",
               "apple-health", "records"}
PLACEHOLDERS = {"KIND": "grok", "TZ": "Asia/Taipei", "HH:MM": "07:00", "TIER": "cron", "NAME": "morning",
                "FOR_DATE": "2026-01-01", "DIGEST": "abc", "FILE": "x.json", "DRAFT": "x.json", "ID": "1",
                "id=value": "symptoms=none"}


def doc_commands(text):
    """brief.py invocations written in backticks, with placeholders filled in."""
    for span in CODE.findall(text):
        span = span.replace("python3 scripts/brief.py ", "").replace("[", "").replace("]", "")
        words = span.split()
        if len(words) < 2 or words[0] not in SUBCOMMANDS:
            continue  # a bare command name in prose
        argv = []
        for word in shlex.split(span):
            if word in ("...", "…"):
                continue
            word = PLACEHOLDERS.get(word, word)
            if "|" in word and not word.startswith("-"):
                word = word.split("|")[0]
            argv.append(word)
        yield span, argv


class SkillDocsTest(unittest.TestCase):
    def test_size_budgets(self):
        self.assertLessEqual(len(SKILL.read_bytes()), SKILL_BUDGET_BYTES)
        for ref in REFERENCES:
            self.assertLessEqual(len(ref.read_bytes()), REFERENCE_BUDGET_BYTES, ref.name)

    def test_every_task_guide_exists_and_is_linked_from_skill(self):
        skill = SKILL.read_text(encoding="utf-8")
        for guide, _, _ in protocol.TASK_KINDS.values():
            self.assertTrue((ROOT / guide).is_file(), guide)
            self.assertIn(f"]({guide})", skill)
        for ref in REFERENCES:
            self.assertIn(f"](references/{ref.name})", skill, f"{ref.name} is not reachable from SKILL.md")

    def test_relative_links_resolve(self):
        for doc in DOCS:
            for target, _ in LINK.findall(doc.read_text(encoding="utf-8")):
                if "://" in target:
                    continue
                self.assertTrue((doc.parent / target).resolve().exists(), f"{doc.name}: {target}")

    def test_no_pressure_capitals(self):
        for doc in DOCS:
            found = PRESSURE.findall(doc.read_text(encoding="utf-8"))
            self.assertEqual(found, [], f"{doc.name}: state the rule and its reason instead of {found}")

    def test_no_sentence_is_written_twice(self):
        seen = {}
        for doc in DOCS:
            text = re.sub(r"\s+", " ", doc.read_text(encoding="utf-8"))
            for sentence in re.split(r"(?<=[.!?。])\s+", text):
                if len(sentence) < 60:
                    continue
                self.assertNotIn(sentence, seen, f"{doc.name} repeats a sentence from {seen.get(sentence)}")
                seen[sentence] = doc.name

    def test_documented_commands_parse(self):
        for doc in DOCS:
            for span, argv in doc_commands(doc.read_text(encoding="utf-8")):
                try:
                    cli.parse_args(argv)
                except errors.BriefError as err:
                    self.fail(f"{doc.name}: `{span}` does not parse: {err}")


if __name__ == "__main__":
    unittest.main()
