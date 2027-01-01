"""Optional host-supplied Apple Health enrichment (Garmin-primary, Apple Health-secondary).

Hosts that have Apple Health access (such as Meta Muse) can pass a JSON file of recent supplemental
readings to `brief.py`. Garmin stays the primary source for HRV, Body Battery, stress, training
load, and overnight recovery: Apple Health never modifies `overnight_deviation` or Garmin's
`recovery_score`.

This module handles:
  1. Fault-tolerant loading of host-supplied Apple Health JSON (missing/bad files degrade to None).
  2. Deterministic time-window workout deduplication against Garmin activities (since Muse does not
     expose workout source/app names, and third-party apps can double-write to both).
  3. Non-overlapping enrichments with explicit freshness (`stale_days`): body composition trends
     and gait stability/asymmetry.
  4. Progressive onboarding state in `onboarding.json` (`connected` / `declined` / `deferred`):
     silent on Day 0, auto-connected when data arrives, and prompted once at the first weekly review
     when a capable host reports Apple Health is available but not yet connected.
"""
from __future__ import annotations

import datetime as dt
import json
import math
import os
import pathlib
import stat
import statistics
import time
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import onboarding
import state

START_PROXIMITY_SECONDS = 15 * 60  # +/-15 min start delta counts as the same workout
OVERLAP_RATIO_THRESHOLD = 0.50     # >50% overlap of the shorter workout counts as the same workout
CARD_WORKOUT_HOURS = 48            # external workouts fresher than 48h may inform today's card
CARD_BODY_MAX_STALE_DAYS = 7       # body composition fresher than 7d is current; older is trend-only
CARD_GAIT_MAX_STALE_DAYS = 3       # gait readings fresher than 3d may inform today's card
PROMPT_COOLDOWN_DAYS = 14
MAX_PROMPTS = 2
MAX_WORKOUT_SECONDS = 7 * 24 * 3600  # longer durations are treated as missing
MAX_FILE_BYTES = 2_000_000       # a week of workouts and a month of readings is far smaller
MAX_TYPE_CHARS = 64
# Plausible ranges; a value outside its range is dropped as if Apple Health had not sent it.
HEART_RATE_BPM = (20, 250)
BODY_MASS_KG = (20, 400)
LEAN_MASS_KG = (10, 300)
BMI = (8, 100)
PERCENT = (0, 100)
ENERGY_KCAL = (0, 20000)
DISTANCE_M = (0, 1_000_000)
NOTE_UNREADABLE = "apple_health_file_unreadable"  # host notes: no health values, no paths
NOTE_FAILED = "apple_health_skipped_after_error"
NOTE_EMPTY = "apple_health_file_has_no_usable_data"
WHOLE_WINDOW = object()  # the Garmin activities passed in cover the whole 7-day window

HOST_STATUSES = ("connected", "available", "unavailable")
USER_STATUSES = ("connected", "declined", "deferred")


def _number(value):
    if type(value) in (int, float) and math.isfinite(value):
        return float(value)
    return None


def _within(value, bounds):
    """value as a float when it is a finite number inside bounds (inclusive), else None."""
    number = _number(value)
    return number if number is not None and bounds[0] <= number <= bounds[1] else None


def _first(item, keys, bounds):
    for key in keys:
        value = _within(item.get(key), bounds)
        if value is not None:
            return value
    return None


def _zone(name, default_tz):
    if isinstance(name, str) and name.strip():
        try:
            return ZoneInfo(name.strip())
        except (ZoneInfoNotFoundError, ValueError, OSError):
            pass
    return default_tz


def _parse_datetime(raw, tz):
    """Parse ISO or 'YYYY-MM-DD HH:MM:SS' timestamps into an aware datetime in tz, or None."""
    if not isinstance(raw, str) or not raw.strip():
        return None
    text = raw.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = dt.datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=tz)
    try:
        return parsed.astimezone(tz)
    except (OverflowError, ValueError):
        return None


def _duration(value):
    """Seconds as a float when positive and plausible for one workout, else None."""
    seconds = _number(value)
    return seconds if seconds is not None and 0 < seconds <= MAX_WORKOUT_SECONDS else None


def _add_seconds(start, seconds):
    try:
        return start + dt.timedelta(seconds=seconds) if seconds else start
    except OverflowError:
        return None


def _parse_date(raw):
    if not isinstance(raw, str):
        return None
    text = raw.strip()[:10]
    try:
        return dt.date.fromisoformat(text)
    except ValueError:
        return None


def _is_garmin_source(entry):
    """True when a host explicitly tags a record as coming from Garmin Connect / a Garmin device."""
    for key in ("source", "source_name", "source_app", "app", "device"):
        raw = entry.get(key)
        if isinstance(raw, str) and "garmin" in raw.lower():
            return True
    return False


def garmin_intervals(raw_items, tz):
    """Extract (start_dt, end_dt) tuples in tz from raw Garmin Personal API activity dicts."""
    intervals = []
    for item in raw_items or ():
        if not isinstance(item, dict):
            continue
        start = _parse_datetime(item.get("startTimeLocal"), tz)
        if start is None:
            start = _parse_datetime(item.get("startTimeGMT"), dt.timezone.utc)
            try:
                start = start.astimezone(tz) if start is not None else None
            except (OverflowError, ValueError):
                start = None
        if start is None:
            continue
        dur = _duration(item.get("elapsedDuration")) or _duration(item.get("duration"))
        end = _add_seconds(start, dur)
        if end is not None:
            intervals.append((start, end))
    return intervals


def _workouts_match(ah_start, ah_end, g_start, g_end):
    """True when an Apple Health workout and a Garmin activity represent the same session."""
    if abs((ah_start - g_start).total_seconds()) <= START_PROXIMITY_SECONDS:
        return True
    ah_dur = (ah_end - ah_start).total_seconds()
    g_dur = (g_end - g_start).total_seconds()
    if ah_dur > 0 and g_dur > 0:
        overlap = (min(ah_end, g_end) - max(ah_start, g_start)).total_seconds()
        if overlap > 0 and (overlap / min(ah_dur, g_dur)) > OVERLAP_RATIO_THRESHOLD:
            return True
    return False


def load_payload(path):
    """Read host-supplied Apple Health JSON safely; return None on any missing/corrupt input.

    Only a regular file of at most MAX_FILE_BYTES is read; a device, pipe or larger file is refused
    without reading it."""
    if not path:
        return None
    try:
        fd = os.open(pathlib.Path(path).expanduser(), os.O_RDONLY | getattr(os, "O_NONBLOCK", 0))
        with os.fdopen(fd, "rb") as handle:
            info = os.fstat(handle.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_FILE_BYTES:
                return None
            raw = handle.read(MAX_FILE_BYTES + 1)
        if len(raw) > MAX_FILE_BYTES:
            return None
        data = json.loads(raw.decode("utf-8"))
    except (OSError, ValueError, RecursionError):
        return None
    return data if isinstance(data, dict) else None


def _workout_span(item, tz):
    """(start, end, seconds) of an Apple Health workout in tz, or None when it cannot be placed."""
    item_tz = _zone(item.get("timezone"), tz)
    start = _parse_datetime(item.get("start_datetime") or item.get("start"), item_tz)
    end = _parse_datetime(item.get("end_datetime") or item.get("end"), item_tz)
    try:
        start = start.astimezone(tz) if start is not None else None
        end = end.astimezone(tz) if end is not None else None
    except (OverflowError, ValueError):
        return None
    if start is None:
        return None
    dur = _duration(item.get("active_duration_sec")) or _duration(item.get("duration_sec"))
    if end is not None:
        if end < start or (end - start).total_seconds() > MAX_WORKOUT_SECONDS:
            return None
        if dur is None:
            dur = (end - start).total_seconds()
    else:
        end = _add_seconds(start, dur)
        if end is None:
            return None
    return start, end, dur


def dedupe_workouts(raw_workouts, garmin_raw_items, tz, now, *, compared_since=WHOLE_WINDOW):
    """Deduplicate Apple Health workouts against Garmin activities.

    Returns (external_for_card, external_7d, deduped_count, not_compared_count).
    - Drops any workout tagged with a Garmin source (if a host provides one).
    - Drops any workout matching a Garmin activity within +/-15 min start or >50% overlap.
    - Drops workouts that have not finished yet (`end > now`) or are older than 7 days.
    - compared_since: the start of the time range the Garmin activities were read for, None when
      the read failed. A workout starting before it (or within the match margin after it) could be
      a Garmin copy that was never compared, so it is counted, not reported as external.
    - `external_for_card` holds workouts within the last 48 hours (for today's morning card).
    """
    g_intervals = garmin_intervals(garmin_raw_items, tz)
    cutoff_7d = now - dt.timedelta(days=7)
    cutoff_card = now - dt.timedelta(hours=CARD_WORKOUT_HOURS)
    if compared_since is WHOLE_WINDOW:
        compared_from = cutoff_7d
    elif compared_since is None:
        compared_from = None
    else:
        compared_from = compared_since + dt.timedelta(seconds=START_PROXIMITY_SECONDS)
    external_7d = []
    external_for_card = []
    deduped_count = 0
    not_compared = 0

    for item in raw_workouts or ():
        if not isinstance(item, dict):
            continue
        if _is_garmin_source(item):
            deduped_count += 1
            continue
        span = _workout_span(item, tz)
        if span is None:
            continue
        start, end, dur = span

        if end > now or start < cutoff_7d:
            continue

        if any(_workouts_match(start, end, gs, ge) for gs, ge in g_intervals):
            deduped_count += 1
            continue
        if compared_from is None or start < compared_from:
            not_compared += 1
            continue

        kind = item.get("workout_type") or item.get("type") or "other"
        if not isinstance(kind, str) or not kind.strip():
            kind = "other"
        minutes = round(dur / 60) if dur and dur > 0 else None
        avg_hr = _first(item, ("hr_average_bpm", "avg_hr"), HEART_RATE_BPM)
        max_hr = _first(item, ("hr_max_bpm", "max_hr"), HEART_RATE_BPM)
        energy = _first(item, ("energy_burned_kcal", "calories"), ENERGY_KCAL)
        dist = _within(item.get("distance_meters"), DISTANCE_M)

        normalized = {
            "type": kind.strip()[:MAX_TYPE_CHARS],
            "date": start.date().isoformat(),
            "start_local": start.isoformat(timespec="minutes"),
            "minutes": minutes,
            "avg_hr": round(avg_hr, 1) if avg_hr is not None else None,
            "max_hr": round(max_hr, 1) if max_hr is not None else None,
            "energy_kcal": round(energy) if energy is not None else None,
            "distance_m": round(dist) if dist is not None and dist > 0 else None,
            "source": "apple_health",
        }
        external_7d.append(normalized)
        if end >= cutoff_card:
            external_for_card.append(normalized)

    external_7d.sort(key=lambda w: w["start_local"], reverse=True)
    external_for_card.sort(key=lambda w: w["start_local"], reverse=True)
    return external_for_card, external_7d, deduped_count, not_compared


def _extract_body_rows(payload):
    rows = []
    for key in ("body_composition", "daily_metrics"):
        items = payload.get(key)
        if not isinstance(items, list):
            continue
        for item in items:
            if not isinstance(item, dict):
                continue
            mass = _first(item, ("body_mass_kg", "body_mass_average"), BODY_MASS_KG)
            fat = _first(item, ("body_fat_pct", "body_fat_percentage"), PERCENT)
            lean = _first(item, ("lean_body_mass_kg", "lean_body_mass"), LEAN_MASS_KG)
            bmi = _within(item.get("bmi"), BMI)
            if all(v is None for v in (mass, fat, lean, bmi)):
                continue
            day = _parse_date(item.get("date"))
            if day is None:
                continue
            rows.append((day, {
                "date": day.isoformat(),
                "body_mass_kg": round(mass, 2) if mass is not None else None,
                "body_fat_pct": round(fat, 1) if fat is not None else None,
                "lean_body_mass_kg": round(lean, 2) if lean is not None else None,
                "bmi": round(bmi, 1) if bmi is not None else None,
            }))
    # Deduplicate by date (latest entry wins), filter out future dates
    by_day = {}
    for day, row in rows:
        by_day[day] = row
    return by_day


def summarize_body_composition(payload, today):
    """Latest body composition reading with staleness and 7d/28d trend deltas, or None."""
    by_day = {d: r for d, r in _extract_body_rows(payload).items() if d <= today}
    if not by_day:
        return None
    days_desc = sorted(by_day, reverse=True)
    latest_day = days_desc[0]
    stale_days = (today - latest_day).days
    latest = dict(by_day[latest_day], stale_days=stale_days)

    def trend(window_days):
        cutoff = today - dt.timedelta(days=window_days)
        in_window = [d for d in sorted(by_day) if d >= cutoff]
        if len(in_window) < 2:
            return None
        first_row, last_row = by_day[in_window[0]], by_day[in_window[-1]]
        delta_kg = (round(last_row["body_mass_kg"] - first_row["body_mass_kg"], 2)
                    if first_row["body_mass_kg"] is not None and last_row["body_mass_kg"] is not None else None)
        delta_fat = (round(last_row["body_fat_pct"] - first_row["body_fat_pct"], 1)
                     if first_row["body_fat_pct"] is not None and last_row["body_fat_pct"] is not None else None)
        return {
            "from_date": in_window[0].isoformat(),
            "to_date": in_window[-1].isoformat(),
            "readings": len(in_window),
            "delta_kg": delta_kg,
            "delta_fat_pct": delta_fat,
        }

    return {
        "latest": latest,
        "fresh_for_card": stale_days <= CARD_BODY_MAX_STALE_DAYS,
        "trend_7d": trend(7),
        "trend_28d": trend(28),
    }


def _extract_gait_rows(payload):
    by_day = {}
    for key in ("gait", "daily_metrics"):
        items = payload.get(key)
        if not isinstance(items, list):
            continue
        for item in items:
            if not isinstance(item, dict):
                continue
            asym = _first(item, ("walking_asymmetry_pct", "walking_asymmetry_percentage"), PERCENT)
            steady = _first(item, ("walking_steadiness_pct", "walking_steadiness"), PERCENT)
            double_sup = _first(item, ("double_support_pct", "walking_double_support_percentage"), PERCENT)
            if all(v is None for v in (asym, steady, double_sup)):
                continue
            day = _parse_date(item.get("date"))
            if day is None:
                continue
            by_day[day] = {
                "date": day.isoformat(),
                "walking_asymmetry_pct": round(asym, 1) if asym is not None else None,
                "walking_steadiness_pct": round(steady, 1) if steady is not None else None,
                "double_support_pct": round(double_sup, 1) if double_sup is not None else None,
            }
    return by_day


def summarize_gait(payload, today):
    """Latest gait reading with staleness and 28-day asymmetry baseline, or None."""
    by_day = {d: r for d, r in _extract_gait_rows(payload).items() if d <= today}
    if not by_day:
        return None
    days_desc = sorted(by_day, reverse=True)
    latest_day = days_desc[0]
    stale_days = (today - latest_day).days
    latest = dict(by_day[latest_day], stale_days=stale_days)
    cutoff_28d = today - dt.timedelta(days=28)
    prev_asym = [by_day[d]["walking_asymmetry_pct"] for d in days_desc[1:]
                 if d >= cutoff_28d and by_day[d]["walking_asymmetry_pct"] is not None]
    baseline_asym = round(statistics.median(prev_asym), 1) if len(prev_asym) >= 3 else None
    return {
        "latest": latest,
        "fresh_for_card": stale_days <= CARD_GAIT_MAX_STALE_DAYS,
        "asymmetry_baseline_28d_pct": baseline_asym,
    }


def build_enrichment(payload, garmin_raw_items, tz, now, *, compared_since=WHOLE_WINDOW):
    """Build the `apple_health` evidence block from a parsed payload, or None if payload is invalid."""
    if not isinstance(payload, dict):
        return None
    today = now.date()
    ext_card, ext_7d, deduped, not_compared = dedupe_workouts(
        payload.get("workouts"), garmin_raw_items, tz, now, compared_since=compared_since)
    body = summarize_body_composition(payload, today)
    gait = summarize_gait(payload, today)
    return {
        "role": "secondary",
        "external_activities": ext_card,
        "external_workouts_7d": ext_7d,
        "deduped_workouts": deduped,
        "workouts_not_compared": not_compared,
        "body_composition": body,
        "gait": gait,
    }


# --- Progressive onboarding state machine (persisted in onboarding.json under "apple_health") ---

def load_state():
    marks = onboarding.load_marks(state.state_dir())
    raw = marks.get("apple_health")
    return dict(raw) if isinstance(raw, dict) else {}


def _update(change):
    """Apply change(record) -> record to the saved record as one read-change-write under the
    onboarding.json lock, so a concurrent run cannot lose it. Returns the changed record; a state
    directory that cannot be written leaves it unsaved, as state.mark_onboarding does."""
    try:
        directory = state.state_dir()
        path = directory / onboarding.MARKS_FILE
        with state.locked(path):
            marks = onboarding.load_marks(directory)
            raw = marks.get("apple_health")
            record = change(dict(raw) if isinstance(raw, dict) else {})
            marks["apple_health"] = record
            state.write_private_json(path, marks)
            return record
    except OSError:
        return change(load_state())


def _stamp(record, now_ts):
    record["updated_at"] = int(time.time()) if now_ts is None else int(now_ts)
    return record


def record_connected(today, *, now_ts=None):
    """Note that host data with at least one usable reading arrived. Marks Apple Health connected
    unless the user declined it; only the user's own `apple-health set` changes that."""
    def change(cur):
        if cur.get("status") != "declined":
            cur["status"] = "connected"
        cur["last_synced_date"] = today.isoformat()
        return _stamp(cur, now_ts)
    return _update(change)


def record_user_choice(choice, *, today=None, now_ts=None):
    """Persist an explicit user decision: connected, declined, or deferred."""
    if choice not in USER_STATUSES:
        raise ValueError(f"unsupported apple_health status: {choice}")

    def change(cur):
        cur["status"] = choice
        if choice == "deferred" and today is not None:
            # Deferring answers an invitation. One already recorded within the cooldown is that
            # invitation; otherwise the offer was made in chat and counts now.
            last = _parse_date(cur.get("last_prompted_date"))
            if last is None or not 0 <= (today - last).days < PROMPT_COOLDOWN_DAYS:
                cur["prompted_count"] = int(cur.get("prompted_count") or 0) + 1
            cur["last_prompted_date"] = today.isoformat()
        return _stamp(cur, now_ts)
    return _update(change)


def record_prompt_shown(today, *, now_ts=None):
    """Record that the weekly-review Apple Health prompt was shown to the user."""
    def change(cur):
        cur["prompted_count"] = int(cur.get("prompted_count") or 0) + 1
        cur["last_prompted_date"] = today.isoformat()
        if cur.get("status") not in USER_STATUSES:
            cur["status"] = "deferred"
        return _stamp(cur, now_ts)
    return _update(change)


def should_prompt(host_status, today, *, is_weekly_review=False, record=None):
    """True only when a capable host reports Apple Health is available (not connected), the user
    has neither connected nor declined, cooldown and max-prompt caps allow, and this is a weekly
    review (never Day 0)."""
    if not is_weekly_review:
        return False
    if host_status != "available":
        return False
    cur = load_state() if record is None else (record or {})
    if cur.get("status") in ("connected", "declined"):
        return False
    if int(cur.get("prompted_count") or 0) >= MAX_PROMPTS:
        return False
    last = _parse_date(cur.get("last_prompted_date"))
    if last is not None and (today - last).days < PROMPT_COOLDOWN_DAYS:
        return False
    return True


def prompt_copy(lang):
    """Short, non-intrusive opt-in invitation for the end of the first weekly review."""
    if lang == "ja":
        return ("今週は時計の同期が安定していました。体組成計の測定や時計を外した筋トレの記録も、"
                "毎日のアドバイスと週の振り返りに活用できます。Appleヘルスケアと連携しますか？")
    if lang == "fr":
        return ("La synchronisation de votre montre a été régulière cette semaine. Pour inclure les mesures "
                "de votre balance ou vos séances sans Garmin dans vos conseils et bilans hebdomadaires, "
                "voulez-vous connecter Apple Santé ?")
    if lang == "zhs":
        return ("这周手表同步都很稳定了。如果你有用体脂秤，或在健身房没戴表做力量训练，"
                "可以把 Apple Health 连给助理，之后的建议和每周回顾就能一起算进去——要现在连吗？")
    if lang == "en":
        return ("Your watch sync has been steady this week. If you use a smart scale or log gym "
                "workouts without your Garmin, connecting Apple Health lets your assistant include "
                "them in daily advice and weekly reviews—want to connect it now?")
    return ("這週手錶同步都很穩定了。如果你有用體脂計，或在健身房沒戴錶做重訓，"
            "可以把 Apple Health 連給助理，之後的建議和每週回顧就能一起算進去——要現在連嗎？")


def status_summary(host_status, today, *, is_weekly_review=False, lang="zht"):
    """Structured status for `brief.py apple-health status` and weekly-review integration."""
    cur = load_state()
    prompt = should_prompt(host_status, today, is_weekly_review=is_weekly_review, record=cur)
    out = {
        "kind": "apple_health_status",
        "saved_status": cur.get("status") or "unknown",
        "host_status": host_status or "unknown",
        "prompted_count": int(cur.get("prompted_count") or 0),
        "last_prompted_date": cur.get("last_prompted_date"),
        "last_synced_date": cur.get("last_synced_date"),
        "should_prompt": prompt,
    }
    if prompt:
        out["prompt"] = prompt_copy(lang)
    return out


def has_data(enrichment):
    """True when the enrichment holds at least one usable workout, body or gait reading."""
    if not enrichment:
        return False
    return bool(enrichment["external_workouts_7d"] or enrichment["deduped_workouts"]
                or enrichment["workouts_not_compared"] or enrichment["body_composition"] or enrichment["gait"])


def _day_start(day, tz):
    return dt.datetime.combine(day, dt.time(), tzinfo=tz)


def compared_activities(garmin_raw_items, garmin_complete, tz, now, history=None):
    """(Garmin activities, start of the time range they cover or None) for workout dedupe.

    garmin_raw_items is the morning read of yesterday and today; history, when that read was
    complete too, is (first date, activities) of the training-load read that ends the day before
    yesterday. Together they cover the 7-day window without another Garmin request."""
    if not garmin_complete:
        return [], None
    if history is not None:
        first, items = history
        return list(garmin_raw_items) + list(items), _day_start(first, tz)
    return garmin_raw_items, _day_start(now.date() - dt.timedelta(days=1), tz)


def enrich_morning(facts, garmin_raw_items, tz, now, *, path=None, host_status=None,
                   garmin_complete=True, history=None):
    """Attach optional `apple_health` enrichment to morning facts without touching Garmin core.

    - Never modifies `overnight_deviation`, `recovery_score`, `sleep`, `hrv`, `resting_hr`, or
      Garmin `yesterday_activities`.
    - Missing or corrupt files leave the Garmin facts as they are, with only a short
      `apple_health_note` for the host. The caller treats any exception the same way.
    - A file with at least one usable reading marks `apple_health: connected` in
      `onboarding.json` (see record_connected); a host status alone never does.
    """
    payload = load_payload(path)
    if path and payload is None:
        facts["apple_health_note"] = NOTE_UNREADABLE
    if payload is not None:
        items, since = compared_activities(garmin_raw_items, garmin_complete, tz, now, history)
        enrichment = build_enrichment(payload, items, tz, now, compared_since=since)
        if has_data(enrichment):
            record_connected(now.date())
            facts["apple_health"] = enrichment
        else:
            facts["apple_health_note"] = NOTE_EMPTY
    return facts
