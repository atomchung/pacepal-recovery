"""`brief.py update`: bring this checkout to its published branch before a host job runs.

Host jobs run `brief.py update && brief.py run ...`, so every run uses the published assistant. A
checkout follows the branch it is on: `main` for users, a pull request's branch for a test install.
A test install whose branch is gone from origin or already merged into main goes back to `main`, as
does a detached checkout. The update refuses to run over local edits to tracked files or local
commits: a job must not run code that differs from what was published.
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


def _tracking(branch):
    return f"refs/remotes/{REMOTE}/{branch}"


def _on_origin(branch):
    """Whether origin still has the branch; `ls-remote --exit-code` exits 2 when it has none."""
    listed = _git("ls-remote", "--exit-code", "--heads", REMOTE, f"refs/heads/{branch}")
    if listed.returncode not in (0, 2):
        raise errors.BriefError(errors.TRANSIENT, f"git ls-remote failed: {listed.stderr.strip()[:200]}")
    return listed.returncode == 0


def _switch_to_main():
    if _git("rev-parse", "--verify", "--quiet", f"refs/heads/{BRANCH}").returncode == 0:
        switched = _git("checkout", "--quiet", BRANCH)
    else:
        switched = _git("checkout", "--quiet", "-b", BRANCH, _tracking(BRANCH))
    if switched.returncode != 0:
        raise errors.BriefError(errors.CONFIG, f"could not switch the checkout to {BRANCH}: "
                                f"{switched.stderr.strip()[:200]}")


def run():
    """Fast-forward the checkout to its branch on origin; return what changed."""
    before = _git("rev-parse", "HEAD")
    if before.returncode != 0:
        raise errors.BriefError(errors.CONFIG, f"{REPO} is not a git checkout of the assistant")
    dirty = _git("status", "--porcelain", "--untracked-files=no").stdout.strip()
    if dirty:
        raise errors.BriefError(errors.CONFIG, "tracked files in the checkout were edited locally; "
                                "restore them with `git checkout -- .` and run again")
    branch = _git("rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
    if branch in ("", "HEAD"):
        branch = BRANCH
    follows = [BRANCH] + ([branch] if branch != BRANCH and _on_origin(branch) else [])
    fetch = _git("fetch", "--quiet", REMOTE, *(f"+refs/heads/{b}:{_tracking(b)}" for b in follows))
    if fetch.returncode != 0:
        raise errors.BriefError(errors.TRANSIENT, f"git fetch failed: {fetch.stderr.strip()[:200]}")
    left = None
    if branch != BRANCH and (branch not in follows or _git(
            "merge-base", "--is-ancestor", _tracking(branch), _tracking(BRANCH)).returncode == 0):
        # The pull request was merged or its branch deleted: the install goes back to main.
        _switch_to_main()
        left, branch = branch, BRANCH
    merge = _git("merge", "--ff-only", "--quiet", _tracking(branch))
    head = _git("rev-parse", "HEAD").stdout.strip()
    fetched = _git("rev-parse", _tracking(branch)).stdout.strip()
    if merge.returncode != 0 or head != fetched:
        raise errors.BriefError(errors.CONFIG, f"the checkout has local commits that are not on {REMOTE}/{branch}; "
                                f"reset it with `git reset --hard {REMOTE}/{branch}` and run again")
    result = {"kind": "update", "status": "ok", "head": head, "branch": branch,
              "updated": head != before.stdout.strip()}
    if left:
        result["left_branch"] = left
    return result
