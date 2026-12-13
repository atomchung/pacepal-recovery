"""The user's private context: facts the user stated that affect recovery or scheduling.

The notes are one JSON file in the user's own workspace: GARMIN_BRIEF_CONTEXT, else context.json in
this checkout. A host job runs from the checkout, so a scheduled run finds the file wherever its job
can run; Wrist Bridge never sees it. The program owns the file: its format, what may go in, expiry
and the cap. The agent decides what the user said is worth keeping and how it bears on today's
advice. Every card and chat task carries the facts still in force as `private_context`.

Layout: {"schema_version": 1, "next_id": 4, "entries": [entry, ...]}, an entry being
{"id": "c3", "kind": "injury", "words": "...", "said_on": "YYYY-MM-DD"} plus "starts" and "until"
when the user gave them. Writes drop the entries no longer in force, so expired words do not stay.
"""
from __future__ import annotations

import contextlib
import datetime as dt
import fcntl
import json
import os
import pathlib
import re
import time

import state

SCHEMA_VERSION = 1
DEFAULT_PATH = pathlib.Path(__file__).resolve().parent.parent / "context.json"
KINDS = ("illness", "injury", "travel", "race", "schedule", "other")
MAX_ENTRIES = 20
MAX_WORDS = 160
# An illness without an end date counts on the day it was said and the next morning; then the
# readings decide.
ILLNESS_NEXT_MORNING_UNTIL_HOUR = 12
# A fact other than an illness that the user gave no end date: on day UNDATED_REVIEW_DAYS after it was
# said the daily chat asks once whether it still holds (review), and from day UNDATED_EXPIRY_DAYS it no
# longer counts (expires_on) unless the user confirmed it, which dates it anew. None turns either off.
UNDATED_REVIEW_DAYS = 7
UNDATED_EXPIRY_DAYS = 14
# Dates further out than this are typing errors, not plans.
MAX_DAYS_AHEAD = 3 * 366
# Garmin measures these: they come from Garmin in every task and stay out of the notes.
READINGS = re.compile(
    r"HRV|靜息心率|静息心率|resting\s+heart\s+rate|\bRHR\b|body\s*battery|身體能量|身体能量|恢復分數|恢复分数|"
    r"recovery\s+score|sleep\s+score|睡眠分數|睡眠分数|training\s+readiness|訓練準備度|训练准备度|SpO2|血氧|呼吸率|"
    r"respiration\s+rate|\bbpm\b", re.IGNORECASE)


class ContextError(ValueError):
    """The notes file or a requested change is invalid; the message says what to fix."""


def path():
    raw = os.environ.get("GARMIN_BRIEF_CONTEXT", "").strip()
    return pathlib.Path(raw).expanduser() if raw else DEFAULT_PATH


def _day(text, name):
    try:
        day = dt.date.fromisoformat(text)
    except (TypeError, ValueError):
        raise ContextError(f"{name} must be a date in YYYY-MM-DD format: {text}") from None
    if day.isoformat() != text:
        raise ContextError(f"{name} must be a date in YYYY-MM-DD format: {text}")
    return day


_ID = re.compile(r"c([1-9][0-9]{0,5})")
# How long a best-effort write (marking a fact asked after a card is out) waits for another writer.
BEST_EFFORT_WAIT_SECONDS = 2.0


def _check_entry(entry):
    """The shape every entry needs; a file with a malformed entry does not load at all."""
    if not isinstance(entry, dict) or not isinstance(entry.get("id"), str) or not _ID.fullmatch(entry["id"]):
        raise ContextError("an entry is not an object with an id like c3")
    if entry.get("kind") not in KINDS:
        raise ContextError(f"entry {entry['id']}: unknown kind {entry.get('kind')!r}")
    if not isinstance(entry.get("words"), str) or not entry["words"].strip():
        raise ContextError(f"entry {entry['id']}: words missing")
    for name in ("said_on", "starts", "until", "asked_on"):
        if name in entry and _day(entry[name], f"entry {entry['id']} {name}").year > dt.MAXYEAR - 1:
            raise ContextError(f"entry {entry['id']}: {name} is out of range")
    if "said_on" not in entry:
        raise ContextError(f"entry {entry['id']}: said_on missing")


def _usable(entry):
    """What `add` would accept as words. An entry that is not (a reading, too long) stays out of every
    task but does not hide the others, and `remove` can still delete it."""
    return len(entry["words"]) <= MAX_WORDS and not READINGS.search(entry["words"])


def load(file=None):
    """The notes as {"next_id": n, "entries": [...]}; empty when the file does not exist yet. A file that
    exists but is not a valid notes file raises ContextError: tasks then say the context is unknown and
    writes refuse, so a damaged file is never silently replaced."""
    file = file or path()
    if not file.exists():
        return {"next_id": 1, "entries": []}
    try:
        data = json.loads(file.read_text(encoding="utf-8"))
    except ValueError as err:
        raise ContextError(f"{file} is not JSON: {err}") from None
    if not isinstance(data, dict) or not isinstance(data.get("entries"), list):
        raise ContextError(f"{file} has no entries list")
    if data.get("schema_version") != SCHEMA_VERSION:
        raise ContextError(f"{file} has schema_version {data.get('schema_version')!r}, not {SCHEMA_VERSION}")
    for entry in data["entries"]:
        _check_entry(entry)
    numbers = [int(e["id"][1:]) for e in data["entries"]]
    if len(set(numbers)) != len(numbers):
        raise ContextError(f"{file} has two facts with the same id")
    next_id = data.get("next_id")
    if not isinstance(next_id, int) or isinstance(next_id, bool) or next_id < 1:
        next_id = 1
    return {"next_id": max([next_id, *(n + 1 for n in numbers)]), "entries": data["entries"]}


def readable(file=None):
    """True when the notes file exists and loads: what a scheduled run needs from setup."""
    file = file or path()
    try:
        return file.is_file() and load(file) is not None
    except (ContextError, OSError, UnicodeError):
        return False


@contextlib.contextmanager
def _locked(file=None, wait=None):
    """Hold the notes for one read-change-write, so two writers cannot lose each other's change.

    wait: seconds to wait for another writer before OSError; None waits as long as it takes."""
    file = file or path()
    file.parent.mkdir(parents=True, exist_ok=True)
    lock = file.with_name(f".{file.name}.lock")
    with open(lock, "a", encoding="utf-8") as handle:
        deadline = None if wait is None else time.monotonic() + wait
        while True:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | (0 if deadline is None else fcntl.LOCK_NB))
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise OSError("the notes are busy with another write") from None
                time.sleep(0.05)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def save(notes, file=None):
    state.write_private_json(file or path(), {"schema_version": SCHEMA_VERSION, "next_id": notes["next_id"],
                                              "entries": notes["entries"]})


def ensure_file(file=None):
    """Create an empty notes file when there is none, so a later run can tell whether it is kept."""
    file = file or path()
    if file.exists():
        return file
    with _locked(file):
        if not file.exists():
            save({"next_id": 1, "entries": []}, file)
    return file


def _undated(entry):
    """No end date from the user, and not an illness, which ends the next morning."""
    return entry["kind"] != "illness" and "until" not in entry and not (entry["kind"] == "race" and "starts" in entry)


def _anchor(entry):
    """Where an undated fact's days count from: when it was said, or when it starts if that is later."""
    return max(dt.date.fromisoformat(entry["said_on"]), dt.date.fromisoformat(entry.get("starts") or entry["said_on"]))


def expires_on(entry):
    """The first day an undated fact no longer counts, or None."""
    if not _undated(entry) or UNDATED_EXPIRY_DAYS is None:
        return None
    return _anchor(entry) + dt.timedelta(days=UNDATED_EXPIRY_DAYS)


def due_for_review(entry, now):
    """True when the daily chat should ask, once, whether this undated fact still holds."""
    return (UNDATED_REVIEW_DAYS is not None and _undated(entry) and "asked_on" not in entry
            and (now.date() - _anchor(entry)).days >= UNDATED_REVIEW_DAYS)


def in_force(entry, now):
    """True while the fact still bears on advice at the aware datetime now."""
    today = now.date()
    said = dt.date.fromisoformat(entry["said_on"])
    if "until" in entry:
        return today <= dt.date.fromisoformat(entry["until"])
    if entry["kind"] == "race" and "starts" in entry:
        return today <= dt.date.fromisoformat(entry["starts"])  # a race ends on its day
    if entry["kind"] == "illness":
        return today == said or (today == said + dt.timedelta(days=1)
                                 and now.hour < ILLNESS_NEXT_MORNING_UNTIL_HOUR)
    end = expires_on(entry)
    return end is None or today < end


def _shown(entry, now, review=False):
    shown = {k: entry[k] for k in ("id", "kind", "words", "said_on", "starts", "until") if k in entry}
    end = expires_on(entry)
    if end is not None:
        shown["expires_on"] = end.isoformat()
    if review and due_for_review(entry, now):
        shown["review"] = True
    return shown


def _ordered(entries):
    return sorted(entries, key=lambda e: (e.get("starts") or e["said_on"], e["id"]))


def evidence(now, review=False, file=None):
    """What a task carries: the facts in force, or status "unknown" when the notes cannot be read.

    review: a chat task, whose message asks about the facts marked review: true."""
    try:
        notes = load(file)
        live = [e for e in _ordered(notes["entries"]) if _usable(e) and in_force(e, now)][:MAX_ENTRIES]
        return {"status": "ok", "facts": [_shown(e, now, review) for e in live]}
    except (ContextError, OSError, UnicodeError, OverflowError):
        return {"status": "unknown", "facts": []}


def review_due(now, file=None):
    """The facts the daily chat should ask about now; empty when the notes cannot be read."""
    try:
        notes = load(file)
        return [_shown(e, now) for e in _ordered(notes["entries"])
                if _usable(e) and in_force(e, now) and due_for_review(e, now)]
    except (ContextError, OSError, UnicodeError, OverflowError):
        return []


def claim_review(now, file=None):
    """The facts due for their question, marked asked in the same locked step, so two runs never both
    ask and the question quotes the words as they are now. Best effort: [] when the notes are busy or
    cannot be read or written."""
    try:
        with _locked(file, wait=BEST_EFFORT_WAIT_SECONDS):
            notes = _pruned(load(file), now)
            due = [e for e in _ordered(notes["entries"]) if _usable(e) and due_for_review(e, now)]
            if not due:
                return []
            for entry in due:
                entry["asked_on"] = now.date().isoformat()
            save(notes, file)
            return [_shown(e, now) for e in due]
    except (ContextError, OSError, UnicodeError, OverflowError):
        return []


def _same(entry, fact):
    return all(entry.get(k) == fact.get(k) for k in ("id", "kind", "words", "said_on", "starts", "until"))


def mark_asked(facts, now, file=None):
    """Record that the chat asked about these facts (as a task showed them), so it never asks again.

    A fact corrected or removed since the task was made is left alone: the question was about the
    old words. Best effort: a notes file that cannot be read or written leaves the facts unasked."""
    if not facts:
        return
    try:
        with _locked(file, wait=BEST_EFFORT_WAIT_SECONDS):
            notes = _pruned(load(file), now)
            changed = False
            for entry in notes["entries"]:
                if "asked_on" not in entry and any(_same(entry, f) for f in facts):
                    entry["asked_on"] = now.date().isoformat()
                    changed = True
            if changed:
                save(notes, file)
    except (ContextError, OSError, UnicodeError, OverflowError):
        return


def listing(now, include_past=False, file=None):
    notes = load(file)
    entries = _ordered(notes["entries"])
    if not include_past:
        entries = [e for e in entries if in_force(e, now)]
    return {"kind": "context_list", "status": "ok", "path": str(file or path()),
            "facts": [dict(_shown(e, now), in_force=in_force(e, now)) for e in entries]}


def _new_fact(*, kind, words, said_on, starts, until, now):
    if kind not in KINDS:
        raise ContextError(f"kind must be one of {', '.join(KINDS)}")
    words = (words or "").strip()
    if not words:
        raise ContextError("words: the user's own words are required")
    if len(words) > MAX_WORDS:
        raise ContextError(f"words is longer than {MAX_WORDS} characters; keep the part that bears on recovery")
    if READINGS.search(words):
        raise ContextError("words holds a Garmin reading; readings come from Garmin in every task, so keep only "
                           "what the user said that Garmin cannot measure")
    said = _day(said_on, "--said-on") if said_on else now.date()
    if said > now.date():
        raise ContextError("--said-on is after today")
    fact = {"kind": kind, "words": words, "said_on": said.isoformat()}
    start = _day(starts, "--starts") if starts else None
    end = _day(until, "--until") if until else None
    if any(d and (d - now.date()).days > MAX_DAYS_AHEAD for d in (start, end)):
        raise ContextError(f"--starts and --until must be within {MAX_DAYS_AHEAD} days of today")
    if start and end and end < start:
        raise ContextError("--until is before --starts")
    if end and end < said:
        raise ContextError("--until is before --said-on")
    if start:
        fact["starts"] = start.isoformat()
    if end:
        fact["until"] = end.isoformat()
    return fact


def _pruned(notes, now):
    return dict(notes, entries=[e for e in notes["entries"] if in_force(e, now)])


def add(now, *, kind, words, said_on=None, starts=None, until=None, file=None):
    fact = _new_fact(kind=kind, words=words, said_on=said_on, starts=starts, until=until, now=now)
    with _locked(file):
        notes = _pruned(load(file), now)
        same = next((e for e in notes["entries"] if all(e.get(k) == fact.get(k) for k in
                                                         ("kind", "words", "said_on", "starts", "until"))), None)
        if same is not None:  # a retried add, for example of a migration cut short
            return {"kind": "context_add", "status": "exists", "fact": _shown(same, now),
                    "in_force": len(notes["entries"])}
        fact = {"id": f"c{notes['next_id']}", **fact}
        if not in_force(fact, now):
            raise ContextError("the fact is already over by its dates, so it would not reach any advice")
        if len(notes["entries"]) >= MAX_ENTRIES:
            raise ContextError(f"the notes hold {MAX_ENTRIES} facts in force, the most they keep: remove one the "
                               "user no longer needs (context remove) first")
        notes = {"next_id": notes["next_id"] + 1, "entries": notes["entries"] + [fact]}
        save(notes, file)
    return {"kind": "context_add", "status": "added", "fact": _shown(fact, now), "in_force": len(notes["entries"])}


def replace(now, fact_id, *, kind=None, words, said_on=None, starts=None, until=None, file=None):
    """A correction: the fact keeps its id and takes the new words and dates as given."""
    with _locked(file):
        notes = _pruned(load(file), now)
        old = next((e for e in notes["entries"] if e["id"] == fact_id), None)
        if old is None:
            raise ContextError(f"no fact {fact_id} in force; see context list")
        fact = {"id": fact_id, **_new_fact(kind=kind or old["kind"], words=words, said_on=said_on, starts=starts,
                                           until=until, now=now)}
        if not in_force(fact, now):
            raise ContextError("the corrected fact is already over by its dates; remove it instead")
        notes["entries"] = [fact if e["id"] == fact_id else e for e in notes["entries"]]
        save(notes, file)
    return {"kind": "context_replace", "status": "replaced", "fact": _shown(fact, now)}


def remove(now, fact_ids=(), remove_all=False, file=None):
    """Delete facts by id, in force or past (past ones may still be on disk until the next write)."""
    with _locked(file):
        notes = load(file)
        if remove_all:
            removed = [e["id"] for e in notes["entries"]]
            notes["entries"] = []
        else:
            known = {e["id"] for e in notes["entries"]}
            missing = [i for i in fact_ids if i not in known]
            if missing:
                raise ContextError(f"no fact {', '.join(missing)} in the notes; see context list --all")
            removed = list(dict.fromkeys(fact_ids))
            notes["entries"] = [e for e in notes["entries"] if e["id"] not in set(fact_ids)]
        notes = _pruned(notes, now)
        save(notes, file)
    return {"kind": "context_remove", "status": "removed", "removed": removed, "in_force": len(notes["entries"])}
