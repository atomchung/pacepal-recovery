"""Private service preferences and read-only reconciliation with host scheduler rows."""
from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
import sys

NAMES = ("morning", "bedtime", "activity", "journal")
CHANNELS = ("chat", "watch")


def add_commands(parser):
    sub = parser.add_subparsers(dest="operation", required=True)
    select = sub.add_parser("select", help="save the complete agreed selection without changing any host jobs")
    select.add_argument("services", nargs="+", choices=NAMES)
    select.add_argument("--channel", required=True, choices=CHANNELS,
                        help="destination for recovery cards; journal always goes to private chat")
    select.add_argument("--tz", help="user's timezone or GARMIN_BRIEF_TZ")
    status = sub.add_parser("status", help="show saved preferences and optionally compare a fresh host job listing")
    status.add_argument("--jobs", metavar="FILE", help="current host rows in JSON, or - for stdin")


def preference(data):
    if (not isinstance(data, dict) or data.get("channel") not in CHANNELS
            or not isinstance(data.get("timezone"), str) or not data["timezone"]
            or not isinstance(data.get("services"), list) or not data["services"]
            or any(name not in NAMES for name in data["services"])):
        raise ValueError("invalid saved service selection")
    return {key: data[key] for key in ("channel", "timezone", "services")}


def host_job(row):
    """Accept just scheduler metadata; do not propagate host prompts, URLs or credentials."""
    if not isinstance(row, dict):
        raise ValueError("expected a host job object")
    job_id = row.get("id")
    if not isinstance(job_id, str) or not job_id.strip() or "://" in job_id:
        raise ValueError("provide a non-secret host job identifier")
    trigger = row.get("trigger")
    if (row.get("service") not in NAMES or row.get("channel") not in CHANNELS
            or type(row.get("enabled")) is not bool or trigger not in ("schedule", "webhook")
            or (trigger == "webhook" and row["service"] not in ("activity", "morning"))):
        raise ValueError("invalid service, channel, enabled state or trigger in host listing")
    next_run = row.get("next_run")
    if trigger == "schedule" and row["enabled"]:
        try:
            when = dt.datetime.fromisoformat(next_run.replace("Z", "+00:00"))
            if when.utcoffset() is None:
                raise ValueError
        except (AttributeError, ValueError):
            raise ValueError("an enabled schedule needs next_run with a UTC offset") from None
    else:
        next_run = None
    return {key: row[key] for key in ("id", "service", "channel", "trigger", "enabled")} | {"next_run": next_run}


def service_gaps(selected, jobs):
    """Known gaps between the selection and the host jobs; None when the jobs were not listed.

    The watch morning card appears only after last night's sleep reaches Garmin, so it needs an
    enabled webhook job (the same endpoint as post-workout, routed by reason) and at least one
    enabled scheduled morning run in case a wake is lost."""
    if jobs is None:
        return None
    watch_morning = ((selected is not None and selected["channel"] == "watch" and "morning" in selected["services"])
                     or any(job["service"] == "morning" and job["channel"] == "watch" for job in jobs))
    if not watch_morning:
        return []
    return [{"service": "morning", "channel": "watch", "missing": trigger} for trigger in ("webhook", "schedule")
            if not any(job["service"] == "morning" and job["channel"] == "watch"
                       and job["trigger"] == trigger and job["enabled"] for job in jobs)]


def read_host_jobs(path):
    """Host job rows from a JSON file (or - for stdin), validated like `services status --jobs`."""
    raw = sys.stdin.read() if path == "-" else Path(path).read_text(encoding="utf-8")
    rows = json.loads(raw)
    if not isinstance(rows, list):
        raise ValueError("host job listing must be a JSON array")
    return [host_job(row) for row in rows]


def next_host_morning_run(jobs, now_ts, until):
    """Epoch seconds of the earliest enabled scheduled watch morning run in (now_ts, until), else None.

    Only a scheduled job counts: a webhook job runs when Wrist Bridge wakes the assistant, which is
    exactly what is not available to someone who needs this time."""
    times = []
    for job in jobs or []:
        if (job["service"] == "morning" and job["channel"] == "watch" and job["trigger"] == "schedule"
                and job["enabled"] and job["next_run"]):
            when = int(dt.datetime.fromisoformat(job["next_run"].replace("Z", "+00:00")).timestamp())
            if now_ts < when < until:
                times.append(when)
    return min(times) if times else None


def run(args, path, write_private, timezone):
    """Selecting is atomic. Reading never schedules, pairs, posts, or verifies a host run."""
    if args.operation == "select":
        selected = {"channel": args.channel, "timezone": str(timezone(args)),
                    "services": list(dict.fromkeys(args.services))}
        write_private(path, selected)
        return {"kind": "service_selection", "selection": selected}
    try:
        selected = preference(json.loads(path.read_text(encoding="utf-8")))
    except FileNotFoundError:
        selected = None
    jobs = None
    if args.jobs:
        jobs = read_host_jobs(args.jobs)
    return {"kind": "service_status", "selection": selected, "host_jobs": jobs, "gaps": service_gaps(selected, jobs)}
