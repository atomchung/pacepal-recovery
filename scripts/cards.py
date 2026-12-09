"""Watch cards: contract limits, copy in English and Chinese, card builders and sync sizing."""
from __future__ import annotations

import datetime as dt
import json
import os
import pathlib
import re
import coach
from errors import EXIT_CONFIG, EXIT_DONE, EXIT_LATER, Outcome


MAX_HEADLINE = 18

MAX_SUB = 26

SUGGEST_MINUTES = re.compile(r"(\d{1,3})(?:-(\d{1,3}))?")

SUGGEST_UNITS = {"en": "min", "zht": "分鐘", "zhs": "分钟"}

MAX_DETAIL = 120

MAX_PLAN = 72

MAX_CHECKIN_REASON = 120

MAX_CARD_TTL_SECONDS = 64800

LIMITS_PATH = pathlib.Path(__file__).resolve().parent.parent / "bridge" / "contracts" / "limits.json"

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

def suggestion_sub(activity_text, minutes, card_lang):
    """The morning card's second line: the suggested activity, then minutes joined to the unit."""
    return f"{activity_text.strip()} {minutes.strip()}{SUGGEST_UNITS.get(card_lang, 'min')}"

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
        # Checked here, where the card language that adds the unit is known.
        over = coach.face_line_error("--suggest", sub_text, MAX_SUB)
        if over:
            raise Outcome(EXIT_CONFIG, "error", over)
    else:
        raise Outcome(EXIT_CONFIG, "error",
                      "morning --post needs the face's second line: --sub TEXT or --suggest ACTIVITY MINUTES")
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
