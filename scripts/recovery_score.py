"""The morning recovery score, computed by the program from the user's own readings.

The score answers "how hard can today be?" on 0-100 and sets the morning pose (67+ push, 34-66 easy,
0-33 rest). Every user gets the same formula; each reading is compared with that user's own range or
recent history, so the same numbers give the same score on any host.

Each reading adds or removes points from INTERCEPT. A missing reading adds nothing. Weights were fitted
with sign constraints against Garmin Training Readiness on one athlete's mornings, then rounded; the
direction of every weight is fixed by physiology, not by the fit. Change them only with a replay that
reports agreement with Garmin's levels and with the user's own daily feel, and bump VERSION."""

VERSION = 1

PUSH_MIN, REST_MAX = 67, 33
INTERCEPT = 73.5
NEUTRAL_SLEEP_SCORE = 75
NEUTRAL_STRESS = 30
# Points per unit of each term; see terms() for the units.
WEIGHTS = {
    "sleep_last_night": 0.5,
    "sleep_last_3_nights": 0.9,
    "hrv_7_day": 4.0,
    "hrv_last_night": 1.0,
    "resting_hr": 0.5,
    "stress_last_3_days": 0.1,
    "load_yesterday": 5.0,
    "load_ramp": 7.0,
}
# Two or more readings outside the user's range rule out a push day.
DEVIATION_CAP = PUSH_MIN - 1
DEVIATION_SIGNAL = 2


def _clip(value, low, high):
    return max(low, min(high, value))


def _number(value):
    return value if type(value) in (int, float) else None


def _range_position(value, low, high):
    """Where value sits in Garmin's balanced HRV range: 0 at its middle, -1 at its low edge, +1 at its top."""
    if None in (value, low, high) or high <= low:
        return None
    return _clip((value - (low + high) / 2) / ((high - low) / 2), -3.0, 1.5)


def terms(inputs):
    """Each reading in its own unit, signed so that a larger value means more ready; None when missing.

    inputs: sleep_score, sleep_scores_3 (last night and up to two nights before), hrv_7_day,
    hrv_last_night, hrv_low, hrv_high (Garmin's balanced range), rhr_today, rhr_7_day, stress_3_days
    (average stress of the three days before today), load_yesterday, load_typical_day (median load of
    a training day over the previous four weeks), load_7_days, load_weekly_28_days."""
    get = lambda key: _number(inputs.get(key))
    nights = [s for s in (inputs.get("sleep_scores_3") or []) if _number(s) is not None]
    out = {
        "sleep_last_night": None if get("sleep_score") is None else get("sleep_score") - NEUTRAL_SLEEP_SCORE,
        "sleep_last_3_nights": (sum(nights) / len(nights) - NEUTRAL_SLEEP_SCORE) if len(nights) >= 2 else None,
        "hrv_7_day": _range_position(get("hrv_7_day"), get("hrv_low"), get("hrv_high")),
        "hrv_last_night": _range_position(get("hrv_last_night"), get("hrv_low"), get("hrv_high")),
        "resting_hr": (None if get("rhr_today") is None or get("rhr_7_day") is None
                       else _clip(get("rhr_7_day") - get("rhr_today"), -10.0, 5.0)),
        "stress_last_3_days": None if get("stress_3_days") is None else NEUTRAL_STRESS - get("stress_3_days"),
        "load_yesterday": None,
        "load_ramp": None,
    }
    typical, yesterday = get("load_typical_day"), get("load_yesterday")
    if yesterday is not None and typical:
        out["load_yesterday"] = -_clip(yesterday / typical, 0.0, 3.0)
    week, weekly = get("load_7_days"), get("load_weekly_28_days")
    if week is not None and weekly:
        out["load_ramp"] = -_clip(week / weekly - 1.0, 0.0, 2.0)
    return out


def band(score):
    """The morning pose for a score."""
    return "push" if score >= PUSH_MIN else "rest" if score <= REST_MAX else "easy"


def compute(inputs, deviation_count=0):
    """The score with what went into it, or None without last night's sleep score.

    Returns score, band, version, used (terms that had a reading), missing, calibrating (the watch
    measures HRV but Garmin has not set its range yet, or fewer than two of the last three nights have a
    sleep score) and capped (two or more readings outside range held it below push)."""
    parts = terms(inputs)
    if parts["sleep_last_night"] is None:
        return None
    used = [k for k, v in parts.items() if v is not None]
    raw = INTERCEPT + sum(WEIGHTS[k] * parts[k] for k in used)
    score = int(round(_clip(raw, 1, 100)))
    capped = (deviation_count or 0) >= DEVIATION_SIGNAL and score > DEVIATION_CAP
    if capped:
        score = DEVIATION_CAP
    calibrating = ((parts["hrv_7_day"] is None and _number(inputs.get("hrv_last_night")) is not None)
                   or parts["sleep_last_3_nights"] is None)
    return {"score": score, "band": band(score), "version": VERSION, "used": used,
            "missing": [k for k in parts if k not in used], "calibrating": calibrating, "capped": capped}
