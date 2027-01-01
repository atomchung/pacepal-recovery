"""Private local state: the state directory, private files, credentials on disk and setup marks.

Layout under the state directory (GARMIN_BRIEF_STATE_DIR, default ~/.local/state/garmin-recovery-brief):
  cache/     values brief.py can recompute or fetch again (Garmin token, HRV arrival delays)
  tasks/     tasks handed to the agent and the evidence each was built from
  chat.json  what this machine already delivered in chat, by date
  services.json, onboarding.json  the saved setup and setup progress marks
Credentials live in ~/.config/garmin (or the paths the user names).
"""
from __future__ import annotations

import contextlib
import fcntl
import json
import os
import pathlib
import re
import secrets
import tempfile
import time

import onboarding

CONFIG_DIR = pathlib.Path.home() / ".config/garmin"
DEFAULT_KEY_FILE = CONFIG_DIR / "connect-personal-api-key"
DEFAULT_BRIDGE_TOKEN_FILE = CONFIG_DIR / "wrist-bridge-token"
# A Garmin bearer token the host exchanged itself, for hosts whose credential store keeps the key
# out of this script's reach (Meta Muse connectors). See garmin_client.host_access_token.
DEFAULT_ACCESS_TOKEN_FILE = CONFIG_DIR / "connect-access-token"
# Which assistant runs this copy. Sent to Wrist Bridge only as "(agent=<kind>)" so
# the maintainer can tell which hosts lose their token; Bridge keeps fixed kinds only.
DEFAULT_AGENT_HOST_FILE = CONFIG_DIR / "agent-host"


def state_dir():
    root = pathlib.Path(os.environ.get("GARMIN_BRIEF_STATE_DIR")
                        or pathlib.Path.home() / ".local/state/garmin-recovery-brief")
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    return root


def cache_path(name):
    """A file in the cache directory; deleting the directory only costs a fresh fetch."""
    directory = state_dir() / "cache"
    directory.mkdir(exist_ok=True, mode=0o700)
    return directory / name


def read_json(path):
    """The JSON in a file, or None when it is missing or unreadable."""
    try:
        return json.loads(pathlib.Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def write_private_text(path, text, *, normalize=True):
    """Write text atomically with mode 600, creating private parent directories."""
    p = pathlib.Path(path).expanduser()
    p.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, tmp_name = tempfile.mkstemp(dir=p.parent)
    tmp = pathlib.Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text.strip() + "\n" if normalize else text)
        os.replace(tmp, p)
    finally:
        tmp.unlink(missing_ok=True)
    return p


def write_private_json(path, data):
    return write_private_text(path, json.dumps(data, ensure_ascii=False))


@contextlib.contextmanager
def locked(file, wait=None):
    """Hold `file` for one read-change-write, so overlapping runs (a webhook run and a scheduled one)
    cannot lose each other's change. The lock is advisory and lasts until the block ends or the
    process exits.

    wait: seconds to wait for another writer before OSError; None waits as long as it takes."""
    file = pathlib.Path(file)
    file.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with open(file.with_name(f".{file.name}.lock"), "a", encoding="utf-8") as handle:
        deadline = None if wait is None else time.monotonic() + wait
        while True:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | (0 if deadline is None else fcntl.LOCK_NB))
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise OSError(f"{file.name} is busy with another write") from None
                time.sleep(0.05)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def read_private_text(path):
    try:
        return pathlib.Path(path).expanduser().read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def bridge_token_file(explicit=None):
    """The Wrist Bridge token file: --token-file, WRIST_BRIDGE_TOKEN_FILE, else the default."""
    raw = (explicit or os.environ.get("WRIST_BRIDGE_TOKEN_FILE") or "").strip()
    return pathlib.Path(raw).expanduser() if raw else DEFAULT_BRIDGE_TOKEN_FILE


def access_token_file():
    """The host-provided Garmin token file: GARMIN_ACCESS_TOKEN_FILE, else the default."""
    raw = os.environ.get("GARMIN_ACCESS_TOKEN_FILE", "").strip()
    return pathlib.Path(raw).expanduser() if raw else DEFAULT_ACCESS_TOKEN_FILE


def branded_bridge_file(explicit=None):
    """Local flag for the approved host. Never load an endpoint from disk."""
    tf = bridge_token_file(explicit)
    return tf.with_name(tf.name + ".pacepal")


def pending_token_file(explicit=None):
    """Token issued with a pairing code; it moves to the token file once a watch claims the code."""
    tf = bridge_token_file(explicit)
    return tf.with_name(tf.name + ".pending")


def pending_code_file(explicit=None):
    """The code issued with the pending token and its first cards, so `pair` run again shows the same ones."""
    tf = bridge_token_file(explicit)
    return tf.with_name(tf.name + ".pending-code")


def setup_card_file(explicit=None):
    """Version of the SETUP OK card sent for the current pairing, to tell when the watch shows it."""
    tf = bridge_token_file(explicit)
    return tf.with_name(tf.name + ".setup-card")


def mark_onboarding(*, reset=(), **marks):
    """Record setup evidence for `onboarding`; a state directory that cannot be written is ignored."""
    try:
        directory = state_dir()
        with locked(directory / onboarding.MARKS_FILE):
            return onboarding.record(directory, write_private_json, reset=reset, **marks)
    except OSError:
        return None


def discovery_step(day, *, workout_end=None, commit=False, reserve=False):
    """Preview or atomically advance a new installation's three mornings and first workout.

    Keep only dates and one-time markers. Older installations have no start mark.
    A failed state read/write should silence an invitation, never break a scheduled service.
    """
    try:
        directory = state_dir()
        with locked(directory / onboarding.MARKS_FILE):
            marks = onboarding.load_marks(directory)
            start = marks.get("discovery_start")
            if type(start) is not int or day < marks.get("setup_saved_on", day):
                return None
            if workout_end is not None:
                if workout_end < start or marks.get("first_workout_done"):
                    return None
                step, change = "workout", {"first_workout_done": True}
            else:
                dates = marks.get("brief_dates", [])
                if not isinstance(dates, list) or len(dates) >= 3 or (dates and day <= dates[-1]):
                    return None
                step = ("journal", "goal", "plan")[len(dates)]
                change = {"brief_dates": [*dates, day]}
            # Chat jobs send before submitting. Reserve under the same lock so concurrent
            # jobs cannot both prompt. Only a receipt can advance the morning count.
            key = f"invited_{step}"
            reserved = marks.get(key)
            if commit:
                write_private_json(directory / onboarding.MARKS_FILE, dict(marks, **change))
            elif reserve and step != "journal" and not reserved:
                write_private_json(directory / onboarding.MARKS_FILE, dict(marks, **{key: True}))
            if reserved:
                return None
            return step
    except (OSError, ValueError, TypeError):
        return None


# ---------- tasks handed to the agent ----------

TASK_SCHEMA_VERSION = 1
TASK_KEEP_SECONDS = 2 * 86400
TASK_ID = re.compile(r"[a-z_]+-\d{4}-\d{2}-\d{2}-[0-9a-f]{6}")


def tasks_dir():
    directory = state_dir() / "tasks"
    directory.mkdir(exist_ok=True, mode=0o700)
    return directory


def new_task_id(kind, for_date):
    return f"{kind}-{for_date}-{secrets.token_hex(3)}"


def save_task(record):
    """Store a task record and drop task files older than TASK_KEEP_SECONDS."""
    directory = tasks_dir()
    cutoff = time.time() - TASK_KEEP_SECONDS
    for old in directory.glob("*.json"):
        try:
            if old.stat().st_mtime < cutoff:
                old.unlink()
        except OSError:
            pass
    write_private_json(directory / f"{record['task_id']}.json", dict(record, schema_version=TASK_SCHEMA_VERSION))
    return record


def load_task(task_id):
    """The stored task record, or None when no such task exists on this machine."""
    if not TASK_ID.fullmatch(task_id or ""):
        return None
    record = read_json(tasks_dir() / f"{task_id}.json")
    if not isinstance(record, dict) or record.get("schema_version") != TASK_SCHEMA_VERSION:
        return None
    return record


def stored_tasks():
    """Every task record on this machine (the last TASK_KEEP_SECONDS)."""
    records = (read_json(path) for path in tasks_dir().glob("*.json"))
    return [r for r in records if isinstance(r, dict) and r.get("schema_version") == TASK_SCHEMA_VERSION]


# ---------- what this machine already delivered in chat ----------

CHAT_LEDGER = "chat.json"
CHAT_LEDGER_VERSION = 1
CHAT_KEEP_DAYS = 3


def chat_ledger():
    data = read_json(state_dir() / CHAT_LEDGER)
    if not isinstance(data, dict) or data.get("schema_version") != CHAT_LEDGER_VERSION:
        return {}
    days = data.get("days")
    return days if isinstance(days, dict) else {}


def chat_delivered(day, slot, item=None):
    """True when this machine already delivered the chat slot (or this activity) for the day."""
    entry = chat_ledger().get(day) or {}
    if item is None:
        return entry.get(slot) is True
    return str(item) in (entry.get(slot) or [])


def record_chat(day, slot, item=None):
    with locked(state_dir() / CHAT_LEDGER):
        days = chat_ledger()
        entry = days.setdefault(day, {})
        if item is None:
            entry[slot] = True
        else:
            entry[slot] = sorted(set(entry.get(slot) or []) | {str(item)})
        keep = sorted(days)[-CHAT_KEEP_DAYS:]
        write_private_json(state_dir() / CHAT_LEDGER,
                           {"schema_version": CHAT_LEDGER_VERSION, "days": {d: days[d] for d in keep}})


BEDTIME_RECORD = "bedtime-card.json"


def bedtime_record(night_of):
    """What this machine knows of the bedtime card it put on Wrist Bridge for the night: its version
    (ver), the in-bed time it recommends (in_bed_ts; a go-to-bed-now card shows now instead, now true)
    and the version the agent last finished (coached_ver). {} for another night or none."""
    data = read_json(state_dir() / BEDTIME_RECORD)
    return data if isinstance(data, dict) and data.get("night_of") == night_of else {}


def save_bedtime_record(night_of, **fields):
    """Change fields of the night's record; a record of another night starts again."""
    with locked(state_dir() / BEDTIME_RECORD):
        record = dict(bedtime_record(night_of), night_of=night_of, **fields)
        write_private_json(state_dir() / BEDTIME_RECORD, record)
        return record


LATE_SLEEP = "late-sleep.json"


def late_sleep(day):
    """The times to look for this day's late sleep, or None when the day's chat summary does not lack it.

    For a user without a watch; the times for a watch card are on Wrist Bridge (morning_recheck)."""
    data = read_json(state_dir() / LATE_SLEEP)
    if not isinstance(data, dict) or data.get("for_date") != day or not isinstance(data.get("times"), list):
        return None
    return [t for t in data["times"] if type(t) is int]


def save_late_sleep(day, times):
    write_private_json(state_dir() / LATE_SLEEP, {"for_date": day, "times": times})


def clear_late_sleep(day):
    """Forget this day's times; a late answer to yesterday's task leaves today's."""
    if late_sleep(day) is not None:
        (state_dir() / LATE_SLEEP).unlink(missing_ok=True)


UPDATE_NOTICE = "update_notice.json"


def update_notice_version():
    """The host job version whose update notice the user got on this machine, or None."""
    data = read_json(state_dir() / UPDATE_NOTICE)
    return data.get("jobs_version") if isinstance(data, dict) else None


def record_update_notice(jobs_version):
    write_private_json(state_dir() / UPDATE_NOTICE, {"jobs_version": jobs_version})


BLOCKED_NOTICE = "blocked_notice.json"


def blocked_notice_sent(reason):
    """True when the user was told on this machine that scheduled runs stop on `reason`, and no run
    has shown it fixed since (clear_blocked_notice)."""
    data = read_json(state_dir() / BLOCKED_NOTICE)
    return isinstance(data, dict) and data.get("reason") == reason


def record_blocked_notice(reason):
    write_private_json(state_dir() / BLOCKED_NOTICE, {"reason": reason})


def clear_blocked_notice(fixed):
    """Forget the notice when its reason is among `fixed`, so a later stop on it is news again."""
    try:
        path = state_dir() / BLOCKED_NOTICE
        data = read_json(path)
        if isinstance(data, dict) and data.get("reason") in fixed:
            path.unlink(missing_ok=True)
    except OSError:
        pass
