"""Watch cards: copy in English, Chinese, French and Japanese, card builders and the watch sync size.

Every length and time limit comes from the Wrist Bridge contract (limits.py).
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re

import coach
import errors
import limits
import services
from errors import done, later
from limits import MAX_CARD_TTL_SECONDS, MAX_DETAIL, MAX_HEADLINE, MAX_SUB

SUGGEST_MINUTES = re.compile(r"(\d{1,3})(?:-(\d{1,3}))?")
SUGGEST_UNITS = {"ja": "分", "fr": "min", "en": "min", "zht": "分鐘", "zhs": "分钟"}
MORNING_STATES = ("push", "easy", "rest")
# How long the card that says to go to bed now stays up.
BEDTIME_NOW_MINUTES = 30
# A card made without last night's data says so: this is the face's second line and opens the detail.
NO_OVERNIGHT_DATA = {"ja": "睡眠記録待ち", "fr": "Sommeil en attente", "en": "No sleep data yet", "zht": "尚未收到睡眠", "zhs": "尚未收到睡眠"}
NO_OVERNIGHT_OPENING = {"ja": "睡眠記録待ち。", "fr": "Sommeil en attente. ", "en": "No sleep data yet. ", "zht": "尚未收到睡眠。", "zhs": "尚未收到睡眠。"}


def recovery_data(score=None, hrv_ms=None, rhr_bpm=None, sleep_min=None):
    """The morning card's `recovery_data`: the Recovery data page numbers within the Bridge contract.

    Values are rounded to whole numbers; missing or out-of-range values are left out. Returns None
    when nothing is left, so the card carries no numbers."""
    values = {"score": score, "hrv_ms": hrv_ms, "rhr_bpm": rhr_bpm, "sleep_min": sleep_min}
    data = {}
    for key, (low, high) in limits.recovery_ranges().items():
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
    return (limits.get("morning_wait", "max_rechecks"),
            limits.get("morning_wait", "max_until_ahead_seconds"))


def suggestion_sub(activity_text, minutes, card_lang):
    """The morning card's second line: the suggested activity, then minutes joined to the unit."""
    return f"{activity_text.strip()} {minutes.strip()}{SUGGEST_UNITS.get(card_lang, 'min')}"

def face_text(text, max_len, uppercase=False):
    """Watch text in printable BMP characters, trimmed to max_len.

    A headline or sub with Chinese is trimmed to what the face shows at full size."""
    if max_len in (MAX_HEADLINE, MAX_SUB):
        max_len = coach.face_limit(text, max_len)
    return coach.clean_watch_text(text, max_len, uppercase=uppercase)

def reader_detail(text):
    """Sanitize CLI-generated detail text to the wire limit and one watch reader page."""
    return coach.fit_reader_text(text, MAX_DETAIL)

def card_lang(explicit, status):
    """Card language: the user's choice, else the watch's language (unsupported languages
    use English). The choice is --lang, else the saved setup's (`setup --lang`), else
    GARMIN_BRIEF_LANG. An unsupported --lang or GARMIN_BRIEF_LANG is a config error."""
    saved = (services.saved_setup() or {}).get("lang")
    for source, value in (("--lang", explicit), ("the saved setup", saved),
                          ("GARMIN_BRIEF_LANG", os.environ.get("GARMIN_BRIEF_LANG"))):
        value = (value or "").strip()
        if value:
            try:
                return coach.normalize_lang(value, strict=True)
            except ValueError as err:
                raise errors.BriefError(errors.CONFIG, f"{source}: {err}") from None
    return coach.normalize_lang((status or {}).get("watch_lang"), strict=False)


def bedtime_now_copy(lang, shortfall):
    """(headline, sub, detail) of the card that says to go to bed at once; shortfall: minutes of sleep short."""
    if lang == "ja":
        return "今すぐ就寝", f"今夜は {shortfall}分不足", f"就寝時刻を過ぎました。不足分の {shortfall}分は明日の夜に補いましょう。"
    if lang == "fr":
        return "AU LIT", f"Déficit : {shortfall} min", f"Au lit maintenant. Rattrapez les {shortfall} min restantes demain soir."
    if lang == "zht":
        return "現在就寢", f"今晚少睡 {shortfall}分", f"已過就寢時間，今晚少睡 {shortfall}分，明晚再補。"
    if lang == "zhs":
        return "现在就寝", f"今晚少睡 {shortfall}分", f"已过就寝时间，今晚少睡 {shortfall}分，明晚再补。"
    return ("IN BED NOW", f"{shortfall}min short tonight",
            f"Past bedtime. Lights out now: {shortfall}min short tonight, make it up tomorrow night.")


def bedtime_capped_detail(lang, facts):
    """The detail of a card whose in-bed time stops at the habit cap: the sleep it cannot cover."""
    shortfall = facts["shortfall_minutes"]
    if lang == "ja":
        return f"{facts['in_bed_by']} に就寝、{facts['wake']} に起床。不足分の {shortfall}分は明日の夜に。"
    if lang == "fr":
        return (f"Au lit à {facts['in_bed_by']}, réveil à {facts['wake']}. "
                f"Rattrapez les {shortfall} min restantes demain soir.")
    if lang == "zht":
        return f"{facts['in_bed_by']} 前關燈，起床 {facts['wake']}。今晚補不完的 {shortfall}分，明晚再補。"
    if lang == "zhs":
        return f"{facts['in_bed_by']} 前关灯，起床 {facts['wake']}。今晚补不完的 {shortfall}分，明晚再补。"
    return (f"In bed by {facts['in_bed_by']} for {facts['wake']} wake. "
            f"Make up the last {shortfall}min tomorrow night.")


def build_bedtime_card(facts, tz, now, in_bed_by, remind_at, *, lang="en"):
    """Tonight's bedtime card. A night whose in-bed time has passed but is not over (before local
    midnight) gets a card that says to go to bed now, from now for BEDTIME_NOW_MINUTES."""
    lang = coach.normalize_lang(lang)
    for_date = facts["night_of"]
    need = facts["need_minutes"]
    earlier = facts.get("earlier_than_habit_minutes")
    delta_need = facts.get("delta_need_minutes")
    shortfall = facts.get("shortfall_minutes") or 0
    tone = "caution" if ((earlier is not None and earlier >= 40) or (delta_need is not None and delta_need >= 30)) else "calm"
    now_ts = int(now.timestamp())
    show_dt = remind_at if remind_at.tzinfo is not None else remind_at.replace(tzinfo=tz)
    expires_dt = in_bed_by if in_bed_by.tzinfo is not None else in_bed_by.replace(tzinfo=tz)
    show_at = int(show_dt.timestamp())
    raw_expires_at = int(expires_dt.timestamp())
    now_card = raw_expires_at <= now_ts
    if now_card and now.astimezone(tz).date().isoformat() != for_date:
        return done("expired", "tonight's bedtime reminder has ended", checkin_reason="ended")

    if now_card:
        missed = max(1, -(-(now_ts - (raw_expires_at - shortfall * 60)) // 60))
        headline, sub, detail_text = bedtime_now_copy(lang, missed)
        headline, sub = face_text(headline, MAX_HEADLINE, uppercase=True), face_text(sub, MAX_SUB)
        tone = "caution"
        show_at, raw_expires_at = now_ts, now_ts + BEDTIME_NOW_MINUTES * 60
    elif lang == "zht":
        headline = face_text(f"{facts['in_bed_by']} 前就寢", MAX_HEADLINE, uppercase=True)
        if earlier is not None and earlier >= 15:
            sub = face_text(f"今晚提早 {earlier}分", MAX_SUB)
        elif earlier is not None and earlier <= -15:
            sub = face_text(f"比平常晚 {abs(earlier)}分", MAX_SUB)
        else:
            sub = face_text(f"今晚需睡 {coach.watch_duration(need, lang)}", MAX_SUB)
        detail_text = f"今晚需睡 {coach.watch_duration(need, lang)}，{facts['in_bed_by']} 前關燈，配合 {facts['wake']} 起床。"
    elif lang == "zhs":
        headline = face_text(f"{facts['in_bed_by']} 前就寝", MAX_HEADLINE, uppercase=True)
        if earlier is not None and earlier >= 15:
            sub = face_text(f"今晚提早 {earlier}分", MAX_SUB)
        elif earlier is not None and earlier <= -15:
            sub = face_text(f"比平时晚 {abs(earlier)}分", MAX_SUB)
        else:
            sub = face_text(f"今晚需睡 {coach.watch_duration(need, lang)}", MAX_SUB)
        detail_text = f"今晚需睡 {coach.watch_duration(need, lang)}，{facts['in_bed_by']} 前关灯，配合 {facts['wake']} 起床。"
    elif lang == "ja":
        headline = face_text(f"{facts['in_bed_by']} 就寝", MAX_HEADLINE)
        duration = coach.watch_duration(need, lang)
        sub = f"目標 {duration}"
        if earlier is not None and abs(earlier) >= 15:
            sub = f"普段より {abs(earlier)}分" + ("早く" if earlier > 0 else "遅く")
        sub = face_text(sub, MAX_SUB)
        detail_text = f"睡眠目標は {duration}。{facts['in_bed_by']} に就寝、{facts['wake']} に起床。"
    elif lang == "fr":
        headline = face_text(f"AU LIT À {facts['in_bed_by']}", MAX_HEADLINE)
        duration = coach.watch_duration(need, lang)
        sub = f"Objectif : {duration}"
        if earlier is not None and abs(earlier) >= 15:
            sub = f"{abs(earlier)} min plus " + ("tôt" if earlier > 0 else "tard")
        sub = face_text(sub, MAX_SUB)
        detail_text = f"Pour dormir {duration}, au lit à {facts['in_bed_by']}. Réveil à {facts['wake']}."
    else:
        headline = face_text(f"IN BED BY {facts['in_bed_by']}", MAX_HEADLINE, uppercase=True)
        if earlier is not None and earlier >= 15:
            sub = face_text(f"{earlier}min earlier tonight", MAX_SUB)
        elif earlier is not None and earlier <= -15:
            sub = face_text(f"{abs(earlier)}min later than usual", MAX_SUB)
        else:
            sub = face_text(f"Need {coach.watch_duration(need, lang)} tonight", MAX_SUB)
        detail_text = f"Need {coach.watch_duration(need, lang)} tonight. Lights out by {facts['in_bed_by']} for {facts['wake']} wake."
    if shortfall and not now_card:
        detail_text = bedtime_capped_detail(lang, facts)

    detail = reader_detail(detail_text)

    if show_at >= raw_expires_at:
        raise errors.BriefError(errors.CONFIG, "bedtime card has zero visible window; increase --lead")
    expires_at = min(raw_expires_at, now_ts + MAX_CARD_TTL_SECONDS)
    if show_at >= expires_at:
        return later("not_due", "tonight's reminder is beyond the Bridge scheduling window; retry later",
                     checkin_reason="beyond_window")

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

# Chinese names of Garmin activity type keys: every run, strength and cross type coach.sport_family knows.
_ACTIVITY_LABELS_ZHT = {
    "running": "跑步",
    "trail_running": "越野跑",
    "treadmill_running": "跑步",
    "track_running": "跑步",
    "indoor_running": "跑步",
    "street_running": "跑步",
    "ultra_run": "超馬",
    "cycling": "騎車",
    "indoor_cycling": "騎車",
    "virtual_ride": "騎車",
    "road_biking": "騎車",
    "gravel_cycling": "騎車",
    "mountain_biking": "登山車",
    "strength_training": "肌力",
    "functional_strength_training": "肌力",
    "fitness_equipment": "器材訓練",
    "hiit": "間歇訓練",
    "indoor_cardio": "有氧",
    "walking": "步行",
    "hiking": "健行",
    "lap_swimming": "游泳",
    "open_water_swimming": "游泳",
    "swimming": "游泳",
    "rowing": "划船",
    "indoor_rowing": "划船機",
    "elliptical": "橢圓機",
    "stair_climbing": "爬樓梯",
    "yoga": "瑜珈",
    "pilates": "皮拉提斯",
}

_ACTIVITY_LABELS_ZHS = {
    "running": "跑步",
    "trail_running": "越野跑",
    "treadmill_running": "跑步",
    "track_running": "跑步",
    "indoor_running": "跑步",
    "street_running": "跑步",
    "ultra_run": "超马",
    "cycling": "骑车",
    "indoor_cycling": "骑车",
    "virtual_ride": "骑车",
    "road_biking": "骑车",
    "gravel_cycling": "骑车",
    "mountain_biking": "山地车",
    "strength_training": "力量",
    "functional_strength_training": "力量",
    "fitness_equipment": "器械训练",
    "hiit": "间歇训练",
    "indoor_cardio": "有氧",
    "walking": "步行",
    "hiking": "徒步",
    "lap_swimming": "游泳",
    "open_water_swimming": "游泳",
    "swimming": "游泳",
    "rowing": "划船",
    "indoor_rowing": "划船机",
    "elliptical": "椭圆机",
    "stair_climbing": "爬楼梯",
    "yoga": "瑜伽",
    "pilates": "普拉提",
}
_ACTIVITY_LABELS_FR = {
    "running": "course",
    "trail_running": "trail",
    "treadmill_running": "tapis",
    "track_running": "piste",
    "indoor_running": "course",
    "street_running": "course",
    "ultra_run": "ultra",
    "cycling": "vélo",
    "indoor_cycling": "vélo intérieur",
    "virtual_ride": "vélo virtuel",
    "road_biking": "vélo de route",
    "gravel_cycling": "gravel",
    "mountain_biking": "VTT",
    "strength_training": "musculation",
    "functional_strength_training": "renforcement",
    "fitness_equipment": "machines",
    "hiit": "fractionné",
    "indoor_cardio": "cardio",
    "walking": "marche",
    "hiking": "randonnée",
    "lap_swimming": "natation",
    "open_water_swimming": "eau libre",
    "swimming": "natation",
    "rowing": "aviron",
    "indoor_rowing": "rameur",
    "elliptical": "elliptique",
    "stair_climbing": "escaliers",
    "yoga": "yoga",
    "pilates": "pilates",
}
_ACTIVITY_LABELS_JA = {
    "running": "ラン",
    "trail_running": "トレイルラン",
    "treadmill_running": "室内ラン",
    "track_running": "トラック走",
    "indoor_running": "室内ラン",
    "street_running": "ラン",
    "ultra_run": "ウルトラマラソン",
    "cycling": "自転車",
    "indoor_cycling": "室内バイク",
    "virtual_ride": "バーチャルライド",
    "road_biking": "ロードバイク",
    "gravel_cycling": "グラベル",
    "mountain_biking": "マウンテンバイク",
    "strength_training": "筋トレ",
    "functional_strength_training": "筋トレ",
    "fitness_equipment": "マシン運動",
    "hiit": "高強度インターバル",
    "indoor_cardio": "有酸素運動",
    "walking": "ウォーキング",
    "hiking": "ハイキング",
    "lap_swimming": "プール水泳",
    "open_water_swimming": "屋外水泳",
    "swimming": "水泳",
    "rowing": "ボート",
    "indoor_rowing": "ローイング",
    "elliptical": "クロストレーナー",
    "stair_climbing": "階段昇降",
    "yoga": "ヨガ",
    "pilates": "ピラティス",
}
_ACTIVITY_NAMES = {"ja": _ACTIVITY_LABELS_JA, "fr": _ACTIVITY_LABELS_FR, "zht": _ACTIVITY_LABELS_ZHT, "zhs": _ACTIVITY_LABELS_ZHS}
# A Garmin type key written as code: lower case words joined by underscores, such as strength_training.
_SNAKE_CODE = re.compile(r"(?<![A-Za-z0-9_])[a-z]+(?:_[a-z]+)+(?![A-Za-z0-9_])")
_HAN = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uf900-\ufaff]")


def _named(match, name):
    """The name for a matched type key, keeping a space beside it only toward a digit or a letter
    (COPY_AND_TYPOGRAPHY_SPEC.md: no space between Chinese characters)."""
    text, start, end = match.string, match.start(), match.end()
    left = match.group(1) if start and not _HAN.match(text[start - 1]) else ""
    right = match.group(2) if end < len(text) and not _HAN.match(text[end]) else ""
    return f"{left}{name}{right}"


def activity_codes(evidence):
    """The Garmin activity type keys anywhere in a task's evidence: each `type` value and the keys
    of `recorded_days_by_activity`."""
    found = set()
    if isinstance(evidence, dict):
        for key, value in evidence.items():
            if key == "type" and isinstance(value, str):
                found.add(value.strip().lower())
            elif key == "recorded_days_by_activity" and isinstance(value, dict):
                found.update(str(k).strip().lower() for k in value)
            else:
                found |= activity_codes(value)
    elif isinstance(evidence, list):
        for value in evidence:
            found |= activity_codes(value)
    found.discard("")
    found.discard("other")
    return found


def name_activities(text, lang, codes=()):
    """Text for a localized card with each Garmin activity type key (`running`, `strength_training`,
    also written with spaces or capitalised) replaced by the activity's name in that language.

    codes: type keys from the task's evidence. A key with no localized name, or any other lower case
    snake_case code, raises ValueError naming it. Text for an English card comes back unchanged."""
    names = _ACTIVITY_NAMES.get(lang)
    if names is None:
        return text
    for key in sorted(names, key=len, reverse=True):
        words = r"[_ ]".join(re.escape(part) for part in key.split("_"))
        text = re.sub(rf"( ?)(?<![A-Za-z0-9_]){words}(?![A-Za-z0-9_])( ?)",
                      lambda match, name=names[key]: _named(match, name), text, flags=re.IGNORECASE)
    unnamed = [code for code in sorted(set(codes) - set(names))
               if re.search(rf"(?<![A-Za-z0-9_]){re.escape(code)}(?![A-Za-z0-9_])", text)]
    unnamed += _SNAKE_CODE.findall(text)
    if unnamed:
        raise ValueError(f"the Garmin activity code {unnamed[0]!r}")
    return text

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
        sub = face_text(f"已記錄 {mins}分{label}" if mins is not None else f"已完成{label}", MAX_SUB)
        parts = [f"{mins}分{label}" if mins is not None else label]
        if avg_hr is not None:
            parts.append(f"均心率 {avg_hr}")
        if load is not None:
            parts.append(f"負荷 {load}")
        detail = reader_detail(f"{'、'.join(parts)}。")
    elif lang == "zhs":
        label = _ACTIVITY_LABELS_ZHS.get(raw_type) or "训练"
        headline = "训练完成"
        sub = face_text(f"已记录 {mins}分{label}" if mins is not None else f"已完成{label}", MAX_SUB)
        parts = [f"{mins}分{label}" if mins is not None else label]
        if avg_hr is not None:
            parts.append(f"均心率 {avg_hr}")
        if load is not None:
            parts.append(f"负荷 {load}")
        detail = reader_detail(f"{'、'.join(parts)}。")
    elif lang == "ja":
        label = _ACTIVITY_LABELS_JA.get(raw_type, "運動")
        headline = "運動完了"
        parts = [f"{label} {mins}分" if mins is not None else label]
        sub = face_text(parts[0] if len(parts[0]) <= coach.FACE_SUB_CHINESE else f"{mins}分を記録", MAX_SUB)
        if avg_hr is not None:
            parts.append(f"平均心拍 {avg_hr}")
        if load is not None:
            parts.append(f"負荷 {load}")
        detail = reader_detail("、".join(parts) + "。")
    elif lang == "fr":
        label = _ACTIVITY_LABELS_FR.get(raw_type, "séance").capitalize()
        headline = "SÉANCE TERMINÉE"
        parts = [f"{label} {mins} min" if mins is not None else label]
        sub = face_text(parts[0], MAX_SUB)
        if avg_hr is not None:
            parts.append(f"FC moy. {avg_hr}")
        if load is not None:
            parts.append(f"charge {load}")
        detail = reader_detail(", ".join(parts) + ".")
    else:
        label = _ACTIVITY_LABELS.get(raw_type) or face_text(raw_type.replace("_", " "), 12) or "workout"
        headline = "WORKOUT DONE"
        sub = face_text(f"{mins}min {label} logged" if mins is not None else f"{label.capitalize()} logged", MAX_SUB)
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
        detail = "AI 助理已連上 Wrist Bridge，之後恢復卡片會自動同步到手錶。"
    elif lang == "zhs":
        headline, sub = "连接成功", "Bridge 已连接"
        detail = "AI 助理已连上 Wrist Bridge，之后恢复卡片会自动同步到手表。"
    elif lang == "ja":
        headline, sub = "接続完了", "設定できました"
        detail = "AIアシスタントと接続しました。カードは自動で更新されます。"
    elif lang == "fr":
        headline, sub = "CONNECTÉ", "PacePal est prêt"
        detail = "Votre assistant est connecté. Les cartes se mettront à jour automatiquement."
    else:
        headline, sub = "SETUP OK", "Bridge connected"
        detail = "Your AI assistant reached Wrist Bridge. Watch cards will update automatically."
    return {
        "for_date": for_date,
        "kind": "setup",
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
        if card_lang == "ja":
            return f"回復 {recovery_score}点"
        label = {"fr": "RÉCUP.", "en": "RECOVERY", "zht": "恢復", "zhs": "恢复"}[card_lang]
        return f"{label} {recovery_score}/100"
    defaults = {
        "push": {"ja": "しっかり運動", "fr": "FEU VERT", "en": "GOOD TO PUSH", "zht": "今天可推進", "zhs": "今天可推进"},
        "rest": {"ja": "今日は休養", "fr": "REPOS", "en": "REST TODAY", "zht": "今天先休息", "zhs": "今天先休息"},
        "easy": {"ja": "軽めの運動", "fr": "EN DOUCEUR", "en": "KEEP IT EASY", "zht": "今天輕鬆練", "zhs": "今天轻松练"},
    }
    return defaults.get(state, defaults["easy"])[card_lang]

# Bridge sizes a card's watch sync response with versions and times at their largest.
WIRE_MAX_VER = 999999

WIRE_MAX_TIME = 1999999999

def watch_card_kind(slot, card):
    """The card kind Bridge sends to the watch (mirrors Bridge's validator)."""
    if card.get("kind") == "setup":
        return "setup"
    if slot == "morning":
        return "today"
    return "workout" if slot == "day" and card["state"] == "payoff" else "other"

def sync_response_bytes(slot, card, *, quiet=False):
    """Bytes of the largest watch sync response Bridge projects before accepting `card`.

    Mirrors Bridge's card validator: the full wire card, and the card without its optional plan
    but with its date and kind, each in an envelope with the largest versions and times."""
    # Bridge fills `decay` on every card it sends to the watch, which counts toward the response
    # size. Bedtime cards, and rest cards on older Bridges, carry
    # the longer "window", and a quiet morning refresh carries "recall", so the projection uses
    # the longer value for those cards and never undercounts.
    decay = "recall" if quiet else ("window" if card["state"] in ("rest", "bedtime") else "seen")
    wire = {"ver": WIRE_MAX_VER, "state": card["state"], "tone": card["tone"], "headline": card["headline"],
            "sub": card["sub"], "detail": card["detail"], "decay": decay,
            "show_at": card["show_at"], "expires_at": card["expires_at"]}
    if card.get("plan") is not None:
        wire["plan"] = card["plan"]
    if card.get("activity_end_at") is not None:
        wire["ae"] = card["activity_end_at"]
    if card.get("night_action"):
        wire["na"] = True
    envelope = {"ver": WIRE_MAX_VER, "card": wire, "next_at": max(card["expires_at"], WIRE_MAX_TIME),
                "agent_seen_at": WIRE_MAX_TIME, "mv": WIRE_MAX_VER, "bv": WIRE_MAX_VER}
    required = {k: v for k, v in wire.items() if k != "plan"}
    required.update(for_date=card["for_date"], kind=watch_card_kind(slot, card))

    def size(payload):
        return len(json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))

    return max(size(envelope), size(dict(envelope, card=required)))

def fit_plan_to_watch(slot, card, *, quiet=False):
    """Shorten, then drop, the card's plan so Bridge accepts the card's watch sync size.

    Returns None when the card already fits or has no plan, "shortened" when the plan keeps at least
    half of its characters and ends with "…", and "dropped" otherwise. Other fields are left as written."""
    limit = limits.get("max_sync_response_bytes")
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

def check_sync_size(slot, card, *, quiet=False, shorten="detail"):
    """Refuse a card whose projected watch sync response is over the Bridge limit."""
    size, limit = sync_response_bytes(slot, card, quiet=quiet), limits.get("max_sync_response_bytes")
    if size > limit:
        raise errors.BriefError(errors.CONFIG, f"watch sync payload is {size} bytes (max {limit}); shorten {shorten}",
                                field=shorten.split()[0])


def build_morning_card(card_input, lang, tz, now, for_date, *, numbers=None, current=None, quiet=False):
    """The final morning card from validated agent input, fitted to the watch sync size.

    card_input: detail, sub, headline, state, tone and optional plan (see submit.morning_input).
    numbers: Recovery data numbers (see morning_recovery_data). current: today's card being
    refreshed; its Recovery data numbers carry over, with a new score replacing the old one.
    Returns (card, plan_fit)."""
    midnight = int(dt.datetime.combine(dt.date.fromisoformat(for_date) + dt.timedelta(days=1), dt.time(),
                                       tzinfo=tz).timestamp())
    card = {"for_date": for_date, "state": card_input["state"], "tone": card_input["tone"],
            "headline": face_text(card_input["headline"], MAX_HEADLINE, uppercase=True),
            "sub": card_input["sub"], "detail": card_input["detail"], "show_at": int(now.timestamp()),
            "expires_at": min(midnight, int(now.timestamp()) + MAX_CARD_TTL_SECONDS)}
    if card_input.get("plan"):
        card["plan"] = card_input["plan"]
    if current is not None:
        kept = dict(current.get("recovery_data") or {})
        if card_input.get("recovery_score") is not None:
            kept["score"] = card_input["recovery_score"]
        numbers = recovery_data(**{k: kept.get(k) for k in ("score", "hrv_ms", "rhr_bpm", "sleep_min")})
    if numbers:
        # Bridge drops these before the plan when the watch sync would not fit, so they are not sized here.
        card["recovery_data"] = numbers
    plan_fit = fit_plan_to_watch("morning", card, quiet=quiet)
    check_sync_size("morning", card, quiet=quiet, shorten="detail or sub")
    return card, plan_fit
