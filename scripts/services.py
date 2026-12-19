"""Private service preferences and read-only reconciliation with host scheduler rows.

The saved setup (services.json) is read and written only here: saved_setup, save_setup and
remove_setup.
"""
from __future__ import annotations

import datetime as dt
import json
import shlex
from pathlib import Path
import sys

import errors
import state

REPO = Path(__file__).resolve().parents[1]
SCHEMA_VERSION = 1
# The host jobs `setup` prints: their commands (run_command) and schedule (build_trigger_plan). A `run` whose command
# carries another version, or lacks one of JOB_FLAGS, still runs with the defaults of what it lacks and
# tells the user once what changed (orchestrator.update_notice).
JOBS_VERSION = 3
JOB_FLAGS = ("jobs_version", "channel", "trigger", "tz", "services")
# What a user of each channel notices since an older job version, for the update notice
# (orchestrator.update_notice).
JOBS_CHANGES = {
    2: {"watch": "Each card a watch job puts on the watch now also goes to the user's chat; "
                 "`setup --no-mirror-chat` keeps the cards off chat."},
    3: {"chat": "The morning summary checks again until last night's sleep reaches Garmin, up to 18:00, "
                "instead of stopping after the first try; setting the jobs up again adds those checks."},
}
NAMES = ("morning", "bedtime", "activity", "journal")
CHANNELS = ("chat", "watch")
TRIGGER_TIERS = ("webhook", "hook", "timer", "cron", "none")
# The tiers where Wrist Bridge wakes the assistant: it POSTs to a webhook job, or a host hook
# (Muse) fetches the same wakes every HOOK_INTERVAL_SECONDS.
WAKE_TIERS = ("webhook", "hook")
HOOK_INTERVAL_SECONDS = 300
DEFAULT_WAKE = "07:30"
DEFAULT_BUFFER_MIN = 30
DEFAULT_LEAD_MIN = 60
DEFAULT_EVENING_AT = "20:00"
# The evening run is early enough to size the bedtime card for the usual 9 hours of sleep and the
# reminder lead, with EVENING_RUN_MARGIN_MIN to spare, and never before EARLIEST_EVENING_AT.
EVENING_SLEEP_MIN = 9 * 60
EVENING_RUN_MARGIN_MIN = 30
EARLIEST_EVENING_AT = 17 * 60
LAST_MORNING_CHECK_MIN = 17 * 60 + 45
CRON_MORNING_MAX_GAP_MIN = 120
WATCH_DEFAULT_SERVICES = ("morning", "bedtime", "activity", "journal")
CHAT_DEFAULT_SERVICES = ("morning", "journal")
WEBHOOK_SERVICES = ("morning", "activity")
# The job a wake-tier setup adds, by tier: its id, and the host job row's trigger.
WAKE_JOB_IDS = {"webhook": "pacepal-webhook", "hook": "pacepal-wake-hook"}
# Card languages a user can choose instead of the watch's; `setup --lang watch` drops the choice.
CARD_LANGS = ("en", "zht", "zhs", "fr", "ja")
FOLLOW_WATCH = "watch"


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


def default_evening_at(wake, buffer_min=DEFAULT_BUFFER_MIN, lead_min=DEFAULT_LEAD_MIN):
    """The evening run's time when the user named none: DEFAULT_EVENING_AT, or earlier for an early wake."""
    hour, minute = _parse_hhmm(wake)
    latest = (hour * 60 + minute - EVENING_SLEEP_MIN - buffer_min - lead_min - EVENING_RUN_MARGIN_MIN) % 1440
    start = max(EARLIEST_EVENING_AT, min(_parse_hhmm(DEFAULT_EVENING_AT)[0] * 60, latest))
    return _format_hhmm(start)


def _format_hhmm(total_minutes):
    total_minutes = total_minutes % (24 * 60)
    return f"{total_minutes // 60:02d}:{total_minutes % 60:02d}"


def add_commands(parser):
    sub = parser.add_subparsers(dest="operation", required=True)
    status = sub.add_parser("status", help="show saved preferences and optionally compare a fresh host job listing")
    status.add_argument("--jobs", metavar="FILE", help="current host rows in JSON, or - for stdin")


def preference(data):
    if (not isinstance(data, dict) or data.get("channel") not in CHANNELS
            or not isinstance(data.get("timezone"), str) or not data["timezone"]
            or not isinstance(data.get("services"), list) or not data["services"]
            or any(name not in NAMES for name in data["services"])):
        raise ValueError("invalid saved service selection")
    if data.get("trigger_tier") not in TRIGGER_TIERS:
        raise ValueError(f"invalid trigger_tier: {data.get('trigger_tier')!r}; run `brief.py setup` again")
    result = {key: data[key] for key in ("channel", "timezone", "services", "trigger_tier")}
    if isinstance(data.get("host"), str) and data["host"]:
        result["host"] = data["host"]
    if data.get("lang") is not None:
        if data["lang"] not in CARD_LANGS:
            raise ValueError(f"invalid card language: {data['lang']!r}")
        result["lang"] = data["lang"]
    if isinstance(data.get("mirror_chat"), bool):
        result["mirror_chat"] = data["mirror_chat"]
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
        if sched.get("evening_at_source") in ("auto", "user"):
            cleaned["evening_at_source"] = sched["evening_at_source"]
        if cleaned:
            result["schedule"] = cleaned
    if "plan_path" in data and data["plan_path"] is not None:
        result["plan_path"] = str(data["plan_path"])
    return result


def _path():
    """Where `setup` saves the service selection. Only this module reads or writes the file."""
    return state.state_dir() / "services.json"


def _load(path):
    """Validated saved service preferences, or None when none are saved under this schema version."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    if not isinstance(data, dict) or data.get("schema_version") != SCHEMA_VERSION:
        return None  # a setup saved before versioning: run setup again
    return {"schema_version": SCHEMA_VERSION, **preference(data)}


def has_setup_file():
    """An unrecognized or damaged existing setup is still an existing installation."""
    return _path().exists()


def saved_setup(*, strict=False):
    """The saved setup, or None when none is saved under this schema version.

    A file that cannot be read or does not validate counts as no saved setup, because `setup`
    replaces it. With strict=True (`services status`) it is a config error that says so."""
    try:
        return _load(_path())
    except (OSError, ValueError) as err:
        if strict:
            raise errors.BriefError(errors.CONFIG, f"the saved setup cannot be read ({err}); "
                                    "run `brief.py setup` again") from None
        return None


def save_setup(config):
    """Save the setup privately; raises OSError when the state directory is not writable."""
    state.write_private_json(_path(), config)


def remove_setup():
    _path().unlink(missing_ok=True)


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
                trigger_tier=None, enabled_services=None, host=None, lang=None, mirror_chat=True):
    """The shell command of a host job: update the checkout, then `brief.py run`. It carries every
    choice, so a job never depends on files kept between runs; `run webhook` reads Bridge's event
    JSON on stdin, which `update` leaves unread."""
    parts = ["python3 scripts/brief.py update && python3 scripts/brief.py run", slot,
             "--jobs-version", str(JOBS_VERSION), "--channel", channel]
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
    if host:
        parts += ["--host", host]
    if lang:
        parts += ["--lang", lang]
    if channel == "watch" and not mirror_chat:
        parts += ["--no-mirror-chat"]
    return " ".join(parts)


def job_text(command, webhook=False):
    """The whole text of a host job, for the agent to copy: where the command runs, what it reads and
    who handles its result. Each host worded these its own way, or left them out."""
    # The redirect belongs to `run`, the last command: a pipe into the whole line would feed `update`.
    body, stdin = ("save the webhook request body to a temporary file BODY, ", " < BODY") if webhook else ("", "")
    return f"In {REPO}, {body}run `{command}{stdin}`, then handle its result as SKILL.md there says."


def job_changes(jobs_version, channel):
    """What changed for a user of channel since a job of jobs_version (None: before versions), oldest
    first. A job without --channel ran the watch path."""
    return [JOBS_CHANGES[v][channel or "watch"] for v in sorted(JOBS_CHANGES)
            if (jobs_version or 0) < v <= JOBS_VERSION and (channel or "watch") in JOBS_CHANGES[v]]


def job_mismatch(args):
    """How a `run` command differs from what this version's `setup` prints, or None when it does not.

    args: the parsed `run` arguments, where a flag the command lacks is None."""
    missing = [f"--{flag.replace('_', '-')}" for flag in JOB_FLAGS if getattr(args, flag, None) is None]
    if args.jobs_version == JOBS_VERSION and not missing:
        return None
    return {"jobs_version": args.jobs_version, "current_jobs_version": JOBS_VERSION, "missing_flags": missing}


def build_trigger_plan(channel, enabled_services, trigger_tier, wake=DEFAULT_WAKE, evening_at=DEFAULT_EVENING_AT,
                       timezone=None, buffer_min=None, lead_min=None, plan=None, host=None, lang=None,
                       mirror_chat=True):
    """Build the minimal declarative trigger list for a given host capability tier.

    mirror_chat: on the watch path each job's entry says whether the cards it publishes also go to
    chat (its result's chat_mirror)."""
    if trigger_tier not in TRIGGER_TIERS:
        raise ValueError(f"invalid trigger_tier: {trigger_tier!r}")
    if trigger_tier == "none":
        return []
    enabled = set(enabled_services)

    def command(slot):
        return run_command(slot, channel, timezone, wake, buffer_min, lead_min, plan, trigger_tier, enabled_services,
                           host, lang, mirror_chat)
    triggers = []
    if "morning" in enabled:
        coverage = ""
        if "journal" in enabled and (channel == "chat" or mirror_chat):
            coverage += "; can ask journal questions in chat"
        if channel == "watch" and "bedtime" in enabled:
            coverage += "; can prepare the bedtime card independently of the evening update"
        if "activity" in enabled:
            coverage += "; also catches up on completed workouts"
        # Without a timer or a Bridge wake, fixed checks catch a late sleep upload; chat has no Bridge wake.
        if trigger_tier == "cron" or (channel == "chat" and trigger_tier != "timer"):
            for idx, hhmm in enumerate(cron_morning_checkpoints(wake), start=1):
                triggers.append({
                    "id": f"pacepal-morning-{idx}",
                    "service": "morning",
                    "channel": channel,
                    "trigger": "schedule",
                    "time_local": hhmm,
                    "command": command("morning"),
                    "purpose": "one of the fixed morning checks: the first run after last night's sleep reaches "
                               f"Garmin sends {'the summary' if channel == 'chat' else 'the card'} once{coverage}",
                })
        else:
            entry = {
                "id": "pacepal-morning",
                "service": "morning",
                "channel": channel,
                "trigger": "schedule",
                "time_local": wake,
                "command": command("morning"),
                "purpose": ("the morning reading in chat" if channel == "chat" else "the morning card") + coverage,
            }
            if trigger_tier == "timer":
                entry["dynamic_retry"] = True
                entry["purpose"] += "; schedules its own retry while last night's sleep is missing"
            triggers.append(entry)
    if "bedtime" in enabled or "activity" in enabled:
        triggers.append({
            "id": "pacepal-evening",
            "service": "evening",
            "channel": channel,
            "trigger": "schedule",
            "time_local": evening_at,
            "command": command("evening"),
            "purpose": " and ".join(name for svc, name in (("bedtime", "the bedtime card"),
                                                           ("activity", "reviews of workouts no event covered"))
                                    if svc in enabled),
        })
    if channel == "watch" and trigger_tier in WAKE_TIERS and (enabled & set(WEBHOOK_SERVICES)):
        events = [r for r, svc in (("morning_awaiting_sleep", "morning"), ("step_goal", "morning"),
                                   ("activity_completed", "activity"))
                  if svc in enabled] + ["ping"]
        purpose = ("runs when Wrist Bridge wakes the assistant (sleep arrived, a workout ended, the step goal) "
                   "and checks every enabled service")
        if trigger_tier == "webhook":
            triggers.append({
                "id": WAKE_JOB_IDS["webhook"],
                "service": "webhook",
                "channel": "watch",
                "trigger": "webhook",
                "events": events,
                "command": command("webhook"),
                "stdin": "the webhook request body (Bridge's event JSON)",
                "register_command": "python3 scripts/brief.py wake register",
                "purpose": purpose,
            })
        else:
            triggers.append({
                "id": WAKE_JOB_IDS["hook"],
                "service": "webhook",
                "channel": "watch",
                "trigger": "hook",
                "interval_seconds": HOOK_INTERVAL_SECONDS,
                "events": events,
                "hook_script": "scripts/muse_hook.sh",
                "poll_command": "python3 scripts/brief.py wake poll",
                "command": command("webhook"),
                "stdin": "the JSON the hook handed over with its wake, whole or only its payload",
                "register_command": "python3 scripts/brief.py wake register --poll",
                "purpose": purpose + "; the hook asks Wrist Bridge every 5 minutes and wakes the assistant "
                           "only when there is a new wake",
            })
    if channel == "watch":
        for entry in triggers:
            entry["chat_mirror"] = mirror_chat
            if mirror_chat:
                entry["purpose"] += "; a copy of each card it puts on the watch goes to chat"
    for entry in triggers:
        if entry["trigger"] != "hook":
            entry["job_text"] = job_text(entry["command"], entry["trigger"] == "webhook")
    return triggers


def teardown_selection(selected, remove_services=None, remove_all=False):
    """Compute remaining services, webhook retention, and host slots to remove.

    The wake job's slot is `webhook`, or `hook` on a hook-tier setup; without a saved setup the
    tier is unknown, so both are listed."""
    if selected is None:
        return {
            "remaining_services": [],
            "removed_services": [],
            "webhook_still_needed": False,
            "slots_to_remove": ["morning", "evening", "webhook", "hook"],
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
        slots_to_remove.append("hook" if selected["trigger_tier"] == "hook" else "webhook")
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
            or type(row.get("enabled")) is not bool or trigger not in ("schedule", *WAKE_TIERS)
            or (trigger in WAKE_TIERS and row["service"] not in ("activity", "morning"))):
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
    # Optional: the number after --jobs-version in the job's command, 0 for a command without it.
    version = row.get("jobs_version")
    if version is not None and (type(version) is not int or version < 0):
        raise ValueError("jobs_version must be the job command's --jobs-version number, or 0 without one")
    return ({key: row[key] for key in ("id", "service", "channel", "trigger", "enabled")} | {"next_run": next_run}
            | ({"jobs_version": version} if version is not None else {}))


def plan_for(selected):
    """The host jobs a saved setup calls for: the `required_triggers` that `setup` printed."""
    sched = selected.get("schedule") or {}
    return build_trigger_plan(selected["channel"], selected["services"], selected["trigger_tier"],
                              wake=sched.get("wake", DEFAULT_WAKE),
                              evening_at=sched.get("evening_at", DEFAULT_EVENING_AT),
                              timezone=selected.get("timezone"), buffer_min=sched.get("buffer_min"),
                              lead_min=sched.get("lead_min"), plan=selected.get("plan_path"),
                              host=selected.get("host"), lang=selected.get("lang"),
                              mirror_chat=selected.get("mirror_chat", True))


def job_check(expected, jobs):
    """Compare the host's job rows with the jobs the saved setup expects, by id. outdated: the jobs
    whose rows name a jobs_version older than JOBS_VERSION (a row without one is not judged)."""
    rows = {job["id"]: job for job in jobs}
    wanted = [t["id"] for t in expected]
    outdated = {job["id"] for job in jobs if job.get("jobs_version") is not None and job["jobs_version"] < JOBS_VERSION}
    return {"missing": [i for i in wanted if i not in rows],
            "disabled": [i for i in wanted if i in rows and not rows[i]["enabled"]],
            "unexpected": [i for i in rows if i not in wanted],
            "outdated": [i for i in rows if i in outdated]}


def service_gaps(selected, jobs):
    """Known gaps between the selection and the host jobs; None when the jobs were not listed.

    The watch morning card appears only after last night's sleep reaches Garmin, so a webhook-tier
    host needs an enabled webhook job (a hook-tier host: an enabled hook) and at least one enabled
    scheduled morning run. Timer and cron tiers only require an enabled scheduled morning run; none
    tier expects no background jobs.
    Without a saved setup there is nothing to compare: run `brief.py setup` first."""
    if jobs is None:
        return None
    if selected is None or selected["trigger_tier"] == "none":
        return []
    if selected["channel"] != "watch" or "morning" not in selected["services"]:
        return []
    tier = selected["trigger_tier"]
    required = (tier, "schedule") if tier in WAKE_TIERS else ("schedule",)
    return [{"service": "morning", "channel": "watch", "missing": trigger} for trigger in required
            if not any(job["service"] == "morning" and job["channel"] == "watch"
                       and job["trigger"] == trigger and job["enabled"] for job in jobs)]


def read_host_jobs(path, stdin=None):
    """Host job rows from a JSON file (or - for stdin), validated like `services status --jobs`."""
    raw = (stdin or sys.stdin).read() if path == "-" else Path(path).read_text(encoding="utf-8")
    rows = json.loads(raw)
    if not isinstance(rows, list):
        raise ValueError("host job listing must be a JSON array")
    return [host_job(row) for row in rows]


def morning_timing(config, triggers):
    """Keep the wake reference separate from the planned checks and observed runs."""
    first = next((t["time_local"] for t in triggers
                  if t["service"] == "morning" and t["trigger"] == "schedule"), None)
    return {"wake_reference": config["schedule"]["wake"], "first_planned_check": first,
            "journal_with_morning": bool(first and "journal" in config["services"]
                                         and (config["channel"] == "chat" or config.get("mirror_chat", True)))}


def next_host_morning_run(jobs, now_ts, until):
    """Epoch seconds of the earliest enabled scheduled watch morning run in (now_ts, until), else None.

    Only a scheduled job counts: a webhook job or hook runs when Wrist Bridge wakes the assistant,
    which is exactly what is not available to someone who needs this time."""
    times = []
    for job in jobs or []:
        if (job["service"] == "morning" and job["channel"] == "watch" and job["trigger"] == "schedule"
                and job["enabled"] and job["next_run"]):
            when = int(dt.datetime.fromisoformat(job["next_run"].replace("Z", "+00:00")).timestamp())
            if now_ts < when < until:
                times.append(when)
    return min(times) if times else None


def next_runs_local(jobs, selected, now):
    """First future scheduled check per service from host rows, never the setup template."""
    from evidence import timezone  # evidence also reads saved_setup from this module

    try:
        tz = timezone(selected["timezone"] if selected else None)
    except (errors.BriefError, ValueError):
        return {}  # No trustworthy local time. The host rows still carry their original offsets.
    earliest = {}
    for job in jobs:
        service = job["service"]
        if not job["enabled"] or job["trigger"] != "schedule" or not job["next_run"]:
            continue
        if selected and (job["channel"] != selected["channel"] or service not in selected["services"]):
            continue
        when = dt.datetime.fromisoformat(job["next_run"].replace("Z", "+00:00"))
        if when > now and (service not in earliest or when < earliest[service]):
            earliest[service] = when
    return {name: when.astimezone(tz).isoformat() for name, when in earliest.items()}


def run(args):
    """Reading never schedules, pairs, posts, or verifies a host run."""
    selected = saved_setup(strict=True)
    jobs = None
    if args.jobs:
        try:
            jobs = read_host_jobs(args.jobs, getattr(args, "stdin", None))
        except (OSError, ValueError) as err:
            raise errors.BriefError(errors.CONFIG, f"invalid --jobs listing: {err}") from None
    result = {"kind": "service_status", "selection": selected}
    if jobs is not None:
        result["next_run_local"] = next_runs_local(jobs, selected, dt.datetime.now(dt.timezone.utc))
    if selected and "journal" in selected["services"]:
        result["journal_delivery"] = "chat_only"
    result.update(host_jobs=jobs, gaps=service_gaps(selected, jobs))
    if selected is not None:
        result["selected_service_count"] = len(selected["services"])
        expected = plan_for(selected)
        result["morning_timing"] = morning_timing(selected, expected)
        if result["morning_timing"]["journal_with_morning"]:
            result["journal_schedule"] = "Explain that chat questions run with the morning checks, without a separate job."
        result["expected_jobs"] = [{key: t[key] for key in ("id", "trigger", "time_local", "interval_seconds",
                                                            "events", "chat_mirror", "purpose")
                                    if key in t} for t in expected]
        if jobs is not None:
            result["job_check"] = job_check(expected, jobs)
        checks = sum(t["service"] == "morning" for t in expected)
        if checks > 1:
            result["expected_morning_schedule"] = {"checks_per_day": checks, "daily_reading_limit": 1}
    return result
