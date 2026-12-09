"""Pin each scenario to a local time of day without a clock override.

`brief.py` reads the real clock. A scenario says what local time it happens at (for example a
morning check at 08:10); the harness picks the fixed UTC offset that makes the real clock read
that time, and passes it as the user's timezone (`GARMIN_BRIEF_TZ=+05:45`). Every date in the
fixture is then built relative to that local "today" (the anchor, A).
"""
from __future__ import annotations

import datetime as dt
import re

STEP_MINUTES = 15
MIN_OFFSET = -12 * 60
MAX_OFFSET = 14 * 60


def pin_offset(local_hhmm, now_utc=None):
    """Return the UTC offset in minutes at which the real clock shows ``local_hhmm`` (+-7 minutes)."""
    hh, mm = (int(x) for x in local_hhmm.split(":"))
    now = now_utc or dt.datetime.now(dt.timezone.utc)
    diff = (hh * 60 + mm) - (now.hour * 60 + now.minute)
    candidates = []
    for k in (-1, 0, 1):
        off = round((diff + k * 1440) / STEP_MINUTES) * STEP_MINUTES
        if MIN_OFFSET <= off <= MAX_OFFSET:
            candidates.append(off)
    if not candidates:  # cannot happen: the allowed range spans more than a day
        raise ValueError(f"no UTC offset puts the clock at {local_hhmm}")
    return min(candidates, key=abs)


def offset_name(minutes):
    sign = "+" if minutes >= 0 else "-"
    m = abs(minutes)
    return f"{sign}{m // 60:02d}:{m % 60:02d}"


def offset_tz(minutes):
    return dt.timezone(dt.timedelta(minutes=minutes), offset_name(minutes))


class Clock:
    """The pinned local clock of one scenario run."""

    def __init__(self, local_hhmm, now_utc=None):
        self.target = local_hhmm
        self.offset = pin_offset(local_hhmm, now_utc)
        self.tz = offset_tz(self.offset)
        self.tz_name = offset_name(self.offset)
        self.anchor = self.now().date()

    def now(self):
        return dt.datetime.now(self.tz)

    def day(self, delta):
        return self.anchor + dt.timedelta(days=delta)

    def iso(self, delta):
        return self.day(delta).isoformat()

    def gmt_text(self, delta, hh, mm):
        """Garmin GMT string (no zone) for local wall time ``hh:mm`` on day A+delta."""
        local = dt.datetime.combine(self.day(delta), dt.time(hh, mm), self.tz)
        return local.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.0")

    def epoch(self, delta, hh, mm):
        local = dt.datetime.combine(self.day(delta), dt.time(hh, mm), self.tz)
        return int(local.timestamp())

    def local_from_gmt(self, text):
        """HH:MM local for a Garmin GMT string such as 2030-01-15T23:20:00.0."""
        try:
            at = dt.datetime.strptime(str(text)[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=dt.timezone.utc)
        except ValueError:
            return "?"
        return at.astimezone(self.tz).strftime("%H:%M")

    def describe(self):
        return {"target_local_time": self.target, "tz": self.tz_name, "anchor": self.anchor.isoformat(),
                "started_local": self.now().strftime("%Y-%m-%d %H:%M")}


_PLACEHOLDER = re.compile(r"\{\{(A(?:[+-]\d+)?|TZ|NOW)\}\}")


def render(text, clock):
    """Replace {{A}}, {{A-7}}, {{A+11}}, {{TZ}} and {{NOW}} in hand-written scenario text."""
    def repl(m):
        key = m.group(1)
        if key == "TZ":
            return "UTC" + clock.tz_name
        if key == "NOW":
            return clock.now().strftime("%H:%M")
        delta = int(key[1:]) if len(key) > 1 else 0
        return clock.iso(delta)
    return _PLACEHOLDER.sub(repl, text)
