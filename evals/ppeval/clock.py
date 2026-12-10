"""Place each scenario at a local time of day by choosing the user's real timezone.

`brief.py` reads the real clock. A scenario says what local time it happens at (for example a
morning check at 08:10). The harness picks, from a fixed table of real IANA zones without
daylight saving time (one per whole-hour offset from -11 to +14), the zone whose local time is
closest to that target, and gives it as the user's timezone (`GARMIN_BRIEF_TZ=Asia/Tokyo`). The
local time then lies within 30 minutes of the target. Every date in the fixture is built relative
to that local "today" (the anchor, A).
"""
from __future__ import annotations

import datetime as dt
import functools
import re
from zoneinfo import ZoneInfo

# (UTC offset in hours, IANA zone without DST)
ZONES = [
    (-11, "Pacific/Pago_Pago"), (-10, "Pacific/Honolulu"), (-9, "Pacific/Gambier"), (-8, "Pacific/Pitcairn"),
    (-7, "America/Phoenix"), (-6, "America/Guatemala"), (-5, "America/Bogota"), (-4, "America/La_Paz"),
    (-3, "America/Sao_Paulo"), (-2, "Atlantic/South_Georgia"), (-1, "Atlantic/Cape_Verde"), (0, "Africa/Abidjan"),
    (1, "Africa/Lagos"), (2, "Africa/Johannesburg"), (3, "Europe/Istanbul"), (4, "Asia/Dubai"),
    (5, "Asia/Karachi"), (6, "Asia/Dhaka"), (7, "Asia/Bangkok"), (8, "Asia/Taipei"), (9, "Asia/Tokyo"),
    (10, "Australia/Brisbane"), (11, "Pacific/Noumea"), (12, "Pacific/Fiji"), (13, "Pacific/Tongatapu"),
    (14, "Pacific/Kiritimati"),
]
DEFAULT_TOLERANCE_MIN = 30


class ClockError(RuntimeError):
    pass


def zone_problem(hours, name, year=None):
    """None when `name` is a zone at UTC`hours` all year (no DST), else what is wrong."""
    try:
        tz = ZoneInfo(name)
    except Exception as err:  # missing tzdata entry
        return f"{name}: {err}"
    year = year or dt.datetime.now(dt.timezone.utc).year
    for month in range(1, 13):
        off = dt.datetime(year, month, 15, 12, tzinfo=tz).utcoffset()
        if off != dt.timedelta(hours=hours):
            return f"{name}: offset {off} in {year}-{month:02d}, expected {hours:+d} h all year"
    return None


@functools.lru_cache(maxsize=None)
def verified_zones(year=None):
    """The zones of ZONES that zoneinfo confirms at their offset all year, as (minutes, name)."""
    return tuple((h * 60, name) for h, name in ZONES if zone_problem(h, name, year) is None)


def _minute_of_day(t):
    return t.hour * 60 + t.minute


def choose_zone(local_hhmm, now_utc=None, tolerance_min=DEFAULT_TOLERANCE_MIN):
    """(offset minutes, zone name, signed distance in minutes) of the zone closest to the target."""
    hh, mm = (int(x) for x in local_hhmm.split(":"))
    target = hh * 60 + mm
    now = now_utc or dt.datetime.now(dt.timezone.utc)
    best = None
    for offset, name in verified_zones(now.year):
        local = now + dt.timedelta(minutes=offset)
        diff = (_minute_of_day(local) - target + 720) % 1440 - 720  # signed, -720..719
        key = (abs(diff), diff < 0)  # on a tie, prefer the zone where it is a little later
        if best is None or key < best[0]:
            best = (key, offset, name, diff)
    if best is None or abs(best[3]) > tolerance_min:
        raise ClockError(f"no verified zone puts the local time within {tolerance_min} min of {local_hhmm}")
    return best[1], best[2], best[3]


class Clock:
    """The local clock of one scenario run, in a real timezone."""

    def __init__(self, local_hhmm, now_utc=None, tolerance_min=DEFAULT_TOLERANCE_MIN):
        self.target = local_hhmm
        self.tolerance_min = tolerance_min
        self.offset, self.zone, self.distance_min = choose_zone(local_hhmm, now_utc, tolerance_min)
        self.tz = ZoneInfo(self.zone)
        self.tz_name = self.zone  # what the user and PacePal call the timezone
        self._now_utc = now_utc
        self.anchor = self.now().date()

    def now(self):
        return (self._now_utc or dt.datetime.now(dt.timezone.utc)).astimezone(self.tz)

    def day(self, delta):
        return self.anchor + dt.timedelta(days=delta)

    def iso(self, delta):
        return self.day(delta).isoformat()

    def at(self, delta, hh, mm):
        return dt.datetime.combine(self.day(delta), dt.time(hh, mm), self.tz)

    def gmt_text(self, delta, hh, mm):
        """Garmin GMT string (no zone) for local wall time ``hh:mm`` on day A+delta."""
        return self.at(delta, hh, mm).astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.0")

    def epoch(self, delta, hh, mm):
        return int(self.at(delta, hh, mm).timestamp())

    def local_from_gmt(self, text):
        """HH:MM local for a Garmin GMT string such as 2030-01-15T23:20:00.0."""
        try:
            at = dt.datetime.strptime(str(text)[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=dt.timezone.utc)
        except ValueError:
            return "?"
        return at.astimezone(self.tz).strftime("%H:%M")

    def describe(self):
        return {"target_local_time": self.target, "tolerance_min": self.tolerance_min, "tz": self.zone,
                "utc_offset_min": self.offset, "anchor": self.anchor.isoformat(),
                "started_local": self.now().strftime("%Y-%m-%d %H:%M")}


_PLACEHOLDER = re.compile(r"\{\{(A(?:[+-]\d+)?|TZ|NOW)\}\}")


def render(text, clock):
    """Replace {{A}}, {{A-7}}, {{A+11}}, {{TZ}} and {{NOW}} in hand-written scenario text."""
    def repl(m):
        key = m.group(1)
        if key == "TZ":
            return clock.zone
        if key == "NOW":
            return clock.now().strftime("%H:%M")
        delta = int(key[1:]) if len(key) > 1 else 0
        return clock.iso(delta)
    return _PLACEHOLDER.sub(repl, text)


def hhmm_minutes(text):
    hh, mm = (int(x) for x in text.split(":"))
    return hh * 60 + mm
