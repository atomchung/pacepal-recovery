#!/usr/bin/env python3
"""Lightweight local/cloud-agent Coach core using only Python standard library.

Provides deterministic training-plan guardrails, 28-day Garmin Personal API activity
analysis, planned-vs-actual reconciliation, and watch-card plan adaptation for
garmin-recovery-brief and PacePal.
"""
from __future__ import annotations

import datetime as dt
import json
import pathlib
import sys
from typing import Any

MAX_HEADLINE = 18
MAX_SUB = 26
MAX_DETAIL = 120
MAX_PLAN = 72
MAX_NOTIFY_BODY = 80
PLAN_CARD_EXPIRES_MIN = 960  # 16h (within Bridge's 18h max TTL) so evening long-press recalls today's plan

VALID_SPORTS = frozenset({"run", "strength", "cross", "rest"})
VALID_INTENSITIES = frozenset({"rest", "easy", "moderate", "quality"})

_RUN_TYPES = frozenset({
    "running",
    "trail_running",
    "treadmill_running",
    "track_running",
    "indoor_running",
    "street_running",
    "ultra_run",
})
_STRENGTH_TYPES = frozenset({
    "strength_training",
    "functional_strength_training",
    "fitness_equipment",
    "hiit",
    "indoor_cardio",
})
_CROSS_TYPES = frozenset({
    "cycling",
    "indoor_cycling",
    "virtual_ride",
    "mountain_biking",
    "gravel_cycling",
    "lap_swimming",
    "open_water_swimming",
    "swimming",
    "rowing",
    "indoor_rowing",
    "elliptical",
    "stair_climbing",
    "hiking",
    "walking",
    "yoga",
    "pilates",
})


VALID_CARD_LANGS = ("en", "zht", "zhs")


def normalize_lang(value: Any, *, strict: bool = False) -> str:
    """Normalize watch/CLI language code to 'zht', 'zhs', or 'en' (fallback)."""
    if value is None:
        return "en"
    raw = str(value).strip().lower().replace("_", "-")
    if not raw or raw == "other":
        return "en"
    if raw in ("zht", "zh-hant", "zh-tw", "zh-hk", "zh-mo", "cht"):
        return "zht"
    if raw in ("zhs", "zh-hans", "zh-cn", "zh-sg", "chs"):
        return "zhs"
    if raw in ("en", "eng", "en-us", "en-gb"):
        return "en"
    if strict:
        raise ValueError(f"unsupported language {value!r}; use en, zht, or zhs")
    return "en"


def is_printable_watch_char(ch: str) -> bool:
    code = ord(ch)
    return (
        0x20 <= code <= 0xFFFF
        and not (0x7F <= code <= 0x9F)
        and not (0xD800 <= code <= 0xDFFF)
        and code not in (0x2028, 0x2029)
    )


def is_printable_watch_text(text: str) -> bool:
    return all(is_printable_watch_char(ch) for ch in text)


def clean_watch_text(text: Any, max_len: int, uppercase: bool = False) -> str:
    """Collapse whitespace, strip control/non-BMP chars, and trim to max_len."""
    cleaned = "".join(ch if is_printable_watch_char(ch) else " " for ch in str(text or ""))
    cleaned = " ".join(cleaned.split())
    if uppercase:
        cleaned = cleaned.upper()
    if len(cleaned) <= max_len:
        return cleaned
    return cleaned[:max_len].rstrip()


def ascii_clean(text: Any, max_len: int, uppercase: bool = False) -> str:
    """Backward-compatible watch text sanitizer preserving printable UTF-8 BMP."""
    return clean_watch_text(text, max_len, uppercase=uppercase)


def format_pace(sec_per_km: int | float) -> str:
    secs = int(round(float(sec_per_km)))
    return f"{secs // 60}:{secs % 60:02d}"


def watch_duration(minutes: int, lang: str = "en") -> str:
    """Format hours and minutes as compact quantities on a watch card."""
    hour_unit, minute_unit = {"zht": ("小時", "分鐘"), "zhs": ("小时", "分钟")}.get(lang, ("h", "min"))
    hours, remainder = divmod(minutes, 60)
    if not hours:
        return f"{remainder}{minute_unit}"
    return f"{hours}{hour_unit}" + (f"{remainder}{minute_unit}" if remainder else "")


def _activity_type_key(item: dict[str, Any]) -> str:
    raw = item.get("activityType")
    if isinstance(raw, dict):
        return str(raw.get("typeKey") or "other").strip().lower()
    if isinstance(raw, str) and raw.strip():
        return raw.strip().lower()
    return str(item.get("type") or "other").strip().lower()


def sport_family(type_key: str) -> str:
    key = (type_key or "").strip().lower()
    if key in _RUN_TYPES or "run" in key:
        return "run"
    if key in _STRENGTH_TYPES or "strength" in key:
        return "strength"
    if key in _CROSS_TYPES:
        return "cross"
    return "other"


def _activity_local_date(item: dict[str, Any]) -> str | None:
    raw = item.get("startTimeLocal") or item.get("start_local") or item.get("date")
    if not raw:
        return None
    text = str(raw).strip()
    if len(text) >= 10 and text[4:5] == "-" and text[7:8] == "-":
        return text[:10]
    return None


def normalize_coach_activity(item: dict[str, Any]) -> dict[str, Any]:
    """Normalize a Garmin Personal API activity item into Coach evidence fields."""
    type_key = _activity_type_key(item)
    dur_sec = item.get("duration")
    minutes = round(float(dur_sec) / 60.0, 1) if dur_sec is not None else item.get("minutes")
    dist_m = item.get("distance")
    dist_km = round(float(dist_m) / 1000.0, 2) if dist_m is not None else item.get("distance_km")

    pace_sec_per_km = None
    avg_speed = item.get("averageSpeed")
    if avg_speed is not None and float(avg_speed) > 0:
        pace_sec_per_km = round(1000.0 / float(avg_speed))
    elif dist_km and dist_km > 0 and dur_sec is not None and float(dur_sec) > 0:
        pace_sec_per_km = round(float(dur_sec) / float(dist_km))

    return {
        "id": item.get("activityId") if "activityId" in item else item.get("id"),
        "date": _activity_local_date(item),
        "start_local": item.get("startTimeLocal") or item.get("start_local"),
        "name": item.get("activityName") or item.get("name"),
        "type": type_key,
        "sport": sport_family(type_key),
        "minutes": round(float(minutes)) if minutes is not None else None,
        "distance_km": dist_km,
        "avg_pace_sec_per_km": pace_sec_per_km if sport_family(type_key) == "run" else None,
        "avg_hr": item.get("averageHR") if "averageHR" in item else item.get("avg_hr"),
        "training_load": (
            item.get("activityTrainingLoad")
            if "activityTrainingLoad" in item
            else item.get("training_load")
        ),
    }


# ---------- structured step rendering (aligned with Coach time_axis model) ----------

def _render_step_duration(step: dict[str, Any], lang: str = "en") -> str:
    is_zh = lang in ("zht", "zhs")
    if step.get("duration_min") is not None:
        val = float(step["duration_min"])
        num = f"{int(val)}" if val.is_integer() else f"{val:g}"
        return f"{num}分" if is_zh else f"{num}min"
    if step.get("duration_sec") is not None:
        secs = int(round(float(step["duration_sec"])))
        if secs % 60 == 0 and secs >= 60:
            return f"{secs // 60}分" if is_zh else f"{secs // 60}min"
        return f"{secs}秒" if is_zh else f"{secs}s"
    if step.get("distance_m") is not None:
        meters = int(round(float(step["distance_m"])))
        if meters >= 1000 and meters % 100 == 0:
            km = meters / 1000.0
            return f"{int(km)}k" if km.is_integer() else f"{km:g}k"
        return f"{meters}m"
    return ""


def _render_step_target(target: Any, lang: str = "en") -> str:
    if not isinstance(target, dict):
        return ""
    is_zh = lang in ("zht", "zhs")
    kind = str(target.get("kind") or "open").strip().lower()
    if kind == "pace":
        low = target.get("low_sec_per_km")
        high = target.get("high_sec_per_km")
        at = "@" if is_zh else "@ "
        if low is not None and high is not None:
            if int(round(float(low))) == int(round(float(high))):
                return f"{at}{format_pace(low)}"
            return f"{at}{format_pace(low)}-{format_pace(high)}"
        if low is not None:
            return f"{at}{format_pace(low)}"
    if kind == "hr_ceiling" and target.get("bpm") is not None:
        bpm = int(round(float(target["bpm"])))
        return f"<{bpm}心率" if is_zh else f"<{bpm}bpm"
    return ""


def _render_work_step(step: dict[str, Any], lang: str = "en") -> str:
    is_zh = lang in ("zht", "zhs")
    dur = _render_step_duration(step, lang=lang)
    tgt = _render_step_target(step.get("target"), lang=lang)
    name = clean_watch_text(step.get("name") or "", 14)
    lower = name.lower()
    if name and lower in ("wu", "warmup", "cd", "cooldown", "jog", "rest", "easy"):
        if is_zh:
            zh_map = {
                "wu": "暖",
                "warmup": "暖",
                "cd": "收",
                "cooldown": "收",
                "jog": "慢跑",
                "rest": "休",
                "easy": "輕鬆" if lang == "zht" else "轻松",
            }
            label = zh_map[lower]
            if dur and not tgt:
                return f"{dur}{label}"
            if dur and tgt:
                return f"{dur}{label}{tgt}"
            return label
        label = "WU" if lower in ("wu", "warmup") else ("CD" if lower in ("cd", "cooldown") else lower)
        if dur and not tgt:
            return f"{dur} {label}"
        if dur and tgt:
            return f"{dur} {label} {tgt}"
        return label
    if is_zh:
        if dur and tgt:
            return f"{dur}{tgt}"
        return dur or tgt or name
    parts = [p for p in (dur, tgt) if p]
    if parts:
        return " ".join(parts)
    return name


def render_steps_watch_plan(steps: Any, lang: str = "en") -> str:
    """Deterministically render structured time_axis-style steps to <= 72 printable chars."""
    lang = normalize_lang(lang)
    if not isinstance(steps, list) or not steps:
        return ""
    rendered: list[str] = []
    for item in steps:
        if not isinstance(item, dict):
            continue
        kind = str(item.get("kind") or "work").strip().lower()
        if kind == "repeat":
            reps = item.get("repetitions")
            inner = item.get("steps") or []
            if not reps or not isinstance(inner, list) or not inner:
                continue
            work_parts = [_render_work_step(s, lang=lang) for s in inner if isinstance(s, dict)]
            work_parts = [p for p in work_parts if p]
            if not work_parts:
                continue
            if len(work_parts) == 2:
                if lang in ("zht", "zhs"):
                    rendered.append(f"{int(reps)}x{work_parts[0]}({work_parts[1]})")
                else:
                    rendered.append(f"{int(reps)}x{work_parts[0]} ({work_parts[1]})")
            else:
                rendered.append(f"{int(reps)}x(" + "+".join(work_parts) + ")")
        else:
            part = _render_work_step(item, lang=lang)
            if part:
                rendered.append(part)
    return clean_watch_text(" + ".join(rendered), MAX_PLAN)


def render_session_watch_plan(session: dict[str, Any], lang: str = "en") -> str:
    """Produce the <= 72-char watch-face plan string for a session."""
    lang = normalize_lang(lang)
    explicit = session.get("watch_plan")
    if isinstance(explicit, str) and explicit.strip():
        return clean_watch_text(explicit, MAX_PLAN)
    from_steps = render_steps_watch_plan(session.get("steps"), lang=lang)
    if from_steps:
        return from_steps
    sport = str(session.get("sport") or "").strip().lower()
    title = clean_watch_text(session.get("title") or "", 40)
    dur = session.get("duration_min")
    if sport == "rest":
        if lang == "zht":
            return clean_watch_text(title if title and any(ord(c) > 126 for c in title) else "今日休息，散步或伸展15分", MAX_PLAN)
        if lang == "zhs":
            return clean_watch_text(title if title and any(ord(c) > 126 for c in title) else "今日休息，散步或拉伸15分", MAX_PLAN)
        return clean_watch_text(title or "Off today. Walk or mobility 15min", MAX_PLAN)
    if title and dur is not None:
        unit = "分" if lang in ("zht", "zhs") else "min"
        return clean_watch_text(f"{title} ({int(round(float(dur)))}{unit})", MAX_PLAN)
    if title:
        return clean_watch_text(title, MAX_PLAN)
    if lang == "zht":
        return clean_watch_text({"run": "跑步訓練", "strength": "肌力訓練", "cross": "交叉訓練"}.get(sport, "今日訓練"), MAX_PLAN)
    if lang == "zhs":
        return clean_watch_text({"run": "跑步训练", "strength": "力量训练", "cross": "交叉训练"}.get(sport, "今日训练"), MAX_PLAN)
    return clean_watch_text(f"{sport.upper()} session", MAX_PLAN)


# ---------- deterministic plan loader & validator ----------

def load_plan_file(path: str | pathlib.Path) -> dict[str, Any]:
    raw = pathlib.Path(path).expanduser().read_text(encoding="utf-8")
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("plan file must contain a JSON object")
    return data


def _parse_iso_date(value: Any) -> dt.date | None:
    if not isinstance(value, str):
        return None
    try:
        return dt.date.fromisoformat(value.strip())
    except ValueError:
        return None


def _validate_steps(steps: Any, prefix: str, errors: list[str]) -> None:
    if not isinstance(steps, list) or not steps:
        errors.append(f"{prefix}.steps must be a non-empty list when provided")
        return
    for idx, step in enumerate(steps):
        sp = f"{prefix}.steps[{idx}]"
        if not isinstance(step, dict):
            errors.append(f"{sp} must be an object")
            continue
        kind = str(step.get("kind") or "work").strip().lower()
        if kind == "repeat":
            reps = step.get("repetitions")
            if not isinstance(reps, int) or isinstance(reps, bool) or reps < 2 or reps > 50:
                errors.append(f"{sp}.repetitions must be an integer between 2 and 50")
            _validate_steps(step.get("steps"), sp, errors)
            continue
        if kind != "work":
            errors.append(f"{sp}.kind must be 'work' or 'repeat'")
            continue
        has_dur = False
        for dk in ("duration_min", "duration_sec", "distance_m"):
            if step.get(dk) is not None:
                has_dur = True
                val = step[dk]
                if not isinstance(val, (int, float)) or isinstance(val, bool) or not (0 < val <= sys.float_info.max):
                    errors.append(f"{sp}.{dk} must be a positive number")
        if not has_dur:
            errors.append(f"{sp} must specify duration_min, duration_sec, or distance_m")
        tgt = step.get("target")
        if tgt is not None:
            if not isinstance(tgt, dict):
                errors.append(f"{sp}.target must be an object")
            else:
                tkind = str(tgt.get("kind") or "open").strip().lower()
                if tkind not in ("open", "pace", "hr_ceiling"):
                    errors.append(f"{sp}.target.kind must be open, pace, or hr_ceiling")
                elif tkind == "pace":
                    low, high = tgt.get("low_sec_per_km"), tgt.get("high_sec_per_km")
                    if not isinstance(low, (int, float)) or not (150 <= low <= 900):
                        errors.append(f"{sp}.target.low_sec_per_km must be between 150 and 900")
                    if high is not None:
                        if not isinstance(high, (int, float)) or not (150 <= high <= 900):
                            errors.append(f"{sp}.target.high_sec_per_km must be between 150 and 900")
                        elif isinstance(low, (int, float)) and low > high:
                            errors.append(f"{sp}.target.low_sec_per_km must be <= high_sec_per_km")
                elif tkind == "hr_ceiling":
                    bpm = tgt.get("bpm")
                    if not isinstance(bpm, (int, float)) or not (90 <= bpm <= 220):
                        errors.append(f"{sp}.target.bpm must be between 90 and 220")


def validate_plan(plan: Any) -> dict[str, Any]:
    """Validate plan.json schema and training-safety guardrails deterministically."""
    errors: list[str] = []
    warnings: list[str] = []
    summary: list[dict[str, Any]] = []

    if not isinstance(plan, dict):
        return {"valid": False, "errors": ["plan must be a JSON object"], "warnings": [], "sessions": []}

    sessions = plan.get("sessions")
    if not isinstance(sessions, list) or not sessions:
        return {"valid": False, "errors": ["plan.sessions must be a non-empty list"], "warnings": [], "sessions": []}

    athlete = plan.get("athlete")
    if athlete is not None and not isinstance(athlete, dict):
        errors.append("plan.athlete must be an object when provided")
    elif isinstance(athlete, dict):
        tp = athlete.get("threshold_pace_sec_per_km")
        if tp is not None and (not isinstance(tp, (int, float)) or not (150 <= tp <= 600)):
            errors.append("athlete.threshold_pace_sec_per_km must be between 150 and 600")
        cap = athlete.get("easy_hr_cap_bpm")
        if cap is not None and (not isinstance(cap, (int, float)) or not (90 <= cap <= 210)):
            errors.append("athlete.easy_hr_cap_bpm must be between 90 and 210")

    by_date: dict[dt.date, list[dict[str, Any]]] = {}

    for idx, sess in enumerate(sessions):
        errors_before_session = len(errors)
        prefix = f"sessions[{idx}]"
        if not isinstance(sess, dict):
            errors.append(f"{prefix} must be an object")
            continue
        day = _parse_iso_date(sess.get("date"))
        if day is None:
            errors.append(f"{prefix}.date must be YYYY-MM-DD")
            continue
        sport = str(sess.get("sport") or "").strip().lower()
        if sport not in VALID_SPORTS:
            errors.append(f"{prefix}.sport must be one of {sorted(VALID_SPORTS)}")
            continue
        intensity = str(sess.get("intensity") or "").strip().lower()
        if intensity not in VALID_INTENSITIES:
            errors.append(f"{prefix}.intensity must be one of {sorted(VALID_INTENSITIES)}")
            continue
        if sport == "rest" and intensity != "rest":
            errors.append(f"{prefix}: rest sport must have intensity 'rest'")
        if sport != "rest" and intensity == "rest":
            errors.append(f"{prefix}: non-rest sport '{sport}' cannot have intensity 'rest'")

        title = sess.get("title")
        if not isinstance(title, str) or not title.strip() or not is_printable_watch_text(title.strip()):
            errors.append(f"{prefix}.title must be a non-empty printable UTF-8 BMP string")

        dur = sess.get("duration_min")
        if dur is not None and (not isinstance(dur, (int, float)) or isinstance(dur, bool) or not (0 < dur <= 480)):
            errors.append(f"{prefix}.duration_min must be > 0 and <= 480")

        if sess.get("steps") is not None:
            _validate_steps(sess["steps"], prefix, errors)

        raw_wp = sess.get("watch_plan")
        if raw_wp is not None:
            if not isinstance(raw_wp, str) or not raw_wp.strip():
                errors.append(f"{prefix}.watch_plan must be a non-empty string when provided")
            elif not is_printable_watch_text(raw_wp.strip()):
                errors.append(f"{prefix}.watch_plan must use printable UTF-8 BMP characters only")
            elif len(raw_wp.strip()) > MAX_PLAN:
                errors.append(f"{prefix}.watch_plan exceeds {MAX_PLAN} chars ({len(raw_wp.strip())})")

        rendered_wp = ""
        if len(errors) == errors_before_session:
            rendered_wp = render_session_watch_plan(sess)
            if not rendered_wp:
                errors.append(f"{prefix}: unable to render a non-empty watch_plan")

        if sport == "run" and intensity == "quality" and not sess.get("easy_fallback"):
            warnings.append(f"{prefix} ({day.isoformat()}): quality run has no explicit easy_fallback; default easy swap will be used if recovery drops")

        validated_session = {
            "date": day.isoformat(),
            "sport": sport,
            "intensity": intensity,
            "title": ascii_clean(title or "", 40),
            "watch_plan": rendered_wp,
        }
        by_date.setdefault(day, []).append(validated_session)
        summary.append(validated_session)

    # Same-date collision guardrails
    for day, day_sessions in sorted(by_date.items()):
        if len(day_sessions) > 2:
            errors.append(f"{day.isoformat()}: at most 2 sessions allowed on one date")
        sports = [s["sport"] for s in day_sessions]
        if "rest" in sports and len(day_sessions) > 1:
            errors.append(f"{day.isoformat()}: cannot combine 'rest' with another session on the same date")
        if len(sports) != len(set(sports)):
            errors.append(f"{day.isoformat()}: duplicate sport on the same date")

    # Guardrail 1: No back-to-back quality runs
    quality_run_days = sorted(
        day for day, day_sessions in by_date.items()
        if any(s["sport"] == "run" and s["intensity"] == "quality" for s in day_sessions)
    )
    for a, b in zip(quality_run_days, quality_run_days[1:]):
        if (b - a).days == 1:
            errors.append(
                f"back-to-back quality runs on {a.isoformat()} and {b.isoformat()}; "
                "separate quality running sessions by at least one easy/rest/strength day"
            )

    # Guardrail 2 & 3: Rolling 7-day quality cap (<= 3) and recovery day floor
    all_days = sorted(by_date.keys())
    reported_quality_cap = False
    reported_no_recovery = False
    for start_day in all_days:
        window_days = [start_day + dt.timedelta(days=offset) for offset in range(7)]
        window_sessions = [
            s for d in window_days for s in by_date.get(d, [])
        ]
        if not reported_quality_cap:
            quality_count = sum(
                1 for s in window_sessions if s["intensity"] == "quality"
            )
            if quality_count > 3:
                errors.append(
                    f"7-day window starting {start_day.isoformat()} has {quality_count} quality sessions (max 3)"
                )
                reported_quality_cap = True
        if not reported_no_recovery and all(d in by_date for d in window_days):
            has_recovery_day = any(
                all(s["intensity"] in ("rest", "easy") for s in by_date[d])
                for d in window_days
            )
            if not has_recovery_day:
                errors.append(
                    f"7-day window starting {start_day.isoformat()} has no rest or easy day"
                )
                reported_no_recovery = True
        if reported_quality_cap and reported_no_recovery:
            break

    return {
        "valid": len(errors) == 0,
        "errors": errors,
        "warnings": warnings,
        "sessions": summary,
    }


# ---------- 28-day training history & reconciliation ----------

def summarize_training_history(
    raw_activities: list[dict[str, Any]],
    today: dt.date,
    days: int = 28,
) -> dict[str, Any]:
    """Aggregate Garmin Personal API activities into rolling 7-day blocks for Coach reasoning."""
    days = max(7, min(int(days), 84))
    start_day = today - dt.timedelta(days=days - 1)
    normalized = []
    for item in raw_activities:
        if not isinstance(item, dict):
            continue
        act = normalize_coach_activity(item)
        day = _parse_iso_date(act.get("date"))
        if day is not None and start_day <= day <= today:
            normalized.append((day, act))

    normalized.sort(key=lambda pair: (pair[0], str(pair[1].get("start_local") or "")), reverse=True)

    num_weeks = (days + 6) // 7
    weeks = []
    for w_idx in range(num_weeks):
        w_end = today - dt.timedelta(days=w_idx * 7)
        w_start = max(start_day, w_end - dt.timedelta(days=6))
        w_acts = [act for day, act in normalized if w_start <= day <= w_end]
        run_acts = [a for a in w_acts if a["sport"] == "run"]
        str_acts = [a for a in w_acts if a["sport"] == "strength"]
        run_km = round(sum(float(a["distance_km"] or 0.0) for a in run_acts), 2)
        run_min = sum(int(a["minutes"] or 0) for a in run_acts)
        str_min = sum(int(a["minutes"] or 0) for a in str_acts)
        total_min = sum(int(a["minutes"] or 0) for a in w_acts)
        total_load = round(sum(float(a["training_load"] or 0.0) for a in w_acts), 1)
        active_dates = {a["date"] for a in w_acts if a.get("date")}
        weeks.append({
            "week_index": w_idx,
            "start_date": w_start.isoformat(),
            "end_date": w_end.isoformat(),
            "run_count": len(run_acts),
            "run_km": run_km,
            "run_minutes": run_min,
            "strength_count": len(str_acts),
            "strength_minutes": str_min,
            "total_sessions": len(w_acts),
            "total_minutes": total_min,
            "total_load": total_load,
            "active_days": len(active_dates),
        })

    run_volume_delta_pct = None
    if len(weeks) >= 2 and weeks[1]["run_km"] > 0:
        run_volume_delta_pct = round(
            ((weeks[0]["run_km"] - weeks[1]["run_km"]) / weeks[1]["run_km"]) * 100.0, 1
        )
    prior_weeks = [w["run_km"] for w in weeks[1:4]]
    avg_prior_run_km = round(sum(prior_weeks) / len(prior_weeks), 2) if prior_weeks else None

    active_days_set = {day for day, _ in normalized}
    streak = 0
    cursor = today if today in active_days_set else today - dt.timedelta(days=1)
    while cursor in active_days_set:
        streak += 1
        cursor -= dt.timedelta(days=1)

    last_run_day = next((day for day, a in normalized if a["sport"] == "run"), None)
    last_str_day = next((day for day, a in normalized if a["sport"] == "strength"), None)

    return {
        "window_days": days,
        "start_date": start_day.isoformat(),
        "end_date": today.isoformat(),
        "weeks": weeks,
        "run_volume_delta_pct": run_volume_delta_pct,
        "avg_prior_3w_run_km": avg_prior_run_km,
        "consecutive_active_days": streak,
        "days_since_last_run": (today - last_run_day).days if last_run_day else None,
        "days_since_last_strength": (today - last_str_day).days if last_str_day else None,
        "activities_count": len(normalized),
        "recent_activities": [act for _, act in normalized[:20]],
    }


def reconcile_plan(
    plan: dict[str, Any],
    raw_activities: list[dict[str, Any]],
    today: dt.date,
) -> dict[str, Any]:
    """Reconcile planned sessions in plan.json against actual Garmin Personal API activities."""
    actual_by_date: dict[str, list[dict[str, Any]]] = {}
    for item in raw_activities:
        if not isinstance(item, dict):
            continue
        act = normalize_coach_activity(item)
        if act.get("date"):
            actual_by_date.setdefault(act["date"], []).append(act)

    sessions = plan.get("sessions") if isinstance(plan, dict) else []
    planned_dates: set[str] = set()
    items: list[dict[str, Any]] = []
    counts = {
        "planned_past_or_today": 0,
        "completed": 0,
        "completed_different_sport": 0,
        "missed": 0,
        "rest_honored": 0,
        "trained_on_rest": 0,
        "pending_today": 0,
        "upcoming": 0,
    }

    for sess in sessions:
        if not isinstance(sess, dict):
            continue
        date_str = str(sess.get("date") or "").strip()
        day = _parse_iso_date(date_str)
        if day is None:
            continue
        planned_dates.add(date_str)
        sport = str(sess.get("sport") or "").strip().lower()
        actuals = actual_by_date.get(date_str, [])
        matched = [a for a in actuals if a["sport"] == sport]

        if day > today:
            status = "upcoming"
            counts["upcoming"] += 1
        elif sport == "rest":
            counts["planned_past_or_today"] += 1
            if actuals:
                status = "trained_on_rest"
                counts["trained_on_rest"] += 1
            elif day == today:
                status = "pending_today"
                counts["pending_today"] += 1
            else:
                status = "rest_honored"
                counts["rest_honored"] += 1
        else:
            counts["planned_past_or_today"] += 1
            if matched:
                status = "completed"
                counts["completed"] += 1
            elif actuals:
                status = "completed_different_sport"
                counts["completed_different_sport"] += 1
            elif day == today:
                status = "pending_today"
                counts["pending_today"] += 1
            else:
                status = "missed"
                counts["missed"] += 1

        planned_min = sess.get("duration_min")
        actual_min = sum(int(a["minutes"] or 0) for a in (matched or actuals)) if (matched or actuals) else None
        dur_ratio = (
            round(actual_min / float(planned_min), 2)
            if (planned_min and actual_min is not None and float(planned_min) > 0)
            else None
        )

        items.append({
            "date": date_str,
            "sport": sport,
            "intensity": str(sess.get("intensity") or "").strip().lower(),
            "title": ascii_clean(sess.get("title") or "", 40),
            "watch_plan": render_session_watch_plan(sess),
            "planned_minutes": planned_min,
            "actual_minutes": actual_min,
            "duration_ratio": dur_ratio,
            "status": status,
            "matched_activities": matched or actuals,
        })

    items.sort(key=lambda x: x["date"])

    # Unplanned activities falling inside the plan's date span (up to today)
    unplanned: list[dict[str, Any]] = []
    if planned_dates:
        min_d, max_d = min(planned_dates), min(max(planned_dates), today.isoformat())
        for d_str, acts in sorted(actual_by_date.items()):
            if min_d <= d_str <= max_d and d_str not in planned_dates:
                unplanned.append({"date": d_str, "activities": acts})

    return {
        "as_of": today.isoformat(),
        "summary": {**counts, "unplanned_days": len(unplanned)},
        "sessions": items,
        "unplanned": unplanned,
    }


# ---------- today's session selection & watch-card adaptation ----------

def find_today_sessions(plan: dict[str, Any] | None, target_date: str) -> list[dict[str, Any]]:
    if not isinstance(plan, dict):
        return []
    sessions = plan.get("sessions")
    if not isinstance(sessions, list):
        return []
    return [
        s for s in sessions
        if isinstance(s, dict) and str(s.get("date") or "").strip() == target_date
    ]


def pick_primary_session(sessions: list[dict[str, Any]]) -> dict[str, Any] | None:
    if not sessions:
        return None
    priority = {"quality": 3, "moderate": 2, "easy": 1, "rest": 0}
    return max(
        sessions,
        key=lambda s: (
            priority.get(str(s.get("intensity") or "").strip().lower(), 0),
            1 if str(s.get("sport") or "").strip().lower() == "run" else 0,
        ),
    )


def find_activity_session(plan: dict[str, Any] | None, activity_facts: dict[str, Any]) -> dict[str, Any] | None:
    """Match a recorded activity to its planned date and sport family."""
    sport = sport_family(_activity_type_key(activity_facts["activity"]))
    return next((
        session for session in find_today_sessions(plan, activity_facts["date"])
        if str(session.get("sport") or "").strip().lower() == sport
    ), None)


def _recovery_summary_prefix(facts: dict[str, Any], lang: str = "en") -> str:
    lang = normalize_lang(lang)
    hint = facts.get("hint") or {}
    reasons = hint.get("reasons") or []
    reason_signals = {r.get("signal") for r in reasons}
    hrv = facts.get("hrv") or {}
    rhr = facts.get("resting_hr") or {}
    sleep = facts.get("sleep") or {}
    resp = facts.get("respiration") or {}
    debt = facts.get("sleep_debt_7d_minutes") or 0

    hrv_below = "hrv_below_balanced_range" in reason_signals
    rhr_elevated = "resting_hr_above_7d_avg" in reason_signals
    resp_elevated = "respiration_above_7d_avg" in reason_signals

    parts: list[str] = []
    if lang == "zht":
        if hrv.get("last_night") is not None:
            parts.append(f"HRV {hrv['last_night']}偏低" if hrv_below else f"HRV {hrv['last_night']}")
        if rhr_elevated and rhr.get("today") is not None and rhr.get("avg_7d") is not None:
            parts.append(f"靜息心率 +{rhr['today'] - rhr['avg_7d']}")
        if resp_elevated and resp.get("last_night") is not None and resp.get("avg_prev_7") is not None:
            parts.append(f"呼吸 +{round(resp['last_night'] - resp['avg_prev_7'], 1)}")
        if sleep.get("minutes") is not None:
            parts.append(f"睡{watch_duration(int(sleep['minutes']), lang)}")
        if debt >= 120:
            parts.append(f"7天欠睡{watch_duration(int(debt), lang)}")
        return "、".join(parts)
    if lang == "zhs":
        if hrv.get("last_night") is not None:
            parts.append(f"HRV {hrv['last_night']}偏低" if hrv_below else f"HRV {hrv['last_night']}")
        if rhr_elevated and rhr.get("today") is not None and rhr.get("avg_7d") is not None:
            parts.append(f"静息心率 +{rhr['today'] - rhr['avg_7d']}")
        if resp_elevated and resp.get("last_night") is not None and resp.get("avg_prev_7") is not None:
            parts.append(f"呼吸 +{round(resp['last_night'] - resp['avg_prev_7'], 1)}")
        if sleep.get("minutes") is not None:
            parts.append(f"睡{watch_duration(int(sleep['minutes']), lang)}")
        if debt >= 120:
            parts.append(f"7天欠睡{watch_duration(int(debt), lang)}")
        return "、".join(parts)

    if hrv.get("last_night") is not None:
        parts.append(f"HRV {hrv['last_night']} (low)" if hrv_below else f"HRV {hrv['last_night']}")
    if rhr_elevated and rhr.get("today") is not None and rhr.get("avg_7d") is not None:
        parts.append(f"RHR +{rhr['today'] - rhr['avg_7d']}")
    if resp_elevated and resp.get("last_night") is not None and resp.get("avg_prev_7") is not None:
        parts.append(f"resp +{round(resp['last_night'] - resp['avg_prev_7'], 1)}")
    if sleep.get("minutes") is not None:
        parts.append(f"sleep {watch_duration(int(sleep['minutes']), lang)}")
    if debt >= 120:
        parts.append(f"7d debt {watch_duration(int(debt), lang)}")
    return ", ".join(parts)


def adapt_today_plan(
    plan: dict[str, Any] | None,
    facts: dict[str, Any],
    *,
    lang: str = "en",
) -> tuple[dict[str, Any], dict[str, Any]] | None:
    """Combine today's scheduled session with morning recovery facts into (verdict_meta, watch_card).

    Returns None when no plan or no session exists for facts["date"], or when recovery is unknown.
    """
    lang = normalize_lang(lang)
    is_zht = lang == "zht"
    is_zhs = lang == "zhs"
    is_zh = is_zht or is_zhs

    hint = facts.get("hint") or {}
    level = hint.get("level")
    if level == "unknown":
        return None

    for_date = facts["date"]
    today_sessions = find_today_sessions(plan, for_date)
    primary = pick_primary_session(today_sessions)
    if primary is None:
        return None

    reasons = hint.get("reasons") or []
    reason_signals = {r.get("signal") for r in reasons}
    hrv = facts.get("hrv") or {}
    sleep = facts.get("sleep") or {}
    debt = facts.get("sleep_debt_7d_minutes") or 0
    y_mins = facts.get("yesterday_workout_minutes")
    y_acts = facts.get("yesterday_activities") or []
    max_load = max((a["training_load"] for a in y_acts if a.get("training_load") is not None), default=None)
    heavy_yesterday = (y_mins is not None and y_mins >= 60) or (max_load is not None and max_load >= 120)

    hrv_below = "hrv_below_balanced_range" in reason_signals
    rhr_elevated = "resting_hr_above_7d_avg" in reason_signals
    resp_elevated = "respiration_above_7d_avg" in reason_signals
    sleep_red = any(r.get("signal") == "sleep_below_need" and r.get("level") == "red" for r in reasons)
    sleep_near_need = bool(
        sleep.get("minutes") is not None
        and sleep.get("need_minutes")
        and sleep["minutes"] / sleep["need_minutes"] >= 0.9
    )
    if (hrv.get("last_night") is not None
            and hrv.get("balanced_low") is not None
            and hrv.get("balanced_high") is not None):
        hrv_upper_half = hrv["last_night"] >= (hrv["balanced_low"] + hrv["balanced_high"]) / 2.0
    else:
        hrv_upper_half = hrv.get("status") == "BALANCED"

    is_rest = (
        (hrv_below and (rhr_elevated or resp_elevated or sleep_red))
        or (len(reasons) >= 2 and not heavy_yesterday)
    )
    is_caution = (level in ("red", "yellow") or debt >= 120 or heavy_yesterday)
    is_strong = (level == "green" and hrv_upper_half and sleep_near_need and debt < 120 and not heavy_yesterday)

    sport = str(primary.get("sport") or "").strip().lower()
    intensity = str(primary.get("intensity") or "").strip().lower()
    title = clean_watch_text(primary.get("title") or sport.upper(), 24)
    watch_plan = render_session_watch_plan(primary, lang=lang)
    if len(today_sessions) == 2:
        other = next((s for s in today_sessions if s is not primary), None)
        if other is not None:
            other_title = clean_watch_text(other.get("title") or other.get("sport") or "", 18)
            combined = f"{watch_plan} + {other_title}"
            if len(combined) <= MAX_PLAN:
                watch_plan = combined

    athlete = plan.get("athlete") if isinstance(plan, dict) and isinstance(plan.get("athlete"), dict) else {}
    hr_cap = athlete.get("easy_hr_cap_bpm")
    explicit_fallback = primary.get("easy_fallback")
    if isinstance(explicit_fallback, str) and explicit_fallback.strip():
        easy_swap = clean_watch_text(explicit_fallback, 48)
    elif sport == "run" and hr_cap is not None:
        bpm = int(round(float(hr_cap)))
        if is_zht:
            easy_swap = f"30-35分輕鬆跑 <{bpm}心率"
        elif is_zhs:
            easy_swap = f"30-35分轻松跑 <{bpm}心率"
        else:
            easy_swap = f"30-35min easy <{bpm}bpm"
    elif sport == "run":
        if is_zht:
            easy_swap = "30分輕鬆跑，放慢強度"
        elif is_zhs:
            easy_swap = "30分轻松跑，放慢强度"
        else:
            easy_swap = "30min easy run, keep effort light"
    else:
        if is_zht:
            easy_swap = "25分輕鬆伸展或低負荷訓練"
        elif is_zhs:
            easy_swap = "25分轻松拉伸或低负荷训练"
        else:
            easy_swap = "25min light mobility or easy sets"

    prefix = _recovery_summary_prefix(facts, lang=lang)
    hrv_val = hrv.get("last_night")

    # 1. Planned rest day
    if sport == "rest" or intensity == "rest":
        if is_rest:
            if is_zht:
                headline, sub = "休息補水", "休息日，身體偏累"
                detail = clean_watch_text(f"{prefix}。今日排定休息日，補水早睡。" if prefix else "訊號偏低，今日排定休息日，補水早睡。", MAX_DETAIL)
                n_sub, n_body = "今天休息補水", "今日排定休息日且恢復偏低，早點休息。"
            elif is_zhs:
                headline, sub = "休息补水", "休息日，身体偏累"
                detail = clean_watch_text(f"{prefix}。今日排定休息日，补水早睡。" if prefix else "信号偏低，今日排定休息日，补水早睡。", MAX_DETAIL)
                n_sub, n_body = "今天休息补水", "今日排定休息日且恢复偏低，早点休息。"
            else:
                headline, sub = "REST & HYDRATE", "Rest day, body off"
                detail = clean_watch_text(f"{prefix}. Rest day confirmed. Hydrate, rest early." if prefix else "Signals off. Rest day confirmed; hydrate early.", MAX_DETAIL)
                n_sub, n_body = "Rest & hydrate today", "Planned rest day and recovery signals are off. Rest early."
            card = {
                "for_date": for_date,
                "state": "rest",
                "tone": "alert",
                "headline": headline,
                "sub": sub,
                "plan": watch_plan,
                "detail": detail,
                "decay": "window",
                "show_in_min": 0,
                "expires_in_min": 360,
                "notify": {
                    "id": f"{for_date}-morning",
                    "title": "PacePal",
                    "sub": n_sub,
                    "body": clean_watch_text(n_body, MAX_NOTIFY_BODY),
                },
            }
            return {"decision": "rest_day", "planned": primary, "effective_plan": watch_plan}, card

        if is_zht:
            headline = "休息日"
            sub = f"HRV {hrv_val}，計畫休息日" if hrv_val is not None else "按計畫休息恢復"
            detail = clean_watch_text(f"{prefix}。今日排定休息日，散步或伸展。" if prefix else "今日排定休息日，散步或輕鬆伸展。", MAX_DETAIL)
        elif is_zhs:
            headline = "休息日"
            sub = f"HRV {hrv_val}，计划休息日" if hrv_val is not None else "按计划休息恢复"
            detail = clean_watch_text(f"{prefix}。今日排定休息日，散步或拉伸。" if prefix else "今日排定休息日，散步或轻松拉伸。", MAX_DETAIL)
        else:
            headline = "REST DAY"
            sub = f"HRV {hrv_val}, planned rest" if hrv_val is not None else "Recovery on plan"
            detail = clean_watch_text(f"{prefix}. Planned rest day. Walk or mobility." if prefix else "Planned rest day. Walk or light mobility.", MAX_DETAIL)
        card = {
            "for_date": for_date,
            "state": "easy",
            "tone": "calm",
            "headline": headline,
            "sub": clean_watch_text(sub, MAX_SUB),
            "plan": watch_plan,
            "detail": detail,
            "decay": "seen",
            "show_in_min": 0,
            "expires_in_min": PLAN_CARD_EXPIRES_MIN,
        }
        return {"decision": "rest_day", "planned": primary, "effective_plan": watch_plan}, card

    # 2. Body signals off -> skip scheduled session & rest
    if is_rest:
        if is_zht:
            headline = "停練休息"
            skip_plan = clean_watch_text(f"跳過{title}，多補水早睡", MAX_PLAN)
            sub = clean_watch_text(f"跳過{title}，狀態偏低", MAX_SUB)
            detail = clean_watch_text(f"{prefix}。訊號偏低，跳過{title}早點休息。" if prefix else f"身體訊號偏低，今天先跳過{title}休息。", MAX_DETAIL)
            n_sub = clean_watch_text(f"今天跳過{title}", 30)
            n_body = clean_watch_text(f"身體訊號偏低，先跳過{title}，多補水早睡。", MAX_NOTIFY_BODY)
        elif is_zhs:
            headline = "停练休息"
            skip_plan = clean_watch_text(f"跳过{title}，多补水早睡", MAX_PLAN)
            sub = clean_watch_text(f"跳过{title}，状态偏低", MAX_SUB)
            detail = clean_watch_text(f"{prefix}。信号偏低，跳过{title}早点休息。" if prefix else f"身体信号偏低，今天先跳过{title}休息。", MAX_DETAIL)
            n_sub = clean_watch_text(f"今天跳过{title}", 30)
            n_body = clean_watch_text(f"身体信号偏低，先跳过{title}，多补水早睡。", MAX_NOTIFY_BODY)
        else:
            headline = "SKIP & REST"
            skip_plan = clean_watch_text(f"Skip {title}. Hydrate & sleep early", MAX_PLAN)
            sub = clean_watch_text(f"Skip {title}, body off", MAX_SUB)
            detail = clean_watch_text(f"{prefix}. Signals off; skip {title}, rest early." if prefix else f"Signals off today; skip {title} and rest early.", MAX_DETAIL)
            n_sub = clean_watch_text(f"Skip {title} today", 30)
            n_body = clean_watch_text(f"Body signals off. Skip {title}, hydrate, rest early.", MAX_NOTIFY_BODY)
        card = {
            "for_date": for_date,
            "state": "rest",
            "tone": "alert",
            "headline": headline,
            "sub": sub,
            "plan": skip_plan,
            "detail": detail,
            "decay": "window",
            "show_in_min": 0,
            "expires_in_min": PLAN_CARD_EXPIRES_MIN,
            "notify": {
                "id": f"{for_date}-morning",
                "title": "PacePal",
                "sub": n_sub,
                "body": n_body,
            },
        }
        return {"decision": "skip", "planned": primary, "effective_plan": skip_plan}, card

    # 3. Quality session: execute if green & rested, otherwise downgrade to easy
    if intensity == "quality":
        if not is_caution:
            if is_zht:
                sub = f"HRV {hrv_val}，綠燈開練" if hrv_val is not None else "綠燈，可按課表執行"
                verdict_tail = "恢復良好，可按原課表執行。" if is_strong else "恢復穩定，照目標配速推進。"
                detail = clean_watch_text(f"{prefix}。{verdict_tail}" if prefix else verdict_tail, MAX_DETAIL)
            elif is_zhs:
                sub = f"HRV {hrv_val}，绿灯开练" if hrv_val is not None else "绿灯，可按课表执行"
                verdict_tail = "恢复良好，可按原课表执行。" if is_strong else "恢复稳定，照目标配速推进。"
                detail = clean_watch_text(f"{prefix}。{verdict_tail}" if prefix else verdict_tail, MAX_DETAIL)
            else:
                sub = f"HRV {hrv_val}, green light" if hrv_val is not None else "Green light today"
                verdict_tail = "Green light for today's session." if is_strong else "Steady recovery; stick to target pace."
                detail = clean_watch_text(f"{prefix}. {verdict_tail}" if prefix else verdict_tail, MAX_DETAIL)
            card = {
                "for_date": for_date,
                "state": "push",
                "tone": "good",
                "headline": clean_watch_text(title, MAX_HEADLINE, uppercase=True),
                "sub": clean_watch_text(sub, MAX_SUB),
                "plan": watch_plan,
                "detail": detail,
                "decay": "seen",
                "show_in_min": 0,
                "expires_in_min": PLAN_CARD_EXPIRES_MIN,
            }
            return {"decision": "execute", "planned": primary, "effective_plan": watch_plan}, card

        tone = "caution" if level in ("red", "yellow") else "easy"
        if is_zht:
            headline = "改輕鬆跑" if sport == "run" else "改輕鬆練"
            reason_short = "昨練負荷高" if heavy_yesterday else ("睡眠債偏高" if debt >= 120 else "恢復偏低")
            sub = clean_watch_text(f"{reason_short}，跳過強度", MAX_SUB)
            swap_plan = clean_watch_text(f"{easy_swap}（改自{title}）", MAX_PLAN)
            detail = clean_watch_text(f"{prefix}。今天把{title}改輕鬆。" if prefix else f"恢復偏低，把{title}改為輕鬆跑。", MAX_DETAIL)
        elif is_zhs:
            headline = "改轻松跑" if sport == "run" else "改轻松练"
            reason_short = "昨练负荷高" if heavy_yesterday else ("睡眠债偏高" if debt >= 120 else "恢复偏低")
            sub = clean_watch_text(f"{reason_short}，跳过强度", MAX_SUB)
            swap_plan = clean_watch_text(f"{easy_swap}（改自{title}）", MAX_PLAN)
            detail = clean_watch_text(f"{prefix}。今天把{title}改轻松。" if prefix else f"恢复偏低，把{title}改为轻松跑。", MAX_DETAIL)
        else:
            headline = "SWAP TO EASY"
            reason_short = "heavy load" if heavy_yesterday else ("sleep debt" if debt >= 120 else "recovery low")
            sub = clean_watch_text(f"Ease off, {reason_short}", MAX_SUB)
            swap_plan = clean_watch_text(f"{easy_swap} (was {title})", MAX_PLAN)
            detail = clean_watch_text(f"{prefix}. Swap {title} to easy today." if prefix else f"Recovery is down. Swap {title} to easy today.", MAX_DETAIL)
        card = {
            "for_date": for_date,
            "state": "easy",
            "tone": tone,
            "headline": headline,
            "sub": sub,
            "plan": swap_plan,
            "detail": detail,
            "decay": "seen",
            "show_in_min": 0,
            "expires_in_min": PLAN_CARD_EXPIRES_MIN,
        }
        return {"decision": "downgrade", "planned": primary, "effective_plan": swap_plan}, card

    # 4. Easy or moderate session (easy run, strength, cross-training)
    if level == "red":
        if is_zht:
            headline = "減量輕鬆練"
            sub = clean_watch_text(f"縮短{title}強度", MAX_SUB)
            trim_plan = clean_watch_text(f"減量：{easy_swap}", MAX_PLAN)
            detail = clean_watch_text(f"{prefix}。把{title}縮短並放輕鬆。" if prefix else f"恢復偏低，把{title}縮短放輕鬆。", MAX_DETAIL)
        elif is_zhs:
            headline = "减量轻松练"
            sub = clean_watch_text(f"缩短{title}强度", MAX_SUB)
            trim_plan = clean_watch_text(f"减量：{easy_swap}", MAX_PLAN)
            detail = clean_watch_text(f"{prefix}。把{title}缩短并放轻松。" if prefix else f"恢复偏低，把{title}缩短放轻松。", MAX_DETAIL)
        else:
            headline = "KEEP IT SHORT"
            sub = clean_watch_text(f"Trim {title} today", MAX_SUB)
            trim_plan = clean_watch_text(f"Trim: {easy_swap}", MAX_PLAN)
            detail = clean_watch_text(f"{prefix}. Keep {title} short and easy." if prefix else f"Recovery low. Keep {title} short and easy.", MAX_DETAIL)
        card = {
            "for_date": for_date,
            "state": "easy",
            "tone": "caution",
            "headline": headline,
            "sub": sub,
            "plan": trim_plan,
            "detail": detail,
            "decay": "seen",
            "show_in_min": 0,
            "expires_in_min": PLAN_CARD_EXPIRES_MIN,
        }
        return {"decision": "trim", "planned": primary, "effective_plan": trim_plan}, card

    state = "push" if (intensity == "moderate" and is_strong) else "easy"
    tone = "good" if level == "green" else "easy"
    if is_zht:
        sub = f"HRV {hrv_val}，按課表執行" if hrv_val is not None else ("狀態正常，按課表練" if level == "green" else "保持穩定輕鬆")
        tail = "按原課表執行，控制好強度。" if intensity == "easy" else "狀態適合訓練，依原訂負荷進行。"
        detail = clean_watch_text(f"{prefix}。{tail}" if prefix else tail, MAX_DETAIL)
    elif is_zhs:
        sub = f"HRV {hrv_val}，按课表执行" if hrv_val is not None else ("状态正常，按课表练" if level == "green" else "保持稳定轻松")
        tail = "按原课表执行，控制好强度。" if intensity == "easy" else "状态适合训练，依原订负荷进行。"
        detail = clean_watch_text(f"{prefix}。{tail}" if prefix else tail, MAX_DETAIL)
    else:
        sub = (
            f"HRV {hrv_val}, on plan"
            if hrv_val is not None
            else ("Good to train today" if level == "green" else "Keep effort steady")
        )
        tail = "On plan today. Keep effort controlled." if intensity == "easy" else "Good to train; stick to planned load."
        detail = clean_watch_text(f"{prefix}. {tail}" if prefix else tail, MAX_DETAIL)
    card = {
        "for_date": for_date,
        "state": state,
        "tone": tone,
        "headline": clean_watch_text(title, MAX_HEADLINE, uppercase=True),
        "sub": clean_watch_text(sub, MAX_SUB),
        "plan": watch_plan,
        "detail": detail,
        "decay": "seen",
        "show_in_min": 0,
        "expires_in_min": PLAN_CARD_EXPIRES_MIN,
    }
    return {"decision": "execute", "planned": primary, "effective_plan": watch_plan}, card


def build_planned_activity_card(
    activity_facts: dict[str, Any],
    plan: dict[str, Any] | None,
    *,
    lang: str = "en",
) -> dict[str, Any] | None:
    """Enhance the post-workout card when the recorded sport matches a planned session."""
    lang = normalize_lang(lang)
    for_date = activity_facts["date"]
    primary = find_activity_session(plan, activity_facts)
    if primary is None:
        return None
    act = activity_facts["activity"]
    mins = act.get("minutes")
    load = act.get("training_load")
    avg_hr = act.get("avg_hr")
    planned_min = primary.get("duration_min")
    heavy = (mins is not None and mins >= 60) or (load is not None and load >= 120)

    if lang in ("zht", "zhs"):
        title = clean_watch_text(primary.get("title") or ("訓練" if lang == "zht" else "训练"), 14, uppercase=True)
        headline = clean_watch_text(f"{title} 完成", MAX_HEADLINE, uppercase=True)
        if mins is not None and planned_min:
            sub = clean_watch_text(
                f"{mins}分／原訂{int(round(float(planned_min)))}分"
                if lang == "zht"
                else f"{mins}分/原订{int(round(float(planned_min)))}分",
                MAX_SUB,
            )
        elif mins is not None:
            sub = clean_watch_text(f"已完成 {mins}分課表" if lang == "zht" else f"已完成 {mins}分课表", MAX_SUB)
        else:
            sub = "今日課表已完成" if lang == "zht" else "今日课表已完成"
        sport_zh = (
            {"run": "跑步", "strength": "肌力", "cross": "交叉", "other": "訓練"}
            if lang == "zht"
            else {"run": "跑步", "strength": "力量", "cross": "交叉", "other": "训练"}
        )[sport_family(act.get("type") or "")]
        parts = [f"{mins}分{sport_zh}" if mins is not None else ("已記錄訓練" if lang == "zht" else "已记录训练")]
        if avg_hr is not None:
            parts.append(f"均心率 {round(avg_hr)}")
        if load is not None:
            parts.append(f"負荷 {round(load)}" if lang == "zht" else f"负荷 {round(load)}")
        if lang == "zht":
            suffix = "記得補水補給，好好恢復。" if heavy else "記得補水補給。"
        else:
            suffix = "记得补水补给，好好恢复。" if heavy else "记得补水补给。"
        detail = clean_watch_text(f"{'、'.join(parts)}。{suffix}", MAX_DETAIL)
    else:
        title = clean_watch_text(primary.get("title") or "WORKOUT", 13, uppercase=True)
        headline = clean_watch_text(f"{title} DONE", MAX_HEADLINE, uppercase=True)
        if mins is not None and planned_min:
            sub = clean_watch_text(f"{mins}min vs {int(round(float(planned_min)))}min plan", MAX_SUB)
        elif mins is not None:
            sub = clean_watch_text(f"{mins}min logged on plan", MAX_SUB)
        else:
            sub = "Planned session done"
        parts = [f"{mins}min {sport_family(act.get('type') or '')}" if mins is not None else "Workout logged"]
        if avg_hr is not None:
            parts.append(f"avg HR {round(avg_hr)}")
        if load is not None:
            parts.append(f"load {round(load)}")
        suffix = "Hydrate, refuel, recover." if heavy else "Hydrate and refuel."
        detail = clean_watch_text(f"{', '.join(parts)}. {suffix}", MAX_DETAIL)

    return {
        "for_date": for_date,
        "state": "payoff",
        "tone": "easy" if heavy else "good",
        "headline": headline,
        "sub": sub,
        "detail": detail,
        "decay": "seen",
        "show_in_min": 0,
        "expires_in_min": 180,
    }
