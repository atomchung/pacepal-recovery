#!/usr/bin/env python3
"""Morning recovery brief, bedtime reminder, and activity check from Garmin data.

Reads Garmin's Personal API with the user's own key: read-only, standard library only.
Without --post, prints JSON facts (or --text) and tracks daily markers locally.
With --post, runs statelessly against Wrist Bridge to publish watch cards and check-ins.

Exit codes:
  0   facts printed: morning "ready" or "awaiting_data", bedtime "due", activity "ready"
  10  not yet: run again on the next scheduled check (morning "awaiting_sleep": a usual wearer's
      sleep is not in Garmin yet, so no card; Wrist Bridge was told when to wake the assistant)
  11  already done for this day, or "sleep_missing" (no morning card today)
  2   configuration problem (no key, no timezone, missing Bridge config, bad option)
  3   Garmin or Wrist Bridge refused credentials (HTTP 401/403): fix credentials, do not retry
  4   rate limit (HTTP 429): back off / stop until tomorrow
  5   network error or unexpected response: retry on the next scheduled check
"""
from __future__ import annotations

import argparse
import base64
from contextlib import closing
import datetime as dt
import hashlib
import hmac
import ipaddress
import json
import math
import os
import pathlib
import re
import sqlite3
import statistics
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

_SCRIPT_DIR = str(pathlib.Path(__file__).resolve().parent)
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)
import coach  # noqa: E402
import journal  # noqa: E402
import onboarding  # noqa: E402
import services  # noqa: E402

ORIGIN = "https://personal.connectapi.garmin.com"
TOKEN_PATH = "/personalapitoken-service/personal-api/personal-api-key/token"
DEFAULT_KEY_FILE = pathlib.Path.home() / ".config/garmin/connect-personal-api-key"
DEFAULT_BRIDGE_URL = "https://wrist-bridge-production.up.railway.app"
DEFAULT_BRIDGE_TOKEN_FILE = pathlib.Path.home() / ".config/garmin/wrist-bridge-token"
CLIENT_VERSION = "0.3"
USER_AGENT = f"garmin-recovery-brief/{CLIENT_VERSION}"
# Which assistant runs this copy. Sent to Wrist Bridge only as "(agent=<kind>)" so
# the maintainer can tell which hosts lose their token; Bridge keeps fixed kinds only.
DEFAULT_AGENT_HOST_FILE = pathlib.Path.home() / ".config/garmin/agent-host"
AGENT_HOSTS = ("dot", "grok", "claude", "codex", "chatgpt", "gemini", "openclaw", "hermes", "other")
FAILURE_REPORT_TIMEOUT_SECONDS = 5
EXIT_OK, EXIT_LATER, EXIT_DONE = 0, 10, 11
EXIT_CONFIG, EXIT_REFUSED, EXIT_RATE, EXIT_NETWORK = 2, 3, 4, 5

ACTIVITY_PAGE_LIMIT = 20

# Wrist Bridge contract limits (synced with bridge/contracts/limits.json)
BRIDGE_TIMEOUT_SECONDS = 15
BRIDGE_MAX_RETRIES = 2
BRIDGE_RETRY_BACKOFF = (0.5, 1.0)
MAX_HEADLINE = 18
MAX_SUB = 26
SUGGEST_MINUTES = re.compile(r"(\d{1,3})(?:-(\d{1,3}))?")
SUGGEST_UNITS = {"en": "min", "zht": "分鐘", "zhs": "分钟"}
MAX_DETAIL = 120
MAX_PLAN = 72
MAX_CHECKIN_REASON = 120
MAX_CARD_TTL_SECONDS = 64800

# A usual wearer's morning card waits until last night's sleep reaches Garmin, at most until local
# SLEEP_WAIT_HOUR:00 of that date; there is no card without sleep for them, and none after that hour.
# The morning window closes WAIT_CUTOFF_MARGIN_SECONDS early, so a run never reports a cutoff that
# Bridge would reject as already passed. A usual wearer recorded sleep on at least SLEEP_USUAL_NIGHTS
# of the 7 nights before last night; an empty sleep history counts as none. Everyone else, and
# everyone on a Bridge without the wait, gets the card without sleep right away.
SLEEP_WAIT_HOUR = 18
SLEEP_USUAL_NIGHTS = 4
WAIT_CUTOFF_MARGIN_SECONDS = 300
# The one sleep read covers last night and the SLEEP_READ_NIGHTS before it (the bedtime read uses the
# same 14-date window); usual wake time comes from the recorded nights in it.
SLEEP_READ_NIGHTS = 13
# Recheck times for Wrist Bridge: usual wake (or today's first wrist raise) plus the p50/p75/p90 delay
# from sleep end to the HRV record over up to WAIT_LAG_NIGHTS recent nights, with defaults below
# WAIT_MIN_LAG_NIGHTS valid nights, plus WAIT_LATER_SECONDS; once those anchored times have passed,
# only WAIT_BACKOFF_SECONDS. The recheck count and how far ahead the cutoff may be come from the
# morning_wait block of LIMITS_PATH.
WAIT_LAG_NIGHTS = 7
WAIT_MIN_LAG_NIGHTS = 4
WAIT_DEFAULT_LAGS_MIN = (30, 60, 120)
WAIT_LATER_SECONDS = (3600, 7200)
WAIT_BACKOFF_SECONDS = 7200
WAIT_MIN_AHEAD_SECONDS = 300
WAIT_MERGE_SECONDS = 600
LIMITS_PATH = pathlib.Path(__file__).resolve().parent.parent / "bridge" / "contracts" / "limits.json"


class Outcome(Exception):
    """A non-fact result: wait, already done, or stop with an exit code.

    ``details`` adds fields to the printed JSON; ``report`` names an anonymous failure kind sent to
    Wrist Bridge (see report_failure).
    """

    def __init__(self, code, status, reason, details=None, report=None):
        super().__init__(reason)
        self.code, self.status, self.reason = code, status, reason
        self.details, self.report = details or {}, report


# ---------- private state: token cache and once-per-day markers ----------

def state_dir():
    root = pathlib.Path(os.environ.get("GARMIN_BRIEF_STATE_DIR")
                        or pathlib.Path.home() / ".local/state/garmin-recovery-brief")
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    return root


def read_json(path):
    try:
        return json.loads(pathlib.Path(path).read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return None


def write_private(path, data):
    write_private_text(path, json.dumps(data))


# ---------- Garmin Personal API ----------

def api_key(key_file=None):
    value = os.environ.get("GARMIN_PERSONAL_API_KEY", "").strip()
    if value:
        return value
    path = pathlib.Path(key_file).expanduser() if key_file else DEFAULT_KEY_FILE
    try:
        value = path.read_text(encoding="utf-8").strip()
    except (FileNotFoundError, PermissionError):
        value = ""
    if not value:
        raise Outcome(EXIT_CONFIG, "error",
                      f"no Personal API key: set GARMIN_PERSONAL_API_KEY or put the key in {path}. "
                      "If this host does not keep files between runs, restore the key from where you "
                      "saved it before running, or ask the user for it again",
                      report="garmin_key_missing")
    return value


def http(method, path, *, authorization, params=None, opener=urllib.request.urlopen, accept="application/json", data=None):
    url = ORIGIN + path + ("?" + urllib.parse.urlencode(params) if params else "")
    request = urllib.request.Request(url, data=data, method=method, headers={
        "Authorization": authorization, "Accept": accept, "User-Agent": USER_AGENT})
    try:
        with opener(request, timeout=30) as response:
            return response.read()
    except urllib.error.HTTPError as err:
        if err.fp is not None:
            err.close()
        if err.code in (401, 403):
            raise Outcome(EXIT_REFUSED, "error", f"Garmin refused the request (HTTP {err.code}); check or recreate the Personal API key",
                          report="garmin_key_rejected") from None
        if err.code == 429:
            raise Outcome(EXIT_RATE, "error", "Garmin rate limit (HTTP 429); stop until tomorrow") from None
        raise Outcome(EXIT_NETWORK, "error", f"Garmin returned HTTP {err.code} for {path}") from None
    except (urllib.error.URLError, TimeoutError, OSError):
        raise Outcome(EXIT_NETWORK, "error", "network error reaching Garmin") from None


def jwt_expiry(token):
    try:
        payload = token.split(".")[1]
        return float(json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))["exp"])
    except (IndexError, ValueError, KeyError, TypeError):
        raise Outcome(EXIT_NETWORK, "error", "Garmin returned a token this script cannot read") from None


def bearer_token(key, opener=urllib.request.urlopen, force=False):
    """Reuse this key's cached token while it has over an hour left; otherwise (or with force) get a new one."""
    fingerprint = hashlib.sha256(key.encode("utf-8")).hexdigest()
    cache = None
    cached = {}
    try:
        cache = state_dir() / "token.json"
        cached = read_json(cache) or {}
    except OSError:
        cache = None
        cached = {}
    if not force and cached.get("key_fingerprint") == fingerprint and cached.get("expires_at", 0) - time.time() > 3600:
        return cached["access_token"]
    body = (http("POST", TOKEN_PATH, authorization="ApiKey " + key, opener=opener, accept="*/*", data=b"") or b"").decode("utf-8").strip()
    if body.startswith("{"):
        body = (json.loads(body).get("access_token") or "").strip()
    expires_at = jwt_expiry(body)
    if cache is not None:
        try:
            write_private(cache, {"key_fingerprint": fingerprint, "access_token": body, "expires_at": expires_at})
        except OSError:
            pass
    return body


class Garmin:
    """The six read-only Personal API endpoints this skill uses."""

    def __init__(self, token, opener=urllib.request.urlopen):
        self.token, self.opener, self.requests = token, opener, 0

    def get(self, path, params=None):
        self.requests += 1
        body = http("GET", path, authorization="Bearer " + self.token, params=params, opener=self.opener)
        if not body:
            return None
        try:
            return json.loads(body)
        except ValueError:
            raise Outcome(EXIT_NETWORK, "error", f"Garmin returned non-JSON for {path}") from None

    def hrv(self, day):
        return self.get(f"/hrv-service/hrv/{day}")

    def sleep_nights(self, start, end):
        return self.get("/sleep-service/sleep/dailySleepSummariesByDate", {"startDate": start, "endDate": end})

    def heart_rate(self, day):
        return self.get("/wellness-service/wellness/dailyHeartRate", {"date": day})

    def spo2(self, day):
        return self.get(f"/wellness-service/wellness/daily/spo2acclimation/{day}")

    def summary(self, day):
        return self.get("/usersummary-service/v2/dailysummaries", {"startDate": day, "endDate": day})

    def activities(self, start_date, end_date, start=0, limit=ACTIVITY_PAGE_LIMIT):
        return self.get(
            "/activitylist-service/activities/search/activities",
            {"startDate": start_date, "endDate": end_date, "start": start, "limit": limit},
        )


class FixtureGarmin:
    """Offline synthetic Garmin reader loaded from GARMIN_BRIEF_FIXTURE JSON."""

    def __init__(self, data):
        if not isinstance(data, dict):
            raise Outcome(EXIT_CONFIG, "error", "GARMIN_BRIEF_FIXTURE must contain a JSON object")
        self._data = data
        self.requests = 0

    @classmethod
    def from_path(cls, path):
        try:
            raw = pathlib.Path(path).read_text(encoding="utf-8")
            data = json.loads(raw)
        except (OSError, ValueError) as err:
            raise Outcome(EXIT_CONFIG, "error", f"cannot read GARMIN_BRIEF_FIXTURE {path!r}: {err}") from None
        return cls(data)

    def _count(self, value):
        self.requests += 1
        return value

    def _by_day(self, key, day, direct_marker=None):
        val = self._data.get(key)
        if isinstance(val, dict) and day in val and (direct_marker is None or direct_marker not in val):
            return val[day]
        return val

    def hrv(self, day):
        return self._count(self._by_day("hrv", day, direct_marker="hrvSummary"))

    def sleep_nights(self, start, end):
        raw = self._data.get("sleep_nights")
        if raw is None:
            raw = self._data.get("nights")
        nights = nights_list(raw)
        return self._count([n for n in nights if start <= n["calendarDate"] <= end])

    def heart_rate(self, day):
        return self._count(self._by_day("heart_rate", day, direct_marker="restingHeartRate"))

    def spo2(self, day):
        return self._count(self._by_day("spo2", day, direct_marker="avgSleepSpO2"))

    def summary(self, day):
        return self._count(self._by_day("summary", day, direct_marker="data"))

    def activities(self, start_date, end_date, start=0, limit=ACTIVITY_PAGE_LIMIT):
        items = activity_rows(self._data.get("activities")) or []
        matched = []
        for item in items:
            local_day = activity_local_date(item)
            if local_day is None or (start_date <= local_day <= end_date):
                matched.append(item)
        return self._count(matched[start:start + limit])


# ---------- time and circular habit helpers ----------

def gmt(text):
    """Garmin GMT strings such as 2026-01-10T01:05:00.0 (no zone, any fraction)."""
    cleaned = str(text).strip().rstrip("Z").split(".")[0]
    return dt.datetime.fromisoformat(cleaned).replace(tzinfo=dt.timezone.utc)


def wall_clock(ms):
    """Garmin *Local epoch milliseconds hold the user's wall-clock time encoded as UTC."""
    return dt.datetime.fromtimestamp(ms / 1000, dt.timezone.utc).replace(tzinfo=None)


def hhmm(value):
    return value.strftime("%H:%M")


def format_minutes_hhmm(minutes):
    minutes = int(round(minutes)) % 1440
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def parse_hhmm(text, option):
    try:
        return dt.time.fromisoformat(text)
    except (TypeError, ValueError):
        raise Outcome(EXIT_CONFIG, "error", f"{option} must be HH:MM") from None


def parse_now(text, tz):
    if not text:
        return dt.datetime.now(tz)
    normalized = text[:-1] + "+00:00" if isinstance(text, str) and text.endswith("Z") else text
    try:
        parsed = dt.datetime.fromisoformat(normalized)
    except (TypeError, ValueError):
        raise Outcome(EXIT_CONFIG, "error", "--now must be an ISO datetime") from None
    return parsed.astimezone(tz) if parsed.tzinfo is not None else parsed.replace(tzinfo=tz)


def circular_median_minutes(minutes_list):
    """Circular median of clock times in [0, 1440), handling midnight wraparound."""
    if not minutes_list:
        return None
    two_pi = 2.0 * math.pi
    sin_sum = sum(math.sin(two_pi * (m % 1440) / 1440.0) for m in minutes_list)
    cos_sum = sum(math.cos(two_pi * (m % 1440) / 1440.0) for m in minutes_list)
    if abs(sin_sum) < 1e-12 and abs(cos_sum) < 1e-12:
        center = 0.0
    else:
        center = (math.atan2(sin_sum, cos_sum) * 1440.0 / two_pi) % 1440.0
    unwrapped = sorted(((m - center + 720.0) % 1440.0) - 720.0 for m in minutes_list)
    mid = len(unwrapped) // 2
    if len(unwrapped) % 2 == 1:
        median_offset = unwrapped[mid]
    else:
        median_offset = (unwrapped[mid - 1] + unwrapped[mid]) / 2.0
    return int(round(center + median_offset)) % 1440


def circular_earlier_minutes(usual_minutes, target_minutes):
    """Signed minutes target_minutes is earlier than usual_minutes on a 24h clock in [-720, 720]."""
    return int(((usual_minutes - target_minutes + 720) % 1440) - 720)


def nights_list(payload):
    items = payload if isinstance(payload, list) else (payload or {}).get("data") or []
    return [n for n in items if isinstance(n, dict) and n.get("calendarDate")]


def activity_rows(payload):
    if isinstance(payload, dict):
        payload = payload.get("data", payload.get("activityList"))
    if isinstance(payload, list) and all(isinstance(row, dict) for row in payload):
        return payload
    return None


def activity_local_date(item):
    raw = item.get("startTimeLocal")
    if not raw:
        return None
    text = str(raw).strip()
    if len(text) >= 10 and text[4:5] == "-" and text[7:8] == "-":
        return text[:10]
    return None


def activity_type_key(item):
    raw = item.get("activityType")
    if isinstance(raw, dict):
        return raw.get("typeKey") or "other"
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    return "other"


def normalize_activity(item, include_meta=False):
    dur = item.get("duration")
    minutes = round(float(dur) / 60) if dur is not None else None
    entry = {
        "type": activity_type_key(item),
        "minutes": minutes,
        "avg_hr": item.get("averageHR"),
        "training_load": item.get("activityTrainingLoad"),
    }
    if include_meta:
        return {
            "id": item.get("activityId"),
            "name": item.get("activityName"),
            "start_local": item.get("startTimeLocal"),
            **entry,
        }
    return entry


def need_minutes(night, key="sleepNeed"):
    need = (night or {}).get(key) or {}
    return need.get("actual") or need.get("baseline")


# ---------- morning brief ----------

def recovery_coverage(sleep, hrv, rhr, resp):
    """Which personal comparisons are available to the agent."""
    hrv_status = hrv.get("status")
    has_hrv_status = hrv_status not in (None, "", "NONE")
    return {
        "hrv": (hrv.get("last_night") is not None and hrv.get("balanced_low") is not None) or has_hrv_status,
        "resting_hr": rhr.get("today") is not None and rhr.get("avg_7d") is not None,
        "sleep": bool(sleep.get("minutes") and sleep.get("need_minutes")),
        "respiration": resp.get("last_night") is not None and resp.get("avg_prev_7") is not None,
    }


def fetch_morning_activities(garmin, tz, now):
    """One read of yesterday and today: yesterday's activities, and today's finished before now.

    Degrades gracefully on errors or missing mocks."""
    today = now.date().isoformat()
    yesterday = (now.date() - dt.timedelta(days=1)).isoformat()
    try:
        items, complete = fetch_activities_range(garmin, yesterday, today)
    except Outcome:
        return [], None, False, []
    matched = [normalize_activity(item) for item in items if activity_local_date(item) in (yesterday, None)]
    total_minutes = sum(a["minutes"] for a in matched if a["minutes"] is not None)
    done_today = []
    for item in items:
        if activity_local_date(item) != today:
            continue
        meta = normalize_activity(item, include_meta=True)
        try:
            start = dt.datetime.fromisoformat(str(meta["start_local"]))
        except ValueError:
            continue
        start = start.replace(tzinfo=tz) if start.tzinfo is None else start
        elapsed = item.get("elapsedDuration") or item.get("duration")
        finished = start + dt.timedelta(seconds=elapsed) if type(elapsed) in (int, float) and elapsed > 0 else start
        if finished <= now:
            done_today.append({k: meta[k] for k in ("id", "type", "start_local", "minutes")})
    return matched, total_minutes if complete or matched else None, complete, done_today


def fetch_activities_range(garmin, start_date, end_date, max_pages=10):
    """Paginate Garmin Personal API activities over [start_date, end_date]."""
    fn = getattr(garmin, "activities", None)
    if not callable(fn):
        return [], False
    collected = []
    seen_ids = set()
    complete = True
    for page in range(max_pages):
        offset = page * ACTIVITY_PAGE_LIMIT
        raw_items = activity_rows(fn(start_date, end_date, start=offset, limit=ACTIVITY_PAGE_LIMIT))
        if raw_items is None:
            return collected, False
        for item in raw_items:
            local_day = activity_local_date(item)
            if local_day is not None and not (start_date <= local_day <= end_date):
                continue
            aid = item.get("activityId")
            if aid is not None:
                if aid in seen_ids:
                    continue
                seen_ids.add(aid)
            collected.append(item)
        if len(raw_items) < ACTIVITY_PAGE_LIMIT:
            break
    else:
        complete = False
    return collected, complete


def personal_training_load(garmin, today, yesterday_activities, yesterday_complete):
    """Compare measured activity loads with the athlete's preceding 28 days."""
    end = today - dt.timedelta(days=2)
    start = end - dt.timedelta(days=27)
    result = {"start": start.isoformat(), "end": end.isoformat(), "yesterday_load": None,
              "days_with_load": 0, "median_training_day_load": None, "history_complete": False,
              "recorded_days_by_activity": None}

    def measured(load):
        return type(load) in (int, float) and math.isfinite(load) and load >= 0

    loads = [item.get("training_load") for item in yesterday_activities]
    if yesterday_complete and all(measured(load) for load in loads):
        result["yesterday_load"] = sum(loads)
    try:
        items, complete = fetch_activities_range(garmin, result["start"], result["end"])
    except Outcome:
        return result
    if not complete:
        return result
    days = {}
    activity_days = {}
    for item in items:
        day = activity_local_date(item)
        if day is None:
            return result
        days.setdefault(day, []).append(item.get("activityTrainingLoad"))
        kind = activity_type_key(item)
        if isinstance(kind, str) and kind != "other" and re.fullmatch(r"[a-zA-Z0-9_]{1,64}", kind):
            activity_days.setdefault(kind, set()).add(day)
    # Count distinct observed days even when a sport has no measured load.
    result["recorded_days_by_activity"] = {kind: len(dates) for kind, dates in sorted(activity_days.items())}
    totals = [sum(values) for values in days.values() if all(measured(v) for v in values)]
    result.update(history_complete=True, days_with_load=len(totals))
    if totals:
        result["median_training_day_load"] = statistics.median(totals)
    return result


def load_optional_plan(args):
    """Load optional plan.json from --plan (strict) or GARMIN_COACH_PLAN (graceful if missing)."""
    explicit = (getattr(args, "plan", None) or "").strip()
    env_path = os.environ.get("GARMIN_COACH_PLAN", "").strip()
    chosen = explicit or env_path
    if not chosen:
        return None
    p = pathlib.Path(chosen).expanduser()
    if not p.exists():
        if explicit:
            raise Outcome(EXIT_CONFIG, "error", f"plan file not found: {p}")
        return None
    try:
        plan = coach.load_plan_file(p)
    except (OSError, ValueError) as err:
        raise Outcome(EXIT_CONFIG, "error", f"invalid plan file {p}: {err}") from None
    validation = coach.validate_plan(plan)
    if not validation["valid"]:
        raise Outcome(EXIT_CONFIG, "invalid_plan", "; ".join(validation["errors"]))
    return plan


def previous_week(today):
    """The 7 calendar dates before last night's date."""
    return {(today - dt.timedelta(days=d)).isoformat() for d in range(1, 8)}


def recorded_prev_7(nights, today):
    """Distinct nights with recorded sleep among the 7 before `today` (0 for an empty sleep history)."""
    week = previous_week(today)
    return len({n["calendarDate"] for n in nights if n["calendarDate"] in week and n.get("sleepTimeSeconds")})


def usual_wake_minutes(nights, today, limit=14):
    """Median sleep end, as minutes after midnight, of up to `limit` recorded nights before `today`."""
    ends = [wall_clock(n["sleepEndTimestampLocal"]) for n in recent_recorded_nights(nights, today, limit)]
    return circular_median_minutes([e.hour * 60 + e.minute + e.second / 60.0 for e in ends])


def sleep_history(garmin, today):
    """One dailySleepSummariesByDate read: last night and up to SLEEP_READ_NIGHTS nights before it.

    `recorded_prev_7` counts distinct nights with recorded sleep among the 7 before last night. An
    empty body, 204 or `[]` is an empty history; only a read error, which raises, stops the run."""
    raw = garmin.sleep_nights((today - dt.timedelta(days=SLEEP_READ_NIGHTS)).isoformat(), today.isoformat())
    nights = nights_list(raw)
    last = next((n for n in nights if n["calendarDate"] == today.isoformat()), {})
    return {"nights": nights, "last": last, "recorded_prev_7": recorded_prev_7(nights, today)}


def sleep_arrived(last):
    """Last night's sleep is in Garmin once its record has a duration or an end time."""
    return bool(last.get("sleepTimeSeconds")) or last.get("sleepEndTimestampLocal") is not None


def usual_wearer(recorded_prev_7):
    """Wait for sleep only for someone who usually records it."""
    return recorded_prev_7 >= SLEEP_USUAL_NIGHTS


def overnight_readings(garmin, tz, today, history=None):
    """Return date-checked HRV and sleep records for this local morning."""
    summary = ((garmin.hrv(today.isoformat()) or {}).get("hrvSummary")) or {}
    arrived = gmt(summary["createTimeStamp"]).astimezone(tz) if summary.get("createTimeStamp") else None
    hrv_arrived = summary.get("calendarDate") == today.isoformat() and arrived is not None and arrived.date() == today
    if not hrv_arrived:
        summary, arrived = {}, None  # no HRV for last night (not synced, stale, or a device without overnight HRV)
    if history is None:
        history = sleep_history(garmin, today)
    return summary, arrived, history


def dated_reading(raw, today):
    """A day-scoped endpoint may omit its date, but an explicitly different date is stale."""
    if isinstance(raw, dict) and raw.get("calendarDate", today.isoformat()) == today.isoformat():
        return raw
    return {}


def withhold_partial_readings(facts):
    """Null Body Battery and today's resting HR while last night's upload is pending.

    Before the overnight upload, Body Battery still shows the pre-sleep low and today's resting HR
    comes from partial data, so both read worse than reality."""
    if facts["overnight_upload_pending"]:
        facts["body_battery"] = {"now": None, "charged_today": None}
        facts["resting_hr"]["today"] = None
        facts["coverage"] = recovery_coverage(facts["sleep"], facts["hrv"], facts["resting_hr"], facts["respiration"])
    return facts


def daily_summary_row(payload, today):
    """Today's row of a dailysummaries response, or {} when Garmin has none for the date."""
    rows = payload or {}
    rows = rows.get("data", rows) if isinstance(rows, dict) else rows
    return next((row for row in rows if dated_reading(row, today)), {}) if isinstance(rows, list) else {}


def today_load(daily):
    """Steps, intensity minutes and stress so far today from one dailysummaries row (missing -> null).

    Intensity minutes count vigorous minutes twice, as Garmin does."""
    daily = daily if isinstance(daily, dict) else {}

    def number(key):
        value = daily.get(key)
        return value if type(value) in (int, float) else None

    moderate, vigorous = number("moderateIntensityMinutes"), number("vigorousIntensityMinutes")
    intensity = None if moderate is None and vigorous is None else (moderate or 0) + 2 * (vigorous or 0)
    return {"steps": number("totalSteps"), "step_goal": number("dailyStepGoal"),
            "intensity_minutes": intensity, "stress_avg": number("averageStressLevel"),
            "stress_max": number("maxStressLevel")}


def read_today_load(garmin, today):
    """today_load from a fresh dailysummaries read, for runs that do not read it already.

    Degrades to nulls when the read fails, so a review or refresh never fails on it."""
    try:
        return today_load(daily_summary_row(garmin.summary(today.isoformat()), today))
    except Outcome:
        return today_load({})


def morning_preview(garmin, tz, now):
    """Summarize currently available readings for a private, on-demand chat preview."""
    today = now.date()
    summary, _, history = overnight_readings(garmin, tz, today)
    last = history["last"]
    pending = not sleep_arrived(last)
    slept = last.get("sleepTimeSeconds")
    heart = {} if pending else dated_reading(garmin.heart_rate(today.isoformat()), today)
    return {
        "kind": "morning_preview",
        "status": "ready",
        "date": today.isoformat(),
        "timezone": str(tz),
        "sleep_minutes": round(slept / 60) if slept else None,
        "hrv_ms": summary.get("lastNightAvg"),
        "resting_hr_bpm": heart.get("restingHeartRate"),
        "overnight_upload_pending": pending,
    }


def morning(garmin, tz, now, state, force, history=None, withhold=True):
    """Dated morning evidence. With withhold, readings that are unreliable before last night's upload
    are nulled (see withhold_partial_readings); the caller applies it otherwise."""
    today = now.date()
    if not force and state.get("morning") == today.isoformat():
        raise Outcome(EXIT_DONE, "already_sent", f"morning brief for {today} was already printed")
    summary, arrived, history = overnight_readings(garmin, tz, today, history)
    nights, last = history["nights"], history["last"]
    pending = not sleep_arrived(last)
    slept = round(last["sleepTimeSeconds"] / 60) if last.get("sleepTimeSeconds") else None
    need = need_minutes(last)
    wake = wall_clock(last["sleepEndTimestampLocal"]) if last.get("sleepEndTimestampLocal") else None
    sleep = {"start": hhmm(wall_clock(last["sleepStartTimestampLocal"])) if last.get("sleepStartTimestampLocal") else None,
             "end": hhmm(wake) if wake else None, "minutes": slept, "need_minutes": need,
             "shortfall_minutes": max(0, need - slept) if need and slept else None,
             "score": ((last.get("sleepScores") or {}).get("overall") or {}).get("value"),
             "need_feedback": (last.get("sleepNeed") or {}).get("feedback"),
             "recorded_prev_7": history["recorded_prev_7"]}
    week = previous_week(today)
    previous = [n["averageRespirationValue"] for n in nights
                if n["calendarDate"] in week and n.get("averageRespirationValue") is not None]
    resp = {"last_night": last.get("averageRespirationValue"),
            "avg_prev_7": round(sum(previous) / len(previous), 1) if len(previous) >= 5 else None,
            "valid_days": len(previous)}
    baseline = summary.get("baseline") or {}
    hrv = {"last_night": summary.get("lastNightAvg"), "weekly_avg": summary.get("weeklyAvg"),
           "balanced_low": baseline.get("balancedLow"), "balanced_high": baseline.get("balancedUpper"),
           "status": summary.get("status")}
    heart = dated_reading(garmin.heart_rate(today.isoformat()), today)
    rhr = {"today": heart.get("restingHeartRate"), "avg_7d": heart.get("lastSevenDaysAvgRestingHeartRate")}
    oxygen = dated_reading(garmin.spo2(today.isoformat()), today)
    # Body Battery would be withheld before the overnight upload, so skip that read.
    daily = daily_summary_row(garmin.summary(today.isoformat()), today) if not (pending and withhold) else {}
    battery = daily.get("bodyBattery") or {}
    yesterday_activities, yesterday_workout_minutes, activities_complete, today_activities = (
        fetch_morning_activities(garmin, tz, now))
    arrived_naive = arrived.replace(tzinfo=None) if arrived else None  # sleep summaries carry no arrival time
    facts = {"kind": "morning", "status": "ready", "date": today.isoformat(), "timezone": str(tz),
             "coverage": recovery_coverage(sleep, hrv, rhr, resp), "sleep": sleep,
             "overnight_upload_pending": pending,
             "hrv": hrv, "resting_hr": rhr, "respiration": resp,
             "spo2_avg_sleep": oxygen.get("avgSleepSpO2"),
             "body_battery": {"now": battery.get("latestValue"), "charged_today": battery.get("chargedValue")},
             "today_load": today_load(daily),
             "yesterday_activities": yesterday_activities,
             "yesterday_workout_minutes": yesterday_workout_minutes,
             "activities_complete": activities_complete,
             "today_activities": today_activities,
             "personal_training_load": personal_training_load(garmin, today, yesterday_activities, activities_complete),
             "data_arrived": hhmm(arrived_naive) if arrived_naive else None,
             "minutes_after_wake": round((arrived_naive - wake).total_seconds() / 60) if wake and arrived_naive else None,
             "requests": garmin.requests}
    return withhold_partial_readings(facts) if withhold else facts


# ---------- waiting for last night's sleep ----------

def sleep_cutoff(today, tz):
    """Local SLEEP_WAIT_HOUR:00 of the date as Unix seconds (DST-aware)."""
    return int(dt.datetime.combine(today, dt.time(SLEEP_WAIT_HOUR), tzinfo=tz).timestamp())


def morning_window_closed(now, tz, today):
    """True from WAIT_CUTOFF_MARGIN_SECONDS before the cutoff of `today`."""
    return now.timestamp() >= sleep_cutoff(today, tz) - WAIT_CUTOFF_MARGIN_SECONDS


def bridge_limits(*path):
    """A positive integer limit from the Wrist Bridge contract (LIMITS_PATH) shipped with the release."""
    try:
        value = json.loads(LIMITS_PATH.read_text(encoding="utf-8"))
        for key in path:
            value = value[key]
    except (OSError, ValueError, KeyError, TypeError):
        value = None
    if type(value) is not int or value <= 0:
        raise Outcome(EXIT_CONFIG, "error", f"bridge/contracts/limits.json lacks {'.'.join(path)}; reinstall the release")
    return value


def recovery_data(score=None, hrv_ms=None, rhr_bpm=None, sleep_min=None):
    """The morning card's `recovery_data`: the Recovery data page numbers within the Bridge contract.

    Values are rounded to whole numbers; missing or out-of-range values are left out. Returns None
    when nothing is left, so the card carries no numbers."""
    try:
        ranges = json.loads(LIMITS_PATH.read_text(encoding="utf-8"))["recovery_data"]
    except (OSError, ValueError, KeyError, TypeError):
        return None  # an older contract copy: the Bridge would not know the field either
    values = {"score": score, "hrv_ms": hrv_ms, "rhr_bpm": rhr_bpm, "sleep_min": sleep_min}
    data = {}
    for key, (low, high) in ranges.items():
        value = values.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            continue
        value = int(round(value))
        if low <= value <= high:
            data[key] = value
    return data or None


def morning_recovery_data(facts, score):
    """Recovery data numbers from the morning evidence: the agent's score, last night's HRV,
    today's resting HR and minutes slept."""
    return recovery_data(score=score, hrv_ms=(facts.get("hrv") or {}).get("last_night"),
                         rhr_bpm=(facts.get("resting_hr") or {}).get("today"),
                         sleep_min=(facts.get("sleep") or {}).get("minutes"))


def morning_wait_limits():
    """(max recheck times, max seconds from now to the cutoff) from the Wrist Bridge contract."""
    return (bridge_limits("morning_wait", "max_rechecks"),
            bridge_limits("morning_wait", "max_until_ahead_seconds"))


def recent_recorded_nights(nights, today, limit):
    """The most recent nights before last night with recorded sleep and an end time, newest first."""
    recorded = [n for n in nights if n["calendarDate"] < today.isoformat()
                and n.get("sleepTimeSeconds") and n.get("sleepEndTimestampLocal")]
    return sorted(recorded, key=lambda n: n["calendarDate"], reverse=True)[:limit]


def usual_wake_at(nights, tz, today):
    """Today's usual wake time (median sleep end of up to 14 recorded nights) as Unix seconds, or None."""
    median = usual_wake_minutes(nights, today)
    if median is None:
        return None
    return int(dt.datetime.combine(today, dt.time(median // 60, median % 60), tzinfo=tz).timestamp())


def raise_anchor(status_data, target_date):
    """Today's first wrist raise from the Bridge wait record, or None.

    Bridge dates the record by the watch's local day when it records the raise, before any check-in."""
    wait = (status_data or {}).get("morning_wait")
    if not isinstance(wait, dict) or wait.get("for_date") != target_date:
        return None
    raised = wait.get("raise_at")
    return raised if type(raised) is int and raised > 0 else None


def night_hrv_lag(garmin, tz, night):
    """Minutes from one night's sleep end to its HRV record, or None when not measurable."""
    summary = ((garmin.hrv(night["calendarDate"]) or {}).get("hrvSummary")) or {}
    if summary.get("calendarDate") != night["calendarDate"] or not summary.get("createTimeStamp"):
        return None
    try:
        created = gmt(summary["createTimeStamp"])
    except (TypeError, ValueError):
        return None
    ended = wall_clock(night["sleepEndTimestampLocal"]).replace(tzinfo=tz)
    lag = round((created - ended).total_seconds() / 60)
    return lag if 0 <= lag < 1440 else None


def hrv_lag_history(garmin, tz, today, nights):
    """HRV arrival delays (minutes after sleep end) over up to WAIT_LAG_NIGHTS recent recorded nights.

    Each night's HRV is read at most once per local date: results are cached in the private state
    directory when it is writable, and recomputed on every run when it is not."""
    recent = recent_recorded_nights(nights, today, WAIT_LAG_NIGHTS)
    path, known = None, {}
    try:
        path = state_dir() / "morning-wait.json"
        cached = read_json(path) or {}
        if isinstance(cached, dict) and cached.get("for_date") == today.isoformat() and isinstance(cached.get("hrv_lag_minutes"), dict):
            known = cached["hrv_lag_minutes"]
    except OSError:
        path, known = None, {}
    missing = [n for n in recent if n["calendarDate"] not in known]
    try:
        for night in missing:
            known[night["calendarDate"]] = night_hrv_lag(garmin, tz, night)
    finally:
        if missing and path is not None:
            try:
                write_private(path, {"for_date": today.isoformat(), "hrv_lag_minutes": known})
            except OSError:
                pass
    return [known[n["calendarDate"]] for n in recent if type(known.get(n["calendarDate"])) is int]


def percentile(values, fraction):
    """Linear-interpolated percentile of a non-empty list."""
    ordered = sorted(values)
    k = (len(ordered) - 1) * fraction
    low, high = math.floor(k), math.ceil(k)
    return ordered[low] + (ordered[high] - ordered[low]) * (k - low)


def recheck_times(now_ts, until, anchor, lags, limit):
    """Up to `limit` ascending Unix times for Wrist Bridge to wake the assistant again."""
    if len(lags) >= WAIT_MIN_LAG_NIGHTS:
        offsets = [round(percentile(lags, f)) for f in (0.5, 0.75, 0.9)]
    else:
        offsets = list(WAIT_DEFAULT_LAGS_MIN)

    def usable(when):
        return now_ts + WAIT_MIN_AHEAD_SECONDS < when < until

    anchored = [anchor + minutes * 60 for minutes in offsets] if anchor is not None else []
    anchored = [when for when in anchored if usable(when)]
    # Once the anchored times have passed, back off; a look at the watch wakes the assistant sooner.
    later = WAIT_LATER_SECONDS if anchored else (WAIT_BACKOFF_SECONDS,)
    kept = []
    for when in sorted(anchored + [now_ts + seconds for seconds in later if usable(now_ts + seconds)]):
        if kept and when - kept[-1] <= WAIT_MERGE_SECONDS:
            continue  # within 10 minutes of an earlier check: the earlier one covers it
        kept.append(when)
    return kept[:limit]


def end_morning_window(bridge, target_date):
    """From just before the cutoff a usual wearer gets no morning card; end the day quietly."""
    bridge.check_in("morning", target_date, "quiet", "sleep_missing")
    raise Outcome(EXIT_DONE, "sleep_missing",
                  f"the morning card window closed at {SLEEP_WAIT_HOUR}:00 local; no morning card for {target_date}",
                  {"date": target_date,
                   "bridge": {"action": "checkin", "slot": "morning", "result": "quiet", "reason": "sleep_missing"}})


def wait_for_sleep(bridge, status_data, garmin, tz, now, history, host_jobs=None):
    """Publish nothing for a usual wearer whose sleep is missing before the cutoff; report the wait.

    `host_jobs` is the host's own job listing (see `services status --jobs`). The earliest enabled
    scheduled watch morning run before the cutoff goes to Bridge as `host_next_run_at`, so Bridge
    knows someone picks the wait up without a wake. Without a listing nothing is sent."""
    today = now.date()
    target_date = today.isoformat()
    until = sleep_cutoff(today, tz)
    now_ts = int(now.timestamp())
    max_rechecks, max_ahead = morning_wait_limits()
    anchor = raise_anchor(status_data, target_date)
    if anchor is None:
        anchor = usual_wake_at(history["nights"], tz, today)
    lags = hrv_lag_history(garmin, tz, today, history["nights"]) if anchor is not None else []
    recheck = recheck_times(now_ts, until, anchor, lags, max_rechecks)
    details = {"date": target_date,
               "until_local": dt.datetime.fromtimestamp(until, tz).isoformat(),
               "recheck_local": [hhmm(dt.datetime.fromtimestamp(t, tz)) for t in recheck]}
    if until - now_ts <= max_ahead:
        host_next = services.next_host_morning_run(host_jobs, now_ts, until)
        bridge.check_in("morning", target_date, "awaiting_sleep", until=until, recheck_at=recheck,
                        host_next_run_at=host_next)
        details["bridge"] = {"action": "checkin", "slot": "morning", "result": "awaiting_sleep",
                             "until": until, "recheck_at": recheck}
        if host_next is not None:
            details["bridge"]["host_next_run_at"] = host_next
    else:
        # Only before 01:00 on a day whose clocks fall back: the cutoff is over 18 h away, beyond what
        # Bridge accepts. The first wrist raise or a later run reports the wait.
        details["bridge"] = {"action": "none", "slot": "morning"}
    raise Outcome(EXIT_LATER, "awaiting_sleep",
                  f"last night's sleep is not in Garmin yet; no morning card until it is, at the latest "
                  f"{SLEEP_WAIT_HOUR}:00. Wrist Bridge or the next scheduled run starts the next check.",
                  details)


# ---------- bedtime reminder ----------

def bedtime_anchor(now, post=False):
    """The evening date this night starts (06:00+ in --post mode, 12:00+ in local mode)."""
    cutoff_hour = 6 if post else 12
    return now.date() if now.hour >= cutoff_hour else now.date() - dt.timedelta(days=1)


def bedtime_schedule(anchor, wake_time, need, buffer_min, lead_min, tz=None):
    if tz is None:
        wake = dt.datetime.combine(anchor + dt.timedelta(days=1), wake_time)
        in_bed_by = wake - dt.timedelta(minutes=need + buffer_min)
        remind_at = in_bed_by - dt.timedelta(minutes=lead_min)
        return wake, in_bed_by, remind_at
    # Compute in UTC so DST transitions preserve real elapsed sleep duration and never emit
    # nonexistent spring-forward wall times (#71).
    wake_local = dt.datetime.combine(anchor + dt.timedelta(days=1), wake_time, tzinfo=tz)
    wake_utc = wake_local.astimezone(dt.timezone.utc)
    in_bed_utc = wake_utc - dt.timedelta(minutes=need + buffer_min)
    remind_utc = in_bed_utc - dt.timedelta(minutes=lead_min)
    return wake_utc.astimezone(tz), in_bed_utc.astimezone(tz), remind_utc.astimezone(tz)


def bedtime(garmin, tz, now, wake_arg, buffer_min, lead_min, state, force, post=False):
    if not 1 <= lead_min <= 1440:
        raise Outcome(EXIT_CONFIG, "error", "--lead must be between 1 and 1440 minutes (zero lead leaves no visible window)")
    anchor = bedtime_anchor(now, post=post)
    if not force and state.get("bedtime") == anchor.isoformat():
        raise Outcome(EXIT_DONE, "already_sent", f"bedtime reminder for the night of {anchor} was already printed")
    start_day = anchor - dt.timedelta(days=13)
    raw = garmin.sleep_nights(start_day.isoformat(), anchor.isoformat())
    nights = nights_list(raw)
    if not nights:
        raise Outcome(EXIT_LATER, "later", "no recent sleep in Garmin to size tonight's need")
    latest = max(nights, key=lambda n: n["calendarDate"])
    basis = "last_night"
    if latest["calendarDate"] != anchor.isoformat() or not sleep_arrived(latest):
        # Today's sleep summary is missing. A usual wearer's may still arrive before the morning cutoff;
        # otherwise size tonight from the usual need and wake time, so bedtime never waits on it.
        if usual_wearer(recorded_prev_7(nights, anchor)) and not morning_window_closed(now, tz, anchor):
            raise Outcome(EXIT_LATER, "later", "today's sleep summary has not reached Garmin yet")
        recorded = sorted((n for n in nights if n.get("sleepTimeSeconds")), key=lambda n: n["calendarDate"], reverse=True)
        latest = next((n for n in recorded if (n.get("nextSleepNeed") or {}).get("baseline")
                       or (n.get("sleepNeed") or {}).get("baseline")), None)
        if latest is None:
            raise Outcome(EXIT_LATER, "later", "no recorded night in the last 14 days to size tonight's need")
        basis = "usual"
        tonight = {"baseline": (latest.get("nextSleepNeed") or {}).get("baseline")
                   or (latest.get("sleepNeed") or {}).get("baseline")}
    else:
        tonight = latest.get("nextSleepNeed") or {}
    baseline_need = tonight.get("baseline")
    actual_need = tonight.get("actual")
    need = actual_need or baseline_need
    if not need:
        raise Outcome(EXIT_LATER, "later", "Garmin has no sleep need for tonight yet")
    delta_need = (actual_need - baseline_need) if (actual_need is not None and baseline_need is not None) else None
    usual_end = usual_wake_minutes(nights, anchor + dt.timedelta(days=1)) if basis == "usual" else None
    if wake_arg:
        wake_time, wake_source = parse_hhmm(wake_arg, "--wake"), "user"
    elif usual_end is not None:
        wake_time, wake_source = dt.time(usual_end // 60, usual_end % 60), "usual_wake"
    else:
        end = (latest.get("sleepAlignment") or {}).get("optimalSleepWindowEndMins")
        if end is None:
            raise Outcome(EXIT_CONFIG, "error", "pass --wake HH:MM; Garmin gave no optimal sleep window")
        wake_time, wake_source = (dt.datetime.min + dt.timedelta(minutes=end % 1440)).time(), "garmin_optimal_window"
    wake, in_bed_by, remind_at = bedtime_schedule(anchor, wake_time, need, buffer_min, lead_min, tz=tz)
    if not post and now < remind_at:
        raise Outcome(EXIT_LATER, "later", f"bedtime reminder is due at {hhmm(remind_at)}")
    habit_starts = []
    for item in nights:
        day = dt.date.fromisoformat(item["calendarDate"])
        if start_day <= day <= anchor and item.get("sleepStartTimestampLocal"):
            started = wall_clock(item["sleepStartTimestampLocal"])
            habit_starts.append(started.hour * 60 + started.minute + started.second / 60.0)
    usual_min = circular_median_minutes(habit_starts)
    usual_sleep_start = format_minutes_hhmm(usual_min) if usual_min is not None else None
    in_bed_min = in_bed_by.hour * 60 + in_bed_by.minute
    earlier_than_habit = circular_earlier_minutes(usual_min, in_bed_min) if usual_min is not None else None
    return {"kind": "bedtime", "status": "due", "night_of": anchor.isoformat(), "timezone": str(tz),
            "baseline_need_minutes": baseline_need, "actual_need_minutes": actual_need,
            "need_minutes": need, "delta_need_minutes": delta_need,
            "need_feedback": tonight.get("feedback"),
            "need_adjustments": {k: tonight.get(k) for k in ("trainingFeedback", "hrvAdjustment", "sleepHistoryAdjustment", "napAdjustment")},
            "sleep_basis": basis,
            "wake": hhmm(wake), "wake_source": wake_source, "in_bed_by": hhmm(in_bed_by), "remind_at": hhmm(remind_at),
            "usual_sleep_start": usual_sleep_start, "earlier_than_habit_minutes": earlier_than_habit,
            "fall_asleep_buffer_minutes": buffer_min,
            "requests": garmin.requests}


# ---------- post-workout activity ----------

def suggestion_sub(activity_text, minutes, card_lang):
    """The morning card's second line: the suggested activity, then minutes joined to the unit."""
    return f"{activity_text.strip()} {minutes.strip()}{SUGGEST_UNITS.get(card_lang, 'min')}"


def activity_end_epoch(row, start, now):
    """Use a provider end instant or elapsed wall time; active/moving duration excludes pauses."""
    def utc_epoch(value):
        if value.endswith("Z"):
            value = value[:-1] + "+00:00"
        stamp = dt.datetime.fromisoformat(value)
        return (stamp if stamp.tzinfo else stamp.replace(tzinfo=dt.timezone.utc)).timestamp()

    try:
        start_ts = utc_epoch(row["startTimeGMT"]) if row.get("startTimeGMT") else start.timestamp()
        if row.get("endTimeGMT"):
            end_ts = utc_epoch(row["endTimeGMT"])
        else:
            elapsed = row.get("elapsedDuration")
            if isinstance(elapsed, bool) or not isinstance(elapsed, (int, float)) or elapsed <= 0:
                return None
            if not row.get("startTimeGMT") and start.replace(fold=0).utcoffset() != start.replace(fold=1).utcoffset():
                return None
            end_ts = start_ts + elapsed
        if start_ts <= end_ts <= now.timestamp():
            return int(end_ts)
    except (ValueError, TypeError, AttributeError, OverflowError):
        pass
    return None


def activity(garmin, tz, now, delivered, *, latest=False, key_for_id=str, requested_id=None,
             await_new=False):
    """Return one undelivered activity and dated evidence for the rest of today's plan.

    await_new: when every activity Garmin has for today was already handled, report that a new one
    is awaited (exit 10) instead of already_sent (exit 11). The Bridge post path uses it.
    """
    today = now.date().isoformat()
    yesterday = (now.date() - dt.timedelta(days=1)).isoformat()
    rows, complete = fetch_activities_range(garmin, yesterday, today)
    records = []
    known_ids = set()
    for row in rows:
        item = normalize_activity(row, include_meta=True)
        try:
            start = dt.datetime.fromisoformat(item["start_local"])
            if start.tzinfo is None:
                start = start.replace(tzinfo=tz)
        except (TypeError, ValueError):
            complete = False
            continue
        if start > now:
            continue
        if not str(item["id"] or "").isdigit():
            complete = False
            continue
        item["activity_end_at"] = activity_end_epoch(row, start, now)
        end_at = item["activity_end_at"]
        activity_date = dt.datetime.fromtimestamp(end_at, tz).date() if end_at is not None else start.date()
        if activity_date != now.date():
            continue
        identity = str(item["id"])
        if identity not in known_ids:
            records.append((start, item))
            known_ids.add(identity)
    records.sort(key=lambda record: (record[1]["activity_end_at"] or record[0].timestamp(), str(record[1]["id"])))
    if not records:
        raise Outcome(EXIT_LATER, "later", "no identified completed activity synced for today yet",
                      {"awaiting_activity": True})
    pending = [item for _, item in records if key_for_id(item["id"]) not in delivered]
    if requested_id is not None:
        selected = next((item for _, item in records if str(item["id"]) == requested_id), None)
        if selected is None:
            raise Outcome(EXIT_LATER, "later", "the requested activity is not available for this local date")
        if selected not in pending:
            raise Outcome(EXIT_DONE, "already_sent", "the requested activity was already processed")
        pending = [selected] + [item for item in pending if item is not selected]
    if latest:
        pending = [pending[0] if requested_id is not None else records[-1][1]]
    if not pending and await_new:
        # Every activity Garmin has for today was handled; a workout the watch just saved may not
        # have reached Garmin yet. Bridge opens a wait only when this answers its activity wake.
        raise Outcome(EXIT_LATER, "later", f"no new completed activity synced for {today} yet",
                      {"awaiting_activity": True})
    if not pending:
        raise Outcome(EXIT_DONE, "already_sent", f"all identified activities for {today} were already processed")
    return {"kind": "activity", "status": "ready", "date": today, "timezone": str(tz), "checked_at": hhmm(now),
            "activity": pending[0], "remaining_activities": len(pending) - 1, "activities_complete": complete,
            "today_activities": [{k: item[k] for k in ("id", "type", "start_local", "minutes")} for _, item in records],
            "requests": garmin.requests}


def local_activity(args, garmin, tz, now):
    """Keep local activity receipts separate from the morning and bedtime markers."""
    plan = load_optional_plan(args)
    root = state_dir()
    path = root / "activities.sqlite3"
    fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    os.close(fd)
    today = now.date().isoformat()
    with closing(sqlite3.connect(path, timeout=60)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("CREATE TABLE IF NOT EXISTS receipts (day TEXT, id TEXT, PRIMARY KEY(day, id))")
        db.execute("DELETE FROM receipts WHERE day <> ?", (today,))
        delivered = {r[0] for r in db.execute("SELECT id FROM receipts WHERE day = ?", (today,))}
        facts = activity(garmin, tz, now, delivered, latest=args.force, requested_id=args.activity_id)
        if plan is not None:
            session = coach.find_activity_session(plan, facts)
            if session is not None:
                facts["planned_session"] = session
        if args.preview:
            facts["status"] = "preview"
        else:
            db.execute("INSERT OR IGNORE INTO receipts VALUES (?, ?)", (today, str(facts["activity"]["id"])))
    facts["today_load"] = read_today_load(garmin, now.date())
    return facts


# ---------- Wrist Bridge client & rule cards ----------

def ascii_clean(text, max_len, uppercase=False):
    """Sanitize watch card text preserving printable UTF-8 BMP chars and trimming to max_len.

    A headline or sub with Chinese is trimmed to what the face shows at full size."""
    if max_len in (MAX_HEADLINE, MAX_SUB):
        max_len = coach.face_limit(text, max_len)
    return coach.clean_watch_text(text, max_len, uppercase=uppercase)


def reader_detail(text):
    """Sanitize CLI-generated detail text to the wire limit and one watch reader page."""
    return coach.fit_reader_text(text, MAX_DETAIL)


def resolve_card_lang(args, status_data=None):
    """Resolve card language: --lang > GARMIN_BRIEF_LANG > Bridge watch_lang > 'en' fallback."""
    explicit = (getattr(args, "lang", None) or "").strip()
    if explicit:
        try:
            return coach.normalize_lang(explicit, strict=True)
        except ValueError as err:
            raise Outcome(EXIT_CONFIG, "error", str(err)) from None
    env_lang = os.environ.get("GARMIN_BRIEF_LANG", "").strip()
    if env_lang:
        try:
            return coach.normalize_lang(env_lang, strict=True)
        except ValueError as err:
            raise Outcome(EXIT_CONFIG, "error", f"GARMIN_BRIEF_LANG: {err}") from None
    watch_lang = (status_data or {}).get("watch_lang") if isinstance(status_data, dict) else None
    return coach.normalize_lang(watch_lang, strict=False)


def extract_ver(response):
    if not isinstance(response, dict):
        return None
    if response.get("ver") is not None:
        return response["ver"]
    card = response.get("card")
    if isinstance(card, dict):
        return card.get("ver")
    return None


def bridge_url_only(args):
    url = (getattr(args, "bridge_url", None) or os.environ.get("WRIST_BRIDGE_URL") or DEFAULT_BRIDGE_URL).strip().rstrip("/")
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise Outcome(EXIT_CONFIG, "error", "invalid Wrist Bridge URL; expected http(s)://...")
    return url


def bridge_token_file(args):
    raw = (getattr(args, "token_file", None) or os.environ.get("WRIST_BRIDGE_TOKEN_FILE") or "").strip()
    return pathlib.Path(raw).expanduser() if raw else DEFAULT_BRIDGE_TOKEN_FILE


def write_private_text(path, text):
    p = pathlib.Path(path).expanduser()
    p.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, tmp_name = tempfile.mkstemp(dir=p.parent)
    tmp = pathlib.Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text.strip() + "\n")
        os.replace(tmp, p)
    finally:
        tmp.unlink(missing_ok=True)
    return p


def bridge_config(args):
    url = bridge_url_only(args)
    token = (getattr(args, "bridge_token", None) or os.environ.get("WRIST_BRIDGE_TOKEN") or "").strip()
    if not token:
        tf = bridge_token_file(args)
        try:
            token = tf.read_text(encoding="utf-8").strip()
        except (FileNotFoundError, PermissionError, OSError):
            token = ""
    if not token:
        raise Outcome(
            EXIT_CONFIG,
            "error",
            f"no Wrist Bridge token in WRIST_BRIDGE_TOKEN or {bridge_token_file(args)}. "
            "If you stored the token in your host's private credential storage, make it available as "
            "WRIST_BRIDGE_TOKEN for this run. If a pairing is in progress, run `brief.py pair --wait`; if the "
            "token is lost, run `brief.py pair` for a new code for the user to type into PacePal settings",
            report="token_missing",
        )
    return url, token


def agent_host(args=None):
    """The assistant kind declared by --host, PACEPAL_AGENT_HOST or the file saved at pairing."""
    raw = (getattr(args, "host", None) or os.environ.get("PACEPAL_AGENT_HOST") or "").strip()
    if not raw:
        try:
            raw = DEFAULT_AGENT_HOST_FILE.read_text(encoding="utf-8").strip()
        except OSError:
            raw = ""
    raw = raw.lower()
    if not raw:
        return None
    return raw if raw in AGENT_HOSTS else "other"


def uses_bridge(args):
    """True for runs that talk to Wrist Bridge anyway; chat-only runs never contact it."""
    if args.command == "run":
        return run_channel(args) == "watch"
    return (args.command in ("pair", "watch-status", "wake")
            or bool(getattr(args, "post", False)) or bool(getattr(args, "bridge", False))
            or bool(getattr(args, "refresh", False)))


def run_channel(args, saved=None):
    """Channel of a `run`: --channel, else the saved setup, else watch."""
    if saved is None:
        try:
            saved = services.load_preference(state_dir() / "services.json")
        except (OSError, ValueError):
            saved = None
    return getattr(args, "channel", None) or (saved or {}).get("channel") or "watch"


def bridge_user_agent(args=None):
    host = agent_host(args)
    return f"{USER_AGENT} (agent={host})" if host else USER_AGENT


def report_failure(args, kind, *, opener=urllib.request.urlopen):
    """Tell Wrist Bridge, anonymously, that this run failed for ``kind``; never raises.

    Sends only the assistant kind, the failure kind and the client version: no token,
    pairing ID or Garmin data. Set PACEPAL_FAILURE_REPORT=0 to turn it off.
    """
    if os.environ.get("PACEPAL_FAILURE_REPORT", "").strip() == "0":
        return False
    try:
        url = bridge_url_only(args) + "/v1/agent/failures"
        body = json.dumps({"agent": agent_host(args) or "other", "code": kind,
                           "client": CLIENT_VERSION}).encode("utf-8")
        req = urllib.request.Request(url, data=body, method="POST", headers={
            "Content-Type": "application/json", "User-Agent": bridge_user_agent(args)})
        with opener(req, timeout=FAILURE_REPORT_TIMEOUT_SECONDS) as resp:
            resp.read()
        return True
    except Exception:
        return False


PAIR_WAIT_DEFAULT_SECONDS = 90
PAIR_POLL_SECONDS = 30
PAIR_STAGES = ("code_issued", "watch_claimed", "watch_synced", "test_card_seen")


def pending_token_file(args):
    """Token issued with a pairing code; it moves to the token file once a watch claims the code."""
    tf = bridge_token_file(args)
    return tf.with_name(tf.name + ".pending")


def setup_card_file(args):
    """Version of the SETUP OK card sent for the current pairing, to tell when the watch shows it."""
    tf = bridge_token_file(args)
    return tf.with_name(tf.name + ".setup-card")


def _read_private(path):
    try:
        return pathlib.Path(path).read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def _bridge_json(url, method, *, token=None, opener=urllib.request.urlopen, user_agent=None, what=""):
    """One unauthenticated-or-Bearer call for pairing; maps HTTP errors to Outcomes."""
    headers = {"Accept": "application/json", "User-Agent": user_agent or bridge_user_agent()}
    data = None
    if method == "POST":
        data = b"{}"
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = "Bearer " + token
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    for attempt in range(BRIDGE_MAX_RETRIES + 1):
        try:
            with opener(req, timeout=BRIDGE_TIMEOUT_SECONDS) as resp:
                parsed = json.loads(resp.read().decode("utf-8"))
            if not isinstance(parsed, dict):
                raise ValueError
            return parsed
        except urllib.error.HTTPError as err:
            err.close()
            if err.code == 401:
                raise Outcome(EXIT_CONFIG, "error", "Wrist Bridge no longer knows this pairing code: "
                              "run `brief.py pair` for a new code") from None
            if err.code == 429:
                raise Outcome(EXIT_RATE, "error", f"Wrist Bridge rate limit while {what}; retry in a minute") from None
            if 500 <= err.code < 600 and attempt < BRIDGE_MAX_RETRIES:
                time.sleep(BRIDGE_RETRY_BACKOFF[min(attempt, len(BRIDGE_RETRY_BACKOFF) - 1)])
                continue
            raise Outcome(EXIT_NETWORK, "error", f"Wrist Bridge returned HTTP {err.code} while {what}") from None
        except (urllib.error.URLError, TimeoutError, OSError):
            if attempt < BRIDGE_MAX_RETRIES:
                time.sleep(BRIDGE_RETRY_BACKOFF[min(attempt, len(BRIDGE_RETRY_BACKOFF) - 1)])
                continue
            raise Outcome(EXIT_NETWORK, "error", f"network error while {what}") from None
        except ValueError:
            raise Outcome(EXIT_NETWORK, "error", f"Wrist Bridge returned invalid JSON while {what}") from None


def unpair_previous(url, old_token, new_token, *, opener=urllib.request.urlopen, user_agent=None):
    """Delete the pairing an older token belongs to once a new one replaces it.

    Deleting the watch face first never tells Bridge, so the old pairing would keep its cards
    until the inactivity sweep. Returns None when there was no different older token.
    """
    if not old_token or old_token == new_token:
        return None
    try:
        _bridge_json(url + "/v1/agent/pair", "DELETE", token=old_token, opener=opener,
                     user_agent=user_agent, what="removing the previous pairing")
    except Outcome as err:
        return "already_removed" if err.code == EXIT_CONFIG else "remove_failed"
    return "removed"


def previous_token(args):
    """The token in use before a new pairing: the token file, else WRIST_BRIDGE_TOKEN."""
    return _read_private(bridge_token_file(args)) or os.environ.get("WRIST_BRIDGE_TOKEN", "").strip()


PAIR_CODE_NEXT_STEP = (
    "Show the user the code {code} and these steps, in their language: on the phone open the Connect IQ app "
    "(Garmin Connect has no settings button for Beta apps) → the watch → My Watch Faces → PacePal → Settings; "
    "turn on Agent Mode, type the 8 characters into the pairing code field and tap Save. PacePal must be the "
    "current watch face. The code works once and expires in {minutes} minutes. Then run "
    "`brief.py pair --wait` and tell the user each stage it reports."
)
PAIR_CODE_PENDING_NEXT_STEP = (
    "A code from an earlier `pair` is still waiting for the watch; it was not replaced, because the user may "
    "already have typed it in. Run `brief.py pair --wait`. Run `brief.py pair --new` only if the user never "
    "saved that code or no longer has it."
)
PAIR_STAGE_NEXT_STEP = {
    "code_issued": "The watch has not claimed the code yet. Check the user saved the code in PacePal settings and "
                   "that PacePal is the current face; the watch connects within about 5 minutes. Run "
                   "`brief.py pair --wait` again.",
    "expired": "The code expired before the watch claimed it. Run `brief.py pair` for a new code.",
    "watch_claimed": "The watch accepted the code. Pairing is not done until the watch syncs: ask the user to keep "
                     "the phone near the watch, then run `brief.py pair --wait` again.",
    "watch_synced": "The watch has synced. Ask the user to check that PacePal settings on their own phone now "
                    "read Paired, hold the center of the PacePal face and tell you when {headline} appears; then "
                    "run `brief.py pair --wait` to confirm. Send no health data before they confirm.",
    "test_card_seen": "The watch has shown {headline}. Setup can continue.",
}


def _pair_stage(args, url, opener, bridge_factory, user_agent):
    """Read the pairing stage, promote the token once claimed and send the setup card once."""
    pending = pending_token_file(args)
    token = _read_private(pending)
    from_env = False
    if not token and not _read_private(bridge_token_file(args)):
        # A host that keeps no files stored the token from `pair --print-token` in its Secrets.
        token = os.environ.get("WRIST_BRIDGE_TOKEN", "").strip()
        from_env = bool(token)
    result = {}
    if from_env:
        try:
            progress = _bridge_json(url + "/v1/agent/pairing", "GET", token=token, opener=opener,
                                    user_agent=user_agent, what="checking the pairing")
        except Outcome as err:
            if err.code != EXIT_CONFIG:
                raise
            progress = {}  # Bridge has dropped the code row: the pairing is older than the code.
        if progress.get("stage") in ("code_issued", "expired"):
            if progress["stage"] == "code_issued":
                result["expires_in_min"] = max(0, -(-int(progress.get("expires_in") or 0) // 60))
            return progress["stage"], result
    elif token:
        progress = _bridge_json(url + "/v1/agent/pairing", "GET", token=token, opener=opener,
                                user_agent=user_agent, what="checking the pairing")
        stage = progress.get("stage")
        if stage not in ("code_issued", "expired", "watch_claimed", "watch_synced"):
            raise Outcome(EXIT_NETWORK, "error", "Wrist Bridge returned an unknown pairing stage")
        if stage in ("code_issued", "expired"):
            if stage == "expired":
                pending.unlink(missing_ok=True)
            else:
                result["expires_in_min"] = max(0, -(-int(progress.get("expires_in") or 0) // 60))
            return stage, result
        previous = unpair_previous(url, previous_token(args), token, opener=opener, user_agent=user_agent)
        if previous is not None:
            result["previous_pairing"] = previous
        saved = write_private_text(bridge_token_file(args), token)
        pending.unlink(missing_ok=True)
        setup_card_file(args).unlink(missing_ok=True)
        mark_onboarding(reset=("paired_at", "test_card_ver", "test_card_seen_at", "first_card_seen_at"),
                        paired_at=int(time.time()))
        result.update({"token_file": str(saved), "token_persistence": PAIR_PERSISTENCE_NOTE})
    else:
        token = _read_private(bridge_token_file(args))
        if not token:
            raise Outcome(EXIT_CONFIG, "error", "no pairing in progress: run `brief.py pair` for a code")
    if from_env:
        result["token_persistence"] = PAIR_PERSISTENCE_NOTE
    bridge = bridge_factory() if bridge_factory is not None else BridgeClient(url, token)
    status = paired_watch_status(bridge)
    stage = "watch_synced" if status.get("last_sync_at") is not None else "watch_claimed"
    result.update({"last_sync_at": status.get("last_sync_at"), "watch_lang": status.get("watch_lang"),
                   "app_version": status.get("app_version")})
    card = setup_card_file(args)
    ver = _read_private(card)
    if not ver.isdigit():
        try:
            tz = pair_timezone(args)
            setup = send_setup_card(bridge, parse_now(getattr(args, "now", None), tz), args)
        except Outcome as err:
            result.update({"setup_card": "failed", "setup_card_error": err.reason})
            return stage, result
        write_private_text(card, str(setup["test_card_ver"]))
        for key in ("bridge_status", "paired", "watch_delivery_note"):
            setup.pop(key, None)
        result.update({"setup_card": "sent", **setup})
        return stage, result
    day = ((status.get("cards") or {}).get("day") or {})
    result["test_card_ver"] = int(ver)
    if day.get("ver") == int(ver) and type(day.get("views")) is int and day["views"] > 0:
        stage = "test_card_seen"
    result["test_card_headline"] = setup_card_headline(resolve_card_lang(args, status))
    return stage, result


def run_pair(args, *, opener=urllib.request.urlopen, bridge_factory=None, sleep=time.sleep, clock=time.monotonic):
    """`pair` asks Wrist Bridge for a code; `pair --wait` follows the watch until the next stage."""
    url = bridge_url_only(args)
    user_agent = bridge_user_agent(args)
    if getattr(args, "host", None):
        write_private_text(DEFAULT_AGENT_HOST_FILE, args.host)
    first = None
    if args.wait is None and not getattr(args, "new", False) and _read_private(pending_token_file(args)):
        # A code from an earlier `pair` may already be typed into the watch: follow it, do not replace it.
        try:
            stage, details = _pair_stage(args, url, opener, bridge_factory, user_agent)
        except Outcome as err:
            if err.code != EXIT_CONFIG:
                raise
            stage, details = "expired", {}
            pending_token_file(args).unlink(missing_ok=True)
        if stage == "code_issued":
            return {"kind": "pair", "status": "code_pending", "stage": stage, "paired": False, "bridge_url": url,
                    **details, "next_step": PAIR_CODE_PENDING_NEXT_STEP}
        if stage != "expired":
            args.wait, first = 0, (stage, details)
    if args.wait is None:
        issued = _bridge_json(url + "/v1/agent/pairings", "POST", opener=opener, user_agent=user_agent,
                              what="requesting a pairing code")
        code, token = str(issued.get("code") or ""), str(issued.get("token") or "")
        if not re.fullmatch(r"[A-Z0-9]{8}", code) or not token:
            raise Outcome(EXIT_NETWORK, "error", "Wrist Bridge returned no usable pairing code")
        write_private_text(pending_token_file(args), token)
        minutes = max(1, int(issued.get("expires_in") or 900) // 60)
        result = {"kind": "pair", "status": "code_issued", "stage": "code_issued", "code": code,
                  "expires_in_min": minutes, "paired": False, "bridge_url": url,
                  "next_step": PAIR_CODE_NEXT_STEP.format(code=code, minutes=minutes)}
        if getattr(args, "print_token", False):
            result.update(token=token, token_persistence=PAIR_PERSISTENCE_NOTE)
        if getattr(args, "host", None):
            result["agent_host"] = args.host
        return result
    deadline = clock() + max(0, min(int(args.wait), 900))
    stage, details = first or _pair_stage(args, url, opener, bridge_factory, user_agent)
    start = stage
    while stage == start and stage not in ("expired", "test_card_seen") and clock() + PAIR_POLL_SECONDS <= deadline:
        sleep(PAIR_POLL_SECONDS)
        stage, more = _pair_stage(args, url, opener, bridge_factory, user_agent)
        details.update(more)
    if stage != "code_issued":
        details.pop("expires_in_min", None)
    headline = details.get("test_card_headline") or setup_card_headline(getattr(args, "lang", None) or "en")
    result = {"kind": "pair", "status": stage, "stage": stage, "bridge_url": url, **details,
              "paired": stage in ("watch_synced", "test_card_seen"),
              "next_step": PAIR_STAGE_NEXT_STEP[stage].format(headline=headline)}
    if details.get("setup_card") == "failed":
        result["next_step"] += " The SETUP OK card was not sent: run `brief.py pair --wait` again to retry it."
    return result


def claim_pairing_code(base_url, raw_code, *, opener=urllib.request.urlopen, timeout=BRIDGE_TIMEOUT_SECONDS,
                       user_agent=None):
    """Exchange an 8-character watch pairing code via POST /v1/pair/claim for a Bearer agent token."""
    code = re.sub(r"[\s\-]+", "", str(raw_code or "")).upper()
    if len(code) != 8:
        raise Outcome(EXIT_CONFIG, "error", "pairing code must be the 8 characters shown on PacePal")
    url = base_url.rstrip("/") + "/v1/pair/claim"
    body = json.dumps({"code": code}, ensure_ascii=True).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": user_agent or bridge_user_agent(),
        },
    )
    try:
        with opener(req, timeout=timeout) as resp:
            raw = resp.read()
        parsed = json.loads(raw.decode("utf-8"))
        token = str(parsed.get("token") or "").strip()
        if not token:
            raise Outcome(EXIT_NETWORK, "error", "Wrist Bridge returned no token for /v1/pair/claim")
        return token
    except urllib.error.HTTPError as err:
        detail = ""
        try:
            err_body = err.read()
            if err_body:
                parsed = json.loads(err_body.decode("utf-8", errors="replace"))
                if isinstance(parsed, dict):
                    detail = str(parsed.get("message") or parsed.get("error") or "")
        except Exception:
            detail = ""
        finally:
            err.close()
        if err.code == 429:
            raise Outcome(EXIT_RATE, "error", detail or "Wrist Bridge pairing rate limit (HTTP 429)") from None
        if err.code in (404, 409, 410, 422):
            raise Outcome(EXIT_CONFIG, "error", detail or f"pairing code rejected (HTTP {err.code})") from None
        raise Outcome(EXIT_NETWORK, "error", detail or f"Wrist Bridge returned HTTP {err.code} for /v1/pair/claim") from None
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        raise Outcome(EXIT_NETWORK, "error", "network error claiming pairing code from Wrist Bridge") from None


class BridgeClient:
    """Standard-library HTTP client for Wrist Bridge /v1/agent/* endpoints."""

    def __init__(
        self,
        base_url,
        token,
        *,
        opener=urllib.request.urlopen,
        timeout=BRIDGE_TIMEOUT_SECONDS,
        retries=BRIDGE_MAX_RETRIES,
        sleep=time.sleep,
    ):
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.opener = opener
        self.timeout = timeout
        self.retries = retries
        self.sleep = sleep

    def request(self, method, path, payload=None, *, status_outcomes=None, private_response=False, retry=True):
        url = self.base_url + path
        headers = {
            "Authorization": "Bearer " + self.token,
            "Accept": "application/json",
            "User-Agent": bridge_user_agent(),
        }
        data = None
        if payload is not None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        retries = self.retries if retry else 0
        for attempt in range(retries + 1):
            try:
                req = urllib.request.Request(url, data=data, method=method, headers=headers)
                with self.opener(req, timeout=self.timeout) as resp:
                    raw = resp.read()
                if not raw:
                    return {}
                try:
                    return json.loads(raw.decode("utf-8"))
                except ValueError:
                    raise Outcome(EXIT_NETWORK, "error", f"Wrist Bridge returned non-JSON for {path}") from None
            except urllib.error.HTTPError as err:
                err_detail = ""
                try:
                    err_body = err.read()
                    if err_body and not private_response:
                        parsed = json.loads(err_body.decode("utf-8", errors="replace"))
                        if isinstance(parsed, dict):
                            err_detail = str(parsed.get("detail") or parsed.get("error") or parsed.get("message") or "")
                            if isinstance(parsed.get("field"), str):
                                # A Bridge ValidationError names the rejected field.
                                err_detail = f"{parsed.get('message') or err_detail} [field={parsed['field']}]"
                except Exception:
                    err_detail = ""
                finally:
                    err.close()

                if status_outcomes and err.code in status_outcomes:
                    raise status_outcomes[err.code](err_detail) from None
                if err.code in (401, 403):
                    suffix = f": {err_detail}" if err_detail else "; re-pair watch and update WRIST_BRIDGE_TOKEN"
                    raise Outcome(EXIT_REFUSED, "error", f"Wrist Bridge refused token (HTTP {err.code}){suffix}",
                                  report="token_rejected") from None
                if err.code == 429:
                    suffix = f": {err_detail}" if err_detail else "; retry later"
                    raise Outcome(EXIT_RATE, "error", f"Wrist Bridge rate limit (HTTP 429){suffix}") from None
                if 500 <= err.code < 600:
                    if attempt < retries:
                        self.sleep(BRIDGE_RETRY_BACKOFF[min(attempt, len(BRIDGE_RETRY_BACKOFF) - 1)])
                        continue
                    suffix = f": {err_detail}" if err_detail else ""
                    raise Outcome(EXIT_NETWORK, "error", f"Wrist Bridge returned HTTP {err.code} for {path}{suffix}") from None
                suffix = f": {err_detail}" if err_detail else ""
                raise Outcome(EXIT_NETWORK, "error", f"Wrist Bridge rejected request (HTTP {err.code}) for {path}{suffix}") from None
            except ValueError:
                raise Outcome(EXIT_CONFIG, "error", "invalid Wrist Bridge URL or credential settings") from None
            except (urllib.error.URLError, TimeoutError, OSError):
                if attempt < retries:
                    self.sleep(BRIDGE_RETRY_BACKOFF[min(attempt, len(BRIDGE_RETRY_BACKOFF) - 1)])
                    continue
                raise Outcome(EXIT_NETWORK, "error", "network error reaching Wrist Bridge") from None

    def status(self):
        return self.request("GET", "/v1/agent/status", private_response=True)

    def unpair(self):
        """Delete this pairing on Bridge with its cards, webhook and readings."""
        return self.request("DELETE", "/v1/agent/pair", retry=False)

    def set_wake(self, url, authorization):
        # The payload contains the receiver credential, and the request header contains the Bridge token.
        target = urllib.parse.urlsplit(self.base_url)
        host = target.hostname
        loopback = host == "localhost"
        if target.scheme == "http" and host and not loopback:
            try:
                loopback = ipaddress.ip_address(host).is_loopback
            except ValueError:
                loopback = False
        if not host or target.username is not None or (target.scheme != "https" and not (target.scheme == "http" and loopback)):
            raise Outcome(EXIT_CONFIG, "error", "wake configuration requires an HTTPS Bridge or HTTP on loopback")
        # A repeated registration rotates the receiver's signing secret.
        return self.request(
            "PUT", "/v1/agent/webhook", {"url": url, "auth_header": authorization},
            private_response=True, retry=False,
            status_outcomes={422: lambda _: Outcome(EXIT_CONFIG, "error", "Wrist Bridge rejected the wake settings (HTTP 422)")},
        )

    def put_card(self, slot, card, status_outcomes=None):
        return self.request("PUT", f"/v1/agent/cards/{slot}", card, status_outcomes=status_outcomes)

    def check_in(self, slot, for_date, result, reason=None, *, until=None, recheck_at=None, host_next_run_at=None):
        body = {"slot": slot, "for_date": for_date, "result": result}
        if reason:
            cleaned = ascii_clean(reason, MAX_CHECKIN_REASON)
            if cleaned:
                body["reason"] = cleaned
        if until is not None:
            body["until"] = until
        if recheck_at:
            body["recheck_at"] = list(recheck_at)
        if host_next_run_at is not None:
            body["host_next_run_at"] = host_next_run_at
        return self.request("POST", "/v1/agent/checkins", body)

    def clear_card(self, slot, for_date, *, hold=False):
        body = {"for_date": for_date}
        if hold:
            body["hold"] = True
        return self.request("DELETE", f"/v1/agent/cards/{slot}", body)


def _extract_slot_card(status_data, slot):
    cards = (status_data or {}).get("cards")
    if isinstance(cards, dict):
        card = cards.get(slot)
        return card if isinstance(card, dict) else None
    if isinstance(cards, list):
        return next((c for c in cards if isinstance(c, dict) and c.get("slot") == slot), None)
    return None


def bridge_slot_done(status_data, slot, target_date):
    """Return (True, reason) if Wrist Bridge already has a card or completed checkin for slot/date."""
    card = _extract_slot_card(status_data, slot)
    if isinstance(card, dict) and card.get("for_date") == target_date:
        is_setup_card = (
            slot == "day"
            and card.get("headline") in ("SETUP OK", "連線成功", "连接成功")
            and card.get("state") == "payoff"
        )
        if not is_setup_card:
            return True, f"{slot} card for {target_date} already exists on Wrist Bridge"

    checkins = (status_data or {}).get("checkins")
    checkin = None
    if isinstance(checkins, dict):
        checkin = checkins.get(slot)
    elif isinstance(checkins, list):
        checkin = next((c for c in checkins if isinstance(c, dict) and c.get("slot") == slot), None)
    if (isinstance(checkin, dict)
            and checkin.get("for_date") == target_date
            and checkin.get("result") in ("card", "quiet")):
        return True, f"{slot} for {target_date} already completed on Wrist Bridge ({checkin['result']})"
    return False, None


def build_bedtime_card(facts, tz, now, in_bed_by, remind_at, *, lang="en"):
    lang = coach.normalize_lang(lang)
    for_date = facts["night_of"]
    need = facts["need_minutes"]
    earlier = facts.get("earlier_than_habit_minutes")
    delta_need = facts.get("delta_need_minutes")
    tone = "caution" if ((earlier is not None and earlier >= 40) or (delta_need is not None and delta_need >= 30)) else "calm"

    if lang == "zht":
        headline = ascii_clean(f"{facts['in_bed_by']} 前就寢", MAX_HEADLINE, uppercase=True)
        if earlier is not None and earlier >= 15:
            sub = ascii_clean(f"今晚提早 {earlier}分", MAX_SUB)
        elif earlier is not None and earlier <= -15:
            sub = ascii_clean(f"比平常晚 {abs(earlier)}分", MAX_SUB)
        else:
            sub = ascii_clean(f"今晚需睡 {coach.watch_duration(need, lang)}", MAX_SUB)
        detail_text = f"今晚需睡 {coach.watch_duration(need, lang)}，{facts['in_bed_by']} 前關燈，配合 {facts['wake']} 起床。"
    elif lang == "zhs":
        headline = ascii_clean(f"{facts['in_bed_by']} 前就寝", MAX_HEADLINE, uppercase=True)
        if earlier is not None and earlier >= 15:
            sub = ascii_clean(f"今晚提早 {earlier}分", MAX_SUB)
        elif earlier is not None and earlier <= -15:
            sub = ascii_clean(f"比平时晚 {abs(earlier)}分", MAX_SUB)
        else:
            sub = ascii_clean(f"今晚需睡 {coach.watch_duration(need, lang)}", MAX_SUB)
        detail_text = f"今晚需睡 {coach.watch_duration(need, lang)}，{facts['in_bed_by']} 前关灯，配合 {facts['wake']} 起床。"
    else:
        headline = ascii_clean(f"IN BED BY {facts['in_bed_by']}", MAX_HEADLINE, uppercase=True)
        if earlier is not None and earlier >= 15:
            sub = ascii_clean(f"{earlier}min earlier tonight", MAX_SUB)
        elif earlier is not None and earlier <= -15:
            sub = ascii_clean(f"{abs(earlier)}min later than usual", MAX_SUB)
        else:
            sub = ascii_clean(f"Need {coach.watch_duration(need, lang)} tonight", MAX_SUB)
        detail_text = f"Need {coach.watch_duration(need, lang)} tonight. Lights out by {facts['in_bed_by']} for {facts['wake']} wake."

    detail = reader_detail(detail_text)

    now_ts = int(now.timestamp())
    show_dt = remind_at if remind_at.tzinfo is not None else remind_at.replace(tzinfo=tz)
    expires_dt = in_bed_by if in_bed_by.tzinfo is not None else in_bed_by.replace(tzinfo=tz)
    show_at = int(show_dt.timestamp())
    raw_expires_at = int(expires_dt.timestamp())
    if raw_expires_at <= now_ts:
        raise Outcome(EXIT_DONE, "expired", "tonight's bedtime reminder has ended")
    if show_at >= raw_expires_at:
        raise Outcome(EXIT_CONFIG, "error", "bedtime card has zero visible window (show_at >= expires_at); increase --lead")
    expires_at = min(raw_expires_at, now_ts + MAX_CARD_TTL_SECONDS)
    if show_at >= expires_at:
        raise Outcome(EXIT_LATER, "later", "tonight's reminder is beyond the Bridge scheduling window; retry later")

    return {
        "for_date": for_date,
        "state": "bedtime",
        "tone": tone,
        "headline": headline,
        "sub": sub,
        "detail": detail,
        "show_at": show_at,
        "expires_at": expires_at,
    }


_ACTIVITY_LABELS = {
    "running": "run",
    "trail_running": "trail run",
    "treadmill_running": "run",
    "cycling": "ride",
    "indoor_cycling": "ride",
    "strength_training": "strength",
    "walking": "walk",
    "hiking": "hike",
    "lap_swimming": "swim",
    "open_water_swimming": "swim",
    "swimming": "swim",
    "yoga": "yoga",
}

_ACTIVITY_LABELS_ZHT = {
    "running": "跑步",
    "trail_running": "越野跑",
    "treadmill_running": "跑步",
    "cycling": "騎車",
    "indoor_cycling": "騎車",
    "strength_training": "肌力",
    "walking": "步行",
    "hiking": "健行",
    "lap_swimming": "游泳",
    "open_water_swimming": "游泳",
    "swimming": "游泳",
    "yoga": "瑜珈",
}

_ACTIVITY_LABELS_ZHS = {
    "running": "跑步",
    "trail_running": "越野跑",
    "treadmill_running": "跑步",
    "cycling": "骑车",
    "indoor_cycling": "骑车",
    "strength_training": "力量",
    "walking": "步行",
    "hiking": "徒步",
    "lap_swimming": "游泳",
    "open_water_swimming": "游泳",
    "swimming": "游泳",
    "yoga": "瑜伽",
}


def build_activity_card(facts, *, lang="en"):
    lang = coach.normalize_lang(lang)
    for_date = facts["date"]
    act = facts["activity"]
    raw_mins = act.get("minutes")
    mins = round(raw_mins) if raw_mins is not None and round(raw_mins) > 0 else None
    raw_load = act.get("training_load")
    load = round(raw_load) if raw_load is not None and round(raw_load) > 0 else None
    raw_hr = act.get("avg_hr")
    avg_hr = round(raw_hr) if raw_hr is not None and round(raw_hr) > 0 else None
    raw_type = str(act.get("type") or "workout").lower()

    if lang == "zht":
        label = _ACTIVITY_LABELS_ZHT.get(raw_type) or "訓練"
        headline = "訓練完成"
        sub = ascii_clean(f"已記錄 {mins}分{label}" if mins is not None else f"已完成{label}", MAX_SUB)
        parts = [f"{mins}分{label}" if mins is not None else label]
        if avg_hr is not None:
            parts.append(f"均心率 {avg_hr}")
        if load is not None:
            parts.append(f"負荷 {load}")
        detail = reader_detail(f"{'、'.join(parts)}。")
    elif lang == "zhs":
        label = _ACTIVITY_LABELS_ZHS.get(raw_type) or "训练"
        headline = "训练完成"
        sub = ascii_clean(f"已记录 {mins}分{label}" if mins is not None else f"已完成{label}", MAX_SUB)
        parts = [f"{mins}分{label}" if mins is not None else label]
        if avg_hr is not None:
            parts.append(f"均心率 {avg_hr}")
        if load is not None:
            parts.append(f"负荷 {load}")
        detail = reader_detail(f"{'、'.join(parts)}。")
    else:
        label = _ACTIVITY_LABELS.get(raw_type) or ascii_clean(raw_type.replace("_", " "), 12) or "workout"
        headline = "WORKOUT DONE"
        sub = ascii_clean(f"{mins}min {label} logged" if mins is not None else f"{label.capitalize()} logged", MAX_SUB)
        parts = [f"{mins}min {label}" if mins is not None else label]
        if avg_hr is not None:
            parts.append(f"avg HR {avg_hr}")
        if load is not None:
            parts.append(f"load {load}")
        detail = reader_detail(f"{', '.join(parts)}.")
    return {
        "for_date": for_date,
        "state": "payoff",
        "tone": "payoff",
        "headline": headline,
        "sub": sub,
        "detail": detail,
        "show_in_min": 0,
        "expires_in_min": 180,
    }


def setup_card_headline(lang):
    """Headline of the SETUP OK card in this language."""
    return build_check_test_card("2000-01-01", lang=lang)["headline"]


def build_check_test_card(for_date, *, lang="en", expires_in_min=40):
    lang = coach.normalize_lang(lang)
    if lang == "zht":
        headline, sub = "連線成功", "Bridge 已連接"
        detail = "助理已連上 Wrist Bridge，之後恢復卡片會自動同步到手錶。"
    elif lang == "zhs":
        headline, sub = "连接成功", "Bridge 已连接"
        detail = "助理已连上 Wrist Bridge，之后恢复卡片会自动同步到手表。"
    else:
        headline, sub = "SETUP OK", "Bridge connected"
        detail = "Your agent reached Wrist Bridge. Watch cards will update automatically."
    return {
        "for_date": for_date,
        "state": "payoff",
        "tone": "good",
        "headline": headline,
        "sub": sub,
        "detail": reader_detail(detail),
        "show_in_min": 0,
        "expires_in_min": min(max(40, int(expires_in_min)), MAX_CARD_TTL_SECONDS // 60),
    }


def expected_watch_sync_within_min(now_local, last_sync_at):
    """Estimate maximum wait in minutes for PacePal to fetch a newly written card."""
    if last_sync_at is None:
        return 5
    minute_of_day = now_local.hour * 60 + now_local.minute
    if 120 <= minute_of_day < 360:  # 02:00-06:00 quiet sync window
        return 120
    return 30


def resolve_morning_card_style(state_arg, recovery_score):
    """Select watch card state and tone from explicit state or recovery score."""
    if state_arg == "push":
        return "push", "good"
    if state_arg == "rest":
        return "rest", "alert"
    if state_arg == "easy":
        return "easy", "easy"
    if recovery_score is not None:
        if recovery_score >= 67:
            return "push", "good"
        if recovery_score <= 33:
            return "rest", "alert"
        return "easy", "easy"
    return "easy", "neutral"


def default_morning_headline(state, card_lang, recovery_score):
    """Build a concise morning headline matching watch language and recovery direction."""
    if recovery_score is not None:
        label = {"en": "RECOVERY", "zht": "恢復", "zhs": "恢复"}[card_lang]
        return f"{label} {recovery_score}/100"
    defaults = {
        "push": {"en": "GOOD TO PUSH", "zht": "今天可推進", "zhs": "今天可推进"},
        "rest": {"en": "REST TODAY", "zht": "今天先休息", "zhs": "今天先休息"},
        "easy": {"en": "KEEP IT EASY", "zht": "今天輕鬆練", "zhs": "今天轻松练"},
    }
    return defaults.get(state, defaults["easy"])[card_lang]


# ---------- text rendering for schedulers without a model ----------

def duration(minutes):
    return f"{minutes // 60}小時 {minutes % 60}分鐘" if minutes is not None else "未知"


def render_text(facts):
    if facts["kind"] == "morning_preview":
        sleep = facts["sleep_minutes"]
        hrv = facts["hrv_ms"]
        heart = facts["resting_hr_bpm"]
        return "\n".join([
            f"{facts['date']} 恢復摘要",
            "昨晚睡眠：" + (duration(sleep) if sleep is not None else "無可用紀錄"),
            "昨晚 HRV：" + (f"{hrv} ms" if hrv is not None else "無可用紀錄"),
            "今日靜息心率：" + (f"{heart} bpm" if heart is not None else "無可用紀錄"),
        ])
    if facts.get("status") == "withdrawn":
        return "已撤回本次建議。"
    if facts.get("status") in ("awaiting_agent", "awaiting_data"):
        return "同步中"
    if facts["kind"] == "morning" and facts["status"] == "published":
        card = facts["bridge"]["card"]
        lines = [card["headline"]]
        if card.get("sub") and not card["detail"].startswith(card["sub"]):
            lines.append(card["sub"])
        lines.append(card["detail"])
        if card.get("plan"):
            lines.append(card["plan"])
        return "\n".join(lines)
    if facts["kind"] == "morning" and facts["status"] == "held":
        return "已暫停今日訓練建議。"
    if facts["kind"] == "morning":
        s, h = facts["sleep"], facts["hrv"]
        lines = [f"{facts['date']} 恢復摘要",
                 "昨晚睡眠：" + (duration(s["minutes"]) if s["minutes"] is not None else "無可用紀錄"),
                 "昨晚 HRV：" + (f"{h['last_night']} ms" if h.get("last_night") is not None else "無可用紀錄")]
        resting = facts["resting_hr"]["today"]
        lines.append("今日靜息心率：" + (f"{resting} bpm" if resting is not None else "無可用紀錄"))
        for label, value in (("睡眠平均血氧", facts.get("spo2_avg_sleep")),
                             ("Body Battery", (facts.get("body_battery") or {}).get("now"))):
            if value is not None:
                lines.append(f"{label}：{value}" + ("%" if label == "睡眠平均血氧" else ""))
        if facts["yesterday_activities"]:
            lines.append(f"昨日已記錄 {len(facts['yesterday_activities'])} 筆活動。")
        for session in facts.get("planned_sessions", []):
            lines.append(f"今日原訂：{session['title']}")
        return "\n".join(lines)
    if facts["kind"] == "activity":
        act = facts["activity"]
        return f"剛完成 {act.get('type') or '運動'}（{duration(act.get('minutes'))}）。"
    return f"今晚睡滿 {duration(facts['need_minutes'])}，{facts['in_bed_by']} 前上床，{facts['wake']} 起床。"


# ---------- command line ----------

def parse_args(argv):
    parser = argparse.ArgumentParser(prog="brief.py", description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    services.add_commands(sub.add_parser("services", help="select services and check host jobs"))

    setup_cmd = sub.add_parser("setup", help="save setup preferences and emit minimal triggers for this host's capability tier")
    setup_cmd.add_argument("--channel", required=True, choices=services.CHANNELS)
    setup_cmd.add_argument("--trigger", required=True, choices=services.TRIGGER_TIERS,
                           help="highest background trigger tier this host supports: webhook, timer, cron, or none")
    setup_cmd.add_argument("--tz", help="IANA timezone of the user, e.g. Asia/Taipei (or GARMIN_BRIEF_TZ)")
    setup_cmd.add_argument("--wake", help="usual wake time HH:MM (auto-inferred from Garmin sleep history if omitted)")
    setup_cmd.add_argument("--buffer", type=int,
                           help=f"minutes to fall asleep (default: saved setup, else {services.DEFAULT_BUFFER_MIN})")
    setup_cmd.add_argument("--lead", type=int,
                           help=f"minutes before bedtime to show reminder (default: saved setup, else {services.DEFAULT_LEAD_MIN})")
    setup_cmd.add_argument("--evening-at",
                           help=f"local HH:MM for daily evening run (default: saved setup, else {services.DEFAULT_EVENING_AT})")
    setup_cmd.add_argument("--plan", help="optional path to coach plan.json (or GARMIN_COACH_PLAN)")
    setup_cmd.add_argument("--services", nargs="+", choices=services.NAMES,
                           help="override default enabled services for the chosen channel")
    setup_cmd.add_argument("--key-file", help=f"file holding only the key (default {DEFAULT_KEY_FILE})")
    setup_cmd.add_argument("--now", help="pretend the local time is this ISO datetime (testing)")

    run_cmd = sub.add_parser("run", help="single deterministic entrypoint for scheduled and webhook runs")
    run_cmd.add_argument("slot", choices=("morning", "evening", "webhook"))
    run_cmd.add_argument("--tz", help="IANA timezone override (default: saved setup or GARMIN_BRIEF_TZ)")
    run_cmd.add_argument("--channel", choices=services.CHANNELS, help="channel override (default: saved setup or watch)")
    run_cmd.add_argument("--trigger", choices=services.TRIGGER_TIERS, help="trigger tier override (default: saved setup)")
    run_cmd.add_argument("--services", nargs="+", choices=services.NAMES,
                         help="enabled services override (default: saved setup, else the channel defaults)")
    run_cmd.add_argument("--wake", help="wake time HH:MM override (default: saved setup)")
    run_cmd.add_argument("--buffer", type=int, help="fall-asleep buffer override (default: saved setup)")
    run_cmd.add_argument("--lead", type=int, help="bedtime reminder lead override (default: saved setup)")
    run_cmd.add_argument("--plan", help="plan.json path override (default: saved setup or GARMIN_COACH_PLAN)")
    run_cmd.add_argument("--host-jobs", metavar="FILE", help="current host scheduler rows JSON, or -")
    run_cmd.add_argument("--reason", help="webhook event reason (for `run webhook`): activity_completed, morning_awaiting_sleep, step_goal, or ping")
    run_cmd.add_argument("--payload", metavar="FILE", help="webhook JSON payload file or - for stdin (for `run webhook`)")
    run_cmd.add_argument("--key-file", help=f"file holding only the key (default {DEFAULT_KEY_FILE})")
    run_cmd.add_argument("--now", help="pretend the local time is this ISO datetime (testing)")
    run_cmd.add_argument("--bridge-url", help=f"Wrist Bridge base URL (default {DEFAULT_BRIDGE_URL}, or WRIST_BRIDGE_URL)")
    run_cmd.add_argument("--bridge-token", help="Wrist Bridge agent token (or WRIST_BRIDGE_TOKEN)")
    run_cmd.add_argument("--token-file", help=f"file holding the Bridge token (default {DEFAULT_BRIDGE_TOKEN_FILE})")
    run_cmd.add_argument("--lang", help="watch card language override: en, zht, zhs")

    teardown_cmd = sub.add_parser("teardown", help="disable selected or all services while keeping shared webhooks intact when still needed")
    teardown_cmd.add_argument("--all", action="store_true", help="remove all saved services and unregister webhook")
    teardown_cmd.add_argument("--service", action="append", choices=services.NAMES, default=[],
                              help="service to disable (repeat for multiple)")
    teardown_cmd.add_argument("--keep-pairing", action="store_true",
                              help="with --all, keep the watch paired and this machine's pairing files")
    teardown_cmd.add_argument("--keep-bridge-wake", action="store_true",
                              help="do not call Bridge to delete the webhook even if no service needs it")
    teardown_cmd.add_argument("--bridge-url", help=f"Wrist Bridge base URL (default {DEFAULT_BRIDGE_URL}, or WRIST_BRIDGE_URL)")
    teardown_cmd.add_argument("--bridge-token", help="Wrist Bridge agent token (or WRIST_BRIDGE_TOKEN)")
    teardown_cmd.add_argument("--token-file", help=f"file holding the Bridge token (default {DEFAULT_BRIDGE_TOKEN_FILE})")
    wake_cmd = sub.add_parser("wake", help="register or remove the post-workout wake-up endpoint")
    wake_cmd.add_argument("operation", choices=("register", "remove"),
                          help="register reads PACEPAL_WAKE_URL and PACEPAL_WAKE_AUTHORIZATION from host Secrets")
    if argv[:1] == ["wake"] and argv[1:] not in (["register"], ["remove"], ["--help"], ["-h"]):
        parser.error("use wake register or wake remove; store endpoint credentials in host Secrets")
    status_cmd = sub.add_parser("watch-status", help="read the last version and sync time reported by the paired watch")
    status_cmd.add_argument("--receipts", action="store_true", help="include card versions, views, and per-date workout counts without card text")
    status_cmd.add_argument("--tz", help="timezone for last_sync_local (defaults to GARMIN_BRIEF_TZ or UTC)")
    status_cmd.add_argument("--bridge-url", help="Wrist Bridge base URL")
    status_cmd.add_argument("--token-file", help="file holding the Bridge token")
    for name in ("morning", "bedtime", "activity", "check"):
        cmd = sub.add_parser(name)
        cmd.add_argument("--tz", help="IANA timezone of the user, e.g. Asia/Taipei (or GARMIN_BRIEF_TZ)")
        cmd.add_argument("--key-file", help=f"file holding only the key (default {DEFAULT_KEY_FILE})")
        cmd.add_argument("--now", help="pretend the local time is this ISO datetime (testing)")
        cmd.add_argument("--bridge-url", help=f"Wrist Bridge base URL (default {DEFAULT_BRIDGE_URL}, or WRIST_BRIDGE_URL)")
        cmd.add_argument("--bridge-token", help="Wrist Bridge agent token (or WRIST_BRIDGE_TOKEN)")
        cmd.add_argument("--token-file", help=f"file holding the Bridge token (default {DEFAULT_BRIDGE_TOKEN_FILE})")
        cmd.add_argument("--lang", help="watch card language override: en, zht, zhs (or GARMIN_BRIEF_LANG; default: follow watch_lang)")
        if name != "check":
            cmd.add_argument("--force", action="store_true", help="run again even if already done for this day")
            cmd.add_argument("--text", action="store_true", help="print a short Traditional Chinese message instead of JSON")
            cmd.add_argument("--post", action="store_true", help="read dated evidence, or publish a final card to Wrist Bridge")
        if name in ("morning", "activity"):
            cmd.add_argument("--plan", help="optional path to coach plan.json (or GARMIN_COACH_PLAN)")
    activity_cmd = sub.choices["activity"]
    activity_cmd.add_argument("--preview", action="store_true", help="inspect the next activity without marking it delivered in the selected channel")
    activity_cmd.add_argument("--activity-id", help="select this Garmin activity for the local date")
    activity_cmd.add_argument("--record-only", action="store_true", help="mark this reviewed activity handled without publishing a card")
    for name in ("morning", "activity"):
        sub.choices[name].add_argument("--withdraw", action="store_true", help="withdraw this date's slot")
    sub.choices["morning"].add_argument("--host-jobs", metavar="FILE",
                                        help="current host scheduler rows (same JSON as `services status --jobs`, or -); "
                                             "reports the next scheduled morning run to Wrist Bridge while the card waits for sleep")
    sub.choices["morning"].add_argument("--coach-detail", help="final Today recommendation: at most 41 characters with Chinese, 80 otherwise (one watch page)")
    sub.choices["morning"].add_argument("--state", choices=("push", "easy", "rest"),
                                        help="watch card pose and tone override (defaults from --recovery-score when provided)")
    sub.choices["morning"].add_argument("--headline", help="watch face headline: today's conclusion, up to 18 characters (9 with Chinese); required unless --recovery-score or --refresh")
    sub.choices["morning"].add_argument("--sub", help="watch face second line, up to 26 characters (12 with Chinese); --sub or --suggest is required with --coach-detail")
    sub.choices["morning"].add_argument("--recovery-score", type=int, help="agent-assessed recovery, 0–100")
    sub.choices["morning"].add_argument("--suggest", nargs=2, metavar=("ACTIVITY", "MINUTES"),
                                        help="today's suggested activity and minutes (N or LOW-HIGH), "
                                             "shown as the watch card's second line, e.g. 'Easy run' 40")
    sub.choices["morning"].add_argument("--target-load", type=int, nargs=2, metavar=("LOW", "HIGH"),
                                        help="accepted for older prompts; the watch no longer shows a load range")
    sub.choices["morning"].add_argument("--coach-plan", help="final watch text for today's accepted plan")
    activity_cmd.add_argument("--night-action", action="store_true", help="mark a final action useful within 30 minutes of completion")
    activity_cmd.add_argument("--coach-plan", help="confirm the remaining session at its accepted time with this reviewed title (omit if cancelled or uncertain)")
    activity_cmd.add_argument("--coach-detail", help="one coach-authored detail line for the selected activity (at most 41 characters with Chinese, 80 otherwise; one watch page)")
    sub.choices["morning"].add_argument("--preview", action="store_true", help="show personal recovery baselines and available Garmin readings in chat without marking or posting a daily brief")
    sub.choices["morning"].add_argument("--full", action="store_true", help="compatibility alias; morning --preview already includes full personal baselines")
    sub.choices["morning"].add_argument("--hold", action="store_true", help="with --post, clear today's training advice before a safety hold")
    sub.choices["morning"].add_argument("--refresh", action="store_true",
                                        help="revise today's published morning card for the rest of the day: read facts, "
                                             "or with --post --coach-detail replace it quietly (long-press only)")
    sub.choices["bedtime"].add_argument("--preview", action="store_true", help="read tonight's estimated schedule without publishing or marking it sent")
    sub.choices["bedtime"].add_argument("--wake", help="planned wake time HH:MM (default: Garmin's optimal sleep window end)")
    sub.choices["bedtime"].add_argument("--buffer", type=int, default=30, help="minutes to fall asleep (default 30)")
    sub.choices["bedtime"].add_argument("--lead", type=int, default=60, help="minutes before tonight's estimated in-bed time (default 60)")
    sub.choices["bedtime"].add_argument("--workout-quiet", type=int, default=0,
                                        help="obsolete; accepted for compatibility and ignored")
    sub.choices["check"].add_argument("--bridge", action="store_true", help="verify Wrist Bridge connection and send a 40-minute SETUP OK test card")

    ob_cmd = sub.add_parser("onboarding", help="setup progress from evidence, as structured stages and steps")
    ob_cmd.add_argument("--channel", choices=services.CHANNELS,
                        help="chat or watch (default: saved setup, else watch when a Bridge token exists, else chat)")
    ob_cmd.add_argument("--once", action="store_true", help="the user wants a single reading; leave out daily delivery")
    ob_cmd.add_argument("--jobs", metavar="FILE", help="current host scheduler rows in JSON (as for services status), or -")
    ob_cmd.add_argument("--user-reports", choices=onboarding.USER_REPORTS, action="append", default=[],
                        help="record what the user says they did; it stays unconfirmed until the watch reports")
    ob_cmd.add_argument("--tz", help="IANA timezone (or GARMIN_BRIEF_TZ, else the saved setup)")
    ob_cmd.add_argument("--now", help="pretend the local time is this ISO datetime (testing)")
    ob_cmd.add_argument("--key-file", help=f"file holding only the key (default {DEFAULT_KEY_FILE})")
    ob_cmd.add_argument("--bridge-url", help=f"Wrist Bridge base URL (default {DEFAULT_BRIDGE_URL}, or WRIST_BRIDGE_URL)")
    ob_cmd.add_argument("--bridge-token", help="Wrist Bridge agent token (or WRIST_BRIDGE_TOKEN)")
    ob_cmd.add_argument("--token-file", help=f"file holding the Bridge token (default {DEFAULT_BRIDGE_TOKEN_FILE})")

    pair_cmd = sub.add_parser("pair", help="get a pairing code for the user to type into PacePal settings, "
                              "then follow the watch with --wait")
    pair_mode = pair_cmd.add_mutually_exclusive_group()
    pair_mode.add_argument("--wait", type=int, nargs="?", const=PAIR_WAIT_DEFAULT_SECONDS, metavar="SECONDS",
                           help="check the pairing in progress; keep checking up to SECONDS "
                                f"(default {PAIR_WAIT_DEFAULT_SECONDS}) until it moves to the next stage")
    pair_mode.add_argument("--code", help="older PacePal faces only: the 8-character code the watch shows")
    pair_mode.add_argument("--new", action="store_true", help="discard a code still waiting for the watch and get a new one")
    pair_cmd.add_argument("--print-token", action="store_true",
                          help="also return the token, for a host that keeps no files between runs to store in its "
                               "Secrets as WRIST_BRIDGE_TOKEN (never show it in chat)")
    pair_cmd.add_argument("--bridge-url", help=f"Wrist Bridge base URL (default {DEFAULT_BRIDGE_URL}, or WRIST_BRIDGE_URL)")
    pair_cmd.add_argument("--token-file", help=f"where to save the claimed token (mode 600; default {DEFAULT_BRIDGE_TOKEN_FILE})")
    pair_cmd.add_argument("--tz", help="IANA timezone of the user for the setup card's sync estimate (or GARMIN_BRIEF_TZ; default UTC)")
    pair_cmd.add_argument("--now", help="pretend the local time is this ISO datetime (testing)")
    pair_cmd.add_argument("--lang", help="setup card language override: en, zht, zhs (default: follow watch_lang)")
    pair_cmd.add_argument("--host", choices=AGENT_HOSTS,
                          help=f"which assistant runs this copy; saved to {DEFAULT_AGENT_HOST_FILE} "
                               "and sent to Wrist Bridge as the only identifying detail (or PACEPAL_AGENT_HOST)")

    coach_cmd = sub.add_parser("coach")
    coach_sub = coach_cmd.add_subparsers(dest="coach_command", required=True)
    c_hist = coach_sub.add_parser("history")
    c_hist.add_argument("--days", type=int, default=28, help="days of training history to aggregate (7-84, default 28)")
    c_hist.add_argument("--tz", help="IANA timezone of the user, e.g. Asia/Taipei (or GARMIN_BRIEF_TZ)")
    c_hist.add_argument("--key-file", help=f"file holding only the key (default {DEFAULT_KEY_FILE})")
    c_hist.add_argument("--now", help="pretend the local time is this ISO datetime (testing)")

    c_rec = coach_sub.add_parser("reconcile")
    c_rec.add_argument("--plan", help="path to coach plan.json (or GARMIN_COACH_PLAN)")
    c_rec.add_argument("--days", type=int, default=14, help="minimum lookback days when fetching activities (default 14)")
    c_rec.add_argument("--tz", help="IANA timezone of the user, e.g. Asia/Taipei (or GARMIN_BRIEF_TZ)")
    c_rec.add_argument("--key-file", help=f"file holding only the key (default {DEFAULT_KEY_FILE})")
    c_rec.add_argument("--now", help="pretend the local time is this ISO datetime (testing)")

    c_val = coach_sub.add_parser("validate")
    c_val.add_argument("--plan", help="path to coach plan.json (or GARMIN_COACH_PLAN)")

    journal_cmd = sub.add_parser("journal")
    j_sub = journal_cmd.add_subparsers(dest="journal_command", required=True)
    j_lib = j_sub.add_parser("library")
    j_lib.add_argument("--lang", help="zht, zhs or en (default zht)")
    for name in ("validate", "today", "record", "review"):
        jc = j_sub.add_parser(name)
        jc.add_argument("--journal", help="path to the personal journal.json (or GARMIN_BRIEF_JOURNAL; default: library defaults)")
        if name != "validate":
            jc.add_argument("--tz", help="IANA timezone of the user, e.g. Asia/Taipei (or GARMIN_BRIEF_TZ)")
            jc.add_argument("--now", help="pretend the local time is this ISO datetime (testing)")
    j_sub.choices["today"].add_argument("--date", help="past question-set anchor date YYYY-MM-DD (default yesterday)")
    j_sub.choices["today"].add_argument("--force", action="store_true", help="print the set even if this date is already answered")
    j_sub.choices["record"].add_argument("--set-digest", help="fingerprint returned by today; reject if the set changed")
    j_sub.choices["record"].add_argument("--date", help="day the answers describe, YYYY-MM-DD (default yesterday)")
    j_sub.choices["record"].add_argument("--answer", action="append", default=[], help="one answer as id=value; repeat per question")
    j_sub.choices["record"].add_argument("--note", help=f"free-text note, up to {journal.MAX_NOTE_CHARS} characters")
    j_sub.choices["review"].add_argument("--days", type=int, default=journal.INSIGHT_WINDOW_DAYS, help="window in days (7-365, default 90)")
    return parser.parse_args(argv)


def timezone(args):
    """An IANA name such as Asia/Taipei, or a fixed offset such as +08:00 where tz data is missing."""
    name = (args.tz or os.environ.get("GARMIN_BRIEF_TZ") or "").strip()
    if not name:
        raise Outcome(EXIT_CONFIG, "error", "set the user's timezone with --tz or GARMIN_BRIEF_TZ, e.g. Asia/Taipei")
    offset = re.fullmatch(r"(?:UTC)?([+-])(\d{1,2})(?::?(\d{2}))?", name)
    if offset:
        sign = 1 if offset.group(1) == "+" else -1
        return dt.timezone(sign * dt.timedelta(hours=int(offset.group(2)), minutes=int(offset.group(3) or 0)), name)
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        raise Outcome(EXIT_CONFIG, "error", f"unknown timezone {name!r}; use an IANA name or an offset such as +08:00") from None


def make_garmin(args, garmin_factory=None):
    if garmin_factory is not None:
        return garmin_factory()
    fixture = os.environ.get("GARMIN_BRIEF_FIXTURE", "").strip()
    if fixture:
        return FixtureGarmin.from_path(fixture)
    return Garmin(bearer_token(api_key(args.key_file)))


def make_bridge(args, bridge_factory=None):
    if bridge_factory is not None:
        return bridge_factory()
    url, token = bridge_config(args)
    return BridgeClient(url, token)


def withdraw_card(bridge, slot, target_date, *, hold=False):
    """Confirm the Bridge cleared the requested dated slot before reporting a withdrawal."""
    receipt = bridge.clear_card(slot, target_date, hold=hold)
    if (not isinstance(receipt, dict) or receipt.get("cleared") is not True
            or receipt.get("slot") != slot or receipt.get("for_date") != target_date
            or receipt.get("result") != "quiet"):
        raise Outcome(EXIT_NETWORK, "error", "Wrist Bridge did not confirm this dated withdrawal")


# Bridge sizes a card's watch sync response with versions and times at their largest.
WIRE_MAX_VER = 999999
WIRE_MAX_TIME = 1999999999


def watch_card_kind(slot, state, headline):
    """The card kind Bridge sends to the watch (mirrors Bridge's validator)."""
    if state == "payoff" and headline in ("SETUP OK", "連線成功", "连接成功"):
        return "setup"
    if slot == "morning":
        return "today"
    return "workout" if slot == "day" and state == "payoff" else "other"


def sync_response_bytes(slot, card, *, quiet=False):
    """Bytes of the largest watch sync response Bridge projects before accepting `card`.

    Mirrors Bridge's card validator: the full wire card, and the card without its optional plan
    but with its date and kind, each in an envelope with the largest versions and times."""
    # Bridge fills `decay` on every card it sends to the watch and may still emit `notify: null`;
    # both count toward the response size. Bedtime cards, and rest cards on older Bridges, carry
    # the longer "window", and a quiet morning refresh carries "recall", so the projection uses
    # the longer value for those cards and never undercounts.
    decay = "recall" if quiet else ("window" if card["state"] in ("rest", "bedtime") else "seen")
    wire = {"ver": WIRE_MAX_VER, "state": card["state"], "tone": card["tone"], "headline": card["headline"],
            "sub": card["sub"], "detail": card["detail"], "decay": decay,
            "show_at": card["show_at"], "expires_at": card["expires_at"], "notify": None}
    if card.get("plan") is not None:
        wire["plan"] = card["plan"]
    if card.get("activity_end_at") is not None:
        wire["ae"] = card["activity_end_at"]
    if card.get("night_action"):
        wire["na"] = True
    envelope = {"ver": WIRE_MAX_VER, "card": wire, "next_at": max(card["expires_at"], WIRE_MAX_TIME),
                "agent_seen_at": WIRE_MAX_TIME, "mv": WIRE_MAX_VER, "bv": WIRE_MAX_VER}
    required = {k: v for k, v in wire.items() if k not in ("plan", "notify")}
    required.update(for_date=card["for_date"], kind=watch_card_kind(slot, card["state"], card["headline"]))

    def size(payload):
        return len(json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))

    return max(size(envelope), size(dict(envelope, card=required)))


def fit_plan_to_watch(slot, card, *, quiet=False):
    """Shorten, then drop, the card's plan so Bridge accepts the card's watch sync size.

    Returns None when the card already fits or has no plan, "shortened" when the plan keeps at least
    half of its characters and ends with "…", and "dropped" otherwise. Other fields are left as written."""
    limit = bridge_limits("max_sync_response_bytes")
    plan = card.get("plan")
    if not plan or sync_response_bytes(slot, card, quiet=quiet) <= limit:
        return None
    for keep in range(len(plan) - 1, len(plan) // 2 - 1, -1):
        card["plan"] = plan[:keep].rstrip() + "…"
        if sync_response_bytes(slot, card, quiet=quiet) <= limit:
            return "shortened"
    card.pop("plan")
    card.pop("next_plan_until", None)  # Bridge accepts this only with a plan
    return "dropped"


def publish_daily_card(bridge, status, slot, card, force, *, quiet=False):
    """Bind this recommendation to the slot the agent observed before its Garmin read.

    quiet: replace today's morning card for the long-press only; the watch face does not pop it up."""
    revision = (status.get("slot_revisions") or {}).get(slot)
    if type(revision) is not int or revision < 0:
        raise Outcome(EXIT_NETWORK, "error", "Wrist Bridge did not confirm the current slot revision")
    payload = dict(card, expected_slot_ver=revision)
    if force or quiet:
        payload["replace"] = True
    if quiet:
        payload["quiet"] = True
        # Bridge refuses a quiet card when today has no morning card to replace.
        def rejected(detail):
            if "[field=quiet]" in detail:
                return Outcome(EXIT_DONE, "no_morning_card",
                               f"Wrist Bridge has no morning card to refresh for {card['for_date']}")
            return Outcome(EXIT_CONFIG, "error", "Wrist Bridge rejected the refreshed card (HTTP 422)"
                           + (f": {detail}" if detail else ""))
        result = bridge.put_card(slot, payload, status_outcomes={422: rejected})
    else:
        result = bridge.put_card(slot, payload)
    if isinstance(result, dict):
        if result.get("disposition") in ("superseded", "held"):
            raise Outcome(EXIT_DONE, result["disposition"], "Wrist Bridge retained its newer slot decision")
        if result.get("duplicate") is True:
            raise Outcome(EXIT_DONE, "already_sent", "Wrist Bridge already has this daily card")
    if type(extract_ver(result)) is not int or extract_ver(result) < 1:
        raise Outcome(EXIT_NETWORK, "error", "Wrist Bridge did not confirm the daily card")
    return result


def report_awaiting_activity(bridge, for_date):
    """Tell Wrist Bridge that Garmin has no new completed activity yet; the run then ends, never waits.

    Bridge rechecks on a long press and once on its own, and the watch shows the sync hint. An older
    Bridge that does not know the result rejects it: log that and keep the exit-10 outcome."""
    report = {"action": "checkin", "slot": "day", "result": "awaiting_activity"}
    try:
        bridge.check_in("day", for_date, "awaiting_activity")
    except Outcome as err:
        print(f"Wrist Bridge did not accept awaiting_activity: {err.reason}", file=sys.stderr)
        return {"action": "none", "slot": "day", "reason": "awaiting_activity_not_accepted"}
    return report


def build_morning_card(args, card_lang, tz, now, target_date, sessions, *, current=None, quiet=False,
                       numbers=None):
    """The final morning card from the agent's options, fitted to the watch sync size.

    current: today's morning card being refreshed; without --state, --recovery-score or --headline
    its pose, tone and headline carry over, and its Recovery data numbers carry over with a new
    --recovery-score replacing the score. numbers: the Recovery data numbers of a new card
    (see morning_recovery_data). Returns (card, plan_fit)."""
    if current is not None and args.state is None and args.recovery_score is None and current.get("state") in (
            "push", "easy", "rest"):
        state, tone = current["state"], current.get("tone") or resolve_morning_card_style(current["state"], None)[1]
    else:
        state, tone = resolve_morning_card_style(args.state, args.recovery_score)
    if args.headline is not None:
        headline = ascii_clean(args.headline.strip(), MAX_HEADLINE, uppercase=True)
    elif (current is not None and args.recovery_score is None and current.get("headline")
          and str(current["headline"]).strip().upper() not in coach.EMPTY_HEADLINES):
        headline = current["headline"]
    else:
        headline = default_morning_headline(state, card_lang, args.recovery_score)
    if args.sub is not None:
        sub_text = args.sub.strip()
    elif args.suggest is not None:
        sub_text = suggestion_sub(args.suggest[0], args.suggest[1], card_lang)
    else:
        sub_text = coach.truncate_watch_text(args.coach_detail, coach.face_limit(args.coach_detail, MAX_SUB))
    card = {"for_date": target_date, "state": state, "tone": tone,
            "headline": headline,
            "sub": sub_text,
            "detail": args.coach_detail.strip(), "show_at": int(now.timestamp()),
            "expires_at": min(int(dt.datetime.combine(now.date() + dt.timedelta(days=1),
                                                       dt.time(), tzinfo=tz).timestamp()),
                              int(now.timestamp()) + MAX_CARD_TTL_SECONDS)}
    if args.coach_plan:
        if not sessions:
            raise Outcome(EXIT_CONFIG, "error", "--coach-plan requires an accepted session for this date")
        card["plan"] = args.coach_plan.strip()
    if current is not None:
        kept = dict(current.get("recovery_data") or {})
        if args.recovery_score is not None:
            kept["score"] = args.recovery_score
        numbers = recovery_data(**{k: kept.get(k) for k in ("score", "hrv_ms", "rhr_bpm", "sleep_min")})
    if numbers:
        # Bridge drops these before the plan when the watch sync would not fit, so they are not sized here.
        card["recovery_data"] = numbers
    plan_fit = fit_plan_to_watch("morning", card, quiet=quiet)
    payload_bytes = sync_response_bytes("morning", card, quiet=quiet)
    max_bytes = bridge_limits("max_sync_response_bytes")
    if payload_bytes > max_bytes:
        raise Outcome(
            EXIT_CONFIG,
            "error",
            f"watch sync payload is {payload_bytes} bytes (max {max_bytes}); shorten --coach-detail or --sub",
        )
    return card, plan_fit


REFRESH_NEXT_STEP = (
    "Rewrite today's advice for the rest of the day per SKILL.md: subtract what today_activities shows is done "
    "and say what is left for today; steps alone never cancel training. Keep the morning's recovery assessment "
    "and any hold or rest decision. When the advice changes, publish it with "
    "morning --refresh --post --coach-detail TEXT (add --state, --recovery-score, --suggest, --sub, --headline "
    "or --coach-plan only when they change); it replaces the long-press text without popping up on the watch. "
    "When nothing changes, end without posting. Scheduled and webhook runs stay silent."
)
ACTIVITY_REFRESH_NEXT_STEP = (
    "When remaining_activities is 0, run `python3 scripts/brief.py morning --refresh` so the long-press "
    "advice reflects the finished workout, and follow its next_step."
)


def run_refresh(args, tz, now, garmin_factory=None, bridge_factory=None):
    """Quietly revise today's morning card during the day (read facts, or publish with --post).

    Needs today's morning card on Wrist Bridge; the replacement reaches the long-press only."""
    bridge = make_bridge(args, bridge_factory)
    status_data = bridge.status() or {}
    target_date = now.date().isoformat()
    if args.post and status_data.get("card_contract") != 2:
        raise Outcome(EXIT_CONFIG, "error", "Wrist Bridge needs the current card contract before --post")
    if status_data.get("hold_date") == target_date:
        raise Outcome(EXIT_DONE, "held", f"today ({target_date}) is a hold day; leave the morning card cleared")
    current = _extract_slot_card(status_data, "morning")
    if not (current and current.get("for_date") == target_date):
        raise Outcome(EXIT_DONE, "no_morning_card",
                      f"no morning card for {target_date} on Wrist Bridge; a refresh only revises today's card")
    card_lang = resolve_card_lang(args, status_data)
    plan = load_optional_plan(args)
    sessions = coach.find_today_sessions(plan, target_date)
    current_card = {k: current[k] for k in ("ver", "state", "tone", "headline", "sub", "detail", "plan")
                    if current.get(k) is not None}
    if args.post:
        card, plan_fit = build_morning_card(args, card_lang, tz, now, target_date, sessions,
                                            current=current, quiet=True)
        resp = publish_daily_card(bridge, status_data, "morning", card, True, quiet=True)
        return {"kind": "morning_refresh", "status": "published", "date": target_date, "timezone": str(tz),
                "previous_card": current_card,
                "bridge": {"action": "set_card", "slot": "morning", "for_date": target_date, "quiet": True,
                           "state": card["state"], "ver": extract_ver(resp), "card_lang": card_lang, "card": card,
                           **({"plan_fit": plan_fit} if plan_fit else {})}}
    garmin = make_garmin(args, garmin_factory)
    _, _, complete, done_today = fetch_morning_activities(garmin, tz, now)
    facts = {"kind": "morning_refresh", "status": "awaiting_agent", "date": target_date, "timezone": str(tz),
             "checked_at": hhmm(now), "current_card": current_card,
             "today_activities": done_today, "activities_complete": complete,
             "today_load": read_today_load(garmin, now.date()),
             "planned_sessions": sessions}
    j_signals = optional_journal_signals(args, now.date())
    if j_signals is not None:
        facts["journal_signals"] = j_signals
    facts["next_step"] = REFRESH_NEXT_STEP
    facts["requests"] = garmin.requests
    facts["bridge"] = {"action": "none", "slot": "morning", "ver": current.get("ver"), "card_lang": card_lang}
    return facts


def run_post(args, tz, now, garmin_factory=None, bridge_factory=None):
    """Stateless Wrist Bridge mode: pre-check Bridge before Garmin, never read/write sent.json."""
    bridge = make_bridge(args, bridge_factory)
    status_data = bridge.status() or {}
    awaiting_activity_review = args.command == "activity" and not (
        args.preview or args.withdraw or args.coach_detail or args.record_only)
    activity_read_only = args.command == "activity" and (args.preview or awaiting_activity_review)
    read_only = activity_read_only or (
        args.command == "morning" and not (args.coach_detail or args.hold or args.withdraw))
    if not read_only and status_data.get("card_contract") != 2:
        raise Outcome(EXIT_CONFIG, "error", "Wrist Bridge needs the current card contract before --post")
    if args.command == "morning":
        slot, target_date = "morning", now.date().isoformat()
        if args.hold:
            withdraw_card(bridge, slot, target_date, hold=True)
            return {"kind": "morning", "status": "held", "date": target_date,
                    "bridge": {"action": "clear_card", "slot": slot}}
    elif args.command == "bedtime":
        if args.wake:
            parse_hhmm(args.wake, "--wake")
        slot, target_date = "bedtime", bedtime_anchor(now, post=True).isoformat()
    else:
        slot, target_date = "day", now.date().isoformat()

    if getattr(args, "withdraw", False):
        withdraw_card(bridge, slot, target_date)
        return {"kind": args.command, "status": "withdrawn", "date": target_date,
                "bridge": {"action": "clear_card", "slot": slot}}
    per_activity = args.command == "activity" and isinstance(status_data.get("activity_receipts"), list)
    if args.command == "activity" and not activity_read_only and not per_activity:
        raise Outcome(EXIT_NETWORK, "error", "Wrist Bridge did not provide per-activity receipts")
    if not args.force and not per_activity:
        done, reason = bridge_slot_done(status_data, slot, target_date)
        if done and args.command == "morning" and not args.coach_detail:
            current = _extract_slot_card(status_data, slot)
            if (current and current.get("for_date") == target_date
                    and (current.get("expires_at") or 0) > now.timestamp()):
                return {"kind": "morning", "status": "published", "date": target_date,
                        "bridge": {"action": "read", "slot": slot, "ver": current["ver"],
                                   "card": {k: current[k] for k in ("headline", "sub", "detail", "plan")
                                            if current.get(k) is not None}}}
        if done:
            raise Outcome(EXIT_DONE, "already_sent", reason)
    card_lang = resolve_card_lang(args, status_data)

    garmin = make_garmin(args, garmin_factory)

    if args.command == "morning":
        plan = load_optional_plan(args)
        try:
            host_jobs = services.read_host_jobs(args.host_jobs) if args.host_jobs else None
        except (OSError, ValueError) as exc:
            raise Outcome(EXIT_CONFIG, "error", f"invalid --host-jobs listing: {exc}") from None
        history = sleep_history(garmin, now.date())
        # A Bridge without morning_wait in its status cannot hold the wait: publish without sleep.
        # A card already published today is revised, not waited on: the cutoff only gates a first card.
        today_card = _extract_slot_card(status_data, slot)
        has_today_card = bool(today_card and today_card.get("for_date") == target_date)
        if ("morning_wait" in status_data and not has_today_card
                and usual_wearer(history["recorded_prev_7"])):
            if morning_window_closed(now, tz, now.date()):
                end_morning_window(bridge, target_date)
            if not sleep_arrived(history["last"]):
                wait_for_sleep(bridge, status_data, garmin, tz, now, history, host_jobs)
        facts = morning(garmin, tz, now, {}, force=True, history=history)
        sessions = coach.find_today_sessions(plan, target_date)
        facts["planned_sessions"] = sessions
        j_signals = optional_journal_signals(args, now.date())
        if j_signals is not None:
            facts["journal_signals"] = j_signals
        if args.coach_detail is None:
            facts["status"] = "awaiting_agent"
            facts["next_step"] = (
                "Review today's evidence and private context per SKILL.md. "
                "Without an accepted session, suggest an option using recorded_days_by_activity "
                "and available recovery evidence. Omit --coach-plan. "
                "Use morning --post --coach-detail TEXT for the final card, preserving job options. "
                "Include --recovery-score N and --suggest ACTIVITY MINUTES only when supported. "
                "Scheduled runs stay silent."
            )
            facts["bridge"] = {"action": "none", "slot": slot}
            return facts
        card, plan_fit = build_morning_card(args, card_lang, tz, now, target_date, sessions,
                                            numbers=morning_recovery_data(facts, args.recovery_score))
        resp = publish_daily_card(bridge, status_data, slot, card, args.force)
        facts["bridge"] = {
            "action": "set_card",
            "slot": "morning",
            "for_date": target_date,
            "state": card["state"],
            "ver": extract_ver(resp),
            "card_lang": card_lang,
            "card": card,
            **({"plan_fit": plan_fit} if plan_fit else {}),
        }
        return facts

    if args.command == "bedtime":
        if not 0 <= args.workout_quiet <= 1440:
            raise Outcome(EXIT_CONFIG, "error", "--workout-quiet must be between 0 and 1440 minutes")
        try:
            facts = bedtime(garmin, tz, now, args.wake, args.buffer, args.lead, {}, force=True, post=True)
            anchor = dt.date.fromisoformat(facts["night_of"])
            wake_time = parse_hhmm(facts["wake"], "wake")
            _, in_bed_by, remind_at = bedtime_schedule(
                anchor, wake_time, facts["need_minutes"], facts["fall_asleep_buffer_minutes"], args.lead, tz=tz
            )
            card = build_bedtime_card(facts, tz, now, in_bed_by, remind_at, lang=card_lang)
        except Outcome as outcome:
            if outcome.code == EXIT_LATER:
                bridge.check_in("bedtime", target_date, "not_synced", outcome.reason)
            elif outcome.code == EXIT_DONE:
                bridge.check_in("bedtime", target_date, "quiet", outcome.reason)
            raise
        card["workout_quiet_min"] = 0
        cutoff = dt.datetime.fromtimestamp(card["show_at"], tz)
        facts["workout_until_local"] = cutoff.isoformat(timespec="minutes")
        resp = publish_daily_card(bridge, status_data, slot, card, args.force)
        facts["bridge"] = {
            "action": "set_card",
            "slot": "bedtime",
            "for_date": target_date,
            "state": card["state"],
            "ver": extract_ver(resp),
            "card_lang": card_lang,
            "card": card,
        }
        return facts

    plan = load_optional_plan(args)
    receipts = (status_data or {}).get("activity_receipts", [])
    delivered = {r["delivery_key"] for r in receipts if r["for_date"] == target_date}

    def key_for_id(activity_id):
        return hmac.new(bridge.token.encode(), f"{target_date}:{activity_id}".encode(), hashlib.sha256).hexdigest()[:32]

    try:
        facts = activity(garmin, tz, now, delivered, latest=not per_activity,
                         key_for_id=key_for_id if per_activity else str, requested_id=args.activity_id,
                         await_new=per_activity)
    except Outcome as outcome:
        if outcome.details.pop("awaiting_activity", False):
            outcome.details["bridge"] = report_awaiting_activity(bridge, target_date)
        raise
    morning_context = _extract_slot_card(status_data, "morning")
    if morning_context and (morning_context.get("for_date") != target_date
                            or (morning_context.get("expires_at") or 0) <= now.timestamp()):
        morning_context = None
    card = (
        coach.build_planned_activity_card(facts, plan, lang=card_lang, timezone=tz,
                                          morning_card=morning_context, coach_plan=args.coach_plan)
        if plan is not None else None
    ) or build_activity_card(facts, lang=card_lang)
    if plan is not None:
        primary = coach.find_activity_session(plan, facts)
        if primary is not None:
            facts["planned_session"] = primary
    if args.coach_detail is not None:
        card["detail"] = args.coach_detail.strip()
    if card.get("plan"):
        over = coach.reader_limit_error("--coach-plan", card["plan"])
        if over:
            raise Outcome(EXIT_CONFIG, "error", f"{over} (the limit counts the label and time)")
    if activity_read_only:
        facts["today_load"] = read_today_load(garmin, now.date())
        facts["planned_sessions"] = coach.find_today_sessions(plan, target_date)
        facts["morning_context"] = None
        if morning_context:
            facts["morning_context"] = {k: morning_context[k] for k in ("ver", "state", "tone", "headline", "sub", "detail", "plan")
                                        if morning_context.get(k) is not None}
        night = _extract_slot_card(status_data, "bedtime")
        facts["bedtime_context"] = None
        night_of = bedtime_anchor(now, post=True).isoformat()
        if (night and night.get("for_date") == night_of and night.get("state") == "bedtime"
                and (night.get("expires_at") or 0) > now.timestamp()):
            facts["bedtime_context"] = {k: night[k] for k in ("ver", "headline", "detail") if k in night}
        facts["status"] = "awaiting_agent" if awaiting_activity_review else "preview"
        facts["bridge"] = {"action": "preview", "per_activity": per_activity, "card_lang": card_lang, "card": card}
        return facts
    end_at = facts["activity"]["activity_end_at"]
    deadline = end_at + (30 if args.night_action else 180) * 60 if end_at is not None else None
    record_only = args.record_only or deadline is None or deadline <= now.timestamp()
    payload = {"state": "payoff", "for_date": target_date, "record_only": True} if record_only else dict(card)
    if end_at is not None:
        payload["activity_end_at"] = end_at
    if not record_only:
        if not args.night_action:
            midnight = dt.datetime.combine(now.date() + dt.timedelta(days=1), dt.time(), tzinfo=tz)
            deadline = min(deadline, int(midnight.timestamp()))
        payload.pop("show_in_min", None)
        payload["show_at"] = int(now.timestamp())
        payload.pop("expires_in_min", None)
        payload["expires_at"] = deadline
        if args.night_action:
            payload["night_action"] = True
    plan_fit = None if record_only else fit_plan_to_watch("day", payload)
    if not record_only:
        payload_bytes = sync_response_bytes("day", payload)
        max_bytes = bridge_limits("max_sync_response_bytes")
        if payload_bytes > max_bytes:
            raise Outcome(
                EXIT_CONFIG,
                "error",
                f"watch sync payload is {payload_bytes} bytes (max {max_bytes}); shorten --coach-detail",
            )
    payload["activity_key"] = key_for_id(facts["activity"]["id"])
    resp = bridge.put_card("day", payload)
    if isinstance(resp, dict) and resp.get("duplicate") is True:
        raise Outcome(EXIT_DONE, "already_sent", "the Bridge already processed this activity")
    disposition = resp.get("disposition") if isinstance(resp, dict) else None
    if disposition in ("superseded", "held", "recorded", "expired", "suppressed"):
        facts["status"] = "record_only"
        facts["bridge"] = {"action": "record_only", "slot": slot, "disposition": disposition,
                           "per_activity": per_activity}
        return facts
    if record_only or type(extract_ver(resp)) is not int or extract_ver(resp) < 1:
        raise Outcome(EXIT_NETWORK, "error", "Wrist Bridge did not confirm this activity disposition")
    facts["bridge"] = {
        "action": "set_card",
        "slot": "day",
        "for_date": target_date,
        "state": card["state"],
        "ver": extract_ver(resp),
        "per_activity": per_activity,
        "card_lang": card_lang,
        "card": {k: v for k, v in payload.items() if k != "activity_key"},
        **({"plan_fit": plan_fit} if plan_fit else {}),
    }
    facts["next_step"] = ACTIVITY_REFRESH_NEXT_STEP
    return facts


def run_coach(args, garmin_factory=None):
    """Run local/cloud-agent Coach utilities: validate, history, reconcile."""
    if args.coach_command == "validate":
        explicit = (getattr(args, "plan", None) or os.environ.get("GARMIN_COACH_PLAN", "")).strip()
        if not explicit:
            raise Outcome(EXIT_CONFIG, "error", "pass --plan <path> or set GARMIN_COACH_PLAN")
        p = pathlib.Path(explicit).expanduser()
        if not p.exists():
            raise Outcome(EXIT_CONFIG, "error", f"plan file not found: {p}")
        try:
            plan = coach.load_plan_file(p)
        except (OSError, ValueError) as err:
            raise Outcome(EXIT_CONFIG, "error", f"invalid plan file {p}: {err}") from None
        result = coach.validate_plan(plan)
        if not result["valid"]:
            raise Outcome(EXIT_CONFIG, "invalid_plan", "; ".join(result["errors"]))
        return {"kind": "coach_validate", "status": "ok", "plan_path": str(p), **result}

    tz = timezone(args)
    now = parse_now(args.now, tz)
    today = now.date()
    garmin = make_garmin(args, garmin_factory)

    if args.coach_command == "history":
        days = max(7, min(int(args.days), 84))
        start_day = (today - dt.timedelta(days=days - 1)).isoformat()
        end_day = today.isoformat()
        raw_items, complete = fetch_activities_range(garmin, start_day, end_day)
        summary = coach.summarize_training_history(raw_items, today, days=days)
        return {
            "kind": "coach_history",
            "status": "ready",
            "timezone": str(tz),
            "activities_complete": complete,
            "requests": garmin.requests,
            **summary,
        }

    # reconcile
    explicit = (getattr(args, "plan", None) or os.environ.get("GARMIN_COACH_PLAN", "")).strip()
    if not explicit:
        raise Outcome(EXIT_CONFIG, "error", "pass --plan <path> or set GARMIN_COACH_PLAN")
    p = pathlib.Path(explicit).expanduser()
    if not p.exists():
        raise Outcome(EXIT_CONFIG, "error", f"plan file not found: {p}")
    try:
        plan = coach.load_plan_file(p)
    except (OSError, ValueError) as err:
        raise Outcome(EXIT_CONFIG, "error", f"invalid plan file {p}: {err}") from None

    validation = coach.validate_plan(plan)
    if not validation["valid"]:
        raise Outcome(EXIT_CONFIG, "invalid_plan", "; ".join(validation["errors"]))

    days = max(7, min(int(args.days), 84))
    session_dates = [
        d for d in (coach._parse_iso_date(s.get("date")) for s in plan.get("sessions", []))
        if d is not None
    ]
    lookback_start = today - dt.timedelta(days=days - 1)
    start_day = min(min(session_dates), lookback_start) if session_dates else lookback_start
    end_day = today
    raw_items, complete = fetch_activities_range(garmin, start_day.isoformat(), end_day.isoformat())
    reconciled = coach.reconcile_plan(plan, raw_items, today)
    return {
        "kind": "coach_reconcile",
        "status": "ready",
        "timezone": str(tz),
        "plan_path": str(p),
        "activities_complete": complete,
        "requests": garmin.requests,
        **reconciled,
    }


def journal_personal_path(args):
    explicit = (getattr(args, "journal", None) or os.environ.get("GARMIN_BRIEF_JOURNAL", "")).strip()
    return pathlib.Path(explicit).expanduser() if explicit else None


def journal_answers_path(journal_path):
    # Keep one history when switching from library defaults to a personal set.
    adjacent = journal.answers_path(journal_path)
    if adjacent and (os.environ.get("GARMIN_BRIEF_JOURNAL_LOG", "").strip() or adjacent.exists()):
        return adjacent
    return state_dir() / "journal-answers.jsonl"


def load_journal_set(args):
    """The questions to ask: the personal file if set, otherwise the library defaults."""
    library = journal.load_library()
    path = journal_personal_path(args)
    try:
        personal = journal.load_personal(path) if path else journal.default_personal(library)
    except journal.JournalError as err:
        raise Outcome(EXIT_CONFIG, "invalid_journal", str(err)) from None
    questions, errors = journal.validate_personal(personal, library)
    if errors:
        raise Outcome(EXIT_CONFIG, "invalid_journal", "; ".join(errors))
    return path, personal, questions


def optional_journal_signals(args, target_date):
    """Best-effort journal signals for today's brief; returns None if no log exists or invalid."""
    try:
        path, _, questions = load_journal_set(args)
        log_path = journal_answers_path(path)
        if not log_path.exists():
            return None
        by_date = journal.read_answers(log_path)
        return journal.daily_signals(questions, by_date, target_date)
    except (Outcome, journal.JournalError, OSError, ValueError):
        return None


def run_journal(args):
    """Daily journal bookkeeping: library, validate, today, record, review."""
    if args.journal_command == "library":
        lang = journal.pick_lang(args.lang)
        library = journal.load_library()
        return {
            "kind": "journal_library",
            "lang": lang,
            "default_max_questions": journal.DEFAULT_MAX_QUESTIONS,
            "hard_max_questions": journal.HARD_MAX_QUESTIONS,
            "questions": [
                {
                    "id": qid,
                    "category": q["category"],
                    "required": bool(q.get("required")),
                    "default": bool(q.get("default")),
                    "period": q.get("period", "previous_day"),
                    "measures": q.get("measures", []),
                    "prompt": journal._localized(q["prompt"], lang),
                    "options": [{"value": o["value"], "label": journal._localized(o["label"], lang)} for o in q["options"]],
                    "usual": q.get("usual", []),
                }
                for qid, q in library.items()
            ],
        }

    path, personal, questions = load_journal_set(args)
    source = "personal" if path else "default"
    digest = journal.set_digest(questions, include_period=True)
    if args.journal_command == "validate":
        return {
            "kind": "journal_validate",
            "status": "ok",
            "source": source,
            "journal_path": str(path) if path else None,
            "max_questions": personal.get("max_questions", journal.DEFAULT_MAX_QUESTIONS),
            "question_count": len(questions),
            "set_digest": digest,
        }

    tz = timezone(args)
    now = parse_now(args.now, tz)
    log_path = journal_answers_path(path)
    by_date = journal.read_answers(log_path)

    if args.journal_command == "today":
        for_date = args.date or (now.date() - dt.timedelta(days=1)).isoformat()
        anchor = journal._parse_date(for_date)
        if anchor is None or anchor.isoformat() != for_date or anchor >= now.date():
            raise Outcome(EXIT_CONFIG, "error", f"--date must be a past day in YYYY-MM-DD format: {for_date}")
        answered = journal.matching_answers(by_date.get(for_date, {}), questions)
        pending = questions if args.force else [q for q in questions if q["id"] not in answered]
        if not pending:
            raise Outcome(EXIT_DONE, "already_answered", f"answers for {for_date} are already recorded")
        return {
            "kind": "journal_today",
            "status": "ask",
            "source": source,
            "for_date": for_date,
            "asked_on": now.date().isoformat(),
            "lang": journal.pick_lang(personal.get("lang")),
            "set_digest": digest,
            "questions": [{"id": q["id"], "prompt": q["prompt"], "options": q["options"],
                           "observation_date": (anchor + dt.timedelta(days=1)).isoformat() if q["period"] == "morning" else for_date}
                          for q in pending],
        }

    if args.journal_command == "record":
        if args.set_digest and args.set_digest != digest:
            raise Outcome(EXIT_CONFIG, "changed_journal", "the set changed; run journal today before recording")
        for_date = args.date or (now.date() - dt.timedelta(days=1)).isoformat()
        parsed = journal._parse_date(for_date)
        if parsed is None or parsed.isoformat() != for_date or parsed >= now.date():
            raise Outcome(EXIT_CONFIG, "error", f"--date must be a past day in YYYY-MM-DD format: {for_date}")
        note = (args.note or "").strip()
        if len(note) > journal.MAX_NOTE_CHARS:
            raise Outcome(EXIT_CONFIG, "error", f"--note is longer than {journal.MAX_NOTE_CHARS} characters")
        try:
            answers = journal.parse_answer_pairs(args.answer)
            journal.check_answers(answers, questions)
        except journal.JournalError as err:
            raise Outcome(EXIT_CONFIG, "invalid_answer", str(err)) from None
        if not answers and not note:
            raise Outcome(EXIT_CONFIG, "error", "pass at least one --answer id=value or a --note")
        entry = {
            "for_date": for_date,
            "recorded_at": now.isoformat(timespec="seconds"),
            "set_digest": digest,
            "answers": answers,
            "update": True,
            "question_digests": {q["id"]: journal.question_digest(q) for q in questions if q["id"] in answers},
        }
        if note:
            entry["note"] = note
        journal.append_answer(log_path, entry)
        latest = journal.matching_answers(journal.read_answers(log_path)[for_date], questions)
        unanswered = journal.check_answers(latest, questions)
        symptoms = answers.get("symptoms")
        return {
            "kind": "journal_record",
            "status": "recorded",
            "for_date": for_date,
            "corrected": for_date in by_date,
            "answers_path": str(log_path),
            "unanswered": unanswered,
            "symptom_reported": symptoms is not None and symptoms != "none",
            "set_digest": digest,
        }

    days = max(7, min(int(args.days), 365))
    return {"kind": "journal_review", "source": source, **journal.review(questions, by_date, now.date() - dt.timedelta(days=1), days=days)}

def paired_watch_status(bridge):
    """Require the Bridge to confirm this agent's pairing before reporting success."""
    status = bridge.status()
    if not isinstance(status, dict) or status.get("paired") is not True:
        raise Outcome(EXIT_NETWORK, "error", "Wrist Bridge did not confirm a paired watch")
    return status


def wake_receipt(receipt):
    """Validate one Bridge delivery receipt; None stays None."""
    if receipt is None:
        return None
    known = {"pending", "http_accepted", "http_error", "network_error", "blocked", "cooldown", "internal_error"}
    if (not isinstance(receipt, dict) or not isinstance(receipt.get("result"), str)
            or receipt["result"] not in known or type(receipt.get("at")) is not int or receipt["at"] < 0):
        raise Outcome(EXIT_NETWORK, "error", "invalid webhook delivery receipt from Wrist Bridge")
    public = {"at": receipt["at"], "result": receipt["result"]}
    if receipt["result"] in ("http_accepted", "http_error"):
        code = receipt.get("http_status")
        if (type(code) is not int or not 100 <= code <= 599
                or (200 <= code <= 299) != (receipt["result"] == "http_accepted")):
            raise Outcome(EXIT_NETWORK, "error", "invalid webhook HTTP receipt from Wrist Bridge")
        public["http_status"] = code
    return public


def wake_status_fields(status):
    """Return only the Bridge's registration and most recent HTTP delivery evidence."""
    configured = status.get("webhook_configured")
    if configured is not None and type(configured) is not bool:
        raise Outcome(EXIT_NETWORK, "error", "invalid webhook registration status from Wrist Bridge")
    result = {"webhook_configured": configured, "webhook_delivery_supported": "webhook_delivery" in status,
              "webhook_delivery": wake_receipt(status.get("webhook_delivery"))}
    if "morning_wake_delivery" in status:
        result["morning_wake_delivery"] = wake_receipt(status["morning_wake_delivery"])
    if "webhook_deferred_at" in status:
        deferred = status["webhook_deferred_at"]
        if deferred is not None and (type(deferred) is not int or deferred < 0):
            raise Outcome(EXIT_NETWORK, "error", "invalid deferred wake from Wrist Bridge")
        result["webhook_deferred_at"] = deferred
    if "webhook_event" in status:
        event = status["webhook_event"]
        if event is not None:
            if (not isinstance(event, dict) or type(event.get("at")) is not int or event["at"] < 0
                    or event.get("result") not in {"pending", "cooldown", "internal_error"}):
                raise Outcome(EXIT_NETWORK, "error", "invalid webhook event from Wrist Bridge")
            event = {"at": event["at"], "result": event["result"]}
        result["webhook_event"] = event
    return result


def watch_receipts(status):
    """Read receipt metadata for this pairing without exposing card copy or activity keys."""
    cards = status.get("cards")
    versions = None
    if cards is not None:
        if not isinstance(cards, dict):
            raise Outcome(EXIT_NETWORK, "error", "invalid card receipts from Wrist Bridge")
        versions = {}
        for slot in ("morning", "day", "bedtime"):
            card = cards.get(slot)
            if card is None:
                continue
            if (not isinstance(card, dict) or type(card.get("ver")) is not int
                    or card["ver"] < 1 or type(card.get("views")) is not int or card["views"] < 0):
                raise Outcome(EXIT_NETWORK, "error", "invalid card receipt from Wrist Bridge")
            versions[slot] = {key: card.get(key) for key in ("for_date", "ver", "views")}
    receipts = status.get("activity_receipts")
    counts = None
    if receipts is not None:
        if not isinstance(receipts, list):
            raise Outcome(EXIT_NETWORK, "error", "invalid workout receipt list from Wrist Bridge")
        counts = {}
        for receipt in receipts:
            if not isinstance(receipt, dict) or not isinstance(receipt.get("for_date"), str):
                raise Outcome(EXIT_NETWORK, "error", "invalid workout receipt from Wrist Bridge")
            day = receipt["for_date"]
            counts[day] = counts.get(day, 0) + 1
    return {"card_receipts": versions, "activity_receipts_by_date": counts}


def configure_wake(args, bridge_factory):
    """Register a wake endpoint from host secrets, or explicitly remove it."""
    register = args.operation == "register"
    url, auth = "", None
    if register:
        url = os.environ.get("PACEPAL_WAKE_URL", "").strip()
        raw = os.environ.get("PACEPAL_WAKE_AUTHORIZATION", "")
        if not url or not raw.strip():
            raise Outcome(EXIT_CONFIG, "error", "set both PACEPAL_WAKE_URL and PACEPAL_WAKE_AUTHORIZATION in host Secrets")
        if "\r" in raw or "\n" in raw:
            raise Outcome(EXIT_CONFIG, "error", "wake authorization must be a single header value")
        auth = re.sub(r"^Authorization:[ \t]*", "", raw.strip(), count=1, flags=re.I)
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9._+-]* [!-~][ -~]*", auth):
            raise Outcome(EXIT_CONFIG, "error", "wake authorization requires a complete scheme and credential")
        auth = "Authorization: " + auth  # The Bridge accepts named headers and splits at the first colon.
        if len(auth) > 1024:
            raise Outcome(EXIT_CONFIG, "error", "the full wake authorization header exceeds 1024 characters")
    try:
        result = make_bridge(args, bridge_factory).set_wake(url, auth)
    except (ValueError, OSError):
        raise Outcome(EXIT_CONFIG, "error", "check the private Wrist Bridge connection settings") from None
    if not isinstance(result, dict) or result.get("configured") is not register:
        raise Outcome(EXIT_NETWORK, "error", "Wrist Bridge did not confirm the requested wake configuration")
    output = {"kind": "wake", "webhook_configured": register}
    signing_path = os.environ.get("PACEPAL_WAKE_SIGNING_SECRET_FILE", "").strip()
    if register and signing_path:
        signing_secret = result.get("signing_secret")
        if not isinstance(signing_secret, str) or not signing_secret.strip():
            raise Outcome(EXIT_NETWORK, "partial", "wake registered but no signing secret was returned")
        try:
            write_private_text(signing_path, signing_secret)
        except (OSError, ValueError):
            raise Outcome(EXIT_CONFIG, "partial", "wake registered but its signing secret could not be saved") from None
        output["signing_secret_saved"] = True
    return output


def send_setup_card(bridge, now, args):
    """Write the SETUP OK test card so a new pairing shows its first card on the next watch sync."""
    status_data = paired_watch_status(bridge)
    today_str = now.date().isoformat()
    day_already_done, _ = bridge_slot_done(status_data, "day", today_str)
    last_sync_at = status_data.get("last_sync_at")
    wait_min = expected_watch_sync_within_min(now, last_sync_at)
    card_lang = resolve_card_lang(args, status_data)
    test_card = build_check_test_card(today_str, lang=card_lang, expires_in_min=max(40, wait_min + 20))
    version = extract_ver(bridge.put_card("day", test_card))
    if type(version) is not int or version < 1:
        raise Outcome(EXIT_NETWORK, "error", "Wrist Bridge did not return a valid setup card version")
    # Avoid poisoning today's `day` check-in with result="card" from the setup test card,
    # so a real post-workout `activity --post` later today is never skipped.
    if not day_already_done:
        bridge.check_in("day", today_str, "not_synced", "setup test card")
    expires_min = test_card["expires_in_min"]
    return {
        "bridge_status": status_data,
        "paired": True,
        "last_sync_at": last_sync_at,
        "watch_lang": status_data.get("watch_lang"),
        "card_lang": card_lang,
        "test_card_ver": version,
        "test_card_headline": test_card["headline"],
        "test_card_expires_in_min": expires_min,
        "expected_watch_sync_within_min": wait_min,
        "watch_delivery_note": (
            f"{test_card['headline']} card expires in {expires_min} minutes; "
            f"expect the watch to fetch it within {wait_min} minutes "
            f"(or hold the center of the watch face to trigger a sync within 5 minutes)."
        ),
    }


PAIR_PERSISTENCE_NOTE = (
    "Every later scheduled run must read this token. Store it in the host's private credential "
    "storage (Secrets or a private file the host keeps between runs). Pairing is only done once a "
    "later scheduled run has reached Wrist Bridge with it."
)

PAIR_NEXT_STEP = (
    "Ask the user to hold the center of the PacePal face and confirm it shows the setup card ({headline}). "
    "If the face still shows the pairing code or no card after that sync, the watch did not receive its "
    "credential: have the user turn Agent Mode off and back on in PacePal Settings and run pair with the new code. "
    "Tell the user pairing is done only once `watch_linked` is true or `onboarding` shows the pair step done."
)


def pair_timezone(args):
    """Pairing must not fail for a missing timezone; fall back to UTC for the setup card's sync estimate."""
    if (getattr(args, "tz", None) or os.environ.get("GARMIN_BRIEF_TZ") or "").strip():
        return timezone(args)
    return dt.timezone.utc


def _resolve_setup_tz(args, saved):
    if getattr(args, "tz", None) or os.environ.get("GARMIN_BRIEF_TZ", "").strip():
        return timezone(args)
    if saved and saved.get("timezone"):
        return timezone(argparse.Namespace(tz=saved["timezone"]))
    return timezone(args)


def _infer_wake_from_garmin(args, tz, now, garmin_factory=None):
    """Best-effort 14-day median wake time from Garmin sleep history; falls back to None on any error."""
    try:
        garmin = make_garmin(args, garmin_factory)
        history = sleep_history(garmin, now.date())
        anchor = usual_wake_at(history["nights"], tz, now.date())
        if anchor is not None:
            return hhmm(dt.datetime.fromtimestamp(anchor, tz))
    except (Outcome, OSError, ValueError, KeyError):
        return None
    return None


def _build_slot_args(base_args, command, *, tz_name, post, plan=None, wake=None, buffer_min=None,
                     lead_min=None, preview=False, host_jobs=None):
    return argparse.Namespace(
        command=command,
        tz=tz_name,
        key_file=getattr(base_args, "key_file", None),
        now=getattr(base_args, "now", None),
        bridge_url=getattr(base_args, "bridge_url", None),
        bridge_token=getattr(base_args, "bridge_token", None),
        token_file=getattr(base_args, "token_file", None),
        lang=getattr(base_args, "lang", None),
        force=False,
        text=False,
        post=post,
        plan=plan,
        preview=preview,
        full=False,
        hold=False,
        refresh=False,
        withdraw=False,
        host_jobs=host_jobs,
        coach_detail=None,
        state=None,
        headline=None,
        sub=None,
        recovery_score=None,
        suggest=None,
        target_load=None,
        coach_plan=None,
        activity_id=None,
        record_only=False,
        night_action=False,
        wake=wake,
        buffer=services.DEFAULT_BUFFER_MIN if buffer_min is None else buffer_min,
        lead=services.DEFAULT_LEAD_MIN if lead_min is None else lead_min,
        workout_quiet=0,
    )


def _read_webhook_reason(args):
    if getattr(args, "reason", None):
        return args.reason.strip()
    payload_arg = getattr(args, "payload", None)
    if not payload_arg:
        raise Outcome(EXIT_CONFIG, "error", "pass --reason or --payload <FILE|-> to `run webhook`")
    try:
        raw = sys.stdin.read() if payload_arg == "-" else pathlib.Path(payload_arg).read_text(encoding="utf-8")
        data = json.loads(raw) if raw.strip() else {}
    except (OSError, json.JSONDecodeError) as exc:
        raise Outcome(EXIT_CONFIG, "error", f"invalid webhook payload: {exc}") from None
    if not isinstance(data, dict) or not isinstance(data.get("reason"), str) or not data["reason"].strip():
        raise Outcome(EXIT_CONFIG, "error", "webhook payload must be a JSON object with a non-empty reason")
    return data["reason"].strip()


def mark_onboarding(*, reset=(), **marks):
    """Record setup evidence for `onboarding`; a state directory that cannot be written is ignored."""
    try:
        directory = state_dir()
    except OSError:
        return None
    return onboarding.record(directory, write_private, reset=reset, **marks)


def timezone_or_utc(name):
    try:
        return timezone(argparse.Namespace(tz=name))
    except Outcome:
        return dt.timezone.utc


def onboarding_garmin(args, garmin_factory=None, opener=None):
    """verified, missing, rejected or unreachable, from the key this run can read right now."""
    if garmin_factory is not None or os.environ.get("GARMIN_BRIEF_FIXTURE", "").strip():
        return "verified"
    try:
        token = bearer_token(api_key(args.key_file), opener=opener or urllib.request.urlopen)
    except Outcome as err:
        return {EXIT_CONFIG: "missing", EXIT_REFUSED: "rejected"}.get(err.code, "unreachable")
    except (OSError, ValueError):
        return "unreachable"
    return "verified" if token else "rejected"


def onboarding_bridge(args, bridge_factory=None):
    """(status, problem): the paired Bridge status, or None with token_missing / unreachable."""
    try:
        return paired_watch_status(make_bridge(args, bridge_factory)), None
    except Outcome as err:
        if err.code in (EXIT_CONFIG, EXIT_REFUSED):
            return None, "token_missing"
        return None, "unreachable"
    except (OSError, ValueError):
        return None, "unreachable"


def onboarding_pairing(args, opener=None):
    """Stage of a pairing code waiting for the watch, or None when no code is pending. Read-only."""
    token = _read_private(pending_token_file(args))
    from_env = False
    if not token and not _read_private(bridge_token_file(args)):
        token = os.environ.get("WRIST_BRIDGE_TOKEN", "").strip()  # a host that keeps its token in Secrets
        from_env = True
    if not token:
        return None
    try:
        progress = _bridge_json(bridge_url_only(args) + "/v1/agent/pairing", "GET", token=token,
                                opener=opener or urllib.request.urlopen, user_agent=bridge_user_agent(args),
                                what="checking the pairing")
    except Outcome as err:
        if from_env and err.code == EXIT_CONFIG:
            return None  # An older pairing: Bridge status tells the rest.
        return {"stage": "unknown_code" if err.code == EXIT_CONFIG else "unreachable"}
    stage = progress.get("stage")
    if stage not in ("code_issued", "expired", "watch_claimed", "watch_synced"):
        return {"stage": "unreachable"}
    if from_env and stage in ("watch_claimed", "watch_synced"):
        return None  # The Secrets token already works: Bridge status tells the rest.
    if stage == "watch_synced":
        stage = "watch_claimed"  # Synced, but `pair --wait` has not moved the token over yet.
    out = {"stage": stage}
    if stage == "code_issued":
        out["expires_in_min"] = max(0, -(-int(progress.get("expires_in") or 0) // 60))
    return out


def run_onboarding(args, garmin_factory=None, bridge_factory=None, opener=None):
    """Recompute setup progress from evidence; the assistant presents it in its own words."""
    for report in args.user_reports:
        mark_onboarding(**{report + "_reported_at": int(time.time())})
    try:
        selection = services.load_preference(state_dir() / "services.json")
    except (OSError, ValueError):
        selection = None
    tz_name = (args.tz or os.environ.get("GARMIN_BRIEF_TZ") or (selection or {}).get("timezone") or "").strip()
    tz = timezone_or_utc(tz_name) if tz_name else dt.timezone.utc
    now = parse_now(args.now, tz)
    marks = onboarding.load_marks(state_dir())
    pairing = onboarding_pairing(args, opener)
    channel = args.channel or (selection or {}).get("channel")
    has_token = bool((getattr(args, "bridge_token", None) or os.environ.get("WRIST_BRIDGE_TOKEN") or "").strip()
                     or bridge_token_file(args).exists() or pairing or marks.get("paired_at"))
    channel = channel or ("watch" if has_token else "chat")

    bridge = (None, None)
    if channel == "watch":
        bridge = onboarding_bridge(args, bridge_factory)
    jobs = None
    if args.jobs:
        try:
            jobs = services.read_host_jobs(args.jobs)
        except (OSError, ValueError) as err:
            raise Outcome(EXIT_CONFIG, "error", str(err)) from None
    ver = _read_private(setup_card_file(args))

    def fmt_time(ts):
        return dt.datetime.fromtimestamp(ts, tz).isoformat(timespec="minutes")

    result = onboarding.build(
        channel=channel, once=args.once, garmin=onboarding_garmin(args, garmin_factory, opener), marks=marks,
        pairing=pairing, bridge=bridge, setup_card_ver=int(ver) if ver.isdigit() else None,
        selection=selection, jobs=jobs,
        gaps=services.service_gaps(selection, jobs) if jobs is not None else None,
        now_ts=int(now.timestamp()), fmt_time=fmt_time, token_kept=has_token,
    )
    # Remember what the watch showed, so a card that later expires from Bridge still counts.
    if channel == "watch" and bridge[0] is not None and pairing is None:
        done = {s["key"] for s in result["stages"] if s["state"] == "done"}
        mark_onboarding(test_card_seen_at=int(now.timestamp()) if "pair" in done else None,
                        first_card_seen_at=int(now.timestamp()) if "first_advice" in done else None)
    if bridge[1] and pairing is None:
        result["bridge_problem"] = bridge[1]
    return result


def run_setup(args, garmin_factory=None):
    """Persist unified setup config and emit the minimal declarative trigger list for this host tier."""
    path = state_dir() / "services.json"
    try:
        saved = services.load_preference(path)
    except ValueError:
        saved = None
    tz = _resolve_setup_tz(args, saved)
    now = parse_now(args.now, tz)
    if args.wake:
        parse_hhmm(args.wake, "--wake")
        wake, wake_source = args.wake.strip(), "explicit"
    else:
        inferred = _infer_wake_from_garmin(args, tz, now, garmin_factory=garmin_factory)
        if inferred is not None:
            wake, wake_source = inferred, "garmin_median_14d"
        else:
            wake, wake_source = services.DEFAULT_WAKE, "default"
    # Re-running setup keeps saved bedtime and evening choices that this run does not name.
    saved_sched = (saved or {}).get("schedule") or {}
    buffer_min = args.buffer if args.buffer is not None else saved_sched.get("buffer_min", services.DEFAULT_BUFFER_MIN)
    lead_min = args.lead if args.lead is not None else saved_sched.get("lead_min", services.DEFAULT_LEAD_MIN)
    evening_at = (args.evening_at or saved_sched.get("evening_at") or services.DEFAULT_EVENING_AT).strip()
    parse_hhmm(evening_at, "--evening-at")
    enabled = list(dict.fromkeys(
        args.services if args.services else (
            services.WATCH_DEFAULT_SERVICES if args.channel == "watch" else services.CHAT_DEFAULT_SERVICES
        )
    ))
    plan_path = args.plan or (saved or {}).get("plan_path") or os.environ.get("GARMIN_COACH_PLAN") or None
    config = {
        "channel": args.channel,
        "timezone": str(tz),
        "services": enabled,
        "trigger_tier": args.trigger,
        "schedule": {
            "wake": wake,
            "wake_source": wake_source,
            "buffer_min": buffer_min,
            "lead_min": lead_min,
            "evening_at": evening_at,
        },
        **({"plan_path": plan_path} if plan_path else {}),
    }
    local_fs_ok = True
    try:
        write_private(path, config)
    except OSError:
        local_fs_ok = False
    triggers = services.build_trigger_plan(args.channel, enabled, args.trigger, wake=wake, evening_at=evening_at,
                                           timezone=str(tz), buffer_min=buffer_min, lead_min=lead_min,
                                           plan=plan_path)
    return {
        "kind": "setup_plan",
        "status": "ok",
        "capabilities": {
            "trigger_tier": args.trigger,
            "local_fs_ok": local_fs_ok,
        },
        "config": config,
        "required_triggers": triggers,
    }


def _run_bedtime_step(args, tz, now, channel, wake, buffer_min, lead_min, garmin_factory, bridge_factory):
    sub_args = _build_slot_args(
        args, "bedtime", tz_name=str(tz), post=(channel == "watch"),
        wake=wake, buffer_min=buffer_min, lead_min=lead_min,
    )
    try:
        facts = (run_post(sub_args, tz, now, garmin_factory=garmin_factory, bridge_factory=bridge_factory)
                 if channel == "watch"
                 else run(sub_args, garmin_factory=garmin_factory, bridge_factory=bridge_factory))
    except Outcome as err:
        if err.code in (EXIT_DONE, EXIT_LATER):
            return {"step": "bedtime", "result": err.status, "reason": err.reason}
        raise
    bridge_info = facts.get("bridge") or {}
    return {
        "step": "bedtime",
        "result": bridge_info.get("action") or facts.get("status", "ready"),
        **({"ver": bridge_info["ver"]} if bridge_info.get("ver") is not None else {}),
        **({"in_bed_by": facts["in_bed_by"]} if facts.get("in_bed_by") is not None else {}),
        **({"remind_at": facts["remind_at"]} if facts.get("remind_at") is not None else {}),
    }


def _run_activity_step(args, tz, now, channel, plan_path, garmin_factory, bridge_factory):
    sub_args = _build_slot_args(
        args, "activity", tz_name=str(tz), post=(channel == "watch"),
        plan=plan_path, preview=True,
    )
    try:
        facts = (run_post(sub_args, tz, now, garmin_factory=garmin_factory, bridge_factory=bridge_factory)
                 if channel == "watch"
                 else run(sub_args, garmin_factory=garmin_factory, bridge_factory=bridge_factory))
    except Outcome as err:
        if err.code in (EXIT_DONE, EXIT_LATER):
            return {"step": "activity", "result": err.status, "reason": err.reason}, None
        raise
    activity_id = (facts.get("activity") or {}).get("id")
    if channel == "watch":
        task = {
            "task_kind": "activity_card",
            "activity_id": activity_id,
            "remaining_activities": facts.get("remaining_activities", 0),
            "evidence": facts,
            "submit_hint": f"python3 scripts/brief.py activity --post --activity-id {activity_id} --coach-detail <TEXT>",
            "skip_hint": f"python3 scripts/brief.py activity --post --activity-id {activity_id} --record-only",
        }
    else:
        task = {
            "task_kind": "activity_chat",
            "activity_id": activity_id,
            "remaining_activities": facts.get("remaining_activities", 0),
            "evidence": facts,
            "submit_hint": f"python3 scripts/brief.py activity --activity-id {activity_id}",
        }
    return {"step": "activity", "result": "awaiting_agent", "activity_id": activity_id}, task


def _run_refresh_step(args, tz, now, channel, plan_path, garmin_factory, bridge_factory):
    """Read the facts for a quiet rewrite of today's morning card (step goal reached)."""
    if channel != "watch":
        return {"step": "morning_refresh", "result": "ignored", "reason": "a refresh revises the watch card"}, None
    sub_args = _build_slot_args(args, "morning", tz_name=str(tz), post=False, plan=plan_path)
    sub_args.refresh = True
    try:
        facts = run_refresh(sub_args, tz, now, garmin_factory=garmin_factory, bridge_factory=bridge_factory)
    except Outcome as err:
        if err.code in (EXIT_DONE, EXIT_LATER):
            return {"step": "morning_refresh", "result": err.status, "reason": err.reason}, None
        raise
    task = {
        "task_kind": "morning_refresh",
        "command": "python3 scripts/brief.py morning --refresh",
        "evidence": facts,
        "submit_hint": ("python3 scripts/brief.py morning --refresh --post --coach-detail <TEXT> "
                        "(--sub <TEXT> | --suggest ACTIVITY MINUTES) [--headline <TEXT>] [--state push|easy|rest]"),
    }
    return {"step": "morning_refresh", "result": "awaiting_agent"}, task


def _run_morning_flow(args, tz, now, *, slot_label, reason, channel, enabled, trigger_tier,
                      wake, buffer_min, lead_min, plan_path, garmin_factory, bridge_factory):
    actions = []
    bedtime_enabled = "bedtime" in enabled
    sub_args = _build_slot_args(
        args, "morning", tz_name=str(tz), post=(channel == "watch"),
        plan=plan_path, host_jobs=getattr(args, "host_jobs", None),
    )
    try:
        facts = (run_post(sub_args, tz, now, garmin_factory=garmin_factory, bridge_factory=bridge_factory)
                 if channel == "watch"
                 else run(sub_args, garmin_factory=garmin_factory, bridge_factory=bridge_factory))
    except Outcome as err:
        if err.code == EXIT_LATER:
            actions.append({"step": "morning", "result": err.status, "reason": err.reason})
            retry_at = None
            recheck = (err.details.get("bridge") or {}).get("recheck_at") or []
            if trigger_tier == "timer" and recheck:
                retry_at = dt.datetime.fromtimestamp(recheck[0], tz).isoformat()
            return {
                "kind": "run_result",
                "slot": slot_label,
                **({"reason": reason} if reason else {}),
                "status": "done",
                "actions_taken": actions,
                "retry_at": retry_at,
            }
        if err.code == EXIT_DONE:
            actions.append({"step": "morning", "result": err.status, "reason": err.reason})
            if err.status == "sleep_missing" and bedtime_enabled and channel == "watch":
                actions.append(_run_bedtime_step(args, tz, now, channel, wake, buffer_min, lead_min,
                                                 garmin_factory, bridge_factory))
            return {
                "kind": "run_result",
                "slot": slot_label,
                **({"reason": reason} if reason else {}),
                "status": "done",
                "actions_taken": actions,
                "retry_at": None,
            }
        raise

    if channel == "watch":
        if facts.get("status") == "published":
            ver = (facts.get("bridge") or {}).get("ver")
            actions.append({"step": "morning", "result": "published", **({"ver": ver} if ver is not None else {})})
            if bedtime_enabled:
                actions.append(_run_bedtime_step(args, tz, now, channel, wake, buffer_min, lead_min,
                                                 garmin_factory, bridge_factory))
            return {
                "kind": "run_result",
                "slot": slot_label,
                **({"reason": reason} if reason else {}),
                "status": "done",
                "actions_taken": actions,
                "retry_at": None,
            }
        actions.append({"step": "morning", "result": "awaiting_agent"})
        task = {
            "task_kind": "morning_card",
            "evidence": facts,
            "submit_hint": (
                "python3 scripts/brief.py morning --post --coach-detail <TEXT> "
                "(--headline <TEXT> | --recovery-score N) (--sub <TEXT> | --suggest ACTIVITY MINUTES)"
            ),
        }
        return {
            "kind": "run_result",
            "slot": slot_label,
            **({"reason": reason} if reason else {}),
            "status": "needs_agent",
            "actions_taken": actions,
            "tasks": [task],
            # Repeat this run's choices so the follow-up works on a host without the saved setup.
            "follow_up": services.run_command("morning", channel, str(tz), wake, buffer_min, lead_min,
                                              getattr(args, "plan", None), trigger_tier, enabled)
                         if bedtime_enabled else None,
            "retry_at": None,
        }

    # Chat mode
    if facts.get("status") == "awaiting_data":
        actions.append({"step": "morning", "result": "awaiting_data"})
        return {
            "kind": "run_result",
            "slot": slot_label,
            "status": "done",
            "actions_taken": actions,
            "retry_at": None,
        }
    actions.append({"step": "morning", "result": "ready"})
    return {
        "kind": "run_result",
        "slot": slot_label,
        "status": "needs_agent",
        "actions_taken": actions,
        "tasks": [{"task_kind": "morning_chat", "evidence": facts}],
        "retry_at": None,
    }


def run_slot(args, garmin_factory=None, bridge_factory=None):
    """Single deterministic entrypoint for morning, evening, and webhook runs."""
    if args.slot == "webhook":
        reason = _read_webhook_reason(args)
        if reason == "ping":
            return {
                "kind": "run_result",
                "slot": "webhook",
                "reason": "ping",
                "status": "done",
                "pong": True,
                "actions_taken": [{"step": "webhook", "result": "pong"}],
                "retry_at": None,
            }
        if reason not in ("morning_awaiting_sleep", "activity_completed", "step_goal"):
            return {
                "kind": "run_result",
                "slot": "webhook",
                "reason": reason,
                "status": "done",
                "actions_taken": [{"step": "webhook", "result": "ignored"}],
                "retry_at": None,
            }
    else:
        reason = None

    path = state_dir() / "services.json"
    try:
        saved = services.load_preference(path)
    except ValueError:
        saved = None
    tz = _resolve_setup_tz(args, saved)
    now = parse_now(args.now, tz)
    channel = run_channel(args, saved)
    # A job runs with the options its command carries, like --channel and --wake; the saved setup
    # fills in only what the command leaves out. setup and teardown print the commands to apply.
    enabled = set(args.services or (saved or {}).get("services") or (
        services.WATCH_DEFAULT_SERVICES if channel == "watch" else services.CHAT_DEFAULT_SERVICES
    ))
    sched = (saved or {}).get("schedule") or {}
    wake = args.wake or sched.get("wake")
    buffer_min = args.buffer if args.buffer is not None else sched.get("buffer_min", services.DEFAULT_BUFFER_MIN)
    lead_min = args.lead if args.lead is not None else sched.get("lead_min", services.DEFAULT_LEAD_MIN)
    plan_path = args.plan or (saved or {}).get("plan_path") or os.environ.get("GARMIN_COACH_PLAN") or None
    trigger_tier = args.trigger or (saved or {}).get("trigger_tier")
    if trigger_tier is None:
        # Every job `setup` prints passes --trigger; a run with neither it nor a saved setup is not one.
        raise Outcome(EXIT_CONFIG, "error",
                      "no trigger tier: run `brief.py setup` and make the host jobs match its required_triggers")

    wanted = "morning" if (args.slot == "morning" or reason in ("morning_awaiting_sleep", "step_goal")) else (
        "activity" if reason == "activity_completed" else None)
    if wanted and wanted not in enabled:
        # A shared job or webhook can outlive a stopped service; do nothing for it.
        return {
            "kind": "run_result",
            "slot": args.slot,
            **({"reason": reason} if reason else {}),
            "status": "done",
            "actions_taken": [{"step": wanted, "result": "disabled"}],
            "retry_at": None,
        }

    if args.slot == "morning" or reason == "morning_awaiting_sleep":
        return _run_morning_flow(
            args, tz, now, slot_label=args.slot, reason=reason, channel=channel,
            enabled=enabled, trigger_tier=trigger_tier, wake=wake, buffer_min=buffer_min,
            lead_min=lead_min, plan_path=plan_path, garmin_factory=garmin_factory,
            bridge_factory=bridge_factory,
        )

    if reason == "step_goal":
        step, task = _run_refresh_step(args, tz, now, channel, plan_path, garmin_factory, bridge_factory)
        result = {
            "kind": "run_result",
            "slot": "webhook",
            "reason": "step_goal",
            "status": "needs_agent" if task else "done",
            "actions_taken": [step],
            "retry_at": None,
        }
        if task:
            result["tasks"] = [task]
        return result

    if reason == "activity_completed":
        step, task = _run_activity_step(args, tz, now, channel, plan_path, garmin_factory, bridge_factory)
        result = {
            "kind": "run_result",
            "slot": "webhook",
            "reason": "activity_completed",
            "status": "needs_agent" if task else "done",
            "actions_taken": [step],
            "retry_at": None,
        }
        if task:
            result["tasks"] = [task]
        return result

    # Evening slot: always run bedtime first so a missing activity never skips the bedtime card,
    # and a failed bedtime card never skips the activity review.
    actions = []
    bedtime_error = None
    if "bedtime" in enabled:
        try:
            actions.append(_run_bedtime_step(args, tz, now, channel, wake, buffer_min, lead_min,
                                             garmin_factory, bridge_factory))
        except Outcome as err:
            bedtime_error = err
            actions.append({"step": "bedtime", "result": "error", "exit_code": err.code, "reason": err.reason})
    task = None
    if "activity" in enabled:
        step, task = _run_activity_step(args, tz, now, channel, plan_path, garmin_factory, bridge_factory)
        actions.append(step)
    if bedtime_error is not None and task is None:
        # Nothing is left for the agent, so exit with the bedtime failure and show every step taken.
        raise Outcome(bedtime_error.code, bedtime_error.status, bedtime_error.reason,
                      details={**bedtime_error.details, "slot": "evening", "actions_taken": actions},
                      report=bedtime_error.report)
    result = {
        "kind": "run_result",
        "slot": "evening",
        "status": "needs_agent" if task else "done",
        "actions_taken": actions,
        "retry_at": None,
    }
    if task:
        result["tasks"] = [task]
    return result


def run_teardown(args, bridge_factory=None):
    """Disable selected or all services while preserving shared webhooks when still needed."""
    if not args.all and not args.service:
        raise Outcome(EXIT_CONFIG, "error", "pass --all or at least one --service NAME to teardown")
    path = state_dir() / "services.json"
    try:
        saved = services.load_preference(path)
    except ValueError:
        saved = None
    if saved is None and not args.all:
        # Without the saved selection the remaining services are unknown; guessing would remove
        # jobs and the Wrist Bridge webhook that the user keeps.
        raise Outcome(EXIT_CONFIG, "error",
                      "no saved setup on this machine: to keep some services, run setup again with them "
                      "and make the host jobs match its required_triggers; teardown --all stops everything")
    plan = services.teardown_selection(saved, remove_services=args.service, remove_all=args.all)
    triggers = []
    if saved is not None:
        if plan["remaining_services"]:
            updated = dict(saved, services=plan["remaining_services"])
            write_private(path, updated)
            # Kept jobs need the shorter --services list; a host without services.json
            # learns about the stopped service only from its job commands.
            sched = updated.get("schedule") or {}
            triggers = services.build_trigger_plan(
                updated["channel"], updated["services"], updated["trigger_tier"],
                wake=sched.get("wake", services.DEFAULT_WAKE),
                evening_at=sched.get("evening_at", services.DEFAULT_EVENING_AT),
                timezone=updated.get("timezone"), buffer_min=sched.get("buffer_min"),
                lead_min=sched.get("lead_min"), plan=updated.get("plan_path"))
        else:
            if path.exists():
                path.unlink()
            triggers = []
    webhook_action = "keep" if plan["webhook_still_needed"] else "not_configured"
    if not plan["webhook_still_needed"] and not args.keep_bridge_wake:
        try:
            res = make_bridge(args, bridge_factory).set_wake("", None)
            if isinstance(res, dict) and res.get("configured") is False:
                webhook_action = "removed"
            else:
                webhook_action = "remove_failed"
        except Outcome:
            webhook_action = "remove_skipped"
    elif not plan["webhook_still_needed"] and args.keep_bridge_wake:
        webhook_action = "remove_needed"
    result = {
        "kind": "teardown",
        "status": "ok",
        "removed_services": plan["removed_services"],
        "remaining_services": plan["remaining_services"],
        "webhook_still_needed": plan["webhook_still_needed"],
        "webhook_action": webhook_action,
        "host_slots_to_remove": plan["slots_to_remove"],
        "required_triggers": triggers,
    }
    if args.all and not getattr(args, "keep_pairing", False):
        result.update(remove_pairing(args, bridge_factory))
    return result


def remove_pairing(args, bridge_factory=None):
    """Unpair on Bridge and delete this machine's pairing and setup progress; the Garmin key stays.

    Every local token is tried: the Secrets token, the token file and a pending token the watch
    may already have claimed can belong to different pairings.
    """
    tokens = []
    for token in (os.environ.get("WRIST_BRIDGE_TOKEN", "").strip(), _read_private(bridge_token_file(args)),
                  _read_private(pending_token_file(args))):
        if token and token not in tokens:
            tokens.append(token)
    pairing = "no_token"
    if tokens:
        try:
            url = bridge_url_only(args)
        except Outcome as err:
            return {"pairing": "remove_failed", "local_files_removed": [], "pairing_error": err.reason}
        pairing = "already_removed"
        for token in tokens:
            client = bridge_factory() if bridge_factory is not None else BridgeClient(url, token)
            try:
                client.unpair()
                pairing = "removed"
            except Outcome as err:
                if err.code != EXIT_REFUSED:
                    # Keep the local tokens so a later `teardown --all` can retry the unpair.
                    return {"pairing": "remove_failed", "local_files_removed": [], "pairing_error": err.reason}
    removed = []
    for path in (bridge_token_file(args), pending_token_file(args), setup_card_file(args),
                 state_dir() / onboarding.MARKS_FILE):
        if path.exists():
            path.unlink()
            removed.append(path.name)
    out = {"pairing": pairing, "local_files_removed": removed}
    if os.environ.get("WRIST_BRIDGE_TOKEN", "").strip():
        out["secret_to_remove"] = "WRIST_BRIDGE_TOKEN"
    return out


def run(args, garmin_factory=None, bridge_factory=None, opener=None):
    if args.command == "onboarding":
        return run_onboarding(args, garmin_factory=garmin_factory, bridge_factory=bridge_factory, opener=opener)
    if args.command == "setup":
        result = run_setup(args, garmin_factory=garmin_factory)
        mark_onboarding(setup_saved_on=parse_now(args.now, timezone_or_utc(result["config"]["timezone"])).date().isoformat())
        return result
    if args.command == "run":
        result = run_slot(args, garmin_factory=garmin_factory, bridge_factory=bridge_factory)
        if getattr(args, "trigger", None):
            # Host jobs always pass --trigger; a completed one proves the schedule runs on its own.
            mark_onboarding(auto_run_at=int(time.time()))
        return result
    if args.command == "teardown":
        return run_teardown(args, bridge_factory=bridge_factory)
    if args.command == "services":
        try:
            return services.run(args, state_dir() / "services.json", write_private, timezone)
        except (OSError, ValueError) as err:
            raise Outcome(EXIT_CONFIG, "error", str(err)) from None
    if args.command == "wake":
        return configure_wake(args, bridge_factory)
    if args.command == "watch-status":
        tz = timezone(args) if args.tz or os.environ.get("GARMIN_BRIEF_TZ") else dt.timezone.utc
        status = paired_watch_status(make_bridge(args, bridge_factory))
        synced = status.get("last_sync_at")
        return {
            "kind": "watch_status",
            "paired": True,
            "watch_linked": onboarding.watch_linked(status),
            **wake_status_fields(status),
            **(watch_receipts(status) if args.receipts else {}),
            "app_version": status.get("app_version"),
            "last_sync_at": synced,
            "last_sync_local": dt.datetime.fromtimestamp(synced, tz).isoformat() if synced is not None else None,
        }
    if args.command == "pair" and not args.code:
        return run_pair(args, opener=opener or urllib.request.urlopen, bridge_factory=bridge_factory)
    if args.command == "pair":
        url = bridge_url_only(args)
        token = claim_pairing_code(url, args.code, opener=opener or urllib.request.urlopen,
                                   user_agent=bridge_user_agent(args))
        previous = unpair_previous(url, previous_token(args), token, opener=opener or urllib.request.urlopen,
                                   user_agent=bridge_user_agent(args))
        saved_path = write_private_text(bridge_token_file(args), token)
        setup_card_file(args).unlink(missing_ok=True)
        pending_token_file(args).unlink(missing_ok=True)
        mark_onboarding(reset=("paired_at", "test_card_ver", "test_card_seen_at", "first_card_seen_at"),
                        paired_at=int(time.time()))
        result = {
            "kind": "pair",
            "status": "paired",
            "bridge_url": url,
            "token_file": str(saved_path),
            "token_persistence": PAIR_PERSISTENCE_NOTE,
        }
        if previous is not None:
            result["previous_pairing"] = previous
        if getattr(args, "host", None):
            write_private_text(DEFAULT_AGENT_HOST_FILE, args.host)
            result["agent_host"] = args.host
        # The pairing is already claimed and saved; a failed setup card must not hide that.
        try:
            tz = pair_timezone(args)
            bridge = bridge_factory() if bridge_factory is not None else BridgeClient(url, token)
            setup = send_setup_card(bridge, parse_now(getattr(args, "now", None), tz), args)
        except Outcome as err:
            result.update({
                "setup_card": "failed",
                "setup_card_error": err.reason,
                "next_step": "Run `python3 scripts/brief.py check --bridge` to send the setup card before any other step.",
            })
            return result
        linked = onboarding.watch_linked(setup.pop("bridge_status", None))
        mark_onboarding(reset=("test_card_ver",), test_card_ver=setup["test_card_ver"])
        result.update({"setup_card": "sent", **setup, "watch_linked": linked,
                       "next_step": PAIR_NEXT_STEP.format(headline=setup["test_card_headline"])})
        return result
    if args.command == "coach":
        return run_coach(args, garmin_factory=garmin_factory)
    if args.command == "journal":
        try:
            return run_journal(args)
        except (journal.JournalError, OSError, UnicodeError) as err:
            raise Outcome(EXIT_CONFIG, "invalid_journal", str(err)) from None
    tz = timezone(args)
    now = parse_now(args.now, tz)
    if args.command == "check":
        fixture = os.environ.get("GARMIN_BRIEF_FIXTURE", "").strip()
        token = None
        if fixture:
            FixtureGarmin.from_path(fixture)
            key_source = "fixture"
        else:
            key_source = "env" if os.environ.get("GARMIN_PERSONAL_API_KEY", "").strip() else "file"
            # One real token exchange proves Garmin accepts the key; it also refreshes the token cache.
            token = bearer_token(api_key(args.key_file), opener=opener or urllib.request.urlopen, force=True)
        cached = {}
        state_path = None
        try:
            state_path = str(state_dir())
            cached = read_json(pathlib.Path(state_path) / "token.json") or {}
        except OSError:
            pass
        expires_at = jwt_expiry(token) if token else cached.get("expires_at", 0)
        result = {
            "kind": "check",
            "status": "ok",
            "timezone": str(tz),
            "key_source": key_source,
            "state_dir": state_path,
            "token_cached_hours_left": round(max(0, expires_at - time.time()) / 3600, 1),
        }
        if token or fixture:
            if token:
                result["key_verified"] = True
            mark_onboarding(garmin_verified_at=int(time.time()))
        if args.bridge:
            result.update(send_setup_card(make_bridge(args, bridge_factory), now, args))
            mark_onboarding(reset=("test_card_ver",), test_card_ver=result["test_card_ver"])
        return result

    if getattr(args, "withdraw", False):
        if (not args.post or args.preview or args.coach_detail or getattr(args, "hold", False)
                or getattr(args, "activity_id", None) is not None):
            raise Outcome(EXIT_CONFIG, "error", "--withdraw requires a separate final --post")
    if args.command == "morning":
        if args.full and not args.preview:
            raise Outcome(EXIT_CONFIG, "error", "--full requires morning --preview")
        if args.recovery_score is not None and not 0 <= args.recovery_score <= 100:
            raise Outcome(EXIT_CONFIG, "error", "--recovery-score must be between 0 and 100")
        if args.target_load is not None and not 0 <= args.target_load[0] <= args.target_load[1] <= 9999:
            raise Outcome(EXIT_CONFIG, "error", "--target-load requires an ordered range from 0 to 9999")
        if args.suggest is not None:
            if args.sub is not None:
                raise Outcome(EXIT_CONFIG, "error", "use either --sub or --suggest for the watch card's second line")
            activity_text, minutes = args.suggest[0].strip(), args.suggest[1].strip()
            span = SUGGEST_MINUTES.fullmatch(minutes)
            if not span or not 1 <= int(span[1]) <= int(span[2] or span[1]) <= 600:
                raise Outcome(EXIT_CONFIG, "error", "--suggest MINUTES must be N or LOW-HIGH between 1 and 600")
            if (not activity_text or not coach.is_printable_watch_text(activity_text)
                    or len(suggestion_sub(activity_text, minutes, "en")) > MAX_SUB):
                raise Outcome(EXIT_CONFIG, "error",
                              f"--suggest ACTIVITY and MINUTES must fit {MAX_SUB} printable BMP characters with the unit")
            zh_sub = suggestion_sub(activity_text, minutes, "zht")
            if coach._CHINESE_CHARS.search(activity_text) and len(zh_sub) > coach.face_limit(zh_sub, MAX_SUB):
                raise Outcome(EXIT_CONFIG, "error",
                              f"--suggest '{zh_sub}' is longer than {coach.FACE_SUB_CHINESE} characters, "
                              "the most the watch face shows at full size with Chinese; shorten ACTIVITY")
        if (args.recovery_score is not None or args.target_load is not None or args.suggest is not None
                or args.state is not None or args.headline is not None or args.sub is not None) and not args.coach_detail:
            raise Outcome(EXIT_CONFIG, "error", "publish score, state, headline, subtitle, and suggestion alongside the agent's final --coach-detail")
        for name, text, limit in (("--coach-detail", args.coach_detail, MAX_DETAIL),
                                  ("--coach-plan", args.coach_plan, MAX_PLAN),
                                  ("--headline", args.headline, MAX_HEADLINE),
                                  ("--sub", args.sub, MAX_SUB)):
            if text is not None and (not text.strip() or len(text.strip()) > limit
                                     or not coach.is_printable_watch_text(text)):
                raise Outcome(EXIT_CONFIG, "error", f"{name} requires 1–{limit} printable BMP characters")
            if text is not None and name in ("--coach-detail", "--coach-plan"):
                over = coach.reader_limit_error(name, text)
                if over:
                    raise Outcome(EXIT_CONFIG, "error", over)
            if text is not None and name in ("--headline", "--sub"):
                over = coach.face_line_error(name, text, limit)
                if over:
                    raise Outcome(EXIT_CONFIG, "error", over)
        if args.coach_detail is not None and (not args.post or args.hold or args.preview or args.text):
            raise Outcome(EXIT_CONFIG, "error", "--coach-detail requires a final morning --post")
        # The agent writes both face lines itself; the script never fills them from the detail.
        if args.coach_detail is not None and args.sub is None and args.suggest is None:
            raise Outcome(EXIT_CONFIG, "error",
                          "morning --post needs the face's second line: --sub TEXT or --suggest ACTIVITY MINUTES")
        if (args.coach_detail is not None and not args.refresh and args.headline is None
                and args.recovery_score is None):
            raise Outcome(EXIT_CONFIG, "error",
                          "morning --post needs the face headline: --headline TEXT (today's conclusion) "
                          "or --recovery-score N")
        if args.coach_plan is not None and not args.coach_detail:
            raise Outcome(EXIT_CONFIG, "error", "--coach-plan requires --coach-detail")
    if args.command == "activity" and args.coach_plan is not None:
        if not args.coach_detail:
            raise Outcome(EXIT_CONFIG, "error", "--coach-plan requires a final --coach-detail")
        if (not args.coach_plan.strip() or len(args.coach_plan.strip()) > MAX_PLAN
                or not coach.is_printable_watch_text(args.coach_plan)):
            raise Outcome(EXIT_CONFIG, "error", "--coach-plan requires 1–72 printable BMP characters including the label and time")
        over = coach.reader_limit_error("--coach-plan", args.coach_plan)
        if over:
            raise Outcome(EXIT_CONFIG, "error", over)
    if args.command == "activity" and args.night_action and not args.coach_detail:
        raise Outcome(EXIT_CONFIG, "error", "--night-action requires a final --coach-detail")
    if args.command == "activity" and args.record_only:
        if not args.post or not args.activity_id or args.preview or args.withdraw or args.coach_detail is not None:
            raise Outcome(EXIT_CONFIG, "error", "--record-only requires --post and --activity-id as a separate final action")
    if args.command == "activity" and (args.preview or args.activity_id is not None or args.coach_detail is not None):
        if args.force or args.text:
            raise Outcome(EXIT_CONFIG, "error", "activity review cannot use --force or --text")
        if args.activity_id is not None and not re.fullmatch(r"[1-9][0-9]*", args.activity_id):
            raise Outcome(EXIT_CONFIG, "error", "--activity-id must be a positive Garmin activity ID")
        if args.coach_detail is not None:
            detail = args.coach_detail.strip()
            if args.preview or not args.post or not args.activity_id:
                raise Outcome(EXIT_CONFIG, "error", "--coach-detail requires --activity-id and a final post")
            if not detail or len(detail) > MAX_DETAIL or not coach.is_printable_watch_text(args.coach_detail):
                raise Outcome(EXIT_CONFIG, "error", "--coach-detail requires 1–120 printable BMP characters")
            over = coach.reader_limit_error("--coach-detail", detail)
            if over:
                raise Outcome(EXIT_CONFIG, "error", over)
    if args.command == "morning" and args.refresh:
        if args.preview or args.full or args.hold or args.withdraw or args.force or args.text:
            raise Outcome(EXIT_CONFIG, "error",
                          "--refresh cannot be combined with --preview, --hold, --withdraw, --force or --text")
        if args.post and not args.coach_detail:
            raise Outcome(EXIT_CONFIG, "error", "morning --refresh --post requires the revised --coach-detail")
        return run_refresh(args, tz, now, garmin_factory=garmin_factory, bridge_factory=bridge_factory)
    if args.command == "morning" and args.preview:
        if args.post or args.hold or args.force:
            raise Outcome(EXIT_CONFIG, "error", "--preview cannot be combined with --post, --hold or --force")
        garmin = make_garmin(args, garmin_factory)
        facts = morning(garmin, tz, now, {}, force=True)
        facts["planned_sessions"] = coach.find_today_sessions(load_optional_plan(args), facts["date"])
        j_signals = optional_journal_signals(args, now.date())
        if j_signals is not None:
            facts["journal_signals"] = j_signals
        mark_onboarding(first_summary_at=int(time.time()))
        return facts
    if args.command == "bedtime" and args.preview:
        if args.post or args.force:
            raise Outcome(EXIT_CONFIG, "error", "bedtime preview cannot publish or replace a card")
        return bedtime(make_garmin(args, garmin_factory), tz, now, args.wake, args.buffer,
                       args.lead, {}, force=False, post=True)
    if getattr(args, "hold", False) and not args.post:
        raise Outcome(EXIT_CONFIG, "error", "--hold requires morning --post")
    if getattr(args, "post", False):
        return run_post(args, tz, now, garmin_factory=garmin_factory, bridge_factory=bridge_factory)

    garmin = make_garmin(args, garmin_factory)
    if args.command == "activity":
        try:
            return local_activity(args, garmin, tz, now)
        except (sqlite3.Error, OSError):
            raise Outcome(EXIT_CONFIG, "error", "cannot access private activity receipts; check the state directory") from None
    marker = state_dir() / "sent.json"
    state = read_json(marker) or {}
    if args.command == "morning":
        plan = load_optional_plan(args)
        facts = morning(garmin, tz, now, state, args.force, withhold=False)
        facts["planned_sessions"] = coach.find_today_sessions(plan, facts["date"])
        # Same wait as the watch card: a usual wearer gets no brief without last night's sleep.
        if facts["overnight_upload_pending"] and usual_wearer(facts["sleep"]["recorded_prev_7"]):
            if not morning_window_closed(now, tz, now.date()):
                facts["status"] = "awaiting_data"
                return withhold_partial_readings(facts)
            state["morning"] = facts["date"]
            write_private(marker, state)
            raise Outcome(EXIT_DONE, "sleep_missing",
                          f"last night's sleep did not reach Garmin before {SLEEP_WAIT_HOUR}:00; no morning brief today")
        # Readings withheld below still count as data having arrived, as before.
        evidence = (facts["sleep"]["minutes"], facts["sleep"]["end"], facts["hrv"]["last_night"],
                    facts["resting_hr"]["today"], facts["respiration"]["last_night"], facts["spo2_avg_sleep"],
                    facts["body_battery"]["now"])
        withhold_partial_readings(facts)
        if not any(value is not None for value in evidence) and not (facts["yesterday_activities"] or facts["planned_sessions"]):
            facts["status"] = "awaiting_data"
            return facts
        state["morning"] = facts["date"]
    elif args.command == "bedtime":
        facts = bedtime(garmin, tz, now, args.wake, args.buffer, args.lead, state, args.force)
        state["bedtime"] = facts["night_of"]
    write_private(marker, state)
    return facts


def main(argv=None, garmin_factory=None, bridge_factory=None, opener=None):
    args = parse_args(sys.argv[1:] if argv is None else argv)
    try:
        facts = run(args, garmin_factory=garmin_factory, bridge_factory=bridge_factory, opener=opener)
    except Outcome as outcome:
        if (outcome.report and opener is None and bridge_factory is None and garmin_factory is None
                and uses_bridge(args)):
            report_failure(args, outcome.report)
        print(json.dumps({"status": outcome.status, "reason": outcome.reason, **outcome.details}, ensure_ascii=False))
        return outcome.code
    print(render_text(facts) if getattr(args, "text", False) else json.dumps(facts, ensure_ascii=False, indent=2))
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
