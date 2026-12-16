#!/usr/bin/env python3
"""List or delete what a PacePal test left in this home directory.

    leftovers.py list   [--ignore PATH]...   exit 1 when something is left or unread, else 0
    leftovers.py delete [--ignore PATH]...   delete the `delete` lines, then list again; exit 2 and
                                             delete nothing while the watch is still paired

With --keep-connector, Garmin connector files are printed as `kept`, never deleted, and do not count as left.
`delete` lines are files only PacePal creates. `mentions` lines are other files whose name or
text mentions it: this script never changes those. Muse's own runtime files are left out. It prints paths and counts, never file contents.
"""
from __future__ import annotations

import argparse
import os
import pathlib
import re
import shutil
import sys

MENTION = re.compile(r"pacepal|garmin|wrist[-_ ]?bridge|paceandstaystrong|brief\.py|muse_hook", re.I)
TEXT_SUFFIXES = {".md", ".txt", ".json", ".jsonl", ".yaml", ".yml", ".toml", ".sh", ".py", ".log", ".csv", ".env", ""}
# Caches and version control hold no user notes.
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".cache", ".npm", ".venv", "venv", "site-packages"}
PAIRING_TOKENS = ("wrist-bridge-token", "wrist-bridge-token.pending")
MAX_BYTES = 2_000_000
# Files Muse's runtime owns: its logs, its own assets, the definitions of removed jobs and its trash.
# Nobody can delete them, and a new chat does not load them.
RUNTIME = re.compile(r"agents/[^/]+/sessions|assets|workspace/cron\.d/_archive|\.stagged-uploads|\.local/share/Trash")
ASSISTANT_NAME = re.compile(r"^name:\s*pacepal-recovery\s*$", re.M)
SKILL_DIR = pathlib.Path(__file__).resolve().parent.parent


def is_checkout(directory):
    """True for a copy of the PacePal assistant: its command and its skill file."""
    if not (directory / "scripts" / "brief.py").is_file():
        return False
    try:
        return bool(ASSISTANT_NAME.search((directory / "SKILL.md").read_text(encoding="utf-8", errors="ignore")))
    except OSError:
        return False


def is_connector(directory):
    """True for a Garmin custom connector, which holds the settings of the key the tester typed."""
    return directory.parent.name == "custom-connectors" and "garmin" in directory.name.lower()


def find(home, ignored=()):
    """(paths to delete, [(path, matching lines)], unreadable paths) under `home`; never follows links."""
    home = home.resolve()
    skip = {SKILL_DIR, *(pathlib.Path(p).expanduser().resolve() for p in ignored)}
    owned = [p for p in (home / ".config" / "garmin", home / ".local" / "state" / "garmin-recovery-brief")
             # A link anywhere in the path would lead the deletion outside this home.
             if p.is_dir() and p.resolve() == p]
    mentions, unreadable = [], []
    for root, dirs, files in os.walk(home, onerror=lambda err: unreadable.append(pathlib.Path(err.filename))):
        here = pathlib.Path(root)
        # The home directory itself is never a candidate, whatever it contains.
        # A checkout made directly in a shared directory, such as the workspace, holds more than PacePal:
        # its files are reported as mentions instead.
        shared = (here / "custom-connectors").exists() or any(here in path.parents for path in skip)
        if here != home and (here in owned or is_connector(here) or (is_checkout(here) and not shared)):
            if here not in owned:
                owned.append(here)
            dirs[:] = []
            continue
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and here / d not in skip
                         and not (here / d).is_symlink()
                         and not RUNTIME.fullmatch((here / d).relative_to(home).as_posix()))
        for name in sorted(files):
            path = here / name
            if path in skip or path.is_symlink():
                continue
            if path.suffix.lower() not in TEXT_SUFFIXES:
                if MENTION.search(name):
                    mentions.append((path, 0))
                continue
            try:
                if path.stat().st_size > MAX_BYTES:
                    unreadable.append(path)
                    continue
                text = path.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                unreadable.append(path)
                continue
            lines = sum(1 for line in text.splitlines() if MENTION.search(line))
            if lines or MENTION.search(name):
                mentions.append((path, lines))
    return sorted(owned), mentions, unreadable


def report(home, ignored, keep_connector=False):
    """Print what is left; True when nothing is and every file could be read."""
    owned, mentions, unreadable = find(home, ignored)
    kept = [path for path in owned if keep_connector and is_connector(path)]
    owned = [path for path in owned if path not in kept]
    for path in kept:
        print(f"kept      {path}")
    for path in owned:
        print(f"delete    {path}")
    for path, lines in mentions:
        print(f"mentions  {path} ({lines} lines)")
    for path in unreadable:
        print(f"unread    {path}")
    print(f"{len(owned)} to delete, {len(mentions)} mentions, {len(unreadable)} unread")
    return not (owned or mentions or unreadable)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("mode", choices=("list", "delete"))
    parser.add_argument("--ignore", action="append", default=[], help="a file or directory to leave out")
    parser.add_argument("--keep-connector", action="store_true", help="keep the Garmin connector files")
    args = parser.parse_args(argv)
    home = pathlib.Path.home()
    if args.mode == "delete":
        # `brief.py teardown --all` removes these files once Wrist Bridge has ended the pairing.
        tokens = [p for p in (home / ".config" / "garmin" / name for name in PAIRING_TOKENS) if p.exists()]
        if tokens:
            print("still paired: run `brief.py teardown --all` first; nothing was deleted")
            return 2
        for path in find(home, args.ignore)[0]:
            if args.keep_connector and is_connector(path):
                continue
            shutil.rmtree(path)
            print(f"deleted   {path}")
    return 0 if report(home, args.ignore, args.keep_connector) else 1


if __name__ == "__main__":
    sys.exit(main())
