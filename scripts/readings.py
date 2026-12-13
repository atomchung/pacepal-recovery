"""Each morning's readings and recovery score, kept one row per morning in the user's workspace.

Garmin's Personal API gives HRV and resting heart rate one day per request, so the journal's
next-morning comparisons over INSIGHT_WINDOW_DAYS and the weekly review read them from here. The
recovery score is the one the watch card carried, with its formula version and whether it was still
calibrating; a day without a score has none here, never 0. The file sits next to the journal answers
log, private to the user, and keeps KEEP_DAYS of mornings.

Standard library only.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import pathlib
import tempfile

import journal
import state

FIELDS = ("hrv", "resting_hr", "sleep_minutes", "recovery_score")
# Kept with the score: the formula version (an integer) and whether the score was calibrating.
SCORE_FIELDS = ("score_version", "calibrating")
KEEP_DAYS = 120
SCHEMA_VERSION = 1
LOCK_WAIT = 10  # seconds


class ReadingsError(ValueError):
    """The readings file does not fit its format."""


def path_for(answers_log):
    return pathlib.Path(answers_log).with_name("readings.jsonl")


def from_morning(facts):
    """The readings of a morning's evidence, or None before last night's upload or without any."""
    if facts.get("overnight_upload_pending") or facts.get("no_overnight_data"):
        return None
    values = {"hrv": (facts.get("hrv") or {}).get("last_night"),
              "resting_hr": (facts.get("resting_hr") or {}).get("today"),
              "sleep_minutes": (facts.get("sleep") or {}).get("minutes")}
    values = {k: v for k, v in values.items() if journal.finite_number(v) is not None}
    return values or None


def _kept(values):
    """The fields of `values` this file keeps, each of the right type."""
    out = {k: values[k] for k in FIELDS if journal.finite_number(values.get(k)) is not None}
    if "recovery_score" in out:
        if type(values.get("score_version")) is int:
            out["score_version"] = values["score_version"]
        if type(values.get("calibrating")) is bool:
            out["calibrating"] = values["calibrating"]
    return out


def _rows(path):
    try:
        lines = pathlib.Path(path).read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return []
    rows, first = [], True
    for line in lines:
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError:
            first = False
            continue  # a broken line costs that morning, not the whole log
        header, first = first, False
        if header and row == {"schema_version": SCHEMA_VERSION}:
            continue
        if isinstance(row, dict) and set(row) == {"schema_version"}:
            raise ReadingsError(f"unsupported readings version in {path}")
        if not isinstance(row, dict) or journal._parse_date(row.get("date")) is None:
            continue
        rows.append(row)
    return rows


def read(path, start=None, end=None):
    """{morning date: {field: value}} between start and end (dates, inclusive); later rows win."""
    out = {}
    for row in _rows(path):
        day = row["date"]
        if (start and day < start.isoformat()) or (end and day > end.isoformat()):
            continue
        out.setdefault(day, {}).update(_kept(row))
    return dict(sorted(out.items()))


def _write(path, rows):
    path = pathlib.Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, tmp = tempfile.mkstemp(dir=path.parent)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(json.dumps({"schema_version": SCHEMA_VERSION}) + "\n")
        for row in rows:
            fh.write(json.dumps(row) + "\n")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def record(path, day, values):
    """Add one morning's readings; older mornings than KEEP_DAYS are dropped on the way. Returns
    whether anything was written."""
    values = _kept(values or {})
    if not values:
        return False
    day = day if isinstance(day, dt.date) else dt.date.fromisoformat(day)
    first = (day - dt.timedelta(days=KEEP_DAYS - 1)).isoformat()
    with state.locked(path, wait=LOCK_WAIT):  # a morning run and a webhook run may record at once
        kept = [{"date": d, **v} for d, v in read(path).items() if first <= d != day.isoformat()]
        previous = read(path, day, day).get(day.isoformat(), {})
        if "recovery_score" in values:  # a new score replaces the old one with its version and flag
            previous = {k: v for k, v in previous.items() if k not in SCORE_FIELDS}
        kept.append({"date": day.isoformat(), **previous, **values})
        _write(path, sorted(kept, key=lambda r: r["date"]))
    return True
