"""Last night's HRV, resting heart rate and sleep, kept one row per morning in the user's workspace.

Garmin's Personal API gives HRV and resting heart rate one day per request, so the journal's
next-morning comparisons over INSIGHT_WINDOW_DAYS and the weekly review read them from here. Each
morning run adds the readings it already has. The file sits next to the journal answers log, private
to the user, and keeps KEEP_DAYS of mornings.

Standard library only.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import pathlib
import tempfile

import journal

FIELDS = ("hrv", "resting_hr", "sleep_minutes")
KEEP_DAYS = 120
SCHEMA_VERSION = 1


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


def _rows(path):
    try:
        lines = pathlib.Path(path).read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return []
    rows = []
    for number, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError:
            raise ReadingsError(f"invalid readings row at line {number}") from None
        if number == 1 and row == {"schema_version": SCHEMA_VERSION}:
            continue
        if number == 1 and isinstance(row, dict) and set(row) == {"schema_version"}:
            raise ReadingsError(f"unsupported readings version in {path}")
        if not isinstance(row, dict) or journal._parse_date(row.get("date")) is None:
            raise ReadingsError(f"invalid readings row at line {number}")
        rows.append(row)
    return rows


def read(path, start=None, end=None):
    """{morning date: {field: value}} between start and end (dates, inclusive); later rows win."""
    out = {}
    for row in _rows(path):
        day = row["date"]
        if (start and day < start.isoformat()) or (end and day > end.isoformat()):
            continue
        out.setdefault(day, {}).update({k: row[k] for k in FIELDS if journal.finite_number(row.get(k)) is not None})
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
    values = {k: values[k] for k in FIELDS if journal.finite_number((values or {}).get(k)) is not None}
    if not values:
        return False
    day = day if isinstance(day, dt.date) else dt.date.fromisoformat(day)
    first = (day - dt.timedelta(days=KEEP_DAYS - 1)).isoformat()
    kept = [{"date": d, **v} for d, v in read(path).items() if first <= d != day.isoformat()]
    previous = read(path, day, day).get(day.isoformat(), {})
    kept.append({"date": day.isoformat(), **previous, **values})
    _write(path, sorted(kept, key=lambda r: r["date"]))
    return True
