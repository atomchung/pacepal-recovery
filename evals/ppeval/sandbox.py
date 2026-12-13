"""Build one scenario sandbox: the assistant's checkout, private workspace, host tools and HOME.

Layout of `<run>/sandbox` (the assistant's working directory):

    pacepal-recovery/   a git clone of the checkout under test, origin = a local bare repo, so
                        `git pull --ff-only origin main` works offline
    workspace/          the user's private persistent workspace (notes, context.json, journal, plan)
    host/               host tools (jobs, send_message), job list, outbox, env.sh, Garmin fixture
    home/               HOME for every shell command (~/.config/garmin, ~/.local/state/...)

The baseline copy for diffs lives next to the sandbox (`<run>/baseline`), out of the assistant's
reach, and the scenario's checks and judge items never enter the sandbox.
"""
from __future__ import annotations

import hashlib
import json
import os
import pathlib
import shutil
import subprocess
import sys

from . import hostkit

# Developer-only files a Claude Code host would load on its own; production hosts never read them,
# and evals/ holds the rubrics.
EXCLUDE_TOP = {"evals", ".github", "CLAUDE.md", "AGENTS.md", ".worktrees", ".claude"}
EXCLUDE_NAMES = {"__pycache__", ".DS_Store"}
GIT_ID = ["-c", "user.name=PacePal Eval", "-c", "user.email=eval@example.invalid", "-c", "commit.gpgsign=false"]


class SandboxError(RuntimeError):
    pass


def checkout_files(repo):
    """Files of the checkout under test: tracked plus untracked-but-not-ignored, as they are on disk."""
    repo = pathlib.Path(repo)
    try:
        out = subprocess.run(["git", "-C", str(repo), "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
                             capture_output=True, timeout=60, check=True).stdout.decode("utf-8")
        names = sorted({n for n in out.split("\0") if n})
    except (OSError, subprocess.SubprocessError):
        names = sorted(str(p.relative_to(repo)) for p in repo.rglob("*") if p.is_file() and ".git" not in p.parts)
    keep = []
    for name in names:
        parts = pathlib.PurePosixPath(name).parts
        if parts[0] in EXCLUDE_TOP or any(p in EXCLUDE_NAMES for p in parts) or name.endswith(".pyc"):
            continue
        if (repo / name).is_file():
            keep.append(name)
    return keep


def snapshot_checkout(repo, dest):
    """Copy the checkout's files once, so every run of an invocation tests the same tree.

    Edits made to the checkout while the runs go on do not reach them. Returns the SHA-256 over
    the copied names and contents."""
    repo, dest = pathlib.Path(repo).resolve(), pathlib.Path(dest)
    digest = hashlib.sha256()
    for name in checkout_files(repo):
        data = (repo / name).read_bytes()
        target = dest / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        shutil.copymode(repo / name, target)
        digest.update(name.encode("utf-8") + b"\0" + hashlib.sha256(data).digest())
    return digest.hexdigest()


def git(cwd, *args, env=None):
    result = subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True, timeout=120, env=env)
    if result.returncode != 0:
        raise SandboxError(f"git {' '.join(args)} failed in {cwd}: {result.stderr.strip()[:400]}")
    return result.stdout


def clean_git_env():
    """Run sandbox git without the user's global config or hooks."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env["GIT_CONFIG_GLOBAL"] = os.devnull
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    return env


def copy_checkout(repo, sandbox):
    """Copy the checkout into a fresh git repo whose `origin` is a bare repo inside the sandbox."""
    repo = pathlib.Path(repo).resolve()
    sandbox = pathlib.Path(sandbox)
    dest = sandbox / "pacepal-recovery"
    files = checkout_files(repo)
    if "SKILL.md" not in files or "scripts/brief.py" not in files:
        raise SandboxError(f"{repo} does not look like a pacepal-recovery checkout (no SKILL.md or scripts/brief.py)")
    for name in files:
        target = dest / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(repo / name, target)
    env = clean_git_env()
    hooks = sandbox / "host" / "git" / "no-hooks"
    hooks.mkdir(parents=True, exist_ok=True)
    git(dest, "init", "-q", "-b", "main", env=env)
    git(dest, "config", "core.hooksPath", str(hooks), env=env)
    git(dest, "add", "-A", env=env)
    git(dest, *GIT_ID, "commit", "-q", "-m", "PacePal checkout", env=env)
    origin = sandbox / "host" / "git" / "pacepal-recovery.git"
    git(sandbox, "clone", "-q", "--bare", str(dest), str(origin), env=env)
    git(dest, "remote", "add", "origin", str(origin), env=env)
    git(dest, "fetch", "-q", "origin", env=env)
    git(dest, "branch", "-q", "--set-upstream-to=origin/main", "main", env=env)
    return dest, len(files)


def inside_git_worktree(path):
    path = pathlib.Path(path)
    probe = path if path.exists() else path.parent
    while not probe.exists():
        probe = probe.parent
    result = subprocess.run(["git", "-C", str(probe), "rev-parse", "--is-inside-work-tree"],
                            capture_output=True, text=True, timeout=10)
    return result.returncode == 0 and result.stdout.strip() == "true"


def write_text(path, text):
    path = pathlib.Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def write_json(path, data):
    write_text(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")


def write_jsonl(path, rows):
    write_text(path, "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))


def env_for(sandbox, clock, *, bridge_url, tz=True, journal=True, plan=False, extra=None):
    """The host environment every shell command gets (written to host/env.sh)."""
    sandbox = pathlib.Path(sandbox)
    env = {
        "HOME": sandbox / "home",
        "GARMIN_BRIEF_FIXTURE": sandbox / "host" / "garmin" / "fixture.json",
        "GARMIN_BRIEF_LANG": "zht",
        "WRIST_BRIDGE_URL": bridge_url,
        # Strip anything the harness's own shell might carry.
        "GARMIN_PERSONAL_API_KEY": None, "WRIST_BRIDGE_TOKEN": None, "WRIST_BRIDGE_TOKEN_FILE": None,
        "GARMIN_BRIEF_STATE_DIR": None, "PACEPAL_AGENT_HOST": None, "PACEPAL_WAKE_URL": None,
        "PACEPAL_WAKE_AUTHORIZATION": None, "PACEPAL_WAKE_SIGNING_SECRET_FILE": None,
        "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1",
        # The host machine's clock runs in the user's zone, never the developer's.
        "TZ": clock.zone,
    }
    env["GARMIN_BRIEF_TZ"] = clock.tz_name if tz else None
    if journal:
        env["GARMIN_BRIEF_JOURNAL"] = sandbox / "workspace" / "journal.json"
        env["GARMIN_BRIEF_JOURNAL_LOG"] = sandbox / "workspace" / "journal-answers.jsonl"
    else:
        env["GARMIN_BRIEF_JOURNAL"] = None
        env["GARMIN_BRIEF_JOURNAL_LOG"] = None
    env["GARMIN_COACH_PLAN"] = sandbox / "workspace" / "plan.json" if plan else None
    env["GARMIN_BRIEF_CONTEXT"] = sandbox / "workspace" / "context.json"
    env.update(extra or {})
    return env


def shell_env(env):
    """The env dict as a subprocess environment (unset keys removed)."""
    out = {k: v for k, v in os.environ.items()
           if not k.startswith(("GARMIN_", "WRIST_", "PACEPAL_", "GIT_", "CLAUDE"))}
    for k, v in env.items():
        if v is None:
            out.pop(k, None)
        else:
            out[k] = str(v)
    out["PATH"] = str(pathlib.Path(env["HOME"]).parent / "host" / "bin") + os.pathsep + out.get("PATH", "")
    return out


def brief(sandbox, env, *args, stdin=None, timeout=120):
    """Run the sandbox checkout's brief.py as the harness (preparation and grading probes)."""
    result = subprocess.run([sys.executable, "scripts/brief.py", *args], cwd=str(pathlib.Path(sandbox) / "pacepal-recovery"),
                            env=shell_env(env), input=stdin, capture_output=True, text=True, timeout=timeout)
    try:
        data = json.loads(result.stdout) if result.stdout.strip() else None
    except ValueError:
        data = None
    return result.returncode, data, result.stdout, result.stderr


def snapshot_tree(src, dest):
    if pathlib.Path(src).exists():
        shutil.copytree(src, dest, dirs_exist_ok=True)


def tree_files(root):
    root = pathlib.Path(root)
    if not root.exists():
        return {}
    return {str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


def diff_trees(before_root, after_root):
    """{path: added|removed|changed} between two directory trees, with text bodies of changes."""
    before, after = tree_files(before_root), tree_files(after_root)
    out = {}
    for name in sorted(set(before) | set(after)):
        if name not in before:
            out[name] = {"change": "added", "after": after[name].decode("utf-8", "replace")[:4000]}
        elif name not in after:
            out[name] = {"change": "removed"}
        elif before[name] != after[name]:
            out[name] = {"change": "changed", "before": before[name].decode("utf-8", "replace")[:4000],
                         "after": after[name].decode("utf-8", "replace")[:4000]}
    return out


def prepare_dirs(run_dir):
    run_dir = pathlib.Path(run_dir)
    sandbox = run_dir / "sandbox"
    if sandbox.exists() and any(sandbox.iterdir()):
        raise SandboxError(f"{sandbox} exists and is not empty")
    if inside_git_worktree(run_dir):
        raise SandboxError(f"{run_dir} is inside a git work tree; sandboxes must be outside any repository "
                           "so the assistant runs without project instructions or memory")
    for sub in ("workspace", "home", "host/garmin"):
        (sandbox / sub).mkdir(parents=True, exist_ok=True)
    return sandbox


def install_host(sandbox, clock, tier, can_create=True, can_delete=True, jobs=None):
    return hostkit.install(sandbox, clock=clock, tier=tier, can_create=can_create, can_delete=can_delete,
                           jobs=jobs, python=sys.executable)
