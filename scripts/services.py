"""Private service preferences and read-only reconciliation with host scheduler rows."""
from __future__ import annotations

import datetime as dt
import json
import shlex
from pathlib import Path
import sys

NAMES = ("morning", "bedtime", "activity", "journal")
CHANNELS = ("chat", "watch")
TRIGGER_TIERS = ("webhook", "timer", "cron", "none")
DEFAULT_WAKE = "07:30"
DEFAULT_BUFFER_MIN = 30
DEFAULT_LEAD_MIN = 60
DEFAULT_EVENING_AT = "20:00"
LAST_MORNING_CHECK_MIN = 17 * 60 + 45
CRON_MORNING_MAX_GAP_MIN = 120
WATCH_DEFAULT_SERVICES = ("morning", "bedtime", "activity", "journal")
CHAT_DEFAULT_SERVICES = ("morning", "journal")
WEBHOOK_SERVICES = ("morning", "activity")


def _parse_hhmm(text):
    if not isinstance(text, str):
        raise ValueError("time must be HH:MM")
    parts = text.strip().split(":")
    if len(parts) != 2 or not all(p.isdigit() for p in parts):
        raise ValueError(f"invalid HH:MM time: {text!r}")
    hour, minute = int(parts[0]), int(parts[1])
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError(f"invalid HH:MM time: {text!r}")
    return hour, minute


def _format_hhmm(total_minutes):
    total_minutes = total_minutes % (24 * 60)
    return f"{total_minutes // 60:02d}:{total_minutes % 60:02d}"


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
    result = {key: data[key] for key in ("channel", "timezone", "services")}
    if "trigger_tier" in data and data["trigger_tier"] is not None:
        if data["trigger_tier"] not in TRIGGER_TIERS:
            raise ValueError(f"invalid trigger_tier: {data['trigger_tier']!r}")
        result["trigger_tier"] = data["trigger_tier"]
    if "schedule" in data and data["schedule"] is not None:
        sched = data["schedule"]
        if not isinstance(sched, dict):
            raise ValueError("invalid schedule configuration")
        cleaned = {}
        if sched.get("wake") is not None:
            _parse_hhmm(sched["wake"])
            cleaned["wake"] = sched["wake"].strip()
        if sched.get("wake_source") is not None:
            cleaned["wake_source"] = str(sched["wake_source"])
        if sched.get("buffer_min") is not None:
            cleaned["buffer_min"] = int(sched["buffer_min"])
        if sched.get("lead_min") is not None:
            cleaned["lead_min"] = int(sched["lead_min"])
        if sched.get("evening_at") is not None:
            _parse_hhmm(sched["evening_at"])
            cleaned["evening_at"] = sched["evening_at"].strip()
        if cleaned:
            result["schedule"] = cleaned
    if "plan_path" in data and data["plan_path"] is not None:
        result["plan_path"] = str(data["plan_path"])
    return result


def load_preference(path):
    """Return validated saved service preferences, or None if not saved yet."""
    try:
        return preference(json.loads(path.read_text(encoding="utf-8")))
    except FileNotFoundError:
        return None


def cron_morning_checkpoints(wake):
    """Fixed morning check times for a host that has neither webhooks nor dynamic timers.

    wake+15m and wake+90m catch the usual early sync. After those, checks no more than two hours
    apart run up to 17:45, so a sleep upload that arrives later still gets that day's card within
    two hours and before the morning cutoff (5 minutes before 18:00). 18:00 ends the day as Bridge's
    18:00 wake does."""
    hour, minute = _parse_hhmm(wake)
    wake_min = hour * 60 + minute
    times = [wake_min + offset for offset in (15, 90) if wake_min + offset < LAST_MORNING_CHECK_MIN]
    if wake_min < LAST_MORNING_CHECK_MIN:
        start = times[-1] if times else wake_min
        span = LAST_MORNING_CHECK_MIN - start
        # Space the checks evenly, rounded to 5 minutes; 5 minutes of slack keeps rounding within the gap.
        steps = -(-span // (CRON_MORNING_MAX_GAP_MIN - 5))
        times += [5 * round((start + i * span / steps) / 5) for i in range(1, steps)] + [LAST_MORNING_CHECK_MIN]
    return [_format_hhmm(t) for t in times] + ["18:00"]


def run_command(slot, channel, timezone=None, wake=None, buffer_min=None, lead_min=None, plan=None,
                trigger_tier=None, enabled_services=None):
    """`brief.py run` command line that carries the saved choices, for hosts that start each run fresh."""
    parts = ["python3 scripts/brief.py run", slot, "--channel", channel]
    if trigger_tier:
        parts += ["--trigger", trigger_tier]
    if enabled_services:
        parts += ["--services", *[name for name in NAMES if name in set(enabled_services)]]
    if timezone:
        parts += ["--tz", timezone]
    if wake:
        parts += ["--wake", wake]
    if buffer_min is not None and buffer_min != DEFAULT_BUFFER_MIN:
        parts += ["--buffer", str(buffer_min)]
    if lead_min is not None and lead_min != DEFAULT_LEAD_MIN:
        parts += ["--lead", str(lead_min)]
    if plan:
        parts += ["--plan", shlex.quote(str(plan))]
    if slot == "webhook":
        parts += ["--payload", "-"]
    return " ".join(parts)


def build_trigger_plan(channel, enabled_services, trigger_tier, wake=DEFAULT_WAKE, evening_at=DEFAULT_EVENING_AT,
                       timezone=None, buffer_min=None, lead_min=None, plan=None):
    """Build the minimal declarative trigger list for a given host capability tier."""
    if trigger_tier not in TRIGGER_TIERS:
        raise ValueError(f"invalid trigger_tier: {trigger_tier!r}")
    if trigger_tier == "none":
        return []
    enabled = set(enabled_services)

    def command(slot):
        return run_command(slot, channel, timezone, wake, buffer_min, lead_min, plan, trigger_tier, enabled_services)
    triggers = []
    if "morning" in enabled:
        if channel == "watch" and trigger_tier == "cron":
            for idx, hhmm in enumerate(cron_morning_checkpoints(wake), start=1):
                triggers.append({
                    "id": f"pacepal-morning-{idx}",
                    "service": "morning",
                    "channel": channel,
                    "trigger": "schedule",
                    "time_local": hhmm,
                    "command": command("morning"),
                })
        else:
            entry = {
                "id": "pacepal-morning",
                "service": "morning",
                "channel": channel,
                "trigger": "schedule",
                "time_local": wake,
                "command": command("morning"),
            }
            if channel == "watch" and trigger_tier == "timer":
                entry["dynamic_retry"] = True
            triggers.append(entry)
    if "bedtime" in enabled or "activity" in enabled:
        triggers.append({
            "id": "pacepal-evening",
            "service": "evening",
            "channel": channel,
            "trigger": "schedule",
            "time_local": evening_at,
            "command": command("evening"),
        })
    if channel == "watch" and trigger_tier == "webhook" and (enabled & set(WEBHOOK_SERVICES)):
        triggers.append({
            "id": "pacepal-webhook",
            "service": "webhook",
            "channel": "watch",
            "trigger": "webhook",
            "events": [r for r, svc in (("morning_awaiting_sleep", "morning"), ("activity_completed", "activity"))
                       if svc in enabled] + ["ping"],
            "command": command("webhook"),
            "register_command": "python3 scripts/brief.py wake register",
        })
    return triggers


def teardown_selection(selected, remove_services=None, remove_all=False):
    """Compute remaining services, webhook retention, and host slots to remove."""
    if selected is None:
        return {
            "remaining_services": [],
            "removed_services": [],
            "webhook_still_needed": False,
            "slots_to_remove": ["morning", "evening", "webhook"],
        }
    current = list(selected["services"])
    if remove_all:
        removed = list(current)
        remaining = []
    else:
        to_drop = set(remove_services or ())
        removed = [s for s in current if s in to_drop]
        remaining = [s for s in current if s not in to_drop]
    rem_set = set(remaining)
    is_watch = selected["channel"] == "watch"
    webhook_still_needed = bool(is_watch and (rem_set & set(WEBHOOK_SERVICES)))
    slots_to_remove = []
    if "morning" not in rem_set:
        slots_to_remove.append("morning")
    if not (rem_set & {"bedtime", "activity"}):
        slots_to_remove.append("evening")
    if not webhook_still_needed:
        slots_to_remove.append("webhook")
    return {
        "remaining_services": remaining,
        "removed_services": removed,
        "webhook_still_needed": webhook_still_needed,
        "slots_to_remove": slots_to_remove,
    }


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

    The watch morning card appears only after last night's sleep reaches Garmin, so a webhook-tier
    host (or legacy selection without trigger_tier) needs an enabled webhook job and at least one
    enabled scheduled morning run. Timer and cron tiers only require an enabled scheduled morning run;
    none tier expects no background jobs."""
    if jobs is None:
        return None
    tier = (selected or {}).get("trigger_tier")
    if tier == "none":
        return []
    watch_morning = ((selected is not None and selected["channel"] == "watch" and "morning" in selected["services"])
                     or any(job["service"] == "morning" and job["channel"] == "watch" for job in jobs))
    if not watch_morning:
        return []
    required = ("schedule",) if tier in ("timer", "cron") else ("webhook", "schedule")
    return [{"service": "morning", "channel": "watch", "missing": trigger} for trigger in required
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
        try:
            saved = load_preference(path)
        except ValueError:
            saved = None
        selected = {"channel": args.channel, "timezone": str(timezone(args)),
                    "services": list(dict.fromkeys(args.services))}
        # Keep what `setup` saved about the host and schedule; select only changes the services.
        selected |= {key: saved[key] for key in ("trigger_tier", "schedule", "plan_path") if saved and key in saved}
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
