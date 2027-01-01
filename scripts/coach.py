#!/usr/bin/env python3
"""Lightweight local/cloud-agent Coach core using only Python standard library.

Provides deterministic training-plan guardrails, 28-day Garmin Personal API activity
analysis, planned-vs-actual reconciliation, and watch-card plan adaptation for
the PacePal assistant and watch face.
"""
from __future__ import annotations

import datetime as dt
import itertools
import json
import pathlib
import re
import sys
from typing import Any

import distance_units
import userdata
from limits import MAX_DETAIL, MAX_HEADLINE, MAX_PLAN, MAX_SUB

# One 4-line reader page on the watch: text with Chinese fits 41 characters, text without fits 80.
READER_LIMIT_CHINESE = 41
READER_LIMIT_OTHER = 80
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


VALID_CARD_LANGS = ("en", "zht", "zhs", "fr", "ja")


def normalize_lang(value: Any, *, strict: bool = False) -> str:
    """Normalize watch/CLI language code to 'zht', 'zhs', 'fr', 'ja', or 'en' (fallback)."""
    if value is None:
        return "en"
    raw = str(value).strip().lower().replace("_", "-")
    if not raw or raw == "other":
        return "en"
    if raw in ("zht", "zh-hant", "zh-tw", "zh-hk", "zh-mo", "cht"):
        return "zht"
    if raw in ("zhs", "zh-hans", "zh-cn", "zh-sg", "chs"):
        return "zhs"
    if raw in ("ja", "jpn", "ja-jp"):
        return "ja"
    if raw in ("fre", "fra", "fr", "fr-fr"):
        return "fr"
    if raw in ("en", "eng", "en-us", "en-gb"):
        return "en"
    if strict:
        raise ValueError(f"unsupported language {value!r}; use en, fr, ja, zht, or zhs")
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


_HAN = "\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff"
# A number written straight before one of these units stays attached ("6小時", "10分鐘"); the watch
# colours and wraps such a quantity as one piece.
_CJK_UNITS = ("時間", "日", "歩", "回", "分鐘", "分钟", "小時", "小时", "公里", "公尺", "英里", "毫秒", "分", "秒", "天", "次", "步", "圈", "組", "组", "米")
_HAN_BEFORE_LATIN = re.compile(rf"([{_HAN}])(?=[A-Za-z0-9<>@+])")
_LATIN_BEFORE_HAN = re.compile(rf"([A-Za-z0-9%])(?=[{_HAN}])")
# A number then spaces then a unit; an ordinal ("第 3 組") keeps its space.
_NUMBER_SPACE_UNIT = re.compile(rf"(第 ?)?(\d+(?:\.\d+)?) +(?=(?:{'|'.join(_CJK_UNITS)}))")


def cjk_spacing(text: str) -> str:
    """Put one space between Chinese and Latin letters or digits ("睡了 6小時", "HRV 58 偏低").

    A number and its Chinese unit are written together ("6 小時" becomes "6小時"), except after
    第; full-width punctuation gets no space."""
    text = _HAN_BEFORE_LATIN.sub(r"\1 ", text)

    def after_latin(m: re.Match) -> str:
        if m.group(1).isdigit() and text.startswith(_CJK_UNITS, m.end()):
            number_start = m.start(1)
            while number_start > 0 and (text[number_start - 1].isdigit() or text[number_start - 1] == "."):
                number_start -= 1
            if not text[:number_start].rstrip(" ").endswith("第"):
                return m.group(1)
        return m.group(1) + " "

    text = _LATIN_BEFORE_HAN.sub(after_latin, text)
    return _NUMBER_SPACE_UNIT.sub(lambda m: m.group(0) if m.group(1) else m.group(2), text)


def clean_watch_text(text: Any, max_len: int, uppercase: bool = False) -> str:
    """Collapse whitespace, strip control/non-BMP chars, space Chinese from Latin and digits, and
    trim to max_len."""
    cleaned = "".join(ch if is_printable_watch_char(ch) else " " for ch in str(text or ""))
    cleaned = " ".join(cjk_spacing(cleaned).split())
    if uppercase:
        cleaned = cleaned.upper()
    if len(cleaned) <= max_len:
        return cleaned
    return cleaned[:max_len].rstrip()


_TRAILING_BOUNDARY = " ,.;:/—–，、；："
_NUM_UNIT_TOKEN = re.compile(r"[+-]?\d[\d.:/-]*(?:[A-Za-z%]+|時間|日|歩|回|分鐘|分钟|小時|小时|分|秒|公里|英里|米|次|組|组)?")
_CJK_CLAUSE_MARKS = "，。、；："
_CJK_CLAUSE_WINDOW = 3
_TRAILING_LABEL = re.compile(r"[A-Za-z]+\s*$")


def _is_latin_word_char(ch: str) -> bool:
    return ch.isalnum() and (ord(ch) <= 0xff or ch in "ŒœŸ")


def truncate_watch_text(text: Any, max_len: int, uppercase: bool = False) -> str:
    """Trim watch text to max_len without slicing numbers, units or Latin-script words (#69).

    A cut inside a number, time or unit backs up to the start of that token and drops an English
    label written right before it (HRV 58, RHR +5bpm), since the label alone reads as a reading.
    A cut inside a Latin-script word backs up to the start of that word. CJK text is cut at max_len:
    every CJK character is a word boundary, so it only moves back to a full-width clause mark
    within the last few characters instead of dropping content.
    """
    cleaned = "".join(ch if is_printable_watch_char(ch) else " " for ch in str(text or ""))
    cleaned = " ".join(cjk_spacing(cleaned).split())
    if uppercase:
        cleaned = cleaned.upper()
    if len(cleaned) <= max_len:
        return cleaned
    cut = max_len
    for match in _NUM_UNIT_TOKEN.finditer(cleaned):
        if match.start() >= cut:
            break
        if cut < match.end():
            cut = match.start()
            label = _TRAILING_LABEL.search(cleaned, 0, cut)
            if label and label.start() > 0:
                cut = label.start()
            break
    if 0 < cut < len(cleaned) and _is_latin_word_char(cleaned[cut - 1]) and _is_latin_word_char(cleaned[cut]):
        j = cut
        while j > 0 and _is_latin_word_char(cleaned[j - 1]):
            j -= 1
        if j > 0:
            cut = j
    # A full-width clause mark within the last few characters ends the line more cleanly than a
    # stray CJK character; ASCII marks are skipped because they also appear inside times (4:30).
    for k in range(cut - 1, max(0, cut - _CJK_CLAUSE_WINDOW) - 1, -1):
        if cleaned[k] in _CJK_CLAUSE_MARKS and k > 0:
            cut = k
            break
    result = cleaned[:cut].rstrip(_TRAILING_BOUNDARY)
    return result or cleaned[:max_len].rstrip()


# Han ideographs, Japanese kana, CJK punctuation and fullwidth forms count as Chinese for the reader limit.
_CHINESE_CHARS = re.compile("[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\u3000-\u30ff\u31f0-\u31ff\uff00-\uffef]")


def reader_limit(text: Any) -> int:
    """Return the one-page reader limit that applies to text (41 with Chinese, 80 otherwise)."""
    return READER_LIMIT_CHINESE if _CHINESE_CHARS.search(str(text or "")) else READER_LIMIT_OTHER


# The main watch face shows headline and sub on one line each. With Chinese, 9 headline and 12 sub
# characters keep the full font on a Forerunner 570 42mm; longer lines shrink or end in "…".
FACE_HEADLINE_CHINESE = 9
FACE_SUB_CHINESE = 12
# Headlines that name the day but carry no conclusion; the face line must say what to do.
EMPTY_HEADLINES = frozenset({"今日", "今天", "今日建議", "今天建議", "今日建议", "今天建议", "今日の予定", "今日の提案", "TODAY", "TODAY'S PLAN"})


def face_limit(text: Any, max_len: int) -> int:
    """Return the face line limit for text: max_len without Chinese, the full-font count with it."""
    if not _CHINESE_CHARS.search(str(text or "")):
        return max_len
    return FACE_HEADLINE_CHINESE if max_len == MAX_HEADLINE else FACE_SUB_CHINESE


def face_line_error(name: str, text: Any, max_len: int) -> str | None:
    """Return an error when a headline or sub line is empty of meaning or too long for the face."""
    # Measure the line as it is sent: spaces go in between Chinese and Latin letters or digits.
    stripped = " ".join(cjk_spacing(str(text or "")).split())
    if max_len == MAX_HEADLINE and stripped.upper() in EMPTY_HEADLINES:
        return f"{name} '{stripped}' names the day without a conclusion; say what to do today"
    limit = face_limit(stripped, max_len)
    if len(stripped) <= limit:
        return None
    if limit == max_len:
        return f"{name} requires 1–{max_len} printable BMP characters"
    return (f"{name} has {len(stripped)} characters; with Chinese the watch face shows {limit} at full size, "
            f"rewrite it shorter")


def reader_limit_error(name: str, text: Any) -> str | None:
    """Return an error message when stripped text exceeds its one-page reader limit, else None."""
    stripped = str(text or "").strip()
    limit = reader_limit(stripped)
    if len(stripped) <= limit:
        return None
    kind = "with" if limit == READER_LIMIT_CHINESE else "without"
    return (f"{name} has {len(stripped)} characters; text {kind} Chinese fits one watch page at "
            f"{limit} characters, rewrite it shorter")


def fit_reader_text(text: Any, wire_max: int) -> str:
    """Clean text to the wire limit, then shorten it to the one-page reader limit."""
    cleaned = clean_watch_text(text, wire_max)
    limit = reader_limit(cleaned)
    if len(cleaned) <= limit:
        return cleaned
    return truncate_watch_text(cleaned, limit)


def format_pace(sec_per_km: int | float) -> str:
    secs = int(round(float(sec_per_km)))
    return f"{secs // 60}:{secs % 60:02d}"


def watch_duration(minutes: int, lang: str = "en") -> str:
    """Format hours and minutes as compact quantities on a watch card."""
    hour_unit, minute_unit = {"ja": ("時間", "分"), "zht": ("小時", "分鐘"), "zhs": ("小时", "分钟")}.get(lang, ("h", "min"))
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

def _zh_minutes(lang: str) -> str:
    if lang == "ja":
        return "分"
    return "分钟" if lang == "zhs" else "分鐘"


def _render_step_duration(step: dict[str, Any], lang: str = "en", units: distance_units.Units = distance_units.METRIC) -> str:
    is_zh = lang in ("zht", "zhs", "ja")
    if step.get("duration_min") is not None:
        val = float(step["duration_min"])
        num = f"{int(val)}" if val.is_integer() else f"{val:g}"
        return f"{num}{_zh_minutes(lang)}" if is_zh else f"{num}min"
    if step.get("duration_sec") is not None:
        secs = int(round(float(step["duration_sec"])))
        if secs % 60 == 0 and secs >= 60:
            return f"{secs // 60}{_zh_minutes(lang)}" if is_zh else f"{secs // 60}min"
        return f"{secs}秒" if is_zh else f"{secs}s"
    if step.get("distance_m") is not None:
        meters = int(round(float(step["distance_m"])))
        if units.distance and meters >= distance_units.MIN_MILES_M:
            return f"{meters / 1000 / distance_units.KM_PER_MI:.1f}".removesuffix(".0") + "mi"
        if not units.distance and meters >= 1000 and meters % 100 == 0:
            km = meters / 1000.0
            return f"{int(km)}k" if km.is_integer() else f"{km:g}k"
        return f"{meters}m"
    return ""


def _render_step_target(target: Any, lang: str = "en", units: distance_units.Units = distance_units.METRIC) -> str:
    if not isinstance(target, dict):
        return ""
    is_zh = lang in ("zht", "zhs")
    kind = str(target.get("kind") or "open").strip().lower()
    if kind == "pace":
        low = target.get("low_sec_per_km")
        high = target.get("high_sec_per_km")
        at = ("配速 " if is_zh else "@ ")
        # Kilometre paces stand without a unit; a mile pace names it.
        pace, per = (distance_units.pace_per_mile, "/mi") if units.pace else (format_pace, "")
        if low is not None and high is not None:
            first, last = pace(low), pace(high)
            return f"{at}{first}{per}" if first == last else f"{at}{first}-{last}{per}"
        if low is not None:
            return f"{at}{pace(low)}{per}"
    if kind == "hr_ceiling" and target.get("bpm") is not None:
        bpm = int(round(float(target["bpm"])))
        if lang == "ja":
            return f"心拍 <{bpm}"
        return f"心率 <{bpm}" if is_zh else f"<{bpm}bpm"
    return ""


def _render_work_step(step: dict[str, Any], lang: str = "en", units: distance_units.Units = distance_units.METRIC) -> str:
    is_zh = lang in ("zht", "zhs")
    dur = _render_step_duration(step, lang=lang, units=units)
    tgt = _render_step_target(step.get("target"), lang=lang, units=units)
    name = clean_watch_text(step.get("name") or "", 14)
    lower = name.lower()
    if name and lower in ("wu", "warmup", "cd", "cooldown", "jog", "rest", "easy"):
        if is_zh:
            zht = lang == "zht"
            zh_map = {
                "wu": "暖身" if zht else "热身",
                "warmup": "暖身" if zht else "热身",
                "cd": "收操" if zht else "放松",
                "cooldown": "收操" if zht else "放松",
                "jog": "慢跑",
                "rest": "休息",
                "easy": "輕鬆跑" if zht else "轻松跑",
            }
            return " ".join(p for p in (zh_map[lower], dur, tgt) if p)
        if lang == "ja":
            label = {"wu": "アップ", "warmup": "アップ", "cd": "ダウン", "cooldown": "ダウン",
                     "jog": "ジョグ", "rest": "休憩", "easy": "軽いラン"}[lower]
            return " ".join(p for p in (label, dur, tgt) if p)
        if lang == "fr":
            label = {"wu": "échauff.", "warmup": "échauff.", "cd": "retour au calme", "cooldown": "retour au calme",
                     "jog": "trot", "rest": "repos", "easy": "facile"}[lower]
            return " ".join(p for p in (dur, label, tgt) if p)
        label = "WU" if lower in ("wu", "warmup") else ("CD" if lower in ("cd", "cooldown") else lower)
        if dur and not tgt:
            return f"{dur} {label}"
        if dur and tgt:
            return f"{dur} {label} {tgt}"
        return label
    if is_zh:
        return " ".join(p for p in (dur, tgt) if p) or name
    parts = [p for p in (dur, tgt) if p]
    if parts:
        return " ".join(parts)
    return name


def render_steps_watch_plan(steps: Any, lang: str = "en", units: distance_units.Units = distance_units.METRIC) -> str:
    """Deterministically render structured time_axis-style steps to <= 72 wire chars."""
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
            work_parts = [_render_work_step(s, lang=lang, units=units) for s in inner if isinstance(s, dict)]
            work_parts = [p for p in work_parts if p]
            if not work_parts:
                continue
            if len(work_parts) == 2:
                if lang in ("zht", "zhs"):
                    rendered.append(f"{int(reps)}x{work_parts[0]}（{work_parts[1]}）")
                else:
                    rendered.append(f"{int(reps)}x{work_parts[0]} ({work_parts[1]})")
            else:
                rendered.append(f"{int(reps)}x(" + "+".join(work_parts) + ")")
        else:
            part = _render_work_step(item, lang=lang, units=units)
            if part:
                rendered.append(part)
    if lang in ("fr", "ja"):
        # A saved plan can predate this language. Keep its original validation rules,
        # and shorten the new rendering by whole steps instead of clipping a unit.
        limit = min(MAX_PLAN, reader_limit(" + ".join(rendered)))
        rendered = _shorter_steps(rendered, limit, mark_omission=True)
        text = clean_watch_text(" + ".join(rendered), limit + 1)
        if len(text) > limit:
            return "Voir le plan complet" if lang == "fr" else "詳細はプランを確認"
        return text
    if any(units):
        rendered = _shorter_steps(rendered)
    return clean_watch_text(" + ".join(rendered), MAX_PLAN)


def _shorter_steps(parts: list[str], limit: int = MAX_PLAN, *, mark_omission: bool = False) -> list[str]:
    """Miles make a step's text longer than the metric one the plan was checked with: name equal
    neighbours once (`4x1mi @ 7:31/mi`), then leave out whole steps from the end, never half a pace."""
    out = []
    for part, same in itertools.groupby(parts):
        count = len(list(same))
        out.append(part if count == 1 else f"{count}x({part})" if " + " in part or "x" in part else f"{count}x{part}")
    suffix = ""
    while len(out) > 1 and len(clean_watch_text(" + ".join(out) + suffix, limit + 1)) > limit:
        out.pop()
        if mark_omission:
            suffix = "…"
    if suffix:
        out[-1] += suffix
    return out


def render_session_watch_plan(session: dict[str, Any], lang: str = "en", fit_reader: bool = True,
                              units: distance_units.Units = distance_units.METRIC) -> str:
    """Produce the watch-face plan string for a session, shortened to one reader page.

    fit_reader=False keeps the wire-sized text so validation can report an over-limit plan."""
    plan = _render_session_watch_plan(session, lang, units)
    return fit_reader_text(plan, MAX_PLAN) if fit_reader else plan


def _render_session_watch_plan(session: dict[str, Any], lang: str, units: distance_units.Units = distance_units.METRIC) -> str:
    lang = normalize_lang(lang)
    from_steps = render_steps_watch_plan(session.get("steps"), lang=lang, units=units)
    explicit = session.get("watch_plan")
    # The plan's own text is metric, so in miles the steps come first.
    if isinstance(explicit, str) and explicit.strip() and not (any(units) and from_steps):
        return clean_watch_text(explicit, MAX_PLAN)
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
        if lang == "ja":
            return clean_watch_text(title or "今日は休養。散歩かストレッチを15分", MAX_PLAN)
        if lang == "fr":
            return clean_watch_text(title or "Repos. Marche ou mobilité 15 min", MAX_PLAN)
        return clean_watch_text(title or "Off today. Walk or mobility 15min", MAX_PLAN)
    if title and dur is not None:
        unit = "分" if lang in ("zht", "zhs", "ja") else "min"
        return clean_watch_text(f"{title} ({int(round(float(dur)))}{unit})", MAX_PLAN)
    if title:
        return clean_watch_text(title, MAX_PLAN)
    if lang == "zht":
        return clean_watch_text({"run": "跑步訓練", "strength": "肌力訓練", "cross": "交叉訓練"}.get(sport, "今日訓練"), MAX_PLAN)
    if lang == "zhs":
        return clean_watch_text({"run": "跑步训练", "strength": "力量训练", "cross": "交叉训练"}.get(sport, "今日训练"), MAX_PLAN)
    if lang == "ja":
        return {"run": "ランニング", "strength": "筋トレ", "cross": "クロストレーニング"}.get(sport, "今日の運動")
    if lang == "fr":
        return {"run": "Course", "strength": "Musculation", "cross": "Entraînement croisé"}.get(sport, "Séance du jour")
    return clean_watch_text(f"{sport.upper()} session", MAX_PLAN)


# ---------- deterministic plan loader & validator ----------

PLAN_SCHEMA_VERSION = 1


def load_plan_file(path: str | pathlib.Path) -> dict[str, Any]:
    """Read plan.json; a plan written before versioning gets schema_version 1 once (.bak kept)."""
    path = pathlib.Path(path).expanduser()
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("plan file must contain a JSON object")
    if "schema_version" not in data:
        data = {"schema_version": PLAN_SCHEMA_VERSION, **data}
        userdata.rewrite_once(path, data)
    if data.get("schema_version") != PLAN_SCHEMA_VERSION or type(data["schema_version"]) is not int:
        raise ValueError(f"plan file needs \"schema_version\": {PLAN_SCHEMA_VERSION}")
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


def _valid_clock(value: Any) -> bool:
    return (isinstance(value, str) and len(value) == 5 and value[2] == ":"
            and value[:2].isascii() and value[:2].isdigit() and int(value[:2]) < 24
            and value[3:].isascii() and value[3:].isdigit() and int(value[3:]) < 60)


def _stored_plan_limit_error(name: str, text: str) -> str | None:
    """Validate the original saved-plan limits. Kana-only text used the Latin limit
    before Japanese support. Render it at the current limit when displaying the card."""
    return reader_limit_error(name, re.sub(r"[ぁ-ヿㇰ-ㇿ]", "a", text))


def validate_plan(plan: Any, units: distance_units.Units = distance_units.METRIC) -> dict[str, Any]:
    """Validate plan.json structure, watch text, and supported session identities."""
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

        if "start_time" in sess and not _valid_clock(sess["start_time"]):
            errors.append(f"{prefix}.start_time must be a local HH:MM time")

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
            else:
                over = _stored_plan_limit_error(f"{prefix}.watch_plan", raw_wp)
                if over:
                    errors.append(over)

        rendered_wp = ""
        if len(errors) == errors_before_session:
            rendered_wp = render_session_watch_plan(sess, fit_reader=any(units), units=units)
            if not rendered_wp:
                errors.append(f"{prefix}: unable to render a non-empty watch_plan")
            else:
                # Preserve validation of stored metric plans across language and unit changes.
                # New translations shorten the displayed steps separately.
                for render_lang in ("en", "zht", "zhs"):
                    over = _stored_plan_limit_error(f"{prefix} rendered watch_plan ({render_lang})",
                                              render_session_watch_plan(sess, lang=render_lang, fit_reader=False))
                    if over:
                        errors.append(over)
                        break

        validated_session = {
            "date": day.isoformat(),
            "sport": sport,
            "intensity": intensity,
            "title": clean_watch_text(title or "", 40),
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
    units: distance_units.Units = distance_units.METRIC,
) -> dict[str, Any]:
    """Reconcile planned sessions in plan.json against actual Garmin Personal API activities."""
    unmatched_by_date: dict[str, list[dict[str, Any]]] = {}
    for item in raw_activities:
        if not isinstance(item, dict):
            continue
        act = normalize_coach_activity(item)
        if act.get("date"):
            unmatched_by_date.setdefault(act["date"], []).append(act)

    sessions = plan.get("sessions") if isinstance(plan, dict) else []
    planned_dates: set[str] = set()
    items: list[dict[str, Any]] = []
    counts = {
        "planned_past_or_today": 0,
        "completed": 0,
        "completed_different_sport": 0,
        "needs_review": 0,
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
        available = unmatched_by_date.get(date_str, [])
        matched = []
        if day > today:
            status = "upcoming"
        elif sport == "rest" and available:
            status = "trained_on_rest"
        else:
            candidates = [act for act in available if session_matches_activity(sess, act)]
            if len(candidates) == 1:
                matched = candidates
                available.remove(matched[0])
                status = "completed"
            elif candidates:
                status = "needs_review"
            elif day == today:
                status = "pending_today"
            elif sport == "rest":
                status = "rest_honored"
            else:
                status = "missed"

        counts[status] += 1
        if day <= today:
            counts["planned_past_or_today"] += 1

        planned_min = sess.get("duration_min")
        actual_min = matched[0]["minutes"] if matched else None
        dur_ratio = (
            round(actual_min / float(planned_min), 2)
            if (planned_min and actual_min is not None and float(planned_min) > 0)
            else None
        )

        items.append({
            "date": date_str,
            "sport": sport,
            "intensity": str(sess.get("intensity") or "").strip().lower(),
            "title": clean_watch_text(sess.get("title") or "", 40),
            "watch_plan": render_session_watch_plan(sess, units=units),
            "planned_minutes": planned_min,
            "actual_minutes": actual_min,
            "duration_ratio": dur_ratio,
            "status": status,
            "matched_activities": matched,
        })

    items.sort(key=lambda x: x["date"])

    # Unplanned activities falling inside the plan's date span (up to today)
    unplanned: list[dict[str, Any]] = []
    if planned_dates:
        min_d, max_d = min(planned_dates), min(max(planned_dates), today.isoformat())
        for d_str, acts in sorted(unmatched_by_date.items()):
            if min_d <= d_str <= max_d and acts:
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
    if all(_valid_clock(s.get("start_time")) for s in sessions):
        return min(sessions, key=lambda s: s["start_time"])
    priority = {"quality": 3, "moderate": 2, "easy": 1, "rest": 0}
    return max(
        sessions,
        key=lambda s: (
            priority.get(str(s.get("intensity") or "").strip().lower(), 0),
            1 if str(s.get("sport") or "").strip().lower() == "run" else 0,
        ),
    )


def session_matches_activity(session: dict[str, Any], activity: dict[str, Any]) -> bool:
    """Match explicit Garmin types. A generic cross-training plan has no recorded modality."""
    sport = str(session.get("sport") or "").strip().lower()
    kind = _activity_type_key(activity)
    if sport == "run":
        return kind in _RUN_TYPES or kind == "run"
    if sport == "strength":
        return kind in ("strength", "strength_training", "functional_strength_training")
    return False


def find_activity_session(plan: dict[str, Any] | None, activity_facts: dict[str, Any]) -> dict[str, Any] | None:
    actual = activity_facts["activity"]
    matches = [s for s in find_today_sessions(plan, activity_facts["date"])
               if session_matches_activity(s, actual)]
    if len(matches) != 1:
        return None
    recorded = activity_facts.get("today_activities") or []
    if sum(session_matches_activity(matches[0], item) for item in recorded) > 1:
        return None
    return matches[0]


def build_planned_activity_card(
    activity_facts: dict[str, Any],
    plan: dict[str, Any] | None,
    *,
    lang: str = "en",
    morning_card: dict[str, Any] | None = None,
    coach_plan: str | None = None,
    timezone: dt.tzinfo | None = None,
) -> dict[str, Any] | None:
    """Enhance the post-workout card when the recorded sport matches a planned session."""
    lang = normalize_lang(lang)
    for_date = activity_facts["date"]
    primary = find_activity_session(plan, activity_facts)
    if primary is None:
        return None
    act = activity_facts["activity"]
    raw_mins = act.get("minutes")
    mins = round(raw_mins) if raw_mins is not None and round(raw_mins) > 0 else None
    raw_load = act.get("training_load")
    load = round(raw_load) if raw_load is not None and round(raw_load) > 0 else None
    raw_hr = act.get("avg_hr")
    avg_hr = round(raw_hr) if raw_hr is not None and round(raw_hr) > 0 else None
    raw_planned_min = primary.get("duration_min")
    planned_min = round(raw_planned_min) if raw_planned_min is not None and round(raw_planned_min) > 0 else None

    title = truncate_watch_text(primary.get("title"), 28)
    sport = sport_family(_activity_type_key(act))
    if lang in ("zht", "zhs"):
        label = {"run": "跑步", "strength": "肌力" if lang == "zht" else "力量"}[sport]
        headline = label + ("已記錄" if lang == "zht" else "已记录")
        planned = "原訂" if lang == "zht" else "原订"
        sub = f"{planned}{title}" if title else headline
        if mins is not None:
            sub = f"{mins}分／{planned}{planned_min}分" if planned_min else f"{label}{mins}分"
        parts = [f"{mins}分{label}" if mins is not None else headline]
        if avg_hr is not None:
            parts.append(f"均心率 {avg_hr}")
        if load is not None:
            parts.append(("負荷 " if lang == "zht" else "负荷 ") + str(load))
        detail = "、".join(parts) + (f"。{planned}：{title}。" if title else "。")
    elif lang == "ja":
        label = {"run": "ラン", "strength": "筋トレ"}[sport]
        headline = label + "完了"
        sub = label + "を記録"
        if mins is not None:
            sub = f"{mins}分／予定 {planned_min}分" if planned_min else f"{mins}分を記録"
            if len(sub) > FACE_SUB_CHINESE:
                sub = f"{mins}分を記録"
        parts = [label if mins is None else f"{label} {mins}分"]
        if avg_hr is not None:
            parts.append(f"平均心拍 {avg_hr}")
        if load is not None:
            parts.append(f"負荷 {load}")
        detail = "、".join(parts) + (f"。予定：{title}。" if title else "。")
    elif lang == "fr":
        label = {"run": "Course", "strength": "Musculation"}[sport]
        headline = "SÉANCE TERMINÉE"
        sub = title or label
        if mins is not None:
            sub = f"{mins} min sur {planned_min} min" if planned_min else f"{label} {mins} min"
        parts = [label if mins is None else f"{label} {mins} min"]
        if avg_hr is not None:
            parts.append(f"FC moy. {avg_hr}")
        if load is not None:
            parts.append(f"charge {load}")
        detail = ", ".join(parts) + (f". Prévu : {title}." if title else ".")
    else:
        headline = sport.upper() + " LOGGED"
        sub = f"Plan: {title}" if title else f"{sport.capitalize()} logged"
        if mins is not None:
            sub = f"{mins}min vs {planned_min}min plan" if planned_min else f"{mins}min logged"
        parts = [f"{mins}min {sport}" if mins is not None else f"{sport.capitalize()} logged"]
        if avg_hr is not None:
            parts.append(f"avg HR {avg_hr}")
        if load is not None:
            parts.append(f"load {load}")
        detail = ", ".join(parts) + (f". Planned: {title}." if title else ".")

    card = {
        "for_date": for_date,
        "state": "payoff",
        "tone": "payoff",
        "headline": headline,
        "sub": clean_watch_text(sub, face_limit(sub, MAX_SUB)),
        "detail": fit_reader_text(detail, MAX_DETAIL),
        "show_in_min": 0,
        "expires_in_min": 180,
    }
    # The original plan is evidence, never confirmation that the second session still applies.
    if not coach_plan:
        return card
    recorded = activity_facts.get("today_activities") or []
    sessions = find_today_sessions(plan, for_date)
    if (not activity_facts.get("activities_complete") or not recorded or len(sessions) != 2
            or not morning_card or morning_card.get("for_date") != for_date
            or morning_card.get("state") not in ("easy", "push")
            or morning_card.get("tone") not in ("good", "easy", "caution", "neutral")):
        return card
    other = next((s for s in sessions if s is not primary), None)
    if (not other or other.get("sport") not in ("strength", "run")
            or not all(session_matches_activity(primary, item) for item in recorded)):
        return card
    start = other.get("start_time")
    if start is not None:
        checked = activity_facts.get("checked_at")
        if timezone is None or not _valid_clock(start) or not _valid_clock(checked) or start <= checked:
            return card
        local_start = dt.datetime.fromisoformat(f"{for_date}T{start}")
        card["next_plan_until"] = int(local_start.replace(tzinfo=timezone).timestamp())
    labels = ({"zht": "下一堂 ", "zhs": "下一堂 ", "ja": "次は ", "fr": "Suite : ", "en": "Next: "} if start else
              {"zht": "今日另排：", "zhs": "今日另排：", "ja": "今日の予定：", "fr": "Aussi prévu : ", "en": "Also planned: "})
    card["plan"] = labels[lang] + (start + " " if start else "") + coach_plan.strip()
    return card
