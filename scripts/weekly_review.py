"""The weekly review: Monday morning in chat, after today's advice and before the day's questions.

It covers last week, Monday to Sunday, and includes Sunday night through Monday morning. Its four sections come in this order, and a section without data is left out:

1. conclusion: one sentence the assistant writes from the others;
2. body: sleep, HRV and resting heart rate against the user's own range and the week before, and
   whether the user still trained hard on days of low recovery (from the recovery scores the watch
   cards carried; the review says when a score was still calibrating);
3. journal: days with symptoms, and one result for each question that can be compared;
4. next_week: one sentence on next week; with a plan, last week's recorded and missed sessions.

It is recomputed from Garmin and the journal every time; nothing here is stored.
"""
from __future__ import annotations

import datetime as dt
import os
import statistics

import journal
import recovery_score
import weekly_report

# The user's own range: mean +/- one standard deviation of the nights before last week.
RANGE_NIGHTS = 28
RANGE_MIN_NIGHTS = 10
REVIEW_WEEKDAY = 0  # Monday
FEEL_ID = "feel_today"
FEEL_POSE = {"1": "rest", "2": "rest", "3": "easy", "4": "push", "5": "push"}  # the library's 1 poor to 5 great
FEEL_MIN_DAYS = 4  # fewer days with both a score and a feel leave the comparison out


def review_weekday():
    """Monday; GARMIN_BRIEF_REVIEW_WEEKDAY (0 Monday to 6 Sunday) moves it, for the eval harness, whose
    runs happen on the real date."""
    override = os.environ.get("GARMIN_BRIEF_REVIEW_WEEKDAY", "").strip()
    return int(override) if override.isdigit() and int(override) < 7 else REVIEW_WEEKDAY


def is_review_day(today):
    return today.weekday() == review_weekday()


def last_week(today):
    """The seven days before the most recent review day on or before `today` (Monday to Sunday)."""
    start = today - dt.timedelta(days=(today.weekday() - review_weekday()) % 7)
    return [(start - dt.timedelta(days=7 - i)).isoformat() for i in range(7)]


def _days_before(first, count):
    start = dt.date.fromisoformat(first)
    return [(start - dt.timedelta(days=count - i)).isoformat() for i in range(count)]


def _values(nights, dates, measure):
    return [v for v in (journal.finite_number((nights.get(d) or {}).get(measure)) for d in dates) if v is not None]


def personal_range(values):
    """(low, high) as mean +/- one standard deviation, or None with fewer than RANGE_MIN_NIGHTS."""
    if len(values) < RANGE_MIN_NIGHTS:
        return None
    mean, sd = statistics.fmean(values), statistics.stdev(values)
    return round(mean - sd, 1), round(mean + sd, 1)


def metric_summary(nights, measure, week, given_range=None):
    """Last week's average of one reading against the user's range and the week before; None without
    a reading last week. `given_range` (such as Garmin's balanced HRV range) wins over the computed one."""
    values = _values(nights, week, measure)
    if not values:
        return None
    previous = _values(nights, _days_before(week[0], 7), measure)
    computed = personal_range(_values(nights, _days_before(week[0], RANGE_NIGHTS), measure))
    low_high = tuple(given_range) if given_range and None not in given_range else computed
    average = statistics.fmean(values)
    position, outside = None, {}
    if low_high:
        position = "below" if average < low_high[0] else "above" if average > low_high[1] else "within"
        # Night by night, so "below on most nights" is told from "one bad night pulled the average".
        outside = {"nights_below": sum(v < low_high[0] for v in values),
                   "nights_above": sum(v > low_high[1] for v in values)}
    return {"week_avg": round(average, 1), "nights": len(values),
            "previous_week_avg": round(statistics.fmean(previous), 1) if previous else None,
            "change": round(average - statistics.fmean(previous), 1) if previous else None,
            "range": list(low_high) if low_high else None, "position": position, **outside}


def hard_on_low_recovery(week, nights, loads, typical_load):
    """Days of low recovery last week and those of them with a training load at or above the user's
    typical training day; None without recovery scores. A day without a score is left out, not
    counted as low. `calibrating` says whether any score was still calibrating, `score_versions` which
    formulas made them."""
    rows = {d: nights[d] for d in week if journal.finite_number((nights.get(d) or {}).get("recovery_score")) is not None}
    if not rows:
        return None
    low = [d for d in week if d in rows and rows[d]["recovery_score"] <= recovery_score.REST_MAX]
    hard = [d for d in low if typical_load and journal.finite_number((loads or {}).get(d)) is not None
            and loads[d] >= typical_load]
    return {"scored_days": len(rows), "low_recovery_days": low, "trained_hard_on": hard,
            "calibrating": any(r.get("calibrating") is True for r in rows.values()),
            "score_versions": sorted({r["score_version"] for r in rows.values() if type(r.get("score_version")) is int})}


def score_and_feel(dates, nights, questions, by_date):
    """Each of `dates` with a recovery score or a feel_today answer: date, recovery_score,
    score_version, calibrating and feel (None when missing). A feel_today answer filed under a day
    describes the next morning, the morning its score belongs to. With feel_today out of the set,
    earlier answers count by the library's values."""
    feel_q = next((q for q in questions if q["id"] == FEEL_ID), None)
    feels = {}
    for day, entry in by_date.items():
        if feel_q is not None:
            value = journal.matching_answers(entry, [feel_q]).get(FEEL_ID)
        else:
            value = (entry.get("answers") or {}).get(FEEL_ID)
        observed = journal._parse_date(day)
        if value in FEEL_POSE and observed is not None:
            feels[(observed + dt.timedelta(days=1)).isoformat()] = value
    labels = {o["value"]: o["label"] for o in feel_q["options"]} if feel_q else {}
    out = []
    for day in dates:
        row = nights.get(day) or {}
        score = journal.finite_number(row.get("recovery_score"))
        if score is None and day not in feels:
            continue
        feel = feels.get(day)
        out.append({"date": day, "recovery_score": score, "score_version": row.get("score_version"),
                    "calibrating": bool(row.get("calibrating")) if score is not None else None,
                    "feel": feel, "feel_label": labels.get(feel, feel)})
    return out


def score_vs_feel(week, nights, questions, by_date):
    """Last week's days with both a recovery score and a feel: the days where they were opposite (a push
    score with a feel of 1-2, a rest score with 4-5), and how many agreed, the score's pose (push, easy,
    rest) at most one step from the feel's (4-5, 3, 1-2). None with fewer than FEEL_MIN_DAYS such days."""
    days = [d for d in score_and_feel(week, nights, questions, by_date)
            if d["recovery_score"] is not None and d["feel"] is not None]
    if len(days) < FEEL_MIN_DAYS:
        return None
    poses = [(recovery_score.band(d["recovery_score"]), FEEL_POSE[d["feel"]]) for d in days]
    opposite = [{k: d[k] for k in ("date", "recovery_score", "feel", "feel_label", "calibrating")}
                for d, (score, feel) in zip(days, poses) if {score, feel} == {"push", "rest"}]
    return {"days": len(days), "agreed": len(days) - len(opposite), "opposite": opposite,
            "calibrating_days": sum(d["calibrating"] for d in days)}


def journal_section(week, questions, by_date, link_entries=None, nights=None):
    """Days with symptoms last week (with the symptom the user chose), how the recovery score matched the user's feel, and one result
    per comparable question; None when the week has no answers and nothing can be compared."""
    by_id = {q["id"]: q for q in questions}
    symptoms = by_id.get("symptoms")
    answered, unwell = [], {}
    if symptoms is not None:
        shift = 1 if symptoms["period"] == "morning" else 0
        for day, entry in by_date.items():
            observed = journal._parse_date(day)
            value = journal.matching_answers(entry, [symptoms]).get("symptoms")
            if observed is None or value is None:
                continue
            observed = (observed + dt.timedelta(days=shift)).isoformat()
            if observed in week:
                answered.append(observed)
                if value != "none":  # as journal record reports a symptom
                    unwell[observed] = next((o["label"] for o in symptoms["options"] if o["value"] == value), value)
    results = []
    for entry in link_entries or []:
        q = by_id.get(entry["id"])
        if q is None or not entry["comparable"]:
            continue
        results.append({
            "id": q["id"], "prompt": q["prompt"],
            "unusual": [o["label"] for o in q["options"] if o["value"] not in q["usual"]],
            "visible": entry["visible"],
            "measures": {m: {k: v[k] for k in ("usual_mean", "unusual_mean", "difference", "visible",
                                                "usual_mornings", "unusual_mornings")}
                         for m, v in entry["measures"].items() if "difference" in v},
        })
    feel = score_vs_feel(week, nights or {}, questions, by_date)
    if not answered and not results and feel is None:
        return None
    return {"name": "journal", "symptom_days": [{"date": d, "label": unwell[d]} for d in sorted(unwell)],
            "answered_days": len(answered),
            **({"score_vs_feel": feel} if feel else {}), "comparisons": results}


def plan_week(week, sessions):
    """A match establishes the sport and date, not the prescribed effort or intervals."""
    if not sessions:
        return None
    in_week = [s for s in sessions if s.get("date") in week and s.get("sport") != "rest"]
    if not in_week:
        return None
    pick = lambda statuses: [{"date": s["date"], "title": s.get("title") or s.get("sport")}
                             for s in in_week if s.get("status") in statuses]
    matched = [{"date": s["date"], "sport": s["sport"], "actual_minutes": s.get("actual_minutes")}
               for s in in_week if s.get("status") == "completed" and s.get("sport")]
    return {"recorded": matched, "missed": pick(("missed",)),
            "different_sport": pick(("completed_different_sport",))}


def review(today, nights, questions=(), by_date=None, *, link_entries=None, hrv_range=None,
           loads=None, typical_load=None, plan_sessions=None):
    """The weekly review sent on `today`, even when sleep is missing.

    nights: readings.read() rows by morning date, covering last week and, for the user's range, up
    to RANGE_NIGHTS before it. loads: {date: training load} for last week. link_entries: journal.links()
    up to last Sunday. plan_sessions: coach.reconcile_plan()'s sessions."""
    week = last_week(today)
    sleep_week = weekly_report.sleep_dates(week)
    slept = len(_values(nights, sleep_week, "sleep_minutes"))
    body = {"name": "body"}
    for measure, given in (("sleep_minutes", None), ("hrv", hrv_range), ("resting_hr", None)):
        dates = sleep_week if measure == "sleep_minutes" else week
        summary = metric_summary(nights, measure, dates, given)
        if summary and measure == "sleep_minutes":
            previous = _values(nights, _days_before(dates[0], 7), measure)
            if min(slept, len(previous)) < weekly_report.MIN_COMPARABLE_NIGHTS:
                summary.update(previous_week_avg=None, change=None)
        if summary is not None:
            body[measure] = summary
    effort = hard_on_low_recovery(week, nights, loads, typical_load)
    if effort is not None:
        body["recovery"] = effort
    sections = [{"name": "conclusion"}]
    if len(body) > 1:
        sections.append(body)
    journal_part = journal_section(week, list(questions), by_date or {}, link_entries, nights)
    if journal_part is not None:
        sections.append(journal_part)
    next_week = {"name": "next_week"}
    plan = plan_week(week, plan_sessions)
    if plan is not None:
        next_week["plan"] = plan
    sections.append(next_week)
    return {"kind": "weekly_review", "week": {"from": week[0], "to": week[-1]}, "sleep_nights": slept,
            "sections": sections}
