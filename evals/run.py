#!/usr/bin/env python3
"""PacePal assistant behaviour eval.

  python3 evals/run.py list
  python3 evals/run.py run --all [--model M ...] [--repeat N] [--out DIR] [--repo PATH] [--jobs N]
  python3 evals/run.py run --only 04 15 [--model claude-haiku-5-5]
  python3 evals/run.py report DIR
  python3 evals/run.py compare BASELINE_DIR CANDIDATE_DIR

See evals/README.md. Results go outside the repository (default ~/.local/share/pacepal-evals/<time>).
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import datetime as dt
import hashlib
import json
import os
import pathlib
import shutil
import subprocess
import sys
import threading
import time

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from ppeval import bridge as bridgemod  # noqa: E402
from ppeval import report  # noqa: E402
from ppeval import runner  # noqa: E402
from ppeval import sandbox as sb  # noqa: E402
from ppeval import scenarios  # noqa: E402

DEFAULT_MODEL = "claude-sonnet-5-5"
JUDGE_MODEL = "claude-opus-5-5"
RESULTS_HOME = pathlib.Path(os.environ.get("XDG_DATA_HOME") or pathlib.Path.home() / ".local" / "share") / "pacepal-evals"


def git_head(path):
    try:
        head = subprocess.run(["git", "-C", str(path), "rev-parse", "--short", "HEAD"], capture_output=True,
                              text=True, timeout=10).stdout.strip()
        dirty = bool(subprocess.run(["git", "-C", str(path), "status", "--porcelain"], capture_output=True,
                                    text=True, timeout=30).stdout.strip())
        return head or None, dirty
    except (OSError, subprocess.SubprocessError):
        return None, None


def claude_version():
    try:
        return subprocess.run(["claude", "--version"], capture_output=True, text=True, timeout=30).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None


def inside(child, parent):
    try:
        pathlib.Path(child).resolve().relative_to(pathlib.Path(parent).resolve())
        return True
    except ValueError:
        return False


def cmd_list(_args):
    for s in scenarios.ALL:
        print(f"{s.id:38} {s.local_time}  {s.channel:5} {len(s.turns)} turn(s)  {s.summary}")
    return 0


def rubric_digest():
    """Compare only like-for-like tasks, fixtures, grading code and judge instructions."""
    digest = hashlib.sha256()
    for name in ("scenarios", "fixtures", "checks", "judge", "runner"):
        digest.update((HERE / "ppeval" / (name + ".py")).read_bytes())
    return digest.hexdigest()


def cmd_run(args):
    repo = pathlib.Path(args.repo).resolve()
    if not (repo / "SKILL.md").is_file() or not (repo / "scripts" / "brief.py").is_file():
        raise SystemExit(f"{repo} is not a pacepal-recovery checkout (needs SKILL.md and scripts/brief.py)")
    chosen = scenarios.select(None if args.all else args.only)
    models = args.model or [DEFAULT_MODEL]
    out = pathlib.Path(args.out).expanduser().resolve() if args.out else RESULTS_HOME / time.strftime("%Y%m%d-%H%M%S")
    if inside(out, repo) or inside(out, HERE.parent):
        raise SystemExit("results must live outside the repository; choose another --out")
    if sb.inside_git_worktree(out):
        raise SystemExit(f"{out} is inside a git work tree; the assistant must run outside any repository")
    bridge_dir = pathlib.Path(args.bridge_dir).resolve() if args.bridge_dir else bridgemod.default_bridge_dir(repo)
    needs_bridge = any(s.bridge != "none" for s in chosen)
    if needs_bridge and (not bridge_dir or not bridgemod.bridge_python(bridge_dir)):
        raise SystemExit("watch scenarios need a Wrist Bridge checkout with .venv: set PACEPAL_BRIDGE_DIR or "
                         "--bridge-dir (default ../garmin-watch-face-bridge/bridge)")
    out.mkdir(parents=True, exist_ok=True)
    repo_head, repo_dirty = git_head(repo)
    bridge_head, _ = git_head(bridge_dir) if bridge_dir else (None, None)
    started = time.time()
    meta = {"rubric": rubric_digest(), "repo": str(repo), "repo_head": repo_head, "repo_dirty": repo_dirty,
            "bridge_dir": str(bridge_dir) if bridge_dir else None, "bridge_head": bridge_head,
            "models": models, "judge_model": args.judge_model, "repeat": args.repeat,
            "scenarios": [s.id for s in chosen], "claude_version": claude_version(),
            "started_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"), "argv": sys.argv[1:]}
    previous = report.load_meta(out)
    if previous:  # a later invocation into the same results (e.g. re-running one scenario)
        if any(previous.get(key) != meta[key] for key in ("rubric", "judge_model")):
            raise SystemExit("Rubric or judge changed. Start a new --out directory.")
        previous.setdefault("later_runs", []).append(meta)
        previous["models"] = list(dict.fromkeys(previous.get("models", []) + models))
        meta = previous
    snapshot = out / "checkouts" / time.strftime("%Y%m%dT%H%M%S")
    run_meta = meta["later_runs"][-1] if previous else meta
    run_meta["checkout_snapshot"] = str(snapshot)
    run_meta["checkout_sha256"] = sb.snapshot_checkout(repo, snapshot)
    (out / "meta.json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
    runner.ensure_env_safe()
    work = []
    for m in models:
        for s in chosen:
            for k in range(1, args.repeat + 1):
                run_dir = out / m.replace(":", "_") / s.id / f"r{k}"
                done = json.loads((run_dir / "result.json").read_text()) if (run_dir / "result.json").is_file() else None
                if done and (done.get("verdict") != "error" or not args.rerun_errors):
                    continue
                if run_dir.exists():
                    if not args.rerun_errors:
                        raise SystemExit(f"{run_dir} exists; use a new --out or --rerun-errors")
                    shutil.rmtree(run_dir)  # an earlier errored or unfinished run of this same results folder
                work.append((s, m, k, run_dir))
    print(f"{len(work)} run(s) → {out}", flush=True)
    stop = threading.Event()

    def one(job):
        s, model, k, run_dir = job
        if stop.is_set():
            print(f"  {model:22} {s.id:38} r{k}  SKIPPED (usage limit reached; rerun with --rerun-errors)", flush=True)
            return None
        res = runner.run_one(s, repo=snapshot, run_dir=run_dir, model=model, judge_model=args.judge_model,
                             bridge_dir=bridge_dir, skip_judge=args.no_judge)
        if res.get("usage_limit"):
            stop.set()
        print(f"  {model:22} {s.id:38} r{k}  {res['verdict'].upper():5}  ${res['cost_usd']['total']:.2f}  "
              f"{res['wall_seconds']:.0f}s" + (f"  ({res.get('error')})" if res.get("error") else ""), flush=True)
        return res

    with cf.ThreadPoolExecutor(max_workers=max(1, args.jobs)) as pool:
        list(pool.map(one, work))
    target = meta["later_runs"][-1] if meta.get("later_runs") else meta
    target["finished_at"] = dt.datetime.now().astimezone().isoformat(timespec="seconds")
    target["elapsed_seconds"] = round(time.time() - started)
    (out / "meta.json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
    summary, text = report.write_summary(out)
    print(text)
    print(f"results: {out}")
    return 0 if all(c["passed"] == c["runs"] for c in summary["cells"].values()) else 1


def cmd_report(args):
    _, text = report.write_summary(args.dir)
    print(text)
    return 0


def cmd_compare(args):
    gate, text = report.compare(args.baseline, args.candidate)
    if args.out:
        if inside(args.out, HERE.parent):
            raise SystemExit("write the comparison outside the repository")
        pathlib.Path(args.out).write_text(text, encoding="utf-8")
    print(text)
    return report.GATE_EXIT[gate]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list", help="list the scenarios")
    r = sub.add_parser("run", help="run scenarios")
    pick = r.add_mutually_exclusive_group(required=True)
    pick.add_argument("--all", action="store_true", help="every scenario")
    pick.add_argument("--only", nargs="+", metavar="ID", help="scenario ids or number prefixes (e.g. 04 15)")
    r.add_argument("--model", action="append", metavar="MODEL",
                   help=f"host model; repeat to run several (default {DEFAULT_MODEL}). "
                        "A prefix picks the host adapter, e.g. claude:claude-haiku-5-5")
    r.add_argument("--judge-model", default=JUDGE_MODEL)
    r.add_argument("--repeat", type=int, default=1, help="runs per scenario and model")
    r.add_argument("--out", help="results directory (default ~/.local/share/pacepal-evals/<time>)")
    r.add_argument("--repo", default=str(HERE.parent), help="pacepal-recovery checkout to test (default: this one)")
    r.add_argument("--bridge-dir", help="Wrist Bridge checkout's bridge/ dir with .venv "
                                        "(default $PACEPAL_BRIDGE_DIR or ../garmin-watch-face-bridge/bridge)")
    r.add_argument("--jobs", type=int, default=1, help="runs in parallel (default 1)")
    r.add_argument("--no-judge", action="store_true", help="code checks only (judge items are not graded)")
    r.add_argument("--rerun-errors", action="store_true",
                   help="with an existing --out: run again only the runs that ended in a harness error or never ran")
    rep = sub.add_parser("report", help="rewrite summary.json and report.md of a results directory")
    rep.add_argument("dir")
    c = sub.add_parser("compare", help="baseline vs candidate per scenario and item, plus cost; exit 0 = gate "
                                       "passes, 1 = FAIL, 3 = INCOMPLETE")
    c.add_argument("baseline")
    c.add_argument("candidate")
    c.add_argument("--out", help="also write the comparison to this file (outside the repository)")
    args = ap.parse_args(argv)
    return {"list": cmd_list, "run": cmd_run, "report": cmd_report, "compare": cmd_compare}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
