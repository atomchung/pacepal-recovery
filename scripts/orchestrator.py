"""Card flows and the scheduled entry point: what to publish for each slot and when."""
from __future__ import annotations

import argparse
from contextlib import closing
import datetime as dt
import hashlib
import hmac
import json
import os
import pathlib
import sqlite3
import sys
import coach
import services
from errors import EXIT_CONFIG, EXIT_DONE, EXIT_LATER, EXIT_NETWORK, Outcome
from state import state_dir
from garmin_client import make_garmin
from evidence import SLEEP_WAIT_HOUR, activity, bedtime, bedtime_anchor, bedtime_schedule, fetch_morning_activities, hhmm, hrv_lag_history, load_optional_plan, morning, morning_window_closed, optional_journal_signals, parse_hhmm, parse_now, raise_anchor, read_today_load, recheck_times, sleep_arrived, sleep_cutoff, sleep_history, timezone, usual_wake_at, usual_wearer
from cards import bridge_limits, build_activity_card, build_bedtime_card, build_morning_card, extract_ver, fit_plan_to_watch, morning_recovery_data, morning_wait_limits, resolve_card_lang, sync_response_bytes
from bridge_client import _extract_slot_card, bridge_slot_done, make_bridge
from state import read_json, write_private
from evidence import withhold_partial_readings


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

def run_channel(args, saved=None):
    """Channel of a `run`: --channel, else the saved setup, else watch."""
    if saved is None:
        try:
            saved = services.load_preference(state_dir() / "services.json")
        except (OSError, ValueError):
            saved = None
    return getattr(args, "channel", None) or (saved or {}).get("channel") or "watch"

def withdraw_card(bridge, slot, target_date, *, hold=False):
    """Confirm the Bridge cleared the requested dated slot before reporting a withdrawal."""
    receipt = bridge.clear_card(slot, target_date, hold=hold)
    if (not isinstance(receipt, dict) or receipt.get("cleared") is not True
            or receipt.get("slot") != slot or receipt.get("for_date") != target_date
            or receipt.get("result") != "quiet"):
        raise Outcome(EXIT_NETWORK, "error", "Wrist Bridge did not confirm this dated withdrawal")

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

REFRESH_NEXT_STEP = (
    "Rewrite today's advice for the rest of the day per SKILL.md: subtract what today_activities shows is done "
    "and say what is left for today; steps alone never cancel training. Keep the morning's recovery assessment "
    "and any hold or rest decision. When the advice changes, publish it with "
    "morning --refresh --post --coach-detail TEXT plus --sub TEXT or --suggest ACTIVITY MINUTES for what is left "
    "today (add --state, --recovery-score, --headline or --coach-plan only when they change); it replaces the long-press text without popping up on the watch. "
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
                "The face needs both lines: --headline TEXT (today's conclusion) or --recovery-score N when "
                "supported, and --sub TEXT or --suggest ACTIVITY MINUTES. "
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

def _resolve_setup_tz(args, saved):
    if getattr(args, "tz", None) or os.environ.get("GARMIN_BRIEF_TZ", "").strip():
        return timezone(args)
    if saved and saved.get("timezone"):
        return timezone(argparse.Namespace(tz=saved["timezone"]))
    return timezone(args)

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

def _run_bedtime_step(args, tz, now, channel, wake, buffer_min, lead_min, garmin_factory, bridge_factory):
    sub_args = _build_slot_args(
        args, "bedtime", tz_name=str(tz), post=(channel == "watch"),
        wake=wake, buffer_min=buffer_min, lead_min=lead_min,
    )
    try:
        facts = (run_post(sub_args, tz, now, garmin_factory=garmin_factory, bridge_factory=bridge_factory)
                 if channel == "watch"
                 else run_local(sub_args, tz, now, garmin_factory=garmin_factory))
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
                 else run_local(sub_args, tz, now, garmin_factory=garmin_factory))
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
                 else run_local(sub_args, tz, now, garmin_factory=garmin_factory))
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


def run_local(args, tz, now, garmin_factory=None):
    """Chat mode: read Garmin and keep the once-per-day markers on this machine."""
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
