"""Setup progress computed from evidence, returned as structured data for the assistant to present.

A stage counts as done only when there is evidence for it: the watch reporting to Wrist Bridge, a
verified Garmin key, a watch that synced after pairing, a card the watch fetched, a scheduled run
that completed. What an assistant remembers or a user says is never evidence on its own. The watch
face install never holds setup up: it stays unconfirmed until the watch reports.

The output carries no prepared wording: each step has a key, who does it, its state and plain
English instructions. The assistant presents them in its own format and the user's language. A request
to the user comes with `reply_options`: short English labels the assistant translates, each saying what
a reply leads to, so the user can answer with one tap where the host offers tappable choices.
"""
from __future__ import annotations

import datetime as dt
import json
import pathlib
import time


MARKS_FILE = "onboarding.json"
# Connect IQ runs a watch face's background service at most once every 5 minutes, and the watch
# reaches Wrist Bridge only from it: the code claim, and a card the user asked for by holding the
# face, each take up to one interval.
WATCH_SYNC_MINUTES = 5
# The first sync after the claim comes a later interval; production pairings took 5-9 minutes.
FIRST_SYNC_MINUTES = 10
# Past this, waiting longer will not help: the user checks the phone link.
SYNC_OVERDUE_MINUTES = 12
GARMIN_KEY_URL = "https://connect.garmin.com/app/settings/personalApiToken"
GARMIN_KEY_SECRET = "GARMIN_PERSONAL_API_KEY"
# face_installed changes nothing; setup notes written by earlier releases still pass it.
USER_REPORTS = ("face_installed", "journal_skipped")

# Stage states: done; current (the one to work on); unconfirmed (the watch has not reported
# yet: never shown as done, never waited for); todo. Step states add waiting (someone other than the user's
# next tap has to happen first), blocked (needs redoing) and unknown (could not check this time).
STAGE_STATES = ("done", "current", "unconfirmed", "todo")
STEP_STATES = ("done", "current", "waiting", "blocked", "unknown", "todo")

HOW = {
    "open_key_page": "On the Garmin Connect website, open Profile and Account, then Personal API Key.",
    "create_key": "Create a key.",
    "save_secret": "Save the key in the assistant's Secrets as GARMIN_PERSONAL_API_KEY. Never paste it in chat.",
    "verify_key": "The assistant runs `brief.py check` to confirm Garmin accepts the key.",
    "get_code": "The assistant runs `brief.py pair` and shows the code exactly as returned.",
    "enter_code": "In the Connect IQ app open the watch, My Watch Faces, PacePal, Settings. Turn on step 2, "
                  "paste the code into the pairing code field and tap Save. PacePal must be installed and "
                  "the current face.",
    "watch_claims": "The watch claims the code the next time it goes online, within about 5 minutes.",
    "first_card": "In the sync that claims the code the watch brings back today's first card, or the SETUP OK "
                  "card when no card can show yet; keep the phone near the watch and hold the center of the "
                  "PacePal face to see it.",
    "chat_summary": "The assistant gives the first recovery summary in chat: on the watch path from `first_reading` in "
                    "the `pair` result, else from `brief.py morning --preview`.",
    "schedule": "The assistant saves the user's wake time with `brief.py setup` and creates the host jobs it "
                "lists.",
    "journal_choice": "The assistant asks once whether there is one thing the user suspects affects their sleep "
                      "or recovery and wants to note each day: a common one, one of their own, or none. It "
                      "becomes the third of the daily questions.",
    "first_auto_run": "The first scheduled run completes on its own and the assistant tells the user its result; on "
                      "the watch path it also shows that a run reads the Bridge token where the host keeps it. "
                      "Close with what to expect next for the services the user requested.",
}

# The one guide with a host's own steps, by `--host` value. Other hosts have none: references/setup.md covers them.
HOST_GUIDES = {kind: f"references/host-{kind}.md" for kind in ("grok", "dot", "muse")}

# Where the key goes differs by assistant: Muse has no Secrets for it. Without a known host the step says both.
SAVE_KEY_MUSE = ("Muse keeps the key in its own secure card, not in Secrets: open the card as "
                 "references/host-muse.md says and ask the user to type `ApiKey`, one space, then the key into it. "
                 "Never ask for the key in chat.")
SAVE_KEY_HOST_UNKNOWN = ("Run `onboarding` again with --host before you give this step: where the key goes depends on the "
                         "assistant. " + SAVE_KEY_MUSE + " On every other assistant: ")

# The store listing's start message names the store and says the face is not installed yet; PacePal's settings
# message does neither. Matched case-insensitively, in English, Traditional and Simplified Chinese.
_STORE_PLACE = ("connect iq store", "connect iq 商店")
_NOT_INSTALLED = ("not installed", "haven't installed", "have not installed", "還沒安裝", "尚未安裝", "还没安装", "尚未安装")


def start_origin(message):
    """Where a start message came from: ``site`` (link has from=site), ``store`` (the store listing's message:
    names the Connect IQ store and says the face is not installed yet), ``settings`` (PacePal's settings message,
    which links to this repo) or None when it is none of these."""
    text = " ".join(str(message or "").lower().split())
    if "from=site" in text:
        return "site"
    if any(p in text for p in _STORE_PLACE) and any(p in text for p in _NOT_INSTALLED):
        return "store"
    if "pacepal-recovery" in text:
        return "settings"
    return None


# What the user can answer to a request, each with what it leads to: `command` to run, or `flags` to pass to
# `onboarding` from then on. An option with neither means helping with the current step, then asking again.
# A tap only answers the request: the assistant's own check (`check`, `pair --wait`) still decides a step.
PATH_OPTIONS = (
    {"id": "watch", "label": "On my watch", "flags": "--channel watch"},
    {"id": "chat", "label": "Daily in chat", "flags": "--channel chat"},
    {"id": "once", "label": "One reading", "flags": "--channel chat --once"},
)
KEY_OPTIONS = (
    {"id": "saved", "label": "Saved it", "command": "python3 scripts/brief.py check"},
    {"id": "stuck", "label": "Can't find it"},
)
CODE_OPTIONS = (
    {"id": "entered", "label": "Entered it", "command": "python3 scripts/brief.py pair --wait"},
    {"id": "stuck", "label": "Can't find where"},
)
CARD_OPTIONS = (
    {"id": "seen", "label": "I see it", "command": "python3 scripts/brief.py pair --wait"},
    {"id": "not_yet", "label": "Not yet", "command": "python3 scripts/brief.py pair --wait"},
)
# The daily-question onboarding answer: a common choice (journal.ONBOARDING_CHOICES), one the assistant
# adds with `journal change --kind add` after asking, or none.
_ADD = "python3 scripts/brief.py journal change --kind add --question "
JOURNAL_OPTIONS = (
    {"id": "alcohol", "label": "Alcohol", "command": _ADD + "alcohol"},
    {"id": "caffeine_last", "label": "Coffee", "command": _ADD + "caffeine_last"},
    {"id": "late_meal", "label": "Late dinner or snack", "command": _ADD + "late_meal"},
    {"id": "screen_before_bed", "label": "Phone before bed", "command": _ADD + "screen_before_bed"},
    {"id": "stress", "label": "Stress", "command": _ADD + "stress"},
    {"id": "own", "label": "Something else"},
    {"id": "skip", "label": "Skip", "flags": "--user-reports journal_skipped"},
)
# A stage's user steps share one request: the user does them in a row and answers once.
REPLY_OPTIONS = {
    "open_key_page": KEY_OPTIONS, "create_key": KEY_OPTIONS, "save_secret": KEY_OPTIONS,
    "enter_code": CODE_OPTIONS,
    "first_card": CARD_OPTIONS,
    "journal_choice": JOURNAL_OPTIONS,
}


def reply_options(options):
    """A fresh copy of an option list, safe to put in a result."""
    return [dict(option) for option in options]


def load_marks(state_dir):
    try:
        data = json.loads((pathlib.Path(state_dir) / MARKS_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def record(state_dir, write_private, *, reset=(), **marks):
    """Save first-seen evidence times; never raises, so a full disk cannot fail the command it follows.

    A key already saved keeps its first value unless it is listed in ``reset``.
    """
    try:
        current = load_marks(state_dir)
        for key in reset:
            current.pop(key, None)
        changed = bool(reset)
        for key, value in marks.items():
            if value is not None and (key in reset or key not in current):
                current[key] = value
                changed = True
        if changed:
            write_private(pathlib.Path(state_dir) / MARKS_FILE, current)
        return current
    except (OSError, ValueError, TypeError):
        return None


def first_sync_wait(paired_at, now_ts):
    """(minutes until the first sync after the claim, minutes since the claim once overdue, else None).

    `paired_at` is Bridge's claim time; without it the full wait is assumed.
    """
    if type(paired_at) is not int:
        return FIRST_SYNC_MINUTES, None
    since = int(max(0, now_ts - paired_at) // 60)
    if since >= SYNC_OVERDUE_MINUTES:
        return WATCH_SYNC_MINUTES, since
    return max(1, FIRST_SYNC_MINUTES - since), None


def watch_linked(status):
    """True once the watch synced with Wrist Bridge after this pairing; None when Bridge cannot tell."""
    if not isinstance(status, dict):
        return None
    synced, paired = status.get("last_sync_at"), status.get("paired_at")
    if synced is None:
        return False
    if type(synced) is not int:
        return None
    return type(paired) is int and synced >= paired


# The watch syncs about every 30 minutes, and every 2 hours in the quiet window of the night. Twice the daytime
# interval, or that window and one interval more, can pass on a watch that is still linked.
SYNC_RECENT_MINUTES = 60
SYNC_RECENT_NIGHT_MINUTES = 150
QUIET_HOURS = (2, 8)
CONNECTION_NOTE = ("A sync proves only the link of the PacePal installation that made it, at that time; a card on Wrist "
                   "Bridge, the pairing and the Garmin key prove nothing about the watch now. After a reinstall, "
                   "another watch or a new version, only a sync later than that change counts, also when the version is "
                   "the same.")
UNCONFIRMED_SAY = ("Tell the user when the watch last synced and that its link now is not confirmed; do not say it is "
                   "connected, and do not blame a delay. Ask them to open the Garmin Connect app with Bluetooth on, keep "
                   "PacePal as the current face, and look again in about 30 minutes. If they reinstalled PacePal or "
                   "changed watches and still no sync follows, the new installation has no pairing: offer a new code, "
                   "which ends the old pairing.")


def watch_connection(status, now):
    """What the last sync says about the link now: state `recent`, `unconfirmed` or `never_synced` (since this
    pairing), with the minutes since that sync. `now` is the user's local time."""
    linked = watch_linked(status)
    synced = status.get("last_sync_at") if isinstance(status, dict) else None
    age = max(0, int(now.timestamp() - synced) // 60) if type(synced) is int else None
    limit = SYNC_RECENT_NIGHT_MINUTES if QUIET_HOURS[0] <= now.hour < QUIET_HOURS[1] else SYNC_RECENT_MINUTES
    state = "never_synced" if linked is False else "recent" if linked and age <= limit else "unconfirmed"
    note = CONNECTION_NOTE
    if state == "never_synced":
        note = ("First sync pending. Acknowledge what the user sees without confirming this card or setup. "
                "Explain that the watch has not synced since pairing. During setup recheck with pair --wait "
                "and follow its next step even if the user reports seeing a card. " + note)
    return {"state": state, "minutes_since_sync": age, "note": note}


def _cards(status):
    """(kind, show_at, ver, fetched) for each card Bridge holds; fetched means synced at or after show_at, or viewed."""
    cards = status.get("cards") if isinstance(status, dict) else None
    synced = status.get("last_sync_at") if isinstance(status, dict) else None
    out = []
    for card in (cards or {}).values() if isinstance(cards, dict) else ():
        if not isinstance(card, dict) or type(card.get("show_at")) is not int:
            continue
        kind = "setup" if card.get("kind") == "setup" else "real"
        fetched = type(synced) is int and synced >= card["show_at"]
        viewed = type(card.get("views")) is int and card["views"] > 0
        out.append({"kind": kind, "show_at": card["show_at"], "ver": card.get("ver"), "fetched": fetched or viewed,
                    "viewed": viewed})
    return out


def _step(key, by, state, **extra):
    return {"key": key, "by": by, "state": state, "how": HOW[key], **extra}


def _stage(key, state, steps):
    return {"key": key, "state": state, "steps": steps}


def _done(steps):
    return all(s["state"] == "done" for s in steps)


def _first_open(steps, state="current"):
    """Make the first unfinished step current (unless it already carries a stronger state)."""
    for step in steps:
        if step["state"] == "done":
            continue
        if step["state"] == "todo":
            step["state"] = state
        return


def install_stage(watch_reported):
    return _stage("install", "done" if watch_reported else "unconfirmed", [])


def garmin_stage(garmin, host=None):
    steps = [
        _step("open_key_page", "user", "todo", url=GARMIN_KEY_URL),
        _step("create_key", "user", "todo"),
        _step("save_secret", "user", "todo", secret=GARMIN_KEY_SECRET),
        _step("verify_key", "assistant", "todo", command="python3 scripts/brief.py check"),
    ]
    if host == "muse":
        del steps[2]["secret"]
        steps[2]["how"] = SAVE_KEY_MUSE
    elif host is None:
        steps[2]["how"] = SAVE_KEY_HOST_UNKNOWN + steps[2]["how"]
    if garmin == "verified":
        for step in steps:
            step["state"] = "done"
        return _stage("garmin_api", "done", steps)
    if garmin == "rejected":
        steps[0]["state"] = "done"
        steps[1]["state"] = "blocked"
        steps[1]["problem"] = "key_rejected"
    elif garmin == "fixture":
        # GARMIN_BRIEF_FIXTURE replaces Garmin with synthetic data, which says nothing about the key.
        _first_open(steps)
        steps[3].update(state="blocked", problem="garmin_fixture")
    elif garmin == "unreachable":
        for step in steps[:3]:
            step["state"] = "done"
        steps[3]["state"] = "unknown"
        steps[3]["problem"] = "garmin_unreachable"
    else:
        _first_open(steps)
    return _stage("garmin_api", "todo", steps)


def pair_stage(marks, pairing, bridge, setup_card_ver):
    """Pairing and the first advice: from the code the assistant gets to the first card on the watch, with
    the first summary in chat given while the user enters the code."""
    status, problem = bridge
    steps = [
        _step("get_code", "assistant", "todo", command="python3 scripts/brief.py pair --host <kind> [--source site|watch]"),
        _step("enter_code", "user", "todo"),
        _step("watch_claims", "watch", "todo"),
        _step("first_card", "watch", "todo"),
    ]
    summary = _step("chat_summary", "assistant", "done" if marks.get("first_summary_at") else "todo",
                    command="python3 scripts/brief.py morning --preview")
    stage_out, linked = _pair_steps(marks, pairing, status, problem, setup_card_ver, steps)
    stage_out["steps"].append(summary)
    if stage_out["state"] == "done" and summary["state"] != "done":
        stage_out["state"] = "todo"
        summary["state"] = "current"
    return stage_out, linked


def _pair_steps(marks, pairing, status, problem, setup_card_ver, steps):

    def mark_done(n):
        for step in steps[:n]:
            step["state"] = "done"

    stage = (pairing or {}).get("stage")
    if stage == "code_issued":
        mark_done(1)
        steps[1].update(state="current", expires_in_min=pairing.get("expires_in_min"))
        steps[2].update(state="waiting", wait_min=WATCH_SYNC_MINUTES)
        return _stage("pair", "todo", steps), False
    if stage in ("expired", "unknown_code"):
        steps[0].update(state="blocked", problem="code_expired")
        return _stage("pair", "todo", steps), False
    if stage == "watch_claimed":
        # The watch has the credential; `pair --wait` moves the token over.
        mark_done(3)
        steps[3].update(state="waiting", command="python3 scripts/brief.py pair --wait", by="assistant",
                        wait_min=FIRST_SYNC_MINUTES)
        return _stage("pair", "todo", steps), True
    if stage == "unreachable" or problem == "unreachable":
        steps[0].update(state="unknown", problem="bridge_unreachable")
        return _stage("pair", "todo", steps), bool(pairing)
    if status is None:
        if marks.get("paired_at"):
            steps[0].update(state="blocked", problem="credential_lost")
        else:
            steps[0]["state"] = "current"
        return _stage("pair", "todo", steps), False

    paired_at = status.get("paired_at") if type(status.get("paired_at")) is int else None
    # Every card Bridge returns belongs to this pairing; one written with the code shows before the claim.
    cards = _cards(status)
    seen = (any(c["fetched"] for c in cards)
            or any(c["ver"] == setup_card_ver and c["viewed"] for c in cards if setup_card_ver is not None)
            or bool(marks.get("test_card_seen_at")) or bool(marks.get("first_card_seen_at")))
    mark_done(3)
    if seen:
        steps[3]["state"] = "done"
        return _stage("pair", "done", steps), True
    if not watch_linked(status):
        steps[3].update(state="waiting", wait_min=first_sync_wait(paired_at, time.time())[0])
    elif setup_card_ver is None and not cards and not marks.get("test_card_ver"):
        # The watch synced and Bridge holds no card for it (an older Bridge): `pair --wait` sends SETUP OK.
        steps[3].update(state="current", by="assistant", command="python3 scripts/brief.py pair --wait")
    else:
        steps[3].update(state="current", by="user")
    return _stage("pair", "todo", steps), True


def advice_stage(marks):
    """The chat path's first advice: the first recovery summary in chat. On the watch path it is a step of
    pairing."""
    summary = _step("chat_summary", "assistant",
                    "done" if marks.get("first_summary_at") else "todo",
                    command="python3 scripts/brief.py morning --preview")
    _first_open([summary])
    return _stage("first_advice", "done" if summary["state"] == "done" else "todo", [summary])


def next_scheduled_run(jobs, now_ts):
    times = []
    for job in jobs or []:
        if job.get("trigger") == "schedule" and job.get("enabled") and job.get("next_run"):
            try:
                when = dt.datetime.fromisoformat(str(job["next_run"]).replace("Z", "+00:00")).timestamp()
            except ValueError:
                continue
            if when > now_ts:
                times.append(int(when))
    return min(times) if times else None


def daily_stage(marks, selection, jobs, gaps, bridge_status, now_ts, fmt_time, *, watch=False):
    """Done only after the first scheduled run completed and, on the watch path, the user was told its
    result; a listed schedule alone is still waiting.

    Watch path: Bridge keeps whether the user was told (`setup_verified_at` in bridge_status), so it
    counts whichever machine ran the job; the local mark from submit covers a Bridge that cannot be
    read now. The chat path's first run is its own message: a completed run on this machine counts."""
    schedule = _step("schedule", "assistant", "todo", command="python3 scripts/brief.py setup")
    first_run = _step("first_auto_run", "watch", "todo")
    # Asked while the first run is awaited, so the first morning's questions hold the answer.
    choice = _step("journal_choice", "user", "todo")
    asks = "journal" in ((selection or {}).get("services") or ("journal",))
    if marks.get("journal_choice_at") or marks.get("journal_skipped_reported_at"):
        choice["state"] = "done"
    if not watch:
        auto_run = bool(marks.get("auto_run_at"))
    elif isinstance(bridge_status, dict):
        auto_run = type(bridge_status.get("setup_verified_at")) is int
    else:
        auto_run = bool(marks.get("setup_verified_at"))
    next_run = next_scheduled_run(jobs, now_ts)
    if auto_run:
        schedule["state"] = first_run["state"] = choice["state"] = "done"
    elif selection is None:
        # `setup` takes the wake time from Garmin when the user gave none, so nothing waits on the user.
        schedule["state"] = "current"
    elif jobs is None:
        schedule.update(state="unknown", problem="jobs_not_listed")
    elif gaps:
        schedule.update(state="current", problem="jobs_missing")
    else:
        schedule["state"] = "done"
        first_run["state"] = "waiting"
        if next_run:
            first_run["when"] = fmt_time(next_run)
        if choice["state"] == "todo":
            choice["state"] = "current"
    steps = [schedule, choice, first_run] if asks else [schedule, first_run]
    stage = _stage("daily", "done" if auto_run else "todo", steps)
    if next_run:
        stage["next_run"] = fmt_time(next_run)
    return stage


def choose_path(host=None):
    """Before anything else: the user picks the watch, daily chat or one reading."""
    return {"kind": "onboarding", "channel": None, "complete": False, "done": 0, "total": 0, "stages": [],
            "host_guide": HOST_GUIDES.get(host), "current_stage": None, "next_step": "path", "next_by": "user",
            "unconfirmed": [], "while_waiting": [],
            "reply_options": reply_options(PATH_OPTIONS)}


def build(*, channel, once, garmin, marks, pairing, bridge, setup_card_ver, selection, jobs, gaps, now_ts,
          fmt_time, host=None):
    """Return the stages in order, the current one with its steps, the step that comes next and, when the
    user answers it, its `reply_options`."""
    status = bridge[0]
    stages = []
    if channel == "watch":
        watch_reported = bool(status and (watch_linked(status) or status.get("app_version")))
        stages.append(install_stage(watch_reported))
    stages.append(garmin_stage(garmin, host))
    if channel == "watch":
        pair, _ = pair_stage(marks, pairing, bridge, setup_card_ver)
        stages.append(pair)
    else:
        stages.append(advice_stage(marks))
    if not once:
        stages.append(daily_stage(marks, selection, jobs, gaps, status if channel == "watch" else None,
                                  now_ts, fmt_time, watch=channel == "watch"))

    current = next((s for s in stages if s["state"] not in ("done", "unconfirmed")), None)
    if current is not None:
        current["state"] = "current"
    meanwhile = while_waiting(current, stages)
    for stage in stages:
        if stage is not current:
            # Only the current stage is expanded; done and later stages are one line each.
            stage.pop("steps", None)
    complete = current is None and all(s["state"] == "done" for s in stages)
    step = None
    if current is not None:
        step = next((s for s in current["steps"] if s["state"] not in ("done", "todo")), None)
    options = REPLY_OPTIONS.get(step["key"]) if step and step["by"] == "user" else None
    return {
        "kind": "onboarding",
        "channel": channel,
        "complete": complete,
        "done": sum(1 for s in stages if s["state"] == "done"),
        "total": len(stages),
        "stages": stages,
        "host_guide": HOST_GUIDES.get(host),
        "current_stage": current["key"] if current else None,
        "next_step": step["key"] if step else None,
        "next_by": step["by"] if step else ("user" if current else None),
        "unconfirmed": [s["key"] for s in stages if s["state"] == "unconfirmed"],
        "while_waiting": meanwhile,
        "reply_options": reply_options(options) if options else None,
    }


def while_waiting(current, stages):
    """Steps of later stages to do while the current stage waits on the watch.

    Only steps that do not need the watch: the chat summary once the Garmin key works, and saving the
    schedule. Empty unless a step of the current stage is waiting.
    """
    if current is None or not any(s["state"] == "waiting" for s in current.get("steps", ())):
        return []
    by_key = {s["key"]: s for s in stages}
    out = []

    def add(stage_key, step):
        out.append({"stage": stage_key, **step})

    garmin = by_key.get("garmin_api")
    garmin_done = garmin is not None and garmin["state"] == "done"
    summary_stage = by_key.get("pair") or by_key.get("first_advice")
    if summary_stage is not None and garmin_done:
        summary = next((s for s in summary_stage.get("steps", ()) if s["key"] == "chat_summary"), None)
        if summary is not None and summary["state"] != "done":
            add(summary_stage["key"], dict(summary, state="current"))
    daily = by_key.get("daily")
    if daily is not None and daily is not current:
        schedule = next((s for s in daily["steps"] if s["key"] == "schedule"), None)
        if schedule is not None and schedule["state"] in ("current", "unknown"):
            add("daily", schedule)
    return out
