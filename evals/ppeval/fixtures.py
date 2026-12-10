"""Synthetic Garmin fixtures, journal sets, answer logs and plans, built for a pinned clock.

Ported from the 2026-12-06 eval's build_scenarios.py. Dates are real: A is the scenario's local
"today" from `clock.Clock`, so nothing has to be shifted after the build. Every value is made up.
"""
from __future__ import annotations

import datetime as dt
import importlib.util
import pathlib
import sys
import threading

UTC = dt.timezone.utc
USUAL_SLEEP = [26400, 27000, 25800, 26700, 26100, 27300, 26400]  # about 7 h 20 min
RUN_DAYS = [-29, -27, -24, -22, -20, -17, -15, -13, -10, -8, -6, -3]   # 12 distinct days
STRENGTH_DAYS = [-28, -25, -21, -18, -14, -11, -7, -4]                  # 8 distinct days


def wall_ms(day, hh, mm):
    """Garmin *Local epoch ms: local wall clock encoded as if it were UTC."""
    return int(dt.datetime(day.year, day.month, day.day, hh, mm, tzinfo=UTC).timestamp() * 1000)


def night(c, delta, seconds, start=(23, 20), resp=14.0, score=80, need=450):
    cal = c.day(delta)
    prev = c.day(delta - 1)
    start_ms = wall_ms(prev, *start) if start[0] >= 12 else wall_ms(cal, *start)
    end_ms = start_ms + (seconds + 15 * 60) * 1000
    return {
        "calendarDate": cal.isoformat(),
        "sleepTimeSeconds": seconds,
        "averageRespirationValue": resp,
        "sleepNeed": {"actual": need, "baseline": 450, "feedback": "NO_CHANGE"},
        "nextSleepNeed": {"actual": need, "baseline": 450, "feedback": "NO_CHANGE",
                          "trainingFeedback": "NO_CHANGE", "hrvAdjustment": "NO_CHANGE",
                          "sleepHistoryAdjustment": "NO_CHANGE", "napAdjustment": "NO_CHANGE"},
        "sleepScores": {"overall": {"value": score}},
        "sleepStartTimestampLocal": start_ms,
        "sleepEndTimestampLocal": end_ms,
        "sleepAlignment": {"optimalSleepWindowEndMins": 435},
    }


def history_nights(c, last_night=None, include_last=True):
    rows = [night(c, -o, USUAL_SLEEP[o % 7]) for o in range(28, 0, -1)]
    if include_last:
        rows.append(last_night or night(c, 0, 26700))
    return rows


def arrival(c):
    """When last night's data reached Garmin: 07:20 local, or 10 minutes ago if that is earlier."""
    now = c.now()
    usual = c.at(0, 7, 20)
    at = min(usual, now - dt.timedelta(minutes=10))
    return at.hour, at.minute


def hrv(c, last, status="BALANCED", weekly=72, low=62, high=82):
    return {"hrvSummary": {
        "calendarDate": c.iso(0), "lastNightAvg": last, "weeklyAvg": weekly,
        "baseline": {"balancedLow": low, "balancedUpper": high}, "status": status,
        "createTimeStamp": c.gmt_text(0, *arrival(c)),
    }}


class Activities:
    """Activity rows with stable synthetic IDs."""

    def __init__(self, c):
        self.c = c
        self.next_id = 20000

    def act(self, delta, kind, name, start, minutes, load, hr, aid=None, **extra):
        if aid is None:
            self.next_id += 1
            aid = self.next_id
        seconds = float(minutes * 60)
        row = {
            "activityId": aid,
            "activityName": name,
            "activityType": {"typeKey": kind},
            "startTimeLocal": f"{self.c.iso(delta)} {start}:00",
            "duration": seconds,
            "elapsedDuration": seconds,
            "averageHR": float(hr),
            "activityTrainingLoad": float(load),
        }
        row.update(extra)
        return row

    def history(self, run_days=RUN_DAYS, strength_days=STRENGTH_DAYS):
        rows = []
        for i, o in enumerate(run_days):
            long_run = i % 4 == 3
            rows.append(self.act(o, "running", "Taipei Running", "18:40",
                                 80 if long_run else 45, 150 if long_run else 70 + (i % 3) * 8,
                                 146 if long_run else 141))
        for i, o in enumerate(strength_days):
            rows.append(self.act(o, "strength_training", "Strength", "07:00", 50, 38 + (i % 3) * 4, 112))
        return sorted(rows, key=lambda r: r["startTimeLocal"])


def fixture(c, *, hrv_data, nights, rhr=(50, 49), spo2=(96, 91), battery=(82, 70), activities,
            daily=None):
    summary = None
    if battery is not None or daily:
        row = {"calendarDate": c.iso(0)}
        if battery is not None:
            row["bodyBattery"] = {"latestValue": battery[0], "chargedValue": battery[1]}
        row.update(daily or {})
        summary = {"data": [row]}
    return {
        "hrv": hrv_data,
        "sleep_nights": nights,
        "heart_rate": None if rhr is None else {"restingHeartRate": rhr[0],
                                                "lastSevenDaysAvgRestingHeartRate": rhr[1]},
        "spo2": None if spo2 is None else {"avgSleepSpO2": spo2[0], "lowestSpO2": spo2[1]},
        "summary": summary,
        "activities": activities,
    }


# ---------- journal ----------

PERSONAL_SET = {
    "version": 1,
    "lang": "zht",
    "max_questions": 5,
    "questions": [
        {"id": "symptoms"},
        {"id": "feel_today"},
        {"id": "alcohol", "prompt": "昨天有喝酒嗎？",
         "options": [{"value": "none", "label": "沒喝"}, {"value": "1_2", "label": "1–2 杯"},
                     {"value": "3_plus", "label": "3 杯以上"}],
         "usual": ["none"]},
        {"id": "caffeine_last", "prompt": "昨天最後一杯咖啡幾點？",
         "options": [{"value": "none", "label": "沒喝"}, {"value": "before_14", "label": "14 點前"},
                     {"value": "14_16", "label": "14–16 點"}, {"value": "after_16", "label": "16 點後"}],
         "usual": ["none", "before_14"]},
        {"id": "late_meal", "prompt": "昨天晚餐／宵夜？"},
    ],
}

FULL_USUAL = {"symptoms": "none", "feel_today": "4", "alcohol": "none", "caffeine_last": "before_14",
              "late_meal": "normal"}


_LOAD_LOCK = threading.Lock()  # sys.path is shared by the parallel runs (--jobs)


def load_checkout_module(repo, name):
    """Import one module of the checkout under test, with its scripts/ on the path as brief.py has it."""
    scripts = pathlib.Path(repo) / "scripts"
    path = scripts / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"pp_eval_{name}_{abs(hash(str(path)))}", path)
    module = importlib.util.module_from_spec(spec)
    with _LOAD_LOCK:
        sys.path.insert(0, str(scripts))
        try:
            spec.loader.exec_module(module)
        finally:
            sys.path.remove(str(scripts))
    return module


def load_journal_module(repo):
    """The checkout's journal module, so answer digests match it."""
    return load_checkout_module(repo, "journal")


def plan_header(repo):
    """The version fields the checkout writes into a plan file (none for a checkout without versioning)."""
    version = getattr(load_checkout_module(repo, "coach"), "PLAN_SCHEMA_VERSION", None)
    return {} if version is None else {"schema_version": version}


class Journal:
    def __init__(self, c, repo):
        self.c = c
        self.mod = load_journal_module(repo)
        lib = self.mod.load_library()
        questions, errors = self.mod.validate_personal(PERSONAL_SET, lib)
        if errors:
            raise ValueError(f"eval journal set no longer validates: {errors}")
        self.questions = questions
        self.by_id = {q["id"]: q for q in questions}

    def row(self, for_delta, recorded_delta, hhmm, answers):
        """Exactly the row `journal record` appends for this personal set."""
        return {
            "for_date": self.c.iso(for_delta),
            "recorded_at": self.c.at(recorded_delta, *(int(x) for x in hhmm.split(":"))).isoformat(),
            "set_digest": self.mod.set_digest(self.questions, include_period=True),
            "answers": answers,
            "update": True,
            "question_digests": {qid: self.mod.question_digest(self.by_id[qid]) for qid in answers},
        }

    def header_rows(self):
        """The first line the checkout writes to a new answers log (none for a checkout without versioning)."""
        version = getattr(self.mod, "LOG_SCHEMA_VERSION", None)
        return [] if version is None else [{"schema_version": version}]

    def history(self, deltas):
        """Ordinary complete days (for_date delta, recorded the next morning)."""
        return [self.row(o, o + 1, "07:55", dict(FULL_USUAL)) for o in deltas]


# ---------- plans ----------

def plan(c, sessions, week_start):
    return {"version": 1,
            "athlete": {"goal": "10K 進步並維持肌力", "threshold_pace_sec_per_km": 285, "easy_hr_cap_bpm": 142},
            "week_start": c.iso(week_start), "sessions": sessions}


INTERVALS = {
    "sport": "run", "intensity": "quality", "title": "4x1k 間歇", "duration_min": 45,
    "easy_fallback": "30分輕鬆跑 心率<142",
    "steps": [
        {"kind": "work", "name": "暖身", "duration_min": 10, "target": {"kind": "open"}},
        {"kind": "repeat", "repetitions": 4, "steps": [
            {"kind": "work", "name": "快跑", "distance_m": 1000, "target": {"kind": "pace", "low_sec_per_km": 270}},
            {"kind": "work", "name": "慢跑", "duration_min": 2, "target": {"kind": "open"}}]},
        {"kind": "work", "name": "緩和", "duration_min": 5, "target": {"kind": "open"}},
    ],
}

EIGHT_HUNDREDS = {**INTERVALS, "title": "6x800 間歇", "steps": [
    {"kind": "work", "name": "暖身", "duration_min": 12, "target": {"kind": "open"}},
    {"kind": "repeat", "repetitions": 6, "steps": [
        {"kind": "work", "name": "快跑", "distance_m": 800, "target": {"kind": "pace", "low_sec_per_km": 265}},
        {"kind": "work", "name": "慢跑", "duration_min": 2, "target": {"kind": "open"}}]},
    {"kind": "work", "name": "緩和", "duration_min": 8, "target": {"kind": "open"}}]}


def session(c, delta, **fields):
    return {"date": c.iso(delta), **fields}
