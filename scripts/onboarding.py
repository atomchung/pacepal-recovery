"""Setup progress computed from evidence, returned as structured data for the assistant to present.

A stage counts as done only when there is evidence for it: the watch reporting to Wrist Bridge, a
verified Garmin key, a watch that synced after pairing, a card the watch fetched, a scheduled run
that completed. What an assistant remembers or a user says is never evidence on its own; the one
thing the user's word moves forward is the watch face install, which stays unconfirmed until the
watch reports.

The output carries no prepared wording: each step has a key, who does it, its state and plain
English instructions. The assistant presents them in its own format and the user's language.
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
STORE_URL = "https://apps.garmin.com/apps/096df627-5c78-428b-8eda-e6dec8f78f5b"
GARMIN_KEY_URL = "https://connect.garmin.com/app/settings/personalApiToken"
GARMIN_KEY_SECRET = "GARMIN_PERSONAL_API_KEY"
USER_REPORTS = ("face_installed",)

# Stage states: done; current (the one to work on); unconfirmed (the user says it is done, the watch has
# not reported yet: never shown as done); todo. Step states add waiting (someone other than the user's
# next tap has to happen first), blocked (needs redoing) and unknown (could not check this time).
STAGE_STATES = ("done", "current", "unconfirmed", "todo")
STEP_STATES = ("done", "current", "waiting", "blocked", "unknown", "todo")

HOW = {
    "garmin_connect_app": "In the Garmin Connect app on the phone, check the watch is connected.",
    "connect_iq_app": "Install the Connect IQ app from the App Store or Google Play and sign in with the same "
                      "Garmin account.",
    "install_face": "Open the PacePal store page and install it to the watch.",
    "select_face": "After the watch syncs, choose PacePal from the watch face menu on the watch.",
    "open_key_page": "On the Garmin Connect website, open Profile and Account, then Personal API Key.",
    "create_key": "Create a key.",
    "save_secret": "Save the key in the assistant's Secrets as GARMIN_PERSONAL_API_KEY. Never paste it in chat.",
    "verify_key": "The assistant runs `brief.py check` to confirm Garmin accepts the key.",
    "get_code": "The assistant runs `brief.py pair` and shows the 8-character code.",
    "enter_code": "In the Connect IQ app open the watch, My Watch Faces, PacePal, Settings. Turn on Agent Mode, "
                  "paste the code into the pairing code field and tap Save. PacePal must be the current face.",
    "watch_claims": "The watch claims the code the next time it goes online, within about 5 minutes.",
    "watch_syncs": "The watch syncs with Wrist Bridge for the first time; keep the phone near the watch.",
    "test_card": "Hold the center of the PacePal face; the SETUP OK card appears.",
    "chat_summary": "The assistant runs `brief.py morning --preview` and gives the first recovery summary in chat.",
    "first_card": "The assistant publishes today's first recovery card; it appears on the watch at its time or "
                  "after the user holds the center of the face.",
    "schedule": "The assistant saves the user's wake time with `brief.py setup` and creates the host jobs it "
                "lists.",
    "first_auto_run": "The first scheduled run completes on its own.",
}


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


def install_stage(marks, watch_reported, later_progress):
    steps = [
        _step("garmin_connect_app", "user", "todo"),
        _step("connect_iq_app", "user", "todo"),
        _step("install_face", "user", "todo", url=STORE_URL),
        _step("select_face", "user", "todo"),
    ]
    if watch_reported:
        for step in steps:
            step["state"] = "done"
        return _stage("install", "done", steps)
    if marks.get("face_installed_reported_at") or later_progress:
        return _stage("install", "unconfirmed", steps)
    _first_open(steps)
    return _stage("install", "todo", steps)


def garmin_stage(garmin):
    steps = [
        _step("open_key_page", "user", "todo", url=GARMIN_KEY_URL),
        _step("create_key", "user", "todo"),
        _step("save_secret", "user", "todo", secret=GARMIN_KEY_SECRET),
        _step("verify_key", "assistant", "todo", command="python3 scripts/brief.py check"),
    ]
    if garmin == "verified":
        for step in steps:
            step["state"] = "done"
        return _stage("garmin", "done", steps)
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
    return _stage("garmin", "todo", steps)


def pair_stage(marks, pairing, bridge, setup_card_ver):
    """Pairing from the code the assistant gets to the SETUP OK card on the watch."""
    status, problem = bridge
    steps = [
        _step("get_code", "assistant", "todo", command="python3 scripts/brief.py pair --host <kind> [--source site|watch]"),
        _step("enter_code", "user", "todo"),
        _step("watch_claims", "watch", "todo"),
        _step("watch_syncs", "watch", "todo"),
        _step("test_card", "user", "todo"),
    ]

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
        # The watch has the credential; `pair --wait` moves the token over and sends SETUP OK.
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
    cards = [c for c in _cards(status) if paired_at is None or c["show_at"] >= paired_at]
    real_seen = any(c["kind"] == "real" and c["fetched"] for c in cards) or bool(marks.get("first_card_seen_at"))
    setup_seen = (any(c["kind"] == "setup" and c["fetched"] for c in cards)
                  or any(c["ver"] == setup_card_ver and c["viewed"] for c in cards if setup_card_ver is not None)
                  or bool(marks.get("test_card_seen_at")))
    mark_done(3)
    if watch_linked(status) or setup_seen or real_seen:
        steps[3]["state"] = "done"
    else:
        steps[3].update(state="waiting", wait_min=first_sync_wait(paired_at, time.time())[0])
        return _stage("pair", "todo", steps), True
    if setup_seen or real_seen:
        steps[4]["state"] = "done"
        return _stage("pair", "done", steps), True
    if setup_card_ver is None and not any(c["kind"] == "setup" for c in cards) and not marks.get("test_card_ver"):
        # No SETUP OK card on Bridge for this pairing: the assistant sends one first.
        steps[4].update(state="current", by="assistant", command="python3 scripts/brief.py pair --wait")
    else:
        steps[4]["state"] = "current"
    return _stage("pair", "todo", steps), True


def advice_stage(channel, marks, bridge_status, now_ts, fmt_time):
    summary = _step("chat_summary", "assistant",
                    "done" if marks.get("first_summary_at") else "todo",
                    command="python3 scripts/brief.py morning --preview")
    if channel != "watch":
        _first_open([summary])
        return _stage("first_advice", "done" if summary["state"] == "done" else "todo", [summary])
    card = _step("first_card", "assistant", "todo")
    paired_at = (bridge_status or {}).get("paired_at") if isinstance(bridge_status, dict) else None
    cards = [c for c in _cards(bridge_status)
             if c["kind"] == "real" and (type(paired_at) is not int or c["show_at"] >= paired_at)]
    if any(c["fetched"] for c in cards) or marks.get("first_card_seen_at"):
        card["state"] = "done"
    else:
        pending = sorted(c["show_at"] for c in cards)
        future = [t for t in pending if t > now_ts]
        if future:
            card.update(state="waiting", by="watch", when=fmt_time(future[0]))
        elif pending:
            card.update(state="waiting", by="user", how="Hold the center of the PacePal face to sync; today's "
                                                         "recovery card appears.")
    steps = [summary, card]
    _first_open(steps)
    return _stage("first_advice", "done" if _done(steps) else "todo", steps)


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


def daily_stage(marks, selection, jobs, gaps, bridge_status, now_ts, fmt_time):
    """Done only after a scheduled run completed; a listed schedule alone is still waiting."""
    schedule = _step("schedule", "assistant", "todo", command="python3 scripts/brief.py setup")
    first_run = _step("first_auto_run", "watch", "todo")
    auto_run = bool(marks.get("auto_run_at"))
    setup_day = marks.get("setup_saved_on")
    checkins = (bridge_status or {}).get("checkins") if isinstance(bridge_status, dict) else None
    morning = (checkins or {}).get("morning") if isinstance(checkins, dict) else None
    if (isinstance(morning, dict) and isinstance(morning.get("for_date"), str) and setup_day
            and morning["for_date"] > setup_day):
        auto_run = True  # A morning check-in for a later day than setup came from a scheduled run.
    next_run = next_scheduled_run(jobs, now_ts)
    if auto_run:
        schedule["state"] = first_run["state"] = "done"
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
    stage = _stage("daily", "done" if auto_run else "todo", [schedule, first_run])
    if next_run:
        stage["next_run"] = fmt_time(next_run)
    return stage


def build(*, channel, once, garmin, marks, pairing, bridge, setup_card_ver, selection, jobs, gaps, now_ts,
          fmt_time, token_kept=False):
    """Return the stages in order, the current one with its steps, and the step that comes next."""
    status = bridge[0]
    stages = []
    if channel == "watch":
        watch_reported = bool(status and (watch_linked(status) or status.get("app_version")))
        later = bool(pairing) or token_kept or status is not None or bool(marks.get("paired_at"))
        stages.append(install_stage(marks, watch_reported, later))
    stages.append(garmin_stage(garmin))
    if channel == "watch":
        pair, _ = pair_stage(marks, pairing, bridge, setup_card_ver)
        stages.append(pair)
    stages.append(advice_stage(channel, marks, status, now_ts, fmt_time))
    if not once:
        stages.append(daily_stage(marks, selection, jobs, gaps, status if channel == "watch" else None,
                                  now_ts, fmt_time))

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
    return {
        "kind": "onboarding",
        "channel": channel,
        "complete": complete,
        "done": sum(1 for s in stages if s["state"] == "done"),
        "total": len(stages),
        "stages": stages,
        "current_stage": current["key"] if current else None,
        "next_step": step["key"] if step else None,
        "next_by": step["by"] if step else ("user" if current else None),
        "unconfirmed": [s["key"] for s in stages if s["state"] == "unconfirmed"],
        "while_waiting": meanwhile,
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

    garmin = by_key.get("garmin")
    garmin_done = garmin is not None and garmin["state"] == "done"
    advice = by_key.get("first_advice")
    if advice is not None and advice is not current and garmin_done:
        summary = next((s for s in advice["steps"] if s["key"] == "chat_summary"), None)
        if summary is not None and summary["state"] != "done":
            add("first_advice", dict(summary, state="current"))
    daily = by_key.get("daily")
    if daily is not None and daily is not current:
        schedule = next((s for s in daily["steps"] if s["key"] == "schedule"), None)
        if schedule is not None and schedule["state"] in ("current", "unknown"):
            add("daily", schedule)
    return out
