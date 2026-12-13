"""`brief.py update`: bring this checkout to its published code before a host job runs.

Host jobs run `brief.py update && brief.py run ...`, so every run uses the published assistant. A
user install follows the newest release, the highest `assistant-YYYYMMDD.N` tag on origin, and sits
on it with a detached HEAD; while origin has no such tag it follows `main`. A test install on a
pull-request branch follows that branch until the branch is merged or gone from origin, then goes
back to the newest release (or `main`). A release is a tag pushed on a commit of `main`: a merge
reaches users once it is tagged.

The update refuses to run over local edits to tracked files or local commits: a job must not run
code that differs from what was published. An unreachable origin (fetch or ls-remote fails, git
times out) never blocks the job: the checkout stays as it is, the result has status `stale` with the
reason, and the exit code is 0.
"""
from __future__ import annotations

import pathlib
import re
import subprocess

import errors

REPO = pathlib.Path(__file__).resolve().parent.parent
REMOTE = "origin"
BRANCH = "main"
TAG_GLOB = "assistant-*"
TAG_RE = re.compile(r"^assistant-(\d{8})\.(\d+)$")
TIMEOUT_S = 60


class _Unreachable(Exception):
    """origin could not be reached; the update keeps the checkout as it is."""


def _git(*args, network=False):
    try:
        done = subprocess.run(["git", "-C", str(REPO), *args], stdin=subprocess.DEVNULL, capture_output=True,
                              text=True, timeout=TIMEOUT_S, check=False)
    except FileNotFoundError:
        raise errors.BriefError(errors.CONFIG, "git is not installed on this host") from None
    except subprocess.TimeoutExpired:
        if network:
            raise _Unreachable(f"git {args[0]} timed out after {TIMEOUT_S}s") from None
        raise errors.BriefError(errors.TRANSIENT, f"git {args[0]} timed out after {TIMEOUT_S}s") from None
    return done


def _tracking(branch):
    return f"refs/remotes/{REMOTE}/{branch}"


def _release_ref(tag):
    return f"refs/remotes/{REMOTE}/release/{tag}"


def _on_origin(branch):
    """Whether origin still has the branch; `ls-remote --exit-code` exits 2 when it has none."""
    listed = _git("ls-remote", "--exit-code", "--heads", REMOTE, f"refs/heads/{branch}", network=True)
    if listed.returncode not in (0, 2):
        raise _Unreachable(f"git ls-remote failed: {listed.stderr.strip()[:200]}")
    return listed.returncode == 0


def _newest_release():
    """The newest `assistant-YYYYMMDD.N` tag fetched from origin, or None."""
    listed = _git("for-each-ref", "--format=%(refname:strip=4)", f"refs/remotes/{REMOTE}/release/")
    found = []
    for name in listed.stdout.split():
        match = TAG_RE.match(name)
        if match:
            found.append(((int(match.group(1)), int(match.group(2))), name))
    return max(found)[1] if found else None


def _published(rev="HEAD"):
    """Whether `rev` is on origin's main or in a release: anything else is a local commit."""
    contained = _git("for-each-ref", "--contains", rev, "--format=%(refname)", _tracking(BRANCH),
                     f"refs/remotes/{REMOTE}/release/")
    return bool(contained.stdout.strip())


def _checkout(*args, what):
    switched = _git("checkout", "--quiet", *args)
    if switched.returncode != 0:
        raise errors.BriefError(errors.CONFIG, f"could not switch the checkout to {what}: "
                                f"{switched.stderr.strip()[:200]}")


def _switch_to_main():
    if _git("rev-parse", "--verify", "--quiet", f"refs/heads/{BRANCH}").returncode == 0:
        _checkout(BRANCH, what=BRANCH)
    else:
        _checkout("-b", BRANCH, _tracking(BRANCH), what=BRANCH)


def _result(before, branch, **extra):
    head = _git("rev-parse", "HEAD").stdout.strip()
    return {"kind": "update", "status": "ok", "head": head, "branch": branch, "updated": head != before,
            **extra}


def _follow_release(tag, before):
    """Put the checkout on the release tag's commit, detached."""
    target = _git("rev-parse", f"{_release_ref(tag)}^{{commit}}").stdout.strip()
    if _git("rev-parse", "HEAD").stdout.strip() != target:
        if not _published("HEAD"):
            raise errors.BriefError(errors.CONFIG, "the checkout has local commits that are not on "
                                    f"{REMOTE}; reset it with `git reset --hard {_tracking(BRANCH)}` and run again")
        _checkout("--detach", target, what=tag)
    return _result(before, None, release=tag)


def _follow_main(before, branch):
    """Fast-forward main (a detached checkout without a release goes back to it first)."""
    if branch is None:
        if not _published("HEAD"):
            raise errors.BriefError(errors.CONFIG, "the checkout has local commits that are not on "
                                    f"{REMOTE}; reset it with `git reset --hard {_tracking(BRANCH)}` and run again")
        _switch_to_main()
    elif branch != BRANCH:
        _switch_to_main()
    merge = _git("merge", "--ff-only", "--quiet", _tracking(BRANCH))
    head = _git("rev-parse", "HEAD").stdout.strip()
    if merge.returncode != 0 or head != _git("rev-parse", _tracking(BRANCH)).stdout.strip():
        raise errors.BriefError(errors.CONFIG, f"the checkout has local commits that are not on {REMOTE}/{BRANCH}; "
                                f"reset it with `git reset --hard {REMOTE}/{BRANCH}` and run again")
    return _result(before, BRANCH)


def run():
    """Move the checkout to its published code; return what changed, or `stale` when origin is unreachable."""
    before = _git("rev-parse", "HEAD")
    if before.returncode != 0:
        raise errors.BriefError(errors.CONFIG, f"{REPO} is not a git checkout of the assistant")
    before = before.stdout.strip()
    dirty = _git("status", "--porcelain", "--untracked-files=no").stdout.strip()
    if dirty:
        raise errors.BriefError(errors.CONFIG, "tracked files in the checkout were edited locally; "
                                "restore them with `git checkout -- .` and run again")
    current = _git("rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
    branch = None if current in ("", "HEAD") else current
    try:
        pr_branch = branch if branch not in (None, BRANCH) and _on_origin(branch) else None
        refspecs = [f"+refs/heads/{b}:{_tracking(b)}" for b in (BRANCH, pr_branch) if b]
        refspecs.append(f"+refs/tags/{TAG_GLOB}:refs/remotes/{REMOTE}/release/{TAG_GLOB}")
        fetch = _git("fetch", "--quiet", "--prune", REMOTE, *refspecs, network=True)
        if fetch.returncode != 0:
            raise _Unreachable(f"git fetch failed: {fetch.stderr.strip()[:200]}")
    except _Unreachable as unreachable:
        result = _result(before, branch, reason=str(unreachable))
        result["status"] = "stale"
        return result
    left = None
    if pr_branch and _git("merge-base", "--is-ancestor", _tracking(pr_branch), _tracking(BRANCH)).returncode != 0:
        # A test install: the pull request's branch is open on origin.
        merge = _git("merge", "--ff-only", "--quiet", _tracking(pr_branch))
        head = _git("rev-parse", "HEAD").stdout.strip()
        if merge.returncode != 0 or head != _git("rev-parse", _tracking(pr_branch)).stdout.strip():
            raise errors.BriefError(errors.CONFIG, "the checkout has local commits that are not on "
                                    f"{REMOTE}/{pr_branch}; reset it with `git reset --hard {REMOTE}/{pr_branch}` "
                                    "and run again")
        return _result(before, pr_branch)
    if branch not in (None, BRANCH):
        left = branch  # The pull request was merged or its branch deleted: the install goes back.
    tag = _newest_release()
    result = _follow_release(tag, before) if tag else _follow_main(before, branch)
    if left:
        result["left_branch"] = left
    return result
