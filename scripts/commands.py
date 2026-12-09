"""Setup, teardown, onboarding, wake, coach and journal commands."""
from __future__ import annotations

import datetime as dt
import os
import pathlib
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import coach
import journal
import onboarding
import services
from errors import EXIT_CONFIG, EXIT_DONE, EXIT_NETWORK, EXIT_REFUSED, Outcome
from state import _read_private, bridge_token_file, mark_onboarding, pending_token_file, setup_card_file, state_dir, write_private, write_private_text
from garmin_client import api_key, bearer_token, fetch_activities_range, make_garmin
from evidence import hhmm, journal_answers_path, load_journal_set, parse_hhmm, parse_now, sleep_history, timezone, timezone_or_utc, usual_wake_at
from bridge_client import _bridge_json, bridge_url_only, bridge_user_agent, make_bridge, paired_watch_status
from pairing import remove_pairing
from orchestrator import _resolve_setup_tz


def run_coach(args, garmin_factory=None):
    """Run local/cloud-agent Coach utilities: validate, history, reconcile."""
    if args.coach_command == "validate":
        explicit = (getattr(args, "plan", None) or os.environ.get("GARMIN_COACH_PLAN", "")).strip()
        if not explicit:
            raise Outcome(EXIT_CONFIG, "error", "pass --plan <path> or set GARMIN_COACH_PLAN")
        p = pathlib.Path(explicit).expanduser()
        if not p.exists():
            raise Outcome(EXIT_CONFIG, "error", f"plan file not found: {p}")
        try:
            plan = coach.load_plan_file(p)
        except (OSError, ValueError) as err:
            raise Outcome(EXIT_CONFIG, "error", f"invalid plan file {p}: {err}") from None
        result = coach.validate_plan(plan)
        if not result["valid"]:
            raise Outcome(EXIT_CONFIG, "invalid_plan", "; ".join(result["errors"]))
        return {"kind": "coach_validate", "status": "ok", "plan_path": str(p), **result}

    tz = timezone(args)
    now = parse_now(args.now, tz)
    today = now.date()
    garmin = make_garmin(args, garmin_factory)

    if args.coach_command == "history":
        days = max(7, min(int(args.days), 84))
        start_day = (today - dt.timedelta(days=days - 1)).isoformat()
        end_day = today.isoformat()
        raw_items, complete = fetch_activities_range(garmin, start_day, end_day)
        summary = coach.summarize_training_history(raw_items, today, days=days)
        return {
            "kind": "coach_history",
            "status": "ready",
            "timezone": str(tz),
            "activities_complete": complete,
            "requests": garmin.requests,
            **summary,
        }

    # reconcile
    explicit = (getattr(args, "plan", None) or os.environ.get("GARMIN_COACH_PLAN", "")).strip()
    if not explicit:
        raise Outcome(EXIT_CONFIG, "error", "pass --plan <path> or set GARMIN_COACH_PLAN")
    p = pathlib.Path(explicit).expanduser()
    if not p.exists():
        raise Outcome(EXIT_CONFIG, "error", f"plan file not found: {p}")
    try:
        plan = coach.load_plan_file(p)
    except (OSError, ValueError) as err:
        raise Outcome(EXIT_CONFIG, "error", f"invalid plan file {p}: {err}") from None

    validation = coach.validate_plan(plan)
    if not validation["valid"]:
        raise Outcome(EXIT_CONFIG, "invalid_plan", "; ".join(validation["errors"]))

    days = max(7, min(int(args.days), 84))
    session_dates = [
        d for d in (coach._parse_iso_date(s.get("date")) for s in plan.get("sessions", []))
        if d is not None
    ]
    lookback_start = today - dt.timedelta(days=days - 1)
    start_day = min(min(session_dates), lookback_start) if session_dates else lookback_start
    end_day = today
    raw_items, complete = fetch_activities_range(garmin, start_day.isoformat(), end_day.isoformat())
    reconciled = coach.reconcile_plan(plan, raw_items, today)
    return {
        "kind": "coach_reconcile",
        "status": "ready",
        "timezone": str(tz),
        "plan_path": str(p),
        "activities_complete": complete,
        "requests": garmin.requests,
        **reconciled,
    }

def run_journal(args):
    """Daily journal bookkeeping: library, validate, today, record, review."""
    if args.journal_command == "library":
        lang = journal.pick_lang(args.lang)
        library = journal.load_library()
        return {
            "kind": "journal_library",
            "lang": lang,
            "default_max_questions": journal.DEFAULT_MAX_QUESTIONS,
            "hard_max_questions": journal.HARD_MAX_QUESTIONS,
            "questions": [
                {
                    "id": qid,
                    "category": q["category"],
                    "required": bool(q.get("required")),
                    "default": bool(q.get("default")),
                    "period": q.get("period", "previous_day"),
                    "measures": q.get("measures", []),
                    "prompt": journal._localized(q["prompt"], lang),
                    "options": [{"value": o["value"], "label": journal._localized(o["label"], lang)} for o in q["options"]],
                    "usual": q.get("usual", []),
                }
                for qid, q in library.items()
            ],
        }

    path, personal, questions = load_journal_set(args)
    source = "personal" if path else "default"
    digest = journal.set_digest(questions, include_period=True)
    if args.journal_command == "validate":
        return {
            "kind": "journal_validate",
            "status": "ok",
            "source": source,
            "journal_path": str(path) if path else None,
            "max_questions": personal.get("max_questions", journal.DEFAULT_MAX_QUESTIONS),
            "question_count": len(questions),
            "set_digest": digest,
        }

    tz = timezone(args)
    now = parse_now(args.now, tz)
    log_path = journal_answers_path(path)
    by_date = journal.read_answers(log_path)

    if args.journal_command == "today":
        for_date = args.date or (now.date() - dt.timedelta(days=1)).isoformat()
        anchor = journal._parse_date(for_date)
        if anchor is None or anchor.isoformat() != for_date or anchor >= now.date():
            raise Outcome(EXIT_CONFIG, "error", f"--date must be a past day in YYYY-MM-DD format: {for_date}")
        answered = journal.matching_answers(by_date.get(for_date, {}), questions)
        pending = questions if args.force else [q for q in questions if q["id"] not in answered]
        if not pending:
            raise Outcome(EXIT_DONE, "already_answered", f"answers for {for_date} are already recorded")
        return {
            "kind": "journal_today",
            "status": "ask",
            "source": source,
            "for_date": for_date,
            "asked_on": now.date().isoformat(),
            "lang": journal.pick_lang(personal.get("lang")),
            "set_digest": digest,
            "questions": [{"id": q["id"], "prompt": q["prompt"], "options": q["options"],
                           "observation_date": (anchor + dt.timedelta(days=1)).isoformat() if q["period"] == "morning" else for_date}
                          for q in pending],
        }

    if args.journal_command == "record":
        if args.set_digest and args.set_digest != digest:
            raise Outcome(EXIT_CONFIG, "changed_journal", "the set changed; run journal today before recording")
        for_date = args.date or (now.date() - dt.timedelta(days=1)).isoformat()
        parsed = journal._parse_date(for_date)
        if parsed is None or parsed.isoformat() != for_date or parsed >= now.date():
            raise Outcome(EXIT_CONFIG, "error", f"--date must be a past day in YYYY-MM-DD format: {for_date}")
        note = (args.note or "").strip()
        if len(note) > journal.MAX_NOTE_CHARS:
            raise Outcome(EXIT_CONFIG, "error", f"--note is longer than {journal.MAX_NOTE_CHARS} characters")
        try:
            answers = journal.parse_answer_pairs(args.answer)
            journal.check_answers(answers, questions)
        except journal.JournalError as err:
            raise Outcome(EXIT_CONFIG, "invalid_answer", str(err)) from None
        if not answers and not note:
            raise Outcome(EXIT_CONFIG, "error", "pass at least one --answer id=value or a --note")
        entry = {
            "for_date": for_date,
            "recorded_at": now.isoformat(timespec="seconds"),
            "set_digest": digest,
            "answers": answers,
            "update": True,
            "question_digests": {q["id"]: journal.question_digest(q) for q in questions if q["id"] in answers},
        }
        if note:
            entry["note"] = note
        journal.append_answer(log_path, entry)
        latest = journal.matching_answers(journal.read_answers(log_path)[for_date], questions)
        unanswered = journal.check_answers(latest, questions)
        symptoms = answers.get("symptoms")
        return {
            "kind": "journal_record",
            "status": "recorded",
            "for_date": for_date,
            "corrected": for_date in by_date,
            "answers_path": str(log_path),
            "unanswered": unanswered,
            "symptom_reported": symptoms is not None and symptoms != "none",
            "set_digest": digest,
        }

    days = max(7, min(int(args.days), 365))
    return {"kind": "journal_review", "source": source, **journal.review(questions, by_date, now.date() - dt.timedelta(days=1), days=days)}

def wake_receipt(receipt):
    """Validate one Bridge delivery receipt; None stays None."""
    if receipt is None:
        return None
    known = {"pending", "http_accepted", "http_error", "network_error", "blocked", "cooldown", "internal_error"}
    if (not isinstance(receipt, dict) or not isinstance(receipt.get("result"), str)
            or receipt["result"] not in known or type(receipt.get("at")) is not int or receipt["at"] < 0):
        raise Outcome(EXIT_NETWORK, "error", "invalid webhook delivery receipt from Wrist Bridge")
    public = {"at": receipt["at"], "result": receipt["result"]}
    if receipt["result"] in ("http_accepted", "http_error"):
        code = receipt.get("http_status")
        if (type(code) is not int or not 100 <= code <= 599
                or (200 <= code <= 299) != (receipt["result"] == "http_accepted")):
            raise Outcome(EXIT_NETWORK, "error", "invalid webhook HTTP receipt from Wrist Bridge")
        public["http_status"] = code
    return public

def wake_status_fields(status):
    """Return only the Bridge's registration and most recent HTTP delivery evidence."""
    configured = status.get("webhook_configured")
    if configured is not None and type(configured) is not bool:
        raise Outcome(EXIT_NETWORK, "error", "invalid webhook registration status from Wrist Bridge")
    result = {"webhook_configured": configured, "webhook_delivery_supported": "webhook_delivery" in status,
              "webhook_delivery": wake_receipt(status.get("webhook_delivery"))}
    if "morning_wake_delivery" in status:
        result["morning_wake_delivery"] = wake_receipt(status["morning_wake_delivery"])
    if "webhook_deferred_at" in status:
        deferred = status["webhook_deferred_at"]
        if deferred is not None and (type(deferred) is not int or deferred < 0):
            raise Outcome(EXIT_NETWORK, "error", "invalid deferred wake from Wrist Bridge")
        result["webhook_deferred_at"] = deferred
    if "webhook_event" in status:
        event = status["webhook_event"]
        if event is not None:
            if (not isinstance(event, dict) or type(event.get("at")) is not int or event["at"] < 0
                    or event.get("result") not in {"pending", "cooldown", "internal_error"}):
                raise Outcome(EXIT_NETWORK, "error", "invalid webhook event from Wrist Bridge")
            event = {"at": event["at"], "result": event["result"]}
        result["webhook_event"] = event
    return result

def watch_receipts(status):
    """Read receipt metadata for this pairing without exposing card copy or activity keys."""
    cards = status.get("cards")
    versions = None
    if cards is not None:
        if not isinstance(cards, dict):
            raise Outcome(EXIT_NETWORK, "error", "invalid card receipts from Wrist Bridge")
        versions = {}
        for slot in ("morning", "day", "bedtime"):
            card = cards.get(slot)
            if card is None:
                continue
            if (not isinstance(card, dict) or type(card.get("ver")) is not int
                    or card["ver"] < 1 or type(card.get("views")) is not int or card["views"] < 0):
                raise Outcome(EXIT_NETWORK, "error", "invalid card receipt from Wrist Bridge")
            versions[slot] = {key: card.get(key) for key in ("for_date", "ver", "views")}
    receipts = status.get("activity_receipts")
    counts = None
    if receipts is not None:
        if not isinstance(receipts, list):
            raise Outcome(EXIT_NETWORK, "error", "invalid workout receipt list from Wrist Bridge")
        counts = {}
        for receipt in receipts:
            if not isinstance(receipt, dict) or not isinstance(receipt.get("for_date"), str):
                raise Outcome(EXIT_NETWORK, "error", "invalid workout receipt from Wrist Bridge")
            day = receipt["for_date"]
            counts[day] = counts.get(day, 0) + 1
    return {"card_receipts": versions, "activity_receipts_by_date": counts}

def configure_wake(args, bridge_factory):
    """Register a wake endpoint from host secrets, or explicitly remove it."""
    register = args.operation == "register"
    url, auth = "", None
    if register:
        url = os.environ.get("PACEPAL_WAKE_URL", "").strip()
        raw = os.environ.get("PACEPAL_WAKE_AUTHORIZATION", "")
        if not url or not raw.strip():
            raise Outcome(EXIT_CONFIG, "error", "set both PACEPAL_WAKE_URL and PACEPAL_WAKE_AUTHORIZATION in host Secrets")
        if "\r" in raw or "\n" in raw:
            raise Outcome(EXIT_CONFIG, "error", "wake authorization must be a single header value")
        auth = re.sub(r"^Authorization:[ \t]*", "", raw.strip(), count=1, flags=re.I)
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9._+-]* [!-~][ -~]*", auth):
            raise Outcome(EXIT_CONFIG, "error", "wake authorization requires a complete scheme and credential")
        auth = "Authorization: " + auth  # The Bridge accepts named headers and splits at the first colon.
        if len(auth) > 1024:
            raise Outcome(EXIT_CONFIG, "error", "the full wake authorization header exceeds 1024 characters")
    try:
        result = make_bridge(args, bridge_factory).set_wake(url, auth)
    except (ValueError, OSError):
        raise Outcome(EXIT_CONFIG, "error", "check the private Wrist Bridge connection settings") from None
    if not isinstance(result, dict) or result.get("configured") is not register:
        raise Outcome(EXIT_NETWORK, "error", "Wrist Bridge did not confirm the requested wake configuration")
    output = {"kind": "wake", "webhook_configured": register}
    signing_path = os.environ.get("PACEPAL_WAKE_SIGNING_SECRET_FILE", "").strip()
    if register and signing_path:
        signing_secret = result.get("signing_secret")
        if not isinstance(signing_secret, str) or not signing_secret.strip():
            raise Outcome(EXIT_NETWORK, "partial", "wake registered but no signing secret was returned")
        try:
            write_private_text(signing_path, signing_secret)
        except (OSError, ValueError):
            raise Outcome(EXIT_CONFIG, "partial", "wake registered but its signing secret could not be saved") from None
        output["signing_secret_saved"] = True
    return output

def _infer_wake_from_garmin(args, tz, now, garmin_factory=None):
    """Best-effort 14-day median wake time from Garmin sleep history; falls back to None on any error."""
    try:
        garmin = make_garmin(args, garmin_factory)
        history = sleep_history(garmin, now.date())
        anchor = usual_wake_at(history["nights"], tz, now.date())
        if anchor is not None:
            return hhmm(dt.datetime.fromtimestamp(anchor, tz))
    except (Outcome, OSError, ValueError, KeyError):
        return None
    return None

def onboarding_garmin(args, garmin_factory=None, opener=None):
    """verified, missing, rejected or unreachable, from the key this run can read right now."""
    if garmin_factory is not None or os.environ.get("GARMIN_BRIEF_FIXTURE", "").strip():
        return "verified"
    try:
        token = bearer_token(api_key(args.key_file), opener=opener or urllib.request.urlopen)
    except Outcome as err:
        return {EXIT_CONFIG: "missing", EXIT_REFUSED: "rejected"}.get(err.code, "unreachable")
    except (OSError, ValueError):
        return "unreachable"
    return "verified" if token else "rejected"

def onboarding_bridge(args, bridge_factory=None):
    """(status, problem): the paired Bridge status, or None with token_missing / unreachable."""
    try:
        return paired_watch_status(make_bridge(args, bridge_factory)), None
    except Outcome as err:
        if err.code in (EXIT_CONFIG, EXIT_REFUSED):
            return None, "token_missing"
        return None, "unreachable"
    except (OSError, ValueError):
        return None, "unreachable"

def onboarding_pairing(args, opener=None):
    """Stage of a pairing code waiting for the watch, or None when no code is pending. Read-only."""
    token = _read_private(pending_token_file(args))
    from_env = False
    if not token and not _read_private(bridge_token_file(args)):
        token = os.environ.get("WRIST_BRIDGE_TOKEN", "").strip()  # a host that keeps its token in Secrets
        from_env = True
    if not token:
        return None
    try:
        progress = _bridge_json(bridge_url_only(args) + "/v1/agent/pairing", "GET", token=token,
                                opener=opener or urllib.request.urlopen, user_agent=bridge_user_agent(args),
                                what="checking the pairing")
    except Outcome as err:
        if from_env and err.code == EXIT_CONFIG:
            return None  # An older pairing: Bridge status tells the rest.
        return {"stage": "unknown_code" if err.code == EXIT_CONFIG else "unreachable"}
    stage = progress.get("stage")
    if stage not in ("code_issued", "expired", "watch_claimed", "watch_synced"):
        return {"stage": "unreachable"}
    if from_env and stage in ("watch_claimed", "watch_synced"):
        return None  # The Secrets token already works: Bridge status tells the rest.
    if stage == "watch_synced":
        stage = "watch_claimed"  # Synced, but `pair --wait` has not moved the token over yet.
    out = {"stage": stage}
    if stage == "code_issued":
        out["expires_in_min"] = max(0, -(-int(progress.get("expires_in") or 0) // 60))
    return out

def run_onboarding(args, garmin_factory=None, bridge_factory=None, opener=None):
    """Recompute setup progress from evidence; the assistant presents it in its own words."""
    for report in args.user_reports:
        mark_onboarding(**{report + "_reported_at": int(time.time())})
    try:
        selection = services.load_preference(state_dir() / "services.json")
    except (OSError, ValueError):
        selection = None
    tz_name = (args.tz or os.environ.get("GARMIN_BRIEF_TZ") or (selection or {}).get("timezone") or "").strip()
    tz = timezone_or_utc(tz_name) if tz_name else dt.timezone.utc
    now = parse_now(args.now, tz)
    marks = onboarding.load_marks(state_dir())
    pairing = onboarding_pairing(args, opener)
    channel = args.channel or (selection or {}).get("channel")
    has_token = bool((getattr(args, "bridge_token", None) or os.environ.get("WRIST_BRIDGE_TOKEN") or "").strip()
                     or bridge_token_file(args).exists() or pairing or marks.get("paired_at"))
    channel = channel or ("watch" if has_token else "chat")

    bridge = (None, None)
    if channel == "watch":
        bridge = onboarding_bridge(args, bridge_factory)
    jobs = None
    if args.jobs:
        try:
            jobs = services.read_host_jobs(args.jobs)
        except (OSError, ValueError) as err:
            raise Outcome(EXIT_CONFIG, "error", str(err)) from None
    ver = _read_private(setup_card_file(args))

    def fmt_time(ts):
        return dt.datetime.fromtimestamp(ts, tz).isoformat(timespec="minutes")

    result = onboarding.build(
        channel=channel, once=args.once, garmin=onboarding_garmin(args, garmin_factory, opener), marks=marks,
        pairing=pairing, bridge=bridge, setup_card_ver=int(ver) if ver.isdigit() else None,
        selection=selection, jobs=jobs,
        gaps=services.service_gaps(selection, jobs) if jobs is not None else None,
        now_ts=int(now.timestamp()), fmt_time=fmt_time, token_kept=has_token,
    )
    # Remember what the watch showed, so a card that later expires from Bridge still counts.
    if channel == "watch" and bridge[0] is not None and pairing is None:
        done = {s["key"] for s in result["stages"] if s["state"] == "done"}
        mark_onboarding(test_card_seen_at=int(now.timestamp()) if "pair" in done else None,
                        first_card_seen_at=int(now.timestamp()) if "first_advice" in done else None)
    if bridge[1] and pairing is None:
        result["bridge_problem"] = bridge[1]
    return result

def run_setup(args, garmin_factory=None):
    """Persist unified setup config and emit the minimal declarative trigger list for this host tier."""
    path = state_dir() / "services.json"
    try:
        saved = services.load_preference(path)
    except ValueError:
        saved = None
    tz = _resolve_setup_tz(args, saved)
    now = parse_now(args.now, tz)
    if args.wake:
        parse_hhmm(args.wake, "--wake")
        wake, wake_source = args.wake.strip(), "explicit"
    else:
        inferred = _infer_wake_from_garmin(args, tz, now, garmin_factory=garmin_factory)
        if inferred is not None:
            wake, wake_source = inferred, "garmin_median_14d"
        else:
            wake, wake_source = services.DEFAULT_WAKE, "default"
    # Re-running setup keeps saved bedtime and evening choices that this run does not name.
    saved_sched = (saved or {}).get("schedule") or {}
    buffer_min = args.buffer if args.buffer is not None else saved_sched.get("buffer_min", services.DEFAULT_BUFFER_MIN)
    lead_min = args.lead if args.lead is not None else saved_sched.get("lead_min", services.DEFAULT_LEAD_MIN)
    evening_at = (args.evening_at or saved_sched.get("evening_at") or services.DEFAULT_EVENING_AT).strip()
    parse_hhmm(evening_at, "--evening-at")
    enabled = list(dict.fromkeys(
        args.services if args.services else (
            services.WATCH_DEFAULT_SERVICES if args.channel == "watch" else services.CHAT_DEFAULT_SERVICES
        )
    ))
    plan_path = args.plan or (saved or {}).get("plan_path") or os.environ.get("GARMIN_COACH_PLAN") or None
    config = {
        "channel": args.channel,
        "timezone": str(tz),
        "services": enabled,
        "trigger_tier": args.trigger,
        "schedule": {
            "wake": wake,
            "wake_source": wake_source,
            "buffer_min": buffer_min,
            "lead_min": lead_min,
            "evening_at": evening_at,
        },
        **({"plan_path": plan_path} if plan_path else {}),
    }
    local_fs_ok = True
    try:
        write_private(path, config)
    except OSError:
        local_fs_ok = False
    triggers = services.build_trigger_plan(args.channel, enabled, args.trigger, wake=wake, evening_at=evening_at,
                                           timezone=str(tz), buffer_min=buffer_min, lead_min=lead_min,
                                           plan=plan_path)
    return {
        "kind": "setup_plan",
        "status": "ok",
        "capabilities": {
            "trigger_tier": args.trigger,
            "local_fs_ok": local_fs_ok,
        },
        "config": config,
        "required_triggers": triggers,
    }

def run_teardown(args, bridge_factory=None):
    """Disable selected or all services while preserving shared webhooks when still needed."""
    if not args.all and not args.service:
        raise Outcome(EXIT_CONFIG, "error", "pass --all or at least one --service NAME to teardown")
    path = state_dir() / "services.json"
    try:
        saved = services.load_preference(path)
    except ValueError:
        saved = None
    if saved is None and not args.all:
        # Without the saved selection the remaining services are unknown; guessing would remove
        # jobs and the Wrist Bridge webhook that the user keeps.
        raise Outcome(EXIT_CONFIG, "error",
                      "no saved setup on this machine: to keep some services, run setup again with them "
                      "and make the host jobs match its required_triggers; teardown --all stops everything")
    plan = services.teardown_selection(saved, remove_services=args.service, remove_all=args.all)
    triggers = []
    if saved is not None:
        if plan["remaining_services"]:
            updated = dict(saved, services=plan["remaining_services"])
            write_private(path, updated)
            # Kept jobs need the shorter --services list; a host without services.json
            # learns about the stopped service only from its job commands.
            sched = updated.get("schedule") or {}
            triggers = services.build_trigger_plan(
                updated["channel"], updated["services"], updated["trigger_tier"],
                wake=sched.get("wake", services.DEFAULT_WAKE),
                evening_at=sched.get("evening_at", services.DEFAULT_EVENING_AT),
                timezone=updated.get("timezone"), buffer_min=sched.get("buffer_min"),
                lead_min=sched.get("lead_min"), plan=updated.get("plan_path"))
        else:
            if path.exists():
                path.unlink()
            triggers = []
    webhook_action = "keep" if plan["webhook_still_needed"] else "not_configured"
    if not plan["webhook_still_needed"] and not args.keep_bridge_wake:
        try:
            res = make_bridge(args, bridge_factory).set_wake("", None)
            if isinstance(res, dict) and res.get("configured") is False:
                webhook_action = "removed"
            else:
                webhook_action = "remove_failed"
        except Outcome:
            webhook_action = "remove_skipped"
    elif not plan["webhook_still_needed"] and args.keep_bridge_wake:
        webhook_action = "remove_needed"
    result = {
        "kind": "teardown",
        "status": "ok",
        "removed_services": plan["removed_services"],
        "remaining_services": plan["remaining_services"],
        "webhook_still_needed": plan["webhook_still_needed"],
        "webhook_action": webhook_action,
        "host_slots_to_remove": plan["slots_to_remove"],
        "required_triggers": triggers,
    }
    if args.all and not getattr(args, "keep_pairing", False):
        result.update(remove_pairing(args, bridge_factory))
    return result
