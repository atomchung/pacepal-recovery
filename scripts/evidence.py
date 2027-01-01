"""Dated evidence from Garmin readings: morning, bedtime, activities and the wait for sleep."""
from __future__ import annotations

import datetime as dt
import math
import os
import pathlib
import re
import statistics
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import apple_health
import coach
import errors
import journal
import journal_changes
import onboarding
import readings
import recovery_score
import services
import state
import weekly_review
import weekly_report
from errors import done, later
from garmin_client import activity_local_date, activity_type_key, fetch_activities_range, nights_list, normalize_activity


# A usual wearer's morning card waits until last night's sleep reaches Garmin, at most until local
# SLEEP_WAIT_HOUR:00 of that date, and there is none after that hour. An empty night in Garmin
# (no_overnight_data) ends the wait earlier: the card goes out without the sleep.
# The morning window closes WAIT_CUTOFF_MARGIN_SECONDS early, so a run never reports a cutoff that
# Bridge would reject as already passed. A usual wearer recorded sleep on at least SLEEP_USUAL_NIGHTS
# of the 7 nights before last night; an empty sleep history counts as none. Everyone else gets the
# card without sleep right away.
SLEEP_WAIT_HOUR = 18

SLEEP_USUAL_NIGHTS = 4

# A night is empty when Garmin has heart rate from after these local hours and none during them: nothing
# was worn, or the device worn at night has not synced yet.
NIGHT_HOURS = (1, 5)

# Garmin can receive the morning's heart rate before the night's, so an empty night there settles
# nothing at first sight: a scheduled morning keeps waiting, with a recheck UNWORN_WAIT_MINUTES after a
# run first saw it. Any run from UNWORN_SETTLE_MINUTES on settles it, so a fixed check that comes
# a little earlier (the cron tier's second one, 75 minutes after the first) does not wait for the next.
UNWORN_WAIT_MINUTES = 90
UNWORN_SETTLE_MINUTES = 70
EMPTY_NIGHT_FILE = "empty-night.json"
# The reason the wait's check-in carries. Wrist Bridge keeps it with its time, so a run on a fresh machine
# knows when the empty night was first seen.
EMPTY_NIGHT_REASON = "sleep_not_synced"
# The recheck that settles it has to leave time before the window closes for a hook's poll, its one repeat
# 15 minutes later when the first run broke off, and that run's start.
UNWORN_LAST_START_SECONDS = 30 * 60

# After advice went out without last night's sleep: minutes until each look for a sleep that came late.
LATE_SLEEP_RECHECK_MIN = (30, 90, 180, 300)

WAIT_CUTOFF_MARGIN_SECONDS = 300

# The one sleep read covers last night and the SLEEP_READ_NIGHTS before it (the bedtime read uses the
# same 14-date window); usual wake time comes from the recorded nights in it.
SLEEP_READ_NIGHTS = 13

# Tonight's bedtime. The wake time comes from the first source that has one (bedtime_wake); the usual
# wake is the median of the same kind of day (weekday or weekend) when at least WAKE_KIND_MIN_NIGHTS of
# the recorded nights are of that kind. Garmin's sleep need for tonight counts unless it is more than
# NEED_DROP_MINUTES below the median need of the last NEED_MEDIAN_NIGHTS recorded nights (needing at
# least NEED_MEDIAN_MIN_NIGHTS of them). The in-bed time is at most HABIT_CAP_MINUTES earlier than
# the usual sleep start; the sleep that leaves out is the shortfall.
WAKE_KIND_MIN_NIGHTS = 3
NEED_MEDIAN_NIGHTS = 14
NEED_MEDIAN_MIN_NIGHTS = 5
NEED_DROP_MINUTES = 45
HABIT_CAP_MINUTES = 60
NOW_CARD_MINUTES = 30
WAKE_OVERRIDE_FILE = "bedtime-wake.json"
# Saved setup wake times that Garmin or a default supplied: they time the morning run and do not size the night.
UNCONFIRMED_WAKE_SOURCES = ("garmin_median_14d", "default")
WEEKDAY_NAMES = ("MONDAY", "TUESDAY", "WEDNESDAY", "THURSDAY", "FRIDAY", "SATURDAY", "SUNDAY")

# Last night against the user's own range, the way Apple Watch Vitals, Oura Symptom Radar and Garmin
# Health Status flag a night. DEVIATION_SIGNAL readings outside their range at once is the signal the
# cards and the daily questions act on; one alone is most often a short night.
RHR_RISE_BPM = 5
RESPIRATION_RISE_BRPM = 1.0
SLEEP_DROP_MINUTES = 90
DEVIATION_SIGNAL = 2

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
        raise errors.BriefError(errors.CONFIG, f"{option} must be HH:MM") from None

def parse_now(text, tz):
    if not text:
        return dt.datetime.now(tz)
    normalized = text[:-1] + "+00:00" if isinstance(text, str) and text.endswith("Z") else text
    try:
        parsed = dt.datetime.fromisoformat(normalized)
    except (TypeError, ValueError):
        raise errors.BriefError(errors.CONFIG, "--now must be an ISO datetime") from None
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

def need_minutes(night, key="sleepNeed"):
    need = (night or {}).get(key) or {}
    return need.get("actual") or need.get("baseline")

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

def overnight_deviation(sleep, hrv, rhr, resp, usual_sleep_minutes):
    """Last night's readings outside the user's own range; None without a recorded night.

    Without a recorded night Garmin's resting heart rate comes from the day and reads high. HRV uses
    Garmin's own balanced range, the others last week's nights. `checked` names the readings that had
    a range to compare with."""
    if not sleep.get("minutes"):
        return None
    checked, outside = [], []
    if rhr.get("today") is not None and rhr.get("avg_7d") is not None:
        checked.append("resting_hr")
        if rhr["today"] >= rhr["avg_7d"] + RHR_RISE_BPM:
            outside.append({"reading": "resting_hr", "value": rhr["today"], "usual": rhr["avg_7d"]})
    if hrv.get("last_night") is not None and hrv.get("balanced_low") is not None:
        checked.append("hrv")
        if hrv["last_night"] < hrv["balanced_low"]:
            outside.append({"reading": "hrv", "value": hrv["last_night"], "usual_low": hrv["balanced_low"],
                            "usual_high": hrv.get("balanced_high")})
    if resp.get("last_night") is not None and resp.get("avg_prev_7") is not None:
        checked.append("respiration")
        if resp["last_night"] >= resp["avg_prev_7"] + RESPIRATION_RISE_BRPM:
            outside.append({"reading": "respiration", "value": resp["last_night"], "usual": resp["avg_prev_7"]})
    if usual_sleep_minutes is not None:
        checked.append("sleep")
        if sleep["minutes"] <= usual_sleep_minutes - SLEEP_DROP_MINUTES:
            outside.append({"reading": "sleep", "value": sleep["minutes"], "usual": usual_sleep_minutes})
    return {"count": len(outside), "outside": outside, "checked": checked}

def fetch_morning_activities(garmin, tz, now, *, return_raw=False):
    """One read of yesterday and today: yesterday's activities, and today's finished before now.

    A failed read returns no activities and complete False, so it never reads as a day without
    workouts; a refused key is raised, so the run stops with the auth error."""
    today = now.date().isoformat()
    yesterday = (now.date() - dt.timedelta(days=1)).isoformat()
    try:
        items, complete = fetch_activities_range(garmin, yesterday, today)
    except errors.BriefError as err:
        if err.kind == errors.AUTH:
            raise
        empty = ([], None, False, [])
        return (*empty, []) if return_raw else empty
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
    result = (matched, total_minutes if complete or matched else None, complete, done_today)
    return (*result, items) if return_raw else result

def personal_training_load(garmin, today, yesterday_activities, yesterday_complete, keep=None):
    """Compare measured activity loads with the athlete's preceding 28 days; keep, a list, receives
    the activities of a complete read."""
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
    except errors.BriefError as err:
        if err.kind == errors.AUTH:
            raise
        return result
    if not complete:
        return result
    if keep is not None:
        keep.extend(items)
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
    if result["yesterday_load"] is not None:
        # Sums of the measured loads, yesterday included: the last 7 days, and the weekly average of 28.
        def since(days_back):
            first = (today - dt.timedelta(days=days_back)).isoformat()
            return sum(v for day, values in days.items() if day >= first for v in values if measured(v))
        result["load_7_days"] = round(result["yesterday_load"] + since(7), 1)
        result["load_weekly_28_days"] = round((result["yesterday_load"] + since(28)) / 4, 1)
    return result

def load_plan(path=None):
    """The coach plan from `path` (must exist) or GARMIN_COACH_PLAN (skipped when missing), else None."""
    explicit = (path or "").strip()
    chosen = explicit or os.environ.get("GARMIN_COACH_PLAN", "").strip()
    if not chosen:
        return None
    p = pathlib.Path(chosen).expanduser()
    if not p.exists():
        if explicit:
            raise errors.BriefError(errors.CONFIG, f"plan file not found: {p}")
        return None
    try:
        plan = coach.load_plan_file(p)
    except (OSError, ValueError) as err:
        raise errors.BriefError(errors.CONFIG, f"invalid plan file {p}: {err}") from None
    validation = coach.validate_plan(plan)
    if not validation["valid"]:
        raise errors.BriefError(errors.CONFIG, "invalid plan: " + "; ".join(validation["errors"]),
                                details={"plan_errors": validation["errors"]})
    return plan

def previous_week(today):
    """The 7 calendar dates before last night's date."""
    return {(today - dt.timedelta(days=d)).isoformat() for d in range(1, 8)}

def recorded_prev_7(nights, today):
    """Distinct nights with recorded sleep among the 7 before `today` (0 for an empty sleep history)."""
    week = previous_week(today)
    return len({n["calendarDate"] for n in nights if n["calendarDate"] in week and n.get("sleepTimeSeconds")})

def usual_wake_minutes(nights, today, limit=14, *, same_kind_as=None):
    """Median sleep end, as minutes after midnight, of up to `limit` recorded nights before `today`.

    same_kind_as: a date; the median is over the nights whose wake date is a weekday (Mon-Fri) when
    that date is one, or a weekend day (Sat-Sun) when it is one, unless fewer than
    WAKE_KIND_MIN_NIGHTS nights are of that kind, which falls back to all of them."""
    recorded = recent_recorded_nights(nights, today, limit)
    if same_kind_as is not None:
        weekend = same_kind_as.weekday() >= 5
        kind = [n for n in recorded if (dt.date.fromisoformat(n["calendarDate"]).weekday() >= 5) == weekend]
        if len(kind) >= WAKE_KIND_MIN_NIGHTS:
            recorded = kind
    ends = [wall_clock(n["sleepEndTimestampLocal"]) for n in recorded]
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

def watch_was_worn(status_data, target_date):
    """Whether the watch says it was worn last night, so its sleep is still to come.

    Its no is not used: it speaks for that watch only, and the night may be on another Garmin device
    that has not synced yet."""
    wait = (status_data or {}).get("morning_wait")
    return isinstance(wait, dict) and wait.get("for_date") == target_date and wait.get("night_worn") is True

def night_missing_from_heart_rate(heart, tz, today):
    """True when Garmin's heart rate series for `today` goes on past the night with no reading in it.

    Without a later reading the watch may simply not have synced, which proves nothing."""
    start, end = (dt.datetime.combine(today, dt.time(hour), tzinfo=tz).timestamp() * 1000 for hour in NIGHT_HOURS)
    read_at = [row[0] for row in heart.get("heartRateValues") or []
               if isinstance(row, list) and len(row) > 1 and type(row[0]) in (int, float) and row[1] is not None]
    return any(t >= end for t in read_at) and not any(start <= t < end for t in read_at)

def no_overnight_data(garmin, tz, today, status_data=None):
    """Whether last night shows no data right now in Garmin's heart rate, unless the watch was worn.

    For a reading the user asks for. A scheduled morning uses night_off_wrist, which gives a night still
    on its way to Garmin time to arrive."""
    return garmin_night_empty(garmin, tz, today, status_data) is True

def garmin_night_empty(garmin, tz, today, status_data=None):
    """no_overnight_data's answer, or None when Garmin's heart rate cannot be read."""
    if watch_was_worn(status_data, today.isoformat()):
        return False
    try:
        heart = garmin.heart_rate(today.isoformat())
    except errors.BriefError:
        return None  # cannot tell, so the card waits and the wait still gets reported
    return night_missing_from_heart_rate(dated_reading(heart, today), tz, today)

def night_off_wrist(garmin, tz, now, status_data=None):
    """(source, settle_at) for a scheduled morning without last night's sleep.

    source: "garmin" when the card goes out without the sleep, which may still come (late_sleep_times),
    else None and the card waits. settle_at: the Unix time an empty night in Garmin settles, while that
    is still open."""
    today = now.date()
    if watch_was_worn(status_data, today.isoformat()):
        return None, None
    reported = empty_night_reported_at(status_data, today)
    empty = garmin_night_empty(garmin, tz, today)
    # One failed read does not undo the empty night an earlier run saw and reported.
    if empty is False or (empty is None and reported is None):
        return None, None
    now_ts = int(now.timestamp())
    first_seen = min(empty_night_seen_at(today, now_ts), now_ts if reported is None else reported)
    settle_at = first_seen + UNWORN_WAIT_MINUTES * 60
    closes = sleep_cutoff(today, tz) - WAIT_CUTOFF_MARGIN_SECONDS
    if now_ts - first_seen >= UNWORN_SETTLE_MINUTES * 60 or settle_at > closes - UNWORN_LAST_START_SECONDS:
        return "garmin", None  # waited long enough, or waiting on would leave the day without a card
    return None, settle_at

def late_sleep_times(now, tz):
    """When to look again for a night that had not arrived when today's advice went out (Unix seconds)."""
    closes = sleep_cutoff(now.date(), tz) - WAIT_CUTOFF_MARGIN_SECONDS - UNWORN_LAST_START_SECONDS
    times = [int(now.timestamp()) + minutes * 60 for minutes in LATE_SLEEP_RECHECK_MIN]
    return [when for when in times if when <= closes]

def empty_night_reported_at(status_data, today):
    """When a run reported this date's empty night to Wrist Bridge, while that wait is open; else None."""
    checkin = ((status_data or {}).get("checkins") or {}).get("morning")
    if (not isinstance(checkin, dict) or checkin.get("for_date") != today.isoformat()
            or checkin.get("result") != "awaiting_sleep" or checkin.get("reason") != EMPTY_NIGHT_REASON):
        return None
    return checkin.get("at") if type(checkin.get("at")) is int else None

def empty_night_seen_at(today, now_ts):
    """When a run first saw this date's empty night in Garmin; recorded now when none did."""
    path = state.state_dir() / EMPTY_NIGHT_FILE
    try:
        with state.locked(path, wait=2):
            saved = state.read_json(path)
            seen = saved.get("first_seen_at") if isinstance(saved, dict) else None
            if type(seen) is int and saved.get("for_date") == today.isoformat() and seen <= now_ts:
                return seen
            state.write_private_json(path, {"for_date": today.isoformat(), "first_seen_at": now_ts})
    except OSError:
        pass  # nothing remembered: the card waits for the sleep, as without this check
    return now_ts

def mark_no_overnight_data(facts):
    """Swap the upload-pending flag, which asks the user to sync, for no_overnight_data."""
    facts.pop("overnight_upload_pending", None)
    facts["no_overnight_data"] = True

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

    Degrades to nulls when the read fails, so a review or refresh never fails on it; a refused key
    is raised, so the run stops with the auth error."""
    try:
        return today_load(daily_summary_row(garmin.summary(today.isoformat()), today))
    except errors.BriefError as err:
        if err.kind == errors.AUTH:
            raise
        return today_load({})

def stress_last_3_days(garmin, today):
    """Average of Garmin's daily average stress over the three days before today, or None with fewer
    than two days measured. Garmin marks a day without enough data with a negative value."""
    values = []
    for back in (1, 2, 3):
        day = today - dt.timedelta(days=back)
        try:
            row = daily_summary_row(garmin.summary(day.isoformat()), day)
        except errors.BriefError:
            continue
        value = row.get("averageStressLevel")
        if type(value) in (int, float) and 0 <= value <= 100:
            values.append(value)
    return round(sum(values) / len(values), 1) if len(values) >= 2 else None

def morning_recovery_score(garmin, facts, nights, today):
    """The program's recovery score for this morning (see recovery_score.compute), or None before
    last night's sleep score is in."""
    if facts.get("overnight_upload_pending") or facts["sleep"].get("score") is None:
        return None
    scores = {n["calendarDate"]: ((n.get("sleepScores") or {}).get("overall") or {}).get("value") for n in nights}
    load = facts.get("personal_training_load") or {}
    hrv, rhr = facts["hrv"], facts["resting_hr"]
    inputs = {"sleep_score": facts["sleep"]["score"],
              "sleep_scores_3": [scores.get((today - dt.timedelta(days=k)).isoformat()) for k in range(3)],
              "hrv_7_day": hrv.get("weekly_avg"), "hrv_last_night": hrv.get("last_night"),
              "hrv_low": hrv.get("balanced_low"), "hrv_high": hrv.get("balanced_high"),
              "rhr_today": rhr.get("today"), "rhr_7_day": rhr.get("avg_7d"),
              "stress_3_days": stress_last_3_days(garmin, today),
              "load_yesterday": load.get("yesterday_load"), "load_typical_day": load.get("median_training_day_load"),
              "load_7_days": load.get("load_7_days"), "load_weekly_28_days": load.get("load_weekly_28_days")}
    deviation = facts.get("overnight_deviation") or {}
    return recovery_score.compute(inputs, deviation.get("count", 0))

def morning(garmin, tz, now, history=None, withhold=True, *, apple_health_path=None, apple_health_status=None):
    """Dated morning evidence. With withhold, readings that are unreliable before last night's upload
    are nulled (see withhold_partial_readings); the caller applies it otherwise."""
    today = now.date()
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
    slept_before = [n["sleepTimeSeconds"] / 60 for n in nights if n["calendarDate"] in week and n.get("sleepTimeSeconds")]
    usual_sleep = round(sum(slept_before) / len(slept_before)) if len(slept_before) >= 5 else None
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
    yesterday_activities, yesterday_workout_minutes, activities_complete, today_activities, raw_activities = (
        fetch_morning_activities(garmin, tz, now, return_raw=True))
    arrived_naive = arrived.replace(tzinfo=None) if arrived else None  # sleep summaries carry no arrival time
    load_items = []
    facts = {"kind": "morning", "status": "ready", "date": today.isoformat(), "timezone": str(tz),
             "coverage": recovery_coverage(sleep, hrv, rhr, resp), "sleep": sleep,
             "overnight_upload_pending": pending,
             "overnight_deviation": None if pending else overnight_deviation(sleep, hrv, rhr, resp, usual_sleep),
             "hrv": hrv, "resting_hr": rhr, "respiration": resp,
             "spo2_avg_sleep": oxygen.get("avgSleepSpO2"),
             "body_battery": {"now": battery.get("latestValue"), "charged_today": battery.get("chargedValue")},
             "today_load": today_load(daily),
             "yesterday_activities": yesterday_activities,
             "yesterday_workout_minutes": yesterday_workout_minutes,
             "activities_complete": activities_complete,
             "today_activities": today_activities,
             "personal_training_load": personal_training_load(garmin, today, yesterday_activities, activities_complete,
                                                              keep=load_items),
             "data_arrived": hhmm(arrived_naive) if arrived_naive else None,
             "minutes_after_wake": round((arrived_naive - wake).total_seconds() / 60) if wake and arrived_naive else None,
             "requests": garmin.requests}
    facts["recovery_score"] = morning_recovery_score(garmin, facts, nights, today)
    facts["requests"] = garmin.requests
    if withhold:
        withhold_partial_readings(facts)
    if apple_health_path or apple_health_status:
        try:
            load = facts["personal_training_load"]
            apple_health.enrich_morning(
                facts, raw_activities, tz, now, path=apple_health_path, host_status=apple_health_status,
                garmin_complete=activities_complete,
                history=(dt.date.fromisoformat(load["start"]), load_items) if load["history_complete"] else None)
        except Exception:  # optional host input never blocks or changes the Garmin evidence
            facts.pop("apple_health", None)
            facts["apple_health_note"] = apple_health.NOTE_FAILED
    return facts

def sleep_cutoff(today, tz):
    """Local SLEEP_WAIT_HOUR:00 of the date as Unix seconds (DST-aware)."""
    return int(dt.datetime.combine(today, dt.time(SLEEP_WAIT_HOUR), tzinfo=tz).timestamp())

def morning_window_closed(now, tz, today):
    """True from WAIT_CUTOFF_MARGIN_SECONDS before the cutoff of `today`."""
    return now.timestamp() >= sleep_cutoff(today, tz) - WAIT_CUTOFF_MARGIN_SECONDS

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

    Each night's HRV is read at most once per local date: results are cached in the state cache
    directory when it is writable, and recomputed on every run when it is not."""
    recent = recent_recorded_nights(nights, today, WAIT_LAG_NIGHTS)
    path, known = None, {}
    try:
        path = state.cache_path("hrv-lag.json")
        cached = state.read_json(path) or {}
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
                state.write_private_json(path, {"for_date": today.isoformat(), "hrv_lag_minutes": known})
            except OSError:
                pass
    return [known[n["calendarDate"]] for n in recent if type(known.get(n["calendarDate"])) is int]

def percentile(values, fraction):
    """Linear-interpolated percentile of a non-empty list."""
    ordered = sorted(values)
    k = (len(ordered) - 1) * fraction
    low, high = math.floor(k), math.ceil(k)
    return ordered[low] + (ordered[high] - ordered[low]) * (k - low)

def recheck_times(now_ts, until, anchor, lags, limit, settle_at=None):
    """Up to `limit` ascending Unix times for Wrist Bridge to wake the assistant again.

    settle_at: a time that has to be among them (night_off_wrist)."""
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
    if settle_at is not None and usable(settle_at):
        others = [when for when in kept if abs(when - settle_at) > WAIT_MERGE_SECONDS]
        return sorted(others[:limit - 1] + [settle_at])
    return kept[:limit]

def bedtime_anchor(now, watch=False):
    """The evening date this night starts: from 06:00 for the watch card, from 12:00 in chat."""
    cutoff_hour = 6 if watch else 12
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

def wake_override_path():
    return state.state_dir() / WAKE_OVERRIDE_FILE


def store_wake_override(night_of, wake):
    """Keep a one-off wake time the user gave for one night (night_of, HH:MM); it replaces the earlier one."""
    parse_hhmm(wake, "--wake")
    try:
        state.write_private_json(wake_override_path(), {"night_of": night_of, "wake": wake.strip()})
    except OSError as err:
        raise errors.BriefError(errors.CONFIG, f"cannot save the wake time for {night_of}: {err}") from None


def stored_wake_override(anchor):
    """The one-off wake time stored for the night starting on `anchor`, or None (another night's is ignored)."""
    data = state.read_json(wake_override_path())
    if not isinstance(data, dict) or data.get("night_of") != anchor.isoformat():
        return None
    try:
        return dt.time.fromisoformat(str(data.get("wake")))
    except ValueError:
        return None


def saved_schedule():
    """The saved setup's schedule ({} without one)."""
    return (services.saved_setup() or {}).get("schedule") or {}


def explicit_wake(wake_arg):
    """The wake time the user gave (HH:MM), or None: the --wake of the command, or the saved setup's time,
    unless the saved setup took it from Garmin's median or a default. Without a saved setup the
    --wake of the command is the user's. Every entry point sizes the night with this."""
    saved = services.saved_setup()
    if saved is None:
        return wake_arg or None
    schedule = saved.get("schedule") or {}
    if schedule.get("wake_source") in UNCONFIRMED_WAKE_SOURCES:
        return None
    return wake_arg or schedule.get("wake") or None


def saved_wake_is_users(wake_arg):
    """The --wake of a command is the user's own time (see explicit_wake)."""
    return bool(wake_arg) and explicit_wake(wake_arg) is not None


def seconds_to_time(value):
    """A time of day from seconds after midnight, or None for anything else."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value < 86400:
        return None
    return dt.time(int(value) // 3600, int(value) % 3600 // 60)


def parse_garmin_wake(payload, wake_date):
    """The wake time the user set in Garmin Connect for wake_date, or None.

    userSleep.wakeTime (seconds after midnight) counts unless Garmin marks it a default. A per-weekday
    list (userSleepWindows) counts only when exactly one entry names that weekday."""
    if not isinstance(payload, dict):
        return None
    windows = payload.get("userSleepWindows")
    if isinstance(windows, list):
        weekday = WEEKDAY_NAMES[wake_date.weekday()]
        matches = [w for w in windows if isinstance(w, dict)
                   and any(str(w.get(k, "")).upper() == weekday
                           for k in ("sleepWindowFrequency", "dayOfWeek", "weekday", "day"))]
        if len(matches) == 1:
            found = seconds_to_time(next((matches[0][k] for k in ("endSleepTimeSecondsFromMidnight", "wakeTime",
                                                                   "endSleepTimeSeconds")
                                          if k in matches[0]), None))
            if found is not None:
                return found
    sleep = payload.get("userSleep")
    if isinstance(sleep, dict) and sleep.get("defaultWakeTime") is not True:
        return seconds_to_time(sleep.get("wakeTime"))
    return None


def garmin_wake_schedule(garmin, wake_date):
    """The wake time the user set in Garmin Connect for wake_date, or None. One request; any failure
    (the endpoint missing from the Personal API, a refusal, an odd answer) just means no such time."""
    read = getattr(garmin, "user_settings", None)
    if not callable(read):
        return None
    try:
        return parse_garmin_wake(read(), wake_date)
    except Exception:  # noqa: BLE001 - this source is optional: no failure here may stop a run
        return None


def night_needs(nights, today):
    """Garmin's sleep need (actual, else baseline) of up to NEED_MEDIAN_NIGHTS recorded nights up to `today`."""
    recorded = sorted((n for n in nights if n["calendarDate"] <= today.isoformat() and n.get("sleepTimeSeconds")),
                      key=lambda n: n["calendarDate"], reverse=True)
    needs = [need_minutes(n) for n in recorded]
    return [n for n in needs if isinstance(n, (int, float)) and not isinstance(n, bool) and n > 0][:NEED_MEDIAN_NIGHTS]


def sized_need(garmin_need, nights, today):
    """(need to size by, source, median need): Garmin's for tonight, unless it is far below what it gave
    for the recent nights."""
    needs = night_needs(nights, today)
    median = statistics.median(needs) if len(needs) >= NEED_MEDIAN_MIN_NIGHTS else None
    if median is not None and garmin_need < median - NEED_DROP_MINUTES:
        return int(round(median)), "median_14d", int(round(median))
    return garmin_need, "garmin", None if median is None else int(round(median))


def habit_on_night(anchor, minutes, near, tz):
    """The usual sleep start (minutes after midnight) as a local time on the night starting on `anchor`:
    the date, among the day before it, that day and the next, that puts it nearest to `near`."""
    clock = dt.time(int(minutes) // 60, int(minutes) % 60)
    options = [dt.datetime.combine(anchor + dt.timedelta(days=d), clock, tzinfo=tz) for d in (-1, 0, 1)]
    return min(options, key=lambda option: abs(option.timestamp() - near.timestamp()))


def bedtime_wake(garmin, nights, anchor, wake_arg, wake_override, latest):
    """(wake time, source) for the night starting on `anchor`: the first of the user's one-off time for
    tonight, their own saved time, the time set in Garmin Connect, the usual wake of this kind of day,
    and Garmin's optimal sleep window."""
    wake_date = anchor + dt.timedelta(days=1)
    stored = wake_override or stored_wake_override(anchor)
    if stored is not None:
        return stored, "tonight_override"
    given = explicit_wake(wake_arg)
    if given:
        return parse_hhmm(given, "--wake"), "user"
    scheduled = garmin_wake_schedule(garmin, wake_date)
    if scheduled is not None:
        return scheduled, "garmin_sleep_schedule"
    usual_end = usual_wake_minutes(nights, wake_date, same_kind_as=wake_date)
    if usual_end is not None:
        return dt.time(usual_end // 60, usual_end % 60), "usual_wake"
    end = (latest.get("sleepAlignment") or {}).get("optimalSleepWindowEndMins")
    if end is None:
        raise errors.BriefError(errors.CONFIG, "pass --wake HH:MM; Garmin gave no optimal sleep window")
    return (dt.datetime.min + dt.timedelta(minutes=end % 1440)).time(), "garmin_optimal_window"


def bedtime(garmin, tz, now, wake_arg, buffer_min, lead_min, watch=False, unworn=False, wake_override=None,
            for_tonight=False):
    """Tonight's schedule from Garmin's sleep need, or a Stop when it cannot be sized yet.

    wake_arg: the --wake of the run, which counts only when it is the user's own (explicit_wake).
    for_tonight: the night is the one the watch card is for (from 06:00), also in chat.
    wake_override: a one-off wake time (dt.time) the user just gave for tonight; it is not stored here.
    watch: the card is published ahead of the reminder time; in chat the reminder waits until it is due.
    unworn: last night has no data to wait for (see no_overnight_data)."""
    if not 1 <= lead_min <= 1440:
        raise errors.BriefError(errors.CONFIG, "--lead must be between 1 and 1440 minutes "
                                "(zero lead leaves no visible window)")
    if not 0 <= buffer_min <= 240:
        raise errors.BriefError(errors.CONFIG, "--buffer must be between 0 and 240 minutes")
    anchor = bedtime_anchor(now, watch=watch or for_tonight)
    start_day = anchor - dt.timedelta(days=13)
    raw = garmin.sleep_nights(start_day.isoformat(), anchor.isoformat())
    nights = nights_list(raw)
    if not nights:
        return later("not_synced", "no recent sleep in Garmin to size tonight's need", checkin_reason="no_recent_sleep")
    latest = max(nights, key=lambda n: n["calendarDate"])
    basis = "last_night"
    if latest["calendarDate"] != anchor.isoformat() or not sleep_arrived(latest):
        # Today's sleep summary is missing. A usual wearer's may still arrive before the morning cutoff;
        # otherwise size tonight from the usual need and wake time, so bedtime never waits on it.
        if not unworn and usual_wearer(recorded_prev_7(nights, anchor)) and not morning_window_closed(now, tz, anchor):
            return later("not_synced", "today's sleep summary has not reached Garmin yet", checkin_reason="sleep_not_synced")
        recorded = sorted((n for n in nights if n.get("sleepTimeSeconds")), key=lambda n: n["calendarDate"], reverse=True)
        latest = next((n for n in recorded if (n.get("nextSleepNeed") or {}).get("baseline")
                       or (n.get("sleepNeed") or {}).get("baseline")), None)
        if latest is None:
            return later("not_synced", "no recorded night in the last 14 days to size tonight's need",
                         checkin_reason="no_recent_sleep")
        basis = "usual"
        tonight = {"baseline": (latest.get("nextSleepNeed") or {}).get("baseline")
                   or (latest.get("sleepNeed") or {}).get("baseline")}
    else:
        tonight = latest.get("nextSleepNeed") or {}
    baseline_need = tonight.get("baseline")
    actual_need = tonight.get("actual")
    garmin_need = actual_need or baseline_need
    if not garmin_need:
        return later("not_synced", "Garmin has no sleep need for tonight yet", checkin_reason="sleep_need_missing")
    need, need_source, median_need = sized_need(garmin_need, nights, anchor)
    delta_need = (actual_need - baseline_need) if (actual_need is not None and baseline_need is not None) else None
    wake_time, wake_source = bedtime_wake(garmin, nights, anchor, wake_arg, wake_override, latest)
    wake, ideal_in_bed, _ = bedtime_schedule(anchor, wake_time, need, buffer_min, lead_min, tz=tz)
    habit_starts = []
    for item in nights:
        day = dt.date.fromisoformat(item["calendarDate"])
        if start_day <= day <= anchor and item.get("sleepStartTimestampLocal"):
            started = wall_clock(item["sleepStartTimestampLocal"])
            habit_starts.append(started.hour * 60 + started.minute + started.second / 60.0)
    usual_min = circular_median_minutes(habit_starts)
    usual_sleep_start = format_minutes_hhmm(usual_min) if usual_min is not None else None
    in_bed_by, shortfall, earlier_than_habit = ideal_in_bed, 0, None
    if usual_min is not None:
        habit = habit_on_night(anchor, usual_min, ideal_in_bed, tz)
        earlier_than_habit = int(round((habit.timestamp() - ideal_in_bed.timestamp()) / 60))
        if earlier_than_habit > HABIT_CAP_MINUTES:
            capped = (habit.replace(tzinfo=None) - dt.timedelta(minutes=HABIT_CAP_MINUTES)).replace(tzinfo=tz)
            if capped > ideal_in_bed:
                shortfall = int(round((capped.timestamp() - ideal_in_bed.timestamp()) / 60))
                in_bed_by, earlier_than_habit = capped.astimezone(tz), HABIT_CAP_MINUTES
    remind_at = (in_bed_by.astimezone(dt.timezone.utc) - dt.timedelta(minutes=lead_min)).astimezone(tz)
    if not watch and now < remind_at:
        return later("not_due", f"bedtime reminder is due at {hhmm(remind_at)}", remind_at=hhmm(remind_at),
                     checkin_reason="not_due")
    return {"kind": "bedtime", "status": "due", "night_of": anchor.isoformat(), "timezone": str(tz),
            "baseline_need_minutes": baseline_need, "actual_need_minutes": actual_need,
            "need_minutes": need, "need_source": need_source, "garmin_need_minutes": garmin_need,
            "median_need_minutes": median_need, "delta_need_minutes": delta_need,
            "need_feedback": tonight.get("feedback"),
            "need_adjustments": {k: tonight.get(k) for k in ("trainingFeedback", "hrvAdjustment", "sleepHistoryAdjustment", "napAdjustment")},
            "sleep_basis": basis,
            "wake": hhmm(wake), "wake_source": wake_source, "in_bed_by": hhmm(in_bed_by), "remind_at": hhmm(remind_at),
            "in_bed_ts": int(in_bed_by.timestamp()), "remind_ts": int(remind_at.timestamp()),
            "uncapped_in_bed_by": hhmm(ideal_in_bed) if shortfall else None, "shortfall_minutes": shortfall,
            "usual_sleep_start": usual_sleep_start, "earlier_than_habit_minutes": earlier_than_habit,
            "fall_asleep_buffer_minutes": buffer_min,
            "requests": garmin.requests}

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

def activity(garmin, tz, now, handled, *, key_for_id=str, requested_id=None, await_new=False):
    """Today's completed activities not handled yet, oldest first (``pending``), or a Stop.

    handled: delivery keys already handled, compared with key_for_id(activity id).
    await_new: when every activity Garmin has for today was handled, a new one is awaited (exit 10)
    instead of nothing to do (exit 11); the watch uses it, since a just-saved workout may still be
    on its way to Garmin.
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
        return later("awaiting_activity", "no identified completed activity synced for today yet")
    pending = [item for _, item in records if key_for_id(item["id"]) not in handled]
    if requested_id is not None:
        selected = next((item for _, item in records if str(item["id"]) == str(requested_id)), None)
        if selected is None:
            return later("not_synced", "the requested activity is not available for this local date")
        if selected not in pending:
            return done("already_sent", "the requested activity was already handled")
        pending = [selected]
    if not pending and await_new:
        return later("awaiting_activity", f"no new completed activity synced for {today} yet")
    if not pending:
        return done("already_sent", f"all identified activities for {today} were already handled")
    return {"kind": "activity", "status": "ready", "date": today, "timezone": str(tz), "checked_at": hhmm(now),
            "activity": pending[0], "pending": pending, "remaining_activities": len(pending) - 1,
            "activities_complete": complete,
            "today_activities": [{k: item[k] for k in ("id", "type", "start_local", "minutes")} for _, item in records],
            "requests": garmin.requests}


def timezone_name(name=None):
    """The user's timezone as configured: --tz, else the saved setup's, else GARMIN_BRIEF_TZ; "" when
    none is set. The host clock's zone never counts, since a host reset to UTC would date cards wrong."""
    saved = (services.saved_setup() or {}).get("timezone") or ""
    return (name or "").strip() or saved.strip() or os.environ.get("GARMIN_BRIEF_TZ", "").strip()


def timezone(name=None):
    """An IANA name such as Asia/Taipei, or a fixed offset such as +08:00 where tz data is missing.

    name: --tz; without it the saved setup's timezone, else GARMIN_BRIEF_TZ (timezone_name)."""
    name = timezone_name(name)
    if not name:
        raise errors.BriefError(errors.CONFIG, "set the user's timezone with `setup --tz`, --tz or GARMIN_BRIEF_TZ, "
                                "e.g. Asia/Taipei")
    offset = re.fullmatch(r"(?:UTC)?([+-])(\d{1,2})(?::?(\d{2}))?", name)
    if offset:
        sign = 1 if offset.group(1) == "+" else -1
        return dt.timezone(sign * dt.timedelta(hours=int(offset.group(2)), minutes=int(offset.group(3) or 0)), name)
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        raise errors.BriefError(errors.CONFIG, f"unknown timezone {name!r}; use an IANA name or an offset "
                                "such as +08:00") from None


def timezone_or_utc(name):
    try:
        return timezone(name) if timezone_name(name) else dt.timezone.utc
    except errors.BriefError:
        return dt.timezone.utc


def journal_personal_path(explicit=None):
    """The personal set: the given file, else the one changes were saved to; None for the defaults."""
    explicit = (explicit or os.environ.get("GARMIN_BRIEF_JOURNAL", "")).strip()
    if explicit:
        return pathlib.Path(explicit).expanduser()
    saved = journal_saved_path()
    return saved if saved.exists() else None


def journal_saved_path():
    """Where a change to the default set is saved when no personal file is configured."""
    return state.state_dir() / "journal.json"


def journal_answers_path(journal_path):
    # Keep one history when switching from library defaults to a personal set.
    adjacent = journal.answers_path(journal_path)
    if adjacent and (os.environ.get("GARMIN_BRIEF_JOURNAL_LOG", "").strip() or adjacent.exists()):
        return adjacent
    return state.state_dir() / "journal-answers.jsonl"


def load_journal_set(explicit=None):
    """The questions to ask: the personal file if set, otherwise the library defaults. A file that
    GARMIN_BRIEF_JOURNAL names but nobody wrote yet holds the defaults until the first change."""
    library = journal.load_library()
    path = journal_personal_path(explicit)
    unwritten = path is not None and not (explicit or "").strip() and not path.exists()
    try:
        personal = journal.load_personal(path) if path and not unwritten else journal.default_personal(library)
    except journal.JournalError as err:
        raise errors.BriefError(errors.CONFIG, f"invalid journal: {err}") from None
    questions, problems = journal.validate_personal(personal, library)
    if problems:
        raise errors.BriefError(errors.CONFIG, "invalid journal: " + "; ".join(problems))
    return path, personal, questions


def optional_journal_signals(target_date, explicit=None):
    """Best-effort journal signals for today's brief; None when there is no log or it is invalid."""
    try:
        path, _, questions = load_journal_set(explicit)
        log_path = journal_answers_path(path)
        if not log_path.exists():
            return None
        by_date = journal.read_answers(log_path, questions)
        return journal.daily_signals(questions, by_date, target_date)
    except (errors.BriefError, journal.JournalError, OSError, ValueError):
        return None


def readings_path(explicit=None):
    """The per-morning readings log, next to the journal answers log."""
    try:
        path = journal_personal_path(explicit)
    except errors.BriefError:
        path = None
    return readings.path_for(journal_answers_path(path))


def record_morning_readings(day, facts, score=None, explicit=None):
    """Keep this morning's HRV, resting heart rate and sleep, and the card's recovery score when one
    went out ({"recovery_score", "score_version", "calibrating"}), for the journal comparisons and the
    weekly review. Best effort: a log that cannot be written is left for the next morning."""
    values = dict(readings.from_morning(facts) or {}, **(score or {}))
    try:
        return readings.record(readings_path(explicit), day, values)
    except (readings.ReadingsError, OSError, ValueError):
        return False


def _save_set(path, personal):
    journal.save_personal(path or journal_saved_path(), personal)


JOURNAL_LOCK_WAIT = 10  # seconds; a read-change-write of the set takes milliseconds


def journal_set_lock(explicit=None):
    """Held for one read-change-write of the daily-question set (the configured file, else the saved
    one), so the morning's swaps and a change from the chat cannot lose each other's write. OSError
    when another writer holds it too long."""
    return state.locked(journal_personal_path(explicit) or journal_saved_path(), wait=JOURNAL_LOCK_WAIT)


def daily_questions(today, explicit=None):
    """The morning's daily questions, about yesterday: the swaps due this morning are made and saved
    first, then the open questions come with the changes the card announces. None when every question
    is answered or the set cannot be read.

    first: no question card went out yet, so the card adds that the user can say in chat when a
    question does not fit."""
    for_date = today - dt.timedelta(days=1)
    try:
        with journal_set_lock(explicit):
            path, personal, questions = load_journal_set(explicit)
            log_path = journal_answers_path(path)
            by_date = journal.read_answers(log_path, questions)
            metrics = readings.read(readings.path_for(log_path))
            entries = journal.links(questions, by_date, metrics, for_date, journal_changes.NO_LINK_DAYS)
            due = journal_changes.swap_due(personal, questions, by_date, today, entries)
            if journal_changes.apply_due_swaps(personal, journal.load_library(), due, today,
                                               since=for_date.isoformat()):
                _save_set(path, personal)
                questions, _ = journal.validate_personal(personal, journal.load_library())
        pending = journal.open_questions(questions, by_date, for_date.isoformat(), today=today)
        changes = _with_prompts(journal_changes.pending_changes(personal), questions, personal)
    except (errors.BriefError, journal.JournalError, readings.ReadingsError, OSError, ValueError):
        return None
    if not pending:
        return None
    try:
        asked = journal.asked_path(log_path)
        with state.locked(asked, wait=JOURNAL_LOCK_WAIT):
            journal.record_asked(asked, for_date.isoformat(), questions, [q["id"] for q in pending])
    except OSError:
        pass  # a late reply is then read against the set of its day of recording
    ask = {"for_date": for_date.isoformat(), "lang": journal.pick_lang(personal.get("lang")),
           "set_digest": journal.set_digest(questions, include_period=True), "questions": pending}
    if changes:
        ask["changes"] = changes
    if not onboarding.load_marks(state.state_dir()).get("journal_first_card_at"):
        ask["first"] = True
    return ask


def _with_prompts(changes, questions, personal):
    """Each change with the words of the questions it names (out_prompt, in_prompt, question_prompt),
    so the card says which question changed without guessing it from an id."""
    words = {q["id"]: q["prompt"] for q in journal.retired_questions(personal, journal.load_library())}
    words.update({q["id"]: q["prompt"] for q in questions})
    out = []
    for change in changes:
        change = dict(change)
        for key in ("out", "in", "question"):
            if change.get(key) in words:
                change[f"{key}_prompt"] = words[change[key]]
        out.append(change)
    return out


def mark_questions_delivered(ask, explicit=None):
    """The question card `ask` went out: a later reply without a digest is read against its set and
    the questions it showed."""
    try:
        path, _, _ = load_journal_set(explicit)
        asked = journal.asked_path(journal_answers_path(path))
        with state.locked(asked, wait=JOURNAL_LOCK_WAIT):
            return journal.mark_asked_delivered(asked, ask["for_date"], ask["set_digest"],
                                                [q["id"] for q in ask.get("questions") or []])
    except (errors.BriefError, journal.JournalError, OSError, ValueError, KeyError):
        return False


def announce_journal_changes(changes, explicit=None):
    """The question card that announced `changes` went out: they are not announced again. A change
    made after the card was prepared stays for the next card."""
    try:
        with journal_set_lock(explicit):
            path, personal, _ = load_journal_set(explicit)
            if journal_changes.mark_announced(personal, changes):
                _save_set(path, personal)
    except (errors.BriefError, journal.JournalError, OSError, ValueError):
        pass


def weekly_steps(garmin, start, end):
    """One dated range read. An unavailable target or incomplete day cannot count as a miss."""
    if not hasattr(garmin, "summaries"):
        return {}
    try:
        rows = garmin.summaries(start, end)
    except errors.BriefError:
        return {}
    if isinstance(rows, dict):
        rows = rows.get("data")
    result = {}
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict) or not isinstance(row.get("calendarDate"), str):
            continue
        if row.get("isComplete") is not True or not start <= row["calendarDate"] <= end:
            continue
        load = today_load(row)
        result[row["calendarDate"]] = {k: v if type(v) is int and v >= 0 else None
                                       for k, v in load.items() if k in ("steps", "step_goal")}
    return result


def weekly_runs(items):
    """Keep only comparable outdoor runs with recorded course, distance, duration and heart rate."""
    for item in items:
        day, course = activity_local_date(item), item.get("courseId")
        if not day or not course or activity_type_key(item) != "running" or item.get("parentActivityId"):
            continue
        values = [item.get(k) for k in ("distance", "duration", "averageHR")]
        if all(weekly_report.number(v) and v > 0 for v in values):
            yield dict(day=day, course=course, metres=values[0], seconds=values[1], hr=values[2])


def weekly_sessions(items, start, end):
    """Normalize complete, deduplicated Garmin results at the provider boundary."""
    sessions = {(start + dt.timedelta(days=i)).isoformat(): [] for i in range((end-start).days)}
    ids = {str(item["activityId"]) for item in items if item.get("activityId") is not None}
    for item in items:
        day = activity_local_date(item)
        kind = activity_type_key(item)
        if kind in ("timer", "stopwatch") or str(item.get("parentActivityId")) in ids:
            continue
        if day is None:
            return None
        if day in sessions:
            label = {"running": "跑步", "walking": "健走", "strength_training": "重訓",
                     "cycling": "騎車", "swimming": "游泳", "yoga": "瑜伽"}.get(kind, "運動")
            # Keep only known workout categories. Free-form names may contain private locations.
            if kind == "running" and str(item.get("activityName")).strip().casefold() in (
                    "intervals", "interval run", "interval training", "間歇跑", "间歇跑"):
                label = "間歇跑"
            sessions[day].append((label, item.get("duration")))
    return sessions


def weekly_review_inputs(garmin, today, plan=None, explicit=None, *, with_journal=True):
    """What weekly_review.review() needs for the review sent on `today`: last week's nights (Garmin's
    sleep over the readings log), the training loads, the plan and, with_journal, the daily questions.

    Reads daily summaries, sleep for the last SLEEP_READ_NIGHTS nights and the activities of last week and
    the RANGE_NIGHTS days before it."""
    week = weekly_review.last_week(today)
    first = dt.date.fromisoformat(week[0])
    start = first - dt.timedelta(days=weekly_review.RANGE_NIGHTS)
    try:
        nights = readings.read(readings_path(explicit), start, today)
    except (readings.ReadingsError, OSError, ValueError):
        nights = {}
    try:
        rows = sleep_history(garmin, today)["nights"]
    except errors.BriefError as exc:
        if exc.kind not in (errors.TRANSIENT, errors.RATE_LIMIT):
            raise
        rows = []
    for night in rows:
        seconds = night.get("sleepTimeSeconds")
        minutes = int(seconds / 60 + .5) if weekly_report.number(seconds) else None
        if night.get("calendarDate") and minutes:
            nights.setdefault(night["calendarDate"], {})["sleep_minutes"] = minutes
    previous = first - dt.timedelta(days=7)
    out = {"nights": nights, "summaries": weekly_steps(garmin, previous.isoformat(), week[-1])}
    try:
        items, complete = fetch_activities_range(garmin, start.isoformat(), week[-1])
    except errors.BriefError:
        items, complete = [], False
    if complete:
        out["activities"] = weekly_sessions(items, previous, today)
        out["runs"] = list(weekly_runs(items))
        totals = {}
        for item in items:
            day = activity_local_date(item)
            load = item.get("activityTrainingLoad")
            if day and type(load) in (int, float) and math.isfinite(load):
                totals[day] = totals.get(day, 0) + load
        before = [v for d, v in totals.items() if d < week[0] and v > 0]
        out["loads"] = {d: totals.get(d, 0) for d in week}
        out["typical_load"] = statistics.median(before) if before else None
        if plan:
            out["plan_sessions"] = coach.reconcile_plan(plan, items, today).get("sessions")
    if with_journal:
        try:
            path, _, questions = load_journal_set(explicit)
            log_path = journal_answers_path(path)
            by_date = journal.read_answers(log_path, questions)
            metrics = readings.read(readings.path_for(log_path))
            sunday = dt.date.fromisoformat(week[-1])
            out.update(questions=questions, by_date=by_date,
                       link_entries=journal.links(questions, by_date, metrics, sunday))
        except (errors.BriefError, journal.JournalError, readings.ReadingsError, OSError, ValueError):
            pass
    return out
