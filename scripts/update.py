"""`brief.py update`: bring this checkout to the published main before a host job runs.

Host jobs run `brief.py update && brief.py run ...`, so every run uses the published assistant.
The update refuses to run over local edits to tracked files or local commits: a job must not run
code that differs from what was published.
"""
from __future__ import annotations

import pathlib
import subprocess

import errors

REPO = pathlib.Path(__file__).resolve().parent.parent
REMOTE = "origin"
BRANCH = "main"
TIMEOUT_S = 60


def _git(*args):
    try:
        done = subprocess.run(["git", "-C", str(REPO), *args], stdin=subprocess.DEVNULL, capture_output=True,
                              text=True, timeout=TIMEOUT_S, check=False)
    except FileNotFoundError:
        raise errors.BriefError(errors.CONFIG, "git is not installed on this host") from None
    except subprocess.TimeoutExpired:
        raise errors.BriefError(errors.TRANSIENT, f"git {args[0]} timed out after {TIMEOUT_S}s") from None
    return done


def run():
    """Fast-forward the checkout to origin/main; return what changed."""
    before = _git("rev-parse", "HEAD")
    if before.returncode != 0:
        raise errors.BriefError(errors.CONFIG, f"{REPO} is not a git checkout of the assistant")
    fetch = _git("fetch", "--quiet", REMOTE, BRANCH)
    if fetch.returncode != 0:
        raise errors.BriefError(errors.TRANSIENT, f"git fetch failed: {fetch.stderr.strip()[:200]}")
    dirty = _git("status", "--porcelain", "--untracked-files=no").stdout.strip()
    if dirty:
        raise errors.BriefError(errors.CONFIG, "tracked files in the checkout were edited locally; "
                                "restore them with `git checkout -- .` and run again")
    merge = _git("merge", "--ff-only", "--quiet", "FETCH_HEAD")
    head = _git("rev-parse", "HEAD").stdout.strip()
    fetched = _git("rev-parse", "FETCH_HEAD").stdout.strip()
    if merge.returncode != 0 or head != fetched:
        raise errors.BriefError(errors.CONFIG, "the checkout has local commits that are not on origin/main; "
                                f"reset it with `git reset --hard {REMOTE}/{BRANCH}` and run again")
    return {"kind": "update", "status": "ok", "head": head, "updated": head != before.stdout.strip()}
