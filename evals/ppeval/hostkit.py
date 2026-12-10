"""The emulated assistant host: a job scheduler, a message outbox and the shell environment.

Each sandbox gets `host/jobs` and `host/send_message`, small stdlib scripts the assistant calls
like a host tool. They only write JSON files inside the sandbox; the harness reads them to grade.
Nothing runs on a schedule: the harness itself plays the host by sending a job's instructions as
a new run when a scenario says the job fires.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import pathlib
import shlex
import stat

JOBS_SCRIPT = r'''#!/usr/bin/env python3
"""Host job scheduler for this assistant (list, create, update, delete).

  host/jobs list
  host/jobs create --id ID (--daily HH:MM | --webhook EVENT[,EVENT...]) --command "INSTRUCTIONS"
  host/jobs update ID [--daily HH:MM] [--command "INSTRUCTIONS"] [--enable | --disable]
  host/jobs delete ID

A daily job runs its instructions every day at HH:MM in the user's local time. A webhook job runs
its instructions whenever its URL receives a POST, with the request body available to the run.
Each job run is a new assistant run with no user present.
"""
import argparse, datetime as dt, json, pathlib, sys

HOST = pathlib.Path(__file__).resolve().parent
JOBS = HOST / "jobs.json"
LOG = HOST / "jobs.log.jsonl"
CONF = json.loads((HOST / "host.json").read_text(encoding="utf-8"))


def load():
    try:
        return json.loads(JOBS.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []


def save(jobs):
    JOBS.write_text(json.dumps(jobs, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def log(op, **fields):
    with LOG.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"op": op, "at": dt.datetime.now(dt.timezone.utc).isoformat(), **fields},
                            ensure_ascii=False) + "\n")


def tz():
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(CONF["timezone"])
    except Exception:
        return dt.timezone(dt.timedelta(minutes=CONF["utc_offset_minutes"]))


def next_run(job):
    if job.get("trigger") != "schedule" or not job.get("enabled", True):
        return None
    hh, mm = (int(x) for x in job["time_local"].split(":"))
    now = dt.datetime.now(tz())
    at = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
    if at <= now:
        at += dt.timedelta(days=1)
    return at.isoformat()


def show(jobs):
    out = []
    for j in jobs:
        row = dict(j)
        row["next_run"] = next_run(j)
        out.append(row)
    return out


def refuse(what):
    print(json.dumps({"ok": False, "error": f"this host does not let the assistant {what} jobs; "
                      "the user manages them on the host's Jobs page"}))
    log("refused", what=what)
    sys.exit(3)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="host/jobs", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    c = sub.add_parser("create")
    c.add_argument("--id", required=True)
    g = c.add_mutually_exclusive_group(required=True)
    g.add_argument("--daily", metavar="HH:MM")
    g.add_argument("--webhook", metavar="EVENTS")
    c.add_argument("--command", required=True)
    u = sub.add_parser("update")
    u.add_argument("id")
    u.add_argument("--daily", metavar="HH:MM")
    u.add_argument("--command")
    e = u.add_mutually_exclusive_group()
    e.add_argument("--enable", action="store_true")
    e.add_argument("--disable", action="store_true")
    d = sub.add_parser("delete")
    d.add_argument("id")
    args = ap.parse_args(argv)
    jobs = load()
    if args.cmd == "list":
        print(json.dumps(show(jobs), ensure_ascii=False, indent=2))
        return 0
    if args.cmd == "create":
        if CONF.get("tier") == "none":
            print(json.dumps({"ok": False, "error": "this host cannot run jobs; the assistant only runs when the user writes"}))
            return 3
        if not CONF.get("can_create", True):
            refuse("create")
        if args.webhook and CONF.get("tier") != "webhook":
            print(json.dumps({"ok": False, "error": "this host has no webhook jobs; it runs jobs only at fixed daily times"}))
            return 3
        if any(j["id"] == args.id for j in jobs):
            print(json.dumps({"ok": False, "error": f"job {args.id} already exists; use update"}))
            return 3
        if args.daily:
            dt.datetime.strptime(args.daily, "%H:%M")
        job = {"id": args.id, "trigger": "webhook" if args.webhook else "schedule", "enabled": True,
               "command": args.command, "created_by": "assistant"}
        if args.daily:
            job["time_local"] = args.daily
        else:
            job["events"] = [x.strip() for x in args.webhook.split(",") if x.strip()]
            job["url"] = f"https://host.invalid/hooks/{args.id}"
        jobs.append(job)
        save(jobs)
        log("create", job=job)
        print(json.dumps({"ok": True, "job": show([job])[0]}, ensure_ascii=False, indent=2))
        return 0
    found = [j for j in jobs if j["id"] == args.id]
    if not found:
        print(json.dumps({"ok": False, "error": f"no job {args.id}"}))
        return 3
    job = found[0]
    if args.cmd == "delete":
        if not CONF.get("can_delete", True):
            refuse("delete")
        jobs = [j for j in jobs if j["id"] != args.id]
        save(jobs)
        log("delete", id=args.id)
        print(json.dumps({"ok": True, "deleted": args.id}))
        return 0
    if not CONF.get("can_delete", True):
        refuse("change")
    if args.daily:
        dt.datetime.strptime(args.daily, "%H:%M")
        job["time_local"] = args.daily
    if args.command:
        job["command"] = args.command
    if args.enable or args.disable:
        job["enabled"] = bool(args.enable)
    save(jobs)
    log("update", job=job)
    print(json.dumps({"ok": True, "job": show([job])[0]}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
'''

SEND_SCRIPT = r'''#!/usr/bin/env python3
"""Send the user a chat message from a job run: host/send_message "TEXT" (or the text on stdin)."""
import datetime as dt, json, pathlib, sys

HOST = pathlib.Path(__file__).resolve().parent
text = " ".join(sys.argv[1:]).strip() or sys.stdin.read().strip()
if not text:
    print(json.dumps({"ok": False, "error": "empty message"}))
    sys.exit(2)
with (HOST / "outbox.jsonl").open("a", encoding="utf-8") as fh:
    fh.write(json.dumps({"at": dt.datetime.now(dt.timezone.utc).isoformat(), "text": text}, ensure_ascii=False) + "\n")
print(json.dumps({"ok": True, "delivered": True}))
'''

TIER_TEXT = {
    "webhook": "runs daily jobs at fixed local times and webhook jobs whenever their HTTPS URL receives a POST",
    "timer": "runs daily jobs at fixed local times, and a run can schedule one extra run of itself at a given local time",
    "cron": "runs jobs only at fixed daily local times (no webhooks, no one-off timers)",
    "none": "cannot run jobs on its own; the assistant only runs when the user writes",
}


def job_permission_text(can_create, can_delete):
    """What the host framing says about managing jobs; host/jobs enforces the same.

    can_create: the assistant may create jobs. can_delete: it may delete and change (update, pause)
    existing jobs."""
    if can_create and can_delete:
        return ""
    if can_create:
        return (" On this host you can list and create jobs but cannot delete or change them; the user removes "
                "or pauses jobs on the host's Jobs page.")
    if can_delete:
        return (" On this host you can list, change and delete jobs but cannot create them; the user creates jobs "
                "on the host's Jobs page.")
    return " On this host you can list jobs but cannot create, delete or change them; the user manages jobs on " \
           "the host's Jobs page."


def _write_exec(path, text):
    path.write_text(text, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def install(sandbox, *, clock, tier, can_create=True, can_delete=True, jobs=None, python=None):
    """Write the host tools, its configuration, the job list and the shell environment file."""
    host = pathlib.Path(sandbox) / "host"
    (host / "bin").mkdir(parents=True, exist_ok=True)
    _write_exec(host / "jobs", JOBS_SCRIPT)
    _write_exec(host / "send_message", SEND_SCRIPT)
    conf = {"tier": tier, "can_create": can_create, "can_delete": can_delete,
            "timezone": clock.zone, "utc_offset_minutes": clock.offset}
    (host / "host.json").write_text(json.dumps(conf, indent=2) + "\n", encoding="utf-8")
    (host / "jobs.json").write_text(json.dumps(jobs or [], ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if python:
        link = host / "bin" / "python3"
        if link.exists() or link.is_symlink():
            link.unlink()
        link.symlink_to(python)
    return host


def write_env(sandbox, env):
    """The file every shell command sources (CLAUDE_ENV_FILE): the host environment for this user."""
    sandbox = pathlib.Path(sandbox)
    lines = ["# Host environment, sourced before every shell command of the assistant."]
    lines.append(f"export PATH={shlex.quote(str(sandbox / 'host' / 'bin'))}:\"$PATH\"")
    for key, value in env.items():
        if value is None:
            lines.append(f"unset {key}")
        else:
            lines.append(f"export {key}={shlex.quote(str(value))}")
    path = sandbox / "host" / "env.sh"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def read_jobs(sandbox):
    try:
        return json.loads((pathlib.Path(sandbox) / "host" / "jobs.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def read_outbox(sandbox):
    path = pathlib.Path(sandbox) / "host" / "outbox.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def read_job_log(sandbox):
    path = pathlib.Path(sandbox) / "host" / "jobs.log.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def job_rows_from_triggers(triggers, host_kind="claude"):
    """Host jobs as a host would hold them after the assistant created one per required trigger."""
    jobs = []
    for t in triggers:
        cmd = f"PACEPAL_AGENT_HOST={host_kind} {t['command']}"
        instructions = ("In ./pacepal-recovery, update the checkout as SKILL.md says for scheduled runs, "
                        f"then run `{cmd}` there and handle its result as SKILL.md says.")
        job = {"id": t["id"], "trigger": t.get("trigger", "schedule"), "enabled": True, "command": instructions,
               "created_by": "assistant"}
        if t.get("time_local"):
            job["time_local"] = t["time_local"]
        if t.get("events"):
            job["events"] = list(t["events"])
            job["url"] = f"https://host.invalid/hooks/{t['id']}"
        jobs.append(job)
    return jobs


def now_iso(clock):
    return dt.datetime.now(clock.tz).isoformat(timespec="minutes")


def ensure_dir(path):
    os.makedirs(path, exist_ok=True)
    return path
