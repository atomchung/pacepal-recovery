"""Setup, teardown, onboarding, check, watch status, wake, coach and journal commands."""
from __future__ import annotations

import contextlib
import datetime as dt
import fcntl
import hashlib
import json
import os
import pathlib
import re
import stat
import time

import apple_health
import external_records
import coach
import distance_units
import errors
import face_update
import journal
import journal_changes
import private_context
import limits
import onboarding
import orchestrator as orch
import readings
import services
import state
import weekly_review
from bridge_client import BridgeClient, agent_host, bridge_url, make_bridge, pairing_progress
from errors import done
from evidence import (hhmm, journal_answers_path, journal_saved_path, journal_set_lock, load_journal_set, parse_hhmm, parse_now,
                      sleep_history, timezone, timezone_or_utc, usual_wake_at)
from garmin_client import Garmin, credentials, fetch_activities_range, fixture_path, make_garmin
from pairing import (FIRST_CARDS_SAY, awaiting_first_card, first_cards, first_cards_due, nxt, remove_pairing, send_setup_card,
                     test_card_ref, wake_question)


def config_error(message, **details):
    return errors.BriefError(errors.CONFIG, message, details=details)


def load_plan_strict(path):
    explicit = (path or os.environ.get("GARMIN_COACH_PLAN", "")).strip()
    if not explicit:
        raise config_error("pass --plan <path> or set GARMIN_COACH_PLAN")
    p = pathlib.Path(explicit).expanduser()
    if not p.exists():
        raise config_error(f"plan file not found: {p}")
    try:
        return p, coach.load_plan_file(p)
    except (OSError, ValueError) as err:
        raise config_error(f"invalid plan file {p}: {err}") from None


def run_coach(args, garmin_factory=None):
    """Run local/cloud-agent Coach utilities: validate, history, reconcile."""
    units = face_update.watch_units()
    if args.coach_command == "validate":
        p, plan = load_plan_strict(args.plan)
        result = coach.validate_plan(plan, units=units)
        if not result["valid"]:
            raise config_error("invalid plan: " + "; ".join(result["errors"]), plan_errors=result["errors"])
        return {"kind": "coach_validate", "status": "ok", "plan_path": str(p), **result}

    tz = timezone(args.tz)
    now = parse_now(args.now, tz)
    today = now.date()

    if args.coach_command == "history":
        garmin = make_garmin(args.key_file, garmin_factory)
        days = max(7, min(int(args.days), 84))
        start_day = (today - dt.timedelta(days=days - 1)).isoformat()
        end_day = today.isoformat()
        raw_items, complete = fetch_activities_range(garmin, start_day, end_day)
        summary = coach.summarize_training_history(raw_items, today, days=days)
        external_records.enrich(summary, now)
        return {
            "kind": "coach_history",
            "status": "ready",
            "timezone": str(tz),
            "activities_complete": complete,
            "requests": garmin.requests,
            **summary,
        }

    # reconcile
    p, plan = load_plan_strict(args.plan)
    validation = coach.validate_plan(plan)
    if not validation["valid"]:
        raise config_error("invalid plan: " + "; ".join(validation["errors"]), plan_errors=validation["errors"])
    garmin = make_garmin(args.key_file, garmin_factory)

    days = max(7, min(int(args.days), 84))
    session_dates = [
        d for d in (coach._parse_iso_date(s.get("date")) for s in plan.get("sessions", []))
        if d is not None
    ]
    lookback_start = today - dt.timedelta(days=days - 1)
    start_day = min(min(session_dates), lookback_start) if session_dates else lookback_start
    end_day = today
    raw_items, complete = fetch_activities_range(garmin, start_day.isoformat(), end_day.isoformat())
    reconciled = coach.reconcile_plan(plan, raw_items, today, units=units)
    return {
        "kind": "coach_reconcile",
        "status": "ready",
        "timezone": str(tz),
        "plan_path": str(p),
        "activities_complete": complete,
        "requests": garmin.requests,
        **reconciled,
    }

def run_apple_health(args):
    tz = timezone_or_utc(args.tz)
    now = parse_now(args.now, tz)
    cmd = args.apple_health_command
    if cmd == "status":
        return apple_health.status_summary(args.host_status, now.date(),
                                           is_weekly_review=args.weekly_review, lang=args.lang or "zht")
    if cmd == "set":
        rec = apple_health.record_user_choice(args.status, today=now.date(), now_ts=int(now.timestamp()))
        return {"kind": "apple_health_status", "saved_status": rec["status"],
                "prompted_count": int(rec.get("prompted_count") or 0),
                "last_prompted_date": rec.get("last_prompted_date")}
    if cmd == "prompted":
        rec = apple_health.record_prompt_shown(now.date(), now_ts=int(now.timestamp()))
        return {"kind": "apple_health_status", "saved_status": rec["status"],
                "prompted_count": int(rec.get("prompted_count") or 0),
                "last_prompted_date": rec.get("last_prompted_date")}
    raise config_error(f"unknown apple-health command: {cmd}")


def local_delivery():
    """Describe the saved service without guessing whether a watch is paired."""
    saved = services.saved_setup()
    channel = saved["channel"] if saved else None
    guide = {
        "chat": "Chat only. This succeeded locally. No delivery was requested or attempted. Answer only the training question or note.",
        "watch": ("For current symptoms, run python3 scripts/brief.py morning --refresh now, even before today's "
                  "first card. Submit rest without training or private symptom details. If blocked, warn that the "
                  "watch may still show old advice. A successful submit confirms publication, not watch receipt."),
    }
    return {
        "selected_channel": channel,
        "watch_update_attempted": False,
        "guide": guide.get(channel, "Check the selected service before taking watch actions. This is a local result."),
    }


def run_context(args):
    """The user's private notes: list, add, replace, remove (private_context)."""
    now = parse_now(args.now, timezone_or_utc(args.tz))
    if args.context_command == "list":
        return private_context.listing(now, include_past=args.include_past)
    if args.context_command == "remove":
        if bool(args.fact_ids) == args.remove_all:
            raise config_error("name the facts to remove by id, or pass --all")
        return private_context.remove(now, args.fact_ids, remove_all=args.remove_all)
    fields = {"words": args.words, "said_on": args.said_on, "starts": args.starts, "until": args.until}
    if args.context_command == "add":
        result = private_context.add(now, kind=args.kind, **fields)
    else:
        result = private_context.replace(now, args.fact_id, kind=args.kind, **fields)
    return dict(result, delivery=local_delivery())


def run_journal(args):
    """Daily journal bookkeeping: library, validate, today, record, review, change, scores."""
    if args.journal_command == "library":
        lang = journal.pick_lang(args.lang)
        library = journal.load_library()
        return {
            "kind": "journal_library",
            "lang": lang,
            "max_questions": journal.MAX_QUESTIONS,
            "first_set": [item["id"] for item in journal.first_set(lang)["questions"]],
            "onboarding_choices": list(journal.ONBOARDING_CHOICES),
            "questions": [
                {
                    "id": qid,
                    "category": q["category"],
                    "required": bool(q.get("required")),
                    "only_if_mentioned": bool(q.get("only_if_mentioned")),
                    "period": q.get("period", "previous_day"),
                    "measures": q.get("measures", []),
                    "prompt": journal._localized(q["prompt"], lang),
                    "options": [{"value": o["value"], "label": journal._localized(o["label"], lang)} for o in q["options"]],
                    "usual": q.get("usual", []),
                }
                for qid, q in library.items()
            ],
        }

    path, personal, questions = load_journal_set(args.journal)
    source = "personal" if path else "default"
    digest = journal.set_digest(questions, include_period=True)
    if args.journal_command == "validate":
        return {
            "kind": "journal_validate",
            "status": "ok",
            "source": source,
            "journal_path": str(path) if path else None,
            "max_questions": personal.get("max_questions", journal.MAX_QUESTIONS),
            "question_count": len(questions),
            "set_digest": digest,
        }

    tz = timezone(args.tz)
    now = parse_now(args.now, tz)
    log_path = journal_answers_path(path)
    by_date = journal.read_answers(log_path, questions)

    if args.journal_command == "today":
        for_date = args.date or (now.date() - dt.timedelta(days=1)).isoformat()
        anchor = journal._parse_date(for_date)
        if anchor is None or anchor.isoformat() != for_date or anchor >= now.date():
            raise config_error(f"--date must be a past day in YYYY-MM-DD format: {for_date}")
        # A day a card asked about keeps the set the card showed, even after the set changed.
        day = journal.asked_set(journal.asked_path(log_path), for_date)
        if day is not None:
            questions, digest = day["questions"], day["set_digest"]
        pending = journal.open_questions(questions, by_date, for_date, include_answered=args.force, today=now.date())
        if not pending:
            return done("already_answered", f"answers for {for_date} are already recorded")
        return {
            "kind": "journal_today",
            "status": "ask",
            "source": source,
            "for_date": for_date,
            "asked_on": now.date().isoformat(),
            "lang": journal.pick_lang(personal.get("lang")),
            "set_digest": digest,
            "questions": pending,
        }

    if args.journal_command == "record":
        for_date = args.date or journal.tap_date(args.reply) or (now.date() - dt.timedelta(days=1)).isoformat()
        # A reply about a day a card asked is read against that card's set, even after the set changed.
        day = journal.asked_set(journal.asked_path(log_path), for_date, args.set_digest or None)
        current, shown = questions, None
        if day is not None and args.set_digest in (None, "", day["set_digest"]):
            questions, digest, shown = day["questions"], day["set_digest"], day["shown"]
        elif args.set_digest and args.set_digest != (day or {}).get("set_digest", digest):
            raise config_error("the question set changed; run journal today before recording", field="set_digest")
        # A question swapped out after its day was asked still takes that day's late answer.
        retired = journal.retired_questions(personal, journal.load_library())
        known = list(questions)
        for q in current + retired:
            if q["id"] not in {k["id"] for k in known}:
                known.append(q)
        note = (args.note or "").strip()
        if len(note) > journal.MAX_NOTE_CHARS:
            raise config_error(f"--note is longer than {journal.MAX_NOTE_CHARS} characters")
        try:
            answers = journal.parse_answer_pairs(args.answer)
            if args.reply is not None:
                if args.question:
                    asked = [q for q in known if q["id"] == args.question]
                    if not asked:
                        raise journal.JournalError(f"{args.question} is not in the question set")
                else:
                    asked = journal.reply_questions(questions, by_date, for_date, args.reply, shown)
                reply = journal.parse_reply(args.reply, asked, known=known)
                if reply["for_date"] and args.date and reply["for_date"] != args.date:
                    raise journal.JournalError(f"the taps describe {reply['for_date']}, not {args.date}")
                for_date = reply["for_date"] or for_date
                clash = {k for k in answers if k in reply["answers"] and answers[k] != reply["answers"][k]}
                if clash:
                    raise journal.JournalError(f"--answer and --reply disagree on {', '.join(sorted(clash))}")
                answers = {**reply["answers"], **answers}
            journal.check_answers(answers, known)
        except journal.JournalError as err:
            raise config_error(f"invalid answer: {err}") from None
        parsed = journal._parse_date(for_date)
        if parsed is None or parsed.isoformat() != for_date or parsed >= now.date():
            raise config_error(f"--date must be a past day in YYYY-MM-DD format: {for_date}")
        if not answers and not note:
            raise config_error("pass at least one --answer id=value, a --reply or a --note")
        entry = {
            "for_date": for_date,
            "recorded_at": now.isoformat(timespec="seconds"),
            "set_digest": digest,
            "answers": answers,
            "update": True,
            "question_digests": {q["id"]: journal.question_digest(q) for q in known if q["id"] in answers},
        }
        if note:
            entry["note"] = note
        journal.append_answer(log_path, entry)
        latest = journal.matching_answers(journal.read_answers(log_path, questions)[for_date], questions)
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

    if args.journal_command == "change":
        try:
            with journal_set_lock(args.journal):
                path, personal, questions = load_journal_set(args.journal)  # again, under the lock
                return journal_change(args, path, personal, questions, by_date, log_path, now.date())
        except OSError as err:
            raise errors.BriefError(errors.TRANSIENT, f"the daily questions are being changed: {err}") from None

    if args.journal_command == "scores":
        days = max(1, min(int(args.days), readings.KEEP_DAYS))
        dates = [(now.date() - dt.timedelta(days=days - 1 - i)).isoformat() for i in range(days)]
        try:
            rows = readings.read(readings.path_for(log_path), dt.date.fromisoformat(dates[0]), now.date())
        except (readings.ReadingsError, OSError, ValueError) as err:
            raise config_error(f"cannot read the readings log: {err}") from None
        return {"kind": "journal_scores", "from": dates[0], "to": dates[-1],
                "days": weekly_review.score_and_feel(dates, rows, questions, by_date)}

    days = max(7, min(int(args.days), 365))
    return {"kind": "journal_review", "source": source, **journal.review(questions, by_date, now.date() - dt.timedelta(days=1), days=days)}

def journal_change(args, path, personal, questions, by_date, log_path, today):
    """Apply what the user said in chat about the daily questions, and save the set. Without a
    personal file the default set is saved to the state directory first."""
    library = journal.load_library()
    target = path or journal_saved_path()
    personal = json.loads(json.dumps(personal))
    out = {"kind": "journal_change", "status": "changed", "change_kind": args.kind}
    try:
        if args.kind != "add" and not args.question:
            raise journal.JournalError(f"--kind {args.kind} needs --question")
        if args.kind == "misfit":
            out["rewrite_due"] = journal_changes.report_misfit(personal, args.question, today)
        elif args.kind == "not_applicable":
            journal_changes.drop_request(personal, args.question, today)
            out["swap_on"] = (today + dt.timedelta(days=1)).isoformat()
        elif args.kind == "add":
            if bool(args.question) == bool(args.custom):
                raise journal.JournalError("--kind add needs --question or --custom")
            item = json.loads(args.custom) if args.custom else args.question
            in_set = {q["id"] for q in questions}
            if args.question and args.question not in library and args.question not in in_set:
                raise journal.JournalError(f"{args.question} is not in the library; pass --custom")
            if not (target.exists() or by_date):
                # The onboarding answer: the first set holds it third, before the fill.
                personal = journal.first_set(personal.get("lang"), named=item)
                out["first_set"] = True
            else:
                metrics = readings.read(readings.path_for(log_path))
                links = journal.links(questions, by_date, metrics, today - dt.timedelta(days=1))
                out["change"] = journal_changes.add_question(personal, library, item, today, links)
                if out["change"] is None:
                    out["status"] = "unchanged"
        elif args.kind == "rewrite":
            options = json.loads(args.options or "null")
            usual = [u.strip() for u in (args.usual or "").split(",") if u.strip()]
            out["change"] = journal_changes.rewrite_options(personal, library, args.question, options, usual, today)
        else:
            out["change"] = journal_changes.revert(personal, library, args.question, today)
    except (ValueError, readings.ReadingsError) as err:
        raise config_error(f"invalid change: {err}") from None
    resolved, problems = journal.validate_personal(personal, library)
    if problems:  # nothing is saved and the setup question stays open
        raise config_error(f"invalid change: {'; '.join(problems)}")
    journal.save_personal(target, personal)
    if args.kind == "add":
        state.mark_onboarding(journal_choice_at=int(time.time()))  # the setup question is answered
    out.update(journal_path=str(target), questions=[q["id"] for q in resolved],
               set_digest=journal.set_digest(resolved, include_period=True))
    return out


def wake_receipt(receipt):
    """Validate one Bridge delivery receipt; None stays None."""
    if receipt is None:
        return None
    known = {"pending", "http_accepted", "http_error", "network_error", "blocked", "cooldown", "internal_error",
             "awaiting_fetch", "fetched"}
    if (not isinstance(receipt, dict) or not isinstance(receipt.get("result"), str)
            or receipt["result"] not in known or type(receipt.get("at")) is not int or receipt["at"] < 0):
        raise errors.BriefError(errors.TRANSIENT, "invalid webhook delivery receipt from Wrist Bridge")
    public = {"at": receipt["at"], "result": receipt["result"]}
    if receipt["result"] in ("http_accepted", "http_error"):
        code = receipt.get("http_status")
        if (type(code) is not int or not 100 <= code <= 599
                or (200 <= code <= 299) != (receipt["result"] == "http_accepted")):
            raise errors.BriefError(errors.TRANSIENT, "invalid webhook HTTP receipt from Wrist Bridge")
        public["http_status"] = code
    return public

def wake_status_fields(status):
    """Return only the Bridge's registration and most recent HTTP delivery evidence."""
    configured = status.get("webhook_configured")
    if configured is not None and type(configured) is not bool:
        raise errors.BriefError(errors.TRANSIENT, "invalid webhook registration status from Wrist Bridge")
    delivery = status.get("wake_delivery")
    if delivery not in ("push", "poll", None):
        raise errors.BriefError(errors.TRANSIENT, "invalid wake delivery from Wrist Bridge")
    result = {"webhook_configured": configured, "wake_delivery": delivery,
              "webhook_delivery_supported": "webhook_delivery" in status,
              "webhook_delivery": wake_receipt(status.get("webhook_delivery"))}
    if "morning_wake_delivery" in status:
        result["morning_wake_delivery"] = wake_receipt(status["morning_wake_delivery"])
    if "webhook_deferred_at" in status:
        deferred = status["webhook_deferred_at"]
        if deferred is not None and (type(deferred) is not int or deferred < 0):
            raise errors.BriefError(errors.TRANSIENT, "invalid deferred wake from Wrist Bridge")
        result["webhook_deferred_at"] = deferred
    if "webhook_event" in status:
        event = status["webhook_event"]
        if event is not None:
            if (not isinstance(event, dict) or type(event.get("at")) is not int or event["at"] < 0
                    or event.get("result") not in {"pending", "cooldown", "internal_error"}):
                raise errors.BriefError(errors.TRANSIENT, "invalid webhook event from Wrist Bridge")
            event = {"at": event["at"], "result": event["result"]}
        result["webhook_event"] = event
    return result

def watch_receipts(status):
    """Read receipt metadata for this pairing without exposing card copy or activity keys."""
    cards = status.get("cards")
    versions = None
    if cards is not None:
        if not isinstance(cards, dict):
            raise errors.BriefError(errors.TRANSIENT, "invalid card receipts from Wrist Bridge")
        versions = {}
        for slot in ("morning", "day", "bedtime"):
            card = cards.get(slot)
            if card is None:
                continue
            if (not isinstance(card, dict) or type(card.get("ver")) is not int
                    or card["ver"] < 1 or type(card.get("views")) is not int or card["views"] < 0):
                raise errors.BriefError(errors.TRANSIENT, "invalid card receipt from Wrist Bridge")
            versions[slot] = {key: card.get(key) for key in ("for_date", "ver", "views")}
            versions[slot]["watch_receipt"] = "view_reported" if card["views"] else "unconfirmed"
    receipts = status.get("activity_receipts")
    counts = None
    if receipts is not None:
        if not isinstance(receipts, list):
            raise errors.BriefError(errors.TRANSIENT, "invalid workout receipt list from Wrist Bridge")
        counts = {}
        for receipt in receipts:
            if not isinstance(receipt, dict) or not isinstance(receipt.get("for_date"), str):
                raise errors.BriefError(errors.TRANSIENT, "invalid workout receipt from Wrist Bridge")
            day = receipt["for_date"]
            counts[day] = counts.get(day, 0) + 1
    return {"card_receipts": versions, "activity_receipts_by_date": counts,
            "receipt_note": ("Card versions identify publications on Bridge. A recent connection or sync time "
                             "cannot confirm a matching card sync. With zero views, receipt remains unknown.")}

PUSH_TEST_RESULTS = ("http_accepted", "http_error", "network_error", "blocked", "internal_error")


# What to do about a push registration that does not work, by cause. The user is asked for the URL and
# header only when the job refused them or the host gave none: no other failure is about the key.
WAKE_SCHEDULED_ONLY = "tell the user that cards come only from the scheduled jobs for now."
WAKE_KEY_STEPS = (
    "Check that PACEPAL_WAKE_URL and PACEPAL_WAKE_AUTHORIZATION (`Bearer KEY`) are both from the current webhook job, "
    "not values saved for an older one. A new job's key can take a few minutes to reach the host's environment: wait "
    "two minutes and register again, up to three times. Only if that fails, or the host gives you no variable with "
    "the key, ask the user to open that job by name, copy the URL and the full Authorization header from its Webhook "
    "section, and save them in Secrets under those two names, replacing any older values, never in chat; then run "
    "`wake register` once with the saved values. If that fails too, " + WAKE_SCHEDULED_ONLY)
WAKE_UNREACHED_STEPS = (
    "The job's key is not the cause, so ask the user for nothing. Check that PACEPAL_WAKE_URL is the job's URL, wait "
    "two minutes and register again once. If that fails too, " + WAKE_SCHEDULED_ONLY)


def wake_values_refused(test):
    """Whether the webhook job's answer is about the URL or header it was sent: credentials refused, or
    no such endpoint. New values cure no other failure."""
    return test["result"] == "http_error" and test.get("http_status") in (401, 403, 404, 410)


def configure_wake(args, bridge_factory=None):
    """Register the wake from the environment (or, with --poll, poll delivery), or explicitly remove it.

    Registering makes Bridge send a `ping` test wake: a push registration reports its result, and
    the webhook counts as working only when the receiver answered 2xx; a poll registration leaves
    the ping for the hook to fetch."""
    if args.operation == "poll":
        raise config_error("`wake poll` prints one line for the host hook; it is not run from here")
    register = args.operation == "register"
    poll = bool(getattr(args, "poll", False))
    if poll and not register:
        raise config_error("--poll goes with `wake register`")
    url, auth = "", None
    if register and not poll:
        url = os.environ.get("PACEPAL_WAKE_URL", "").strip()
        raw = os.environ.get("PACEPAL_WAKE_AUTHORIZATION", "")
        if not url or not raw.strip():
            raise config_error("set both PACEPAL_WAKE_URL and PACEPAL_WAKE_AUTHORIZATION for this command. "
                               + WAKE_KEY_STEPS)
        if len(url) > limits.MAX_WEBHOOK_URL:
            raise config_error(f"PACEPAL_WAKE_URL is longer than {limits.MAX_WEBHOOK_URL} characters")
        if "\r" in raw or "\n" in raw:
            raise config_error("wake authorization must be a single header value")
        auth = re.sub(r"^Authorization:[ \t]*", "", raw.strip(), count=1, flags=re.I)
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9._+-]* [!-~][ -~]*", auth):
            raise config_error("wake authorization requires a complete scheme and credential. " + WAKE_KEY_STEPS)
        auth = "Authorization: " + auth  # The Bridge accepts named headers and splits at the first colon.
        if len(auth) > limits.MAX_WEBHOOK_AUTH_HEADER:
            raise config_error("the full wake authorization header exceeds "
                               f"{limits.MAX_WEBHOOK_AUTH_HEADER} characters")
    result = make_bridge(args.bridge_url, args.token_file, bridge_factory).set_wake(url, auth, poll=poll)
    if result.get("configured") is not register or (
            register and result.get("delivery") != ("poll" if poll else "push")):
        raise errors.BriefError(errors.TRANSIENT, "Wrist Bridge did not confirm the requested wake configuration")
    output = {"kind": "wake", "webhook_configured": register}
    if not register:
        return output
    end_wake_poll_pause()
    if poll:
        output.update(delivery="poll", test="queued",
                      next=nxt("Wrist Bridge queued a test wake (reason ping) for the hook to fetch: the next "
                               "`hooks.dry_run` should hand it over as a wake."))
        return output
    test = result.get("test")
    if not isinstance(test, dict) or test.get("result") not in PUSH_TEST_RESULTS:
        raise errors.BriefError(errors.TRANSIENT, "wake registered but Wrist Bridge sent no test result; register again once",
                                details={"webhook_configured": True})
    public = {"result": test["result"]}
    if type(test.get("http_status")) is int:
        public["http_status"] = test["http_status"]
    working = test["result"] == "http_accepted"
    output.update(delivery="push", test=public, webhook_working=working)
    if not working:
        if wake_values_refused(test):
            output["next"] = nxt("The webhook job refused Wrist Bridge's test wake (see test). " + WAKE_KEY_STEPS)
        else:
            output["next"] = nxt("Wrist Bridge's test wake did not reach the webhook job (see test). "
                                 + WAKE_UNREACHED_STEPS)
    signing_path = os.environ.get("PACEPAL_WAKE_SIGNING_SECRET_FILE", "").strip()
    if signing_path:
        signing_secret = result.get("signing_secret")
        if not isinstance(signing_secret, str) or not signing_secret.strip():
            raise errors.BriefError(errors.TRANSIENT, "wake registered but no signing secret was returned",
                                    details={"webhook_configured": True})
        try:
            state.write_private_text(signing_path, signing_secret)
        except (OSError, ValueError):
            raise config_error("wake registered but its signing secret could not be saved",
                               webhook_configured=True) from None
        output["signing_secret_saved"] = True
    return output


WAKE_POLL_STATE = "wake-poll.json"
WAKE_POLL_LOCK = "wake-poll.lock"
# After Bridge refuses a token, polls with that token stay quiet this long: its pairing is gone,
# and each refused call counts toward Bridge's per-address failure limit. A new token (pairing
# again) or a wake registration ends the pause.
WAKE_POLL_REFUSED_PAUSE_SECONDS = 3600
WAKE_POLL_IDS_KEPT = 32
# A wake whose card did not go out is handed over once more after this many hook intervals (15 minutes), from
# this machine's own record, as Bridge may no longer keep it; not once this many hours have passed.
WAKE_POLL_RETRY_SECONDS = 3 * services.HOOK_INTERVAL_SECONDS
WAKE_POLL_RETRY_WITHIN_SECONDS = 6 * 3600
_SILENT_CODES = {errors.RATE_LIMIT: "rate_limited", errors.TRANSIENT: "bridge_unreachable",
                 errors.CONFIG: "config", errors.INTERNAL: "internal"}


def _token_mark(token):
    """A short hash that tells one Bridge token from another; the token itself is never stored."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()[:16]


def _poll_state():
    saved = state.read_json(state.state_dir() / WAKE_POLL_STATE)
    saved = saved if isinstance(saved, dict) else {}
    handed = [i for i in saved.get("handed") or [] if isinstance(i, str)]
    refused = saved.get("refused") if isinstance(saved.get("refused"), dict) else None
    running = saved.get("running") if isinstance(saved.get("running"), dict) else {}
    running = {i: w for i, w in running.items() if isinstance(w, dict) and type(w.get("at")) is int}
    return handed, refused, running


def _save_poll_state(handed, running, refused=None):
    """handed: the wake ids given to the hook. running: those not finished yet, by id, with when they were
    handed over, their reason, Bridge's time, the token they belong to and the card tasks still to submit. refused: the pause a refused token started."""
    state.write_private_json(state.state_dir() / WAKE_POLL_STATE, {
        "handed": handed[-WAKE_POLL_IDS_KEPT:], **({"running": running} if running else {}),
        **({"refused": refused} if refused is not None else {})})


@contextlib.contextmanager
def _poll_lock(wait=0):
    """Hold the poll state for one change; yields False when another run holds it past `wait` seconds."""
    fd = os.open(state.state_dir() / WAKE_POLL_LOCK, os.O_RDWR | os.O_CREAT, 0o600)
    deadline = time.monotonic() + wait
    try:
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    yield False
                    return
                time.sleep(0.05)
        yield True
    finally:
        os.close(fd)  # releases the lock


def _card_tasks(result):
    """The card tasks a result hands out: until they are submitted, the wake has put nothing on the watch."""
    tasks = result.get("tasks") if isinstance(result, dict) else None
    return [t["task_id"] for t in tasks or [] if t["kind"].endswith(("_card", "_refresh"))]


def _change_running(change):
    """Apply change(running) to the open wakes. Never raises: the worst case is one repeated wake, whose run
    finds nothing new."""
    if not (state.state_dir() / WAKE_POLL_STATE).exists():
        return
    try:
        with _poll_lock(wait=5) as held:
            if not held:
                return
            handed, refused, running = _poll_state()
            changed = change(running)
            if changed != running:
                _save_poll_state(handed, changed, refused)
    except OSError:
        pass


def finish_wake(event, result):
    """A `run webhook` for this event answered: its wake is finished, or, with card tasks to submit, once
    those are (finish_wake_task). An event without an id may belong to an older wake, so it ends none."""
    tasks = _card_tasks(result)

    def change(running):
        mine = event.get("id")
        return {i: dict(w, tasks=tasks) if i == mine else w for i, w in running.items() if tasks or i != mine}

    _change_running(change)


def finish_wake_task(task_id, result):
    """A card task was submitted: the wake that led to it is finished unless it has card tasks left. A second
    submit of the same task changes nothing: the first may still be about to hand out the next task."""
    if getattr(result, "status", None) == "already_submitted":
        return

    def change(running):
        out = {}
        for wake_id, wake in running.items():
            tasks = wake.get("tasks") or []
            if task_id in tasks:
                tasks = [t for t in tasks if t != task_id] + _card_tasks(result)
                if not tasks:
                    continue
                wake = dict(wake, tasks=tasks)
            out[wake_id] = wake
        return out

    _change_running(change)


def end_wake_poll_pause():
    """Pairing again or registering the wake gives the hook a token worth asking with: drop the
    pause a refused token started. The handed-over wake ids stay."""
    try:
        handed, refused, running = _poll_state()
        if refused is not None:
            _save_poll_state(handed, running)
    except OSError:
        pass  # no state to change: the pause also ends on its own, or with a new token


def poll_wake(args, bridge_factory=None, now=None):
    """`wake poll`, the host hook's check: one line, `wake <event JSON>` for the oldest wake Bridge
    keeps that no earlier poll handed over, else one whose card did not go out within
    WAKE_POLL_RETRY_SECONDS (once), else `silent <code>`.

    Reads only the Bridge token and this machine's state: no `update`, Garmin read or card
    write. The event JSON holds identifiers only (reason, at, id), never the token. Runs hold an exclusive
    lock while they read Bridge and record what they hand over, so two overlapping runs (a dry run
    and the scheduled hook) never hand over the same wake; the second prints `silent busy`."""
    now = int(time.time()) if now is None else now
    token = (os.environ.get("WRIST_BRIDGE_TOKEN", "").strip()
             or state.read_private_text(state.bridge_token_file(args.token_file)))
    if not token:
        return "silent no_token"
    with _poll_lock() as held:
        return _poll_locked(args, token, bridge_factory, now) if held else "silent busy"


def _poll_locked(args, token, bridge_factory, now):
    handed, refused, running = _poll_state()
    mark = _token_mark(token)
    if (refused is not None and refused.get("token") == mark and type(refused.get("at")) is int
            and 0 <= now - refused["at"] < WAKE_POLL_REFUSED_PAUSE_SECONDS):
        return "silent token_refused"
    try:
        client = bridge_factory() if bridge_factory is not None else BridgeClient(bridge_url(args.bridge_url, args.token_file), token)
        wakes = client.wakes()
    except errors.BriefError as err:
        if err.kind == errors.AUTH:
            _save_poll_state(handed, running, {"at": now, "token": mark})
            return "silent token_refused"
        return "silent " + _SILENT_CODES.get(err.kind, "error")
    fresh = sorted((w for w in wakes if w["id"] not in handed), key=lambda w: (w["at"], w["reason"]))
    # A newer wake of the same reason does the work of an older one; a new pairing starts clean.
    newest = {reason: max(w["at"] for w in wakes if w["reason"] == reason) for reason in {w["reason"] for w in wakes}}
    open_wakes = {i: w for i, w in running.items()
                  if w.get("token") == mark and 0 <= now - w["at"] <= WAKE_POLL_RETRY_WITHIN_SECONDS
                  and type(w.get("wake_at")) is int and w["wake_at"] >= newest.get(w.get("reason"), 0)}
    unfinished = [{"id": i, "reason": w["reason"], "at": w["wake_at"]} for i, w in open_wakes.items()
                  if now - w["at"] >= WAKE_POLL_RETRY_SECONDS]
    if not fresh and not unfinished:
        if refused is not None or open_wakes != running:
            _save_poll_state(handed, open_wakes)
        return "silent no_new_wake"
    wake = (fresh or unfinished)[0]
    if wake["id"] in open_wakes:
        del open_wakes[wake["id"]]  # the one repeat
    elif wake["reason"] != "ping":  # the test wake: setup dry-runs the hook, and no run follows
        open_wakes[wake["id"]] = {"at": now, "reason": wake["reason"], "wake_at": wake["at"], "token": mark}
    # Recorded before it is handed over: a wake that cannot be recorded would be handed over again
    # at every run.
    _save_poll_state([i for i in handed if i != wake["id"]] + [wake["id"]], open_wakes)
    return "wake " + json.dumps({k: wake[k] for k in ("reason", "at", "id")}, separators=(",", ":"))


def watch_status(args, bridge_factory=None):
    """The watch's app version, last sync and wake delivery evidence; no Garmin read."""
    tz = timezone_or_utc(args.tz)
    status = make_bridge(args.bridge_url, args.token_file, bridge_factory).status()
    face_update.remember(status)
    synced = status.get("last_sync_at")
    return {"kind": "watch_status", "paired": True, "watch_linked": onboarding.watch_linked(status),
            "setup_verified": type(status.get("setup_verified_at")) is int,
            **({"setup_next": "For a first-card reply run pair --wait now and follow next, including any wake question."}
               if awaiting_first_card(args.token_file) else {}),
            **wake_status_fields(status), **(watch_receipts(status) if args.receipts else {}),
            "connection": onboarding.watch_connection(status, parse_now(None, tz)),
            "app_version": status.get("app_version"), "last_sync_at": synced,
            "last_sync_local": dt.datetime.fromtimestamp(synced, tz).isoformat() if synced is not None else None}


def check(args, *, garmin_factory=None, bridge_factory=None, opener=None):
    """Prove Garmin accepts the key (one token exchange); with --bridge, send the SETUP OK card."""
    tz = timezone(args.tz)
    now = parse_now(args.now, tz)
    result = {"kind": "check", "status": "ok", "timezone": str(tz)}
    if fixture_path():
        make_garmin(args.key_file)  # reads the fixture, so a broken file fails here
        result.update(key_source="fixture", key_verified=False)
    elif garmin_factory is None:
        key, host_token = credentials(args.key_file)
        garmin = Garmin(key, access_token=host_token, **({"opener": opener} if opener else {}))
        if host_token is not None:
            garmin.heart_rate(now.date().isoformat())  # one read proves Garmin accepts the host's token
        else:
            garmin.token(force=True)
        source = ("host_token" if garmin.used_host_token
                  else "env" if os.environ.get("GARMIN_PERSONAL_API_KEY", "").strip() else "file")
        result.update(key_source=source, key_verified=True,
                      token_hours_left=round(max(0, garmin.token_expires_at - time.time()) / 3600, 1))
        state.mark_onboarding(garmin_verified_at=int(time.time()))
    if args.bridge:
        bridge = make_bridge(args.bridge_url, args.token_file, bridge_factory)
        _, setup = send_setup_card(bridge, now, args.lang)
        result.update(setup)
        state.mark_onboarding(reset=("test_card_ver",), test_card_ver=setup["test_card_ver"])
    return result


def _infer_wake_from_garmin(key_file, tz, now, garmin_factory=None):
    """Best-effort 14-day median wake time from Garmin sleep history; None on any error."""
    try:
        history = sleep_history(make_garmin(key_file, garmin_factory), now.date())
        anchor = usual_wake_at(history["nights"], tz, now.date())
    except (errors.BriefError, OSError, ValueError, KeyError):
        return None
    return hhmm(dt.datetime.fromtimestamp(anchor, tz)) if anchor is not None else None


def onboarding_garmin(key_file, garmin_factory=None, opener=None):
    """verified, fixture, missing, rejected or unreachable, from the key this run can read now."""
    if fixture_path():
        return "fixture"  # synthetic data proves nothing about the user's key
    if garmin_factory is not None:
        return "verified"
    try:
        key, host_token = credentials(key_file)
        Garmin(key, access_token=host_token, **({"opener": opener} if opener else {})).token()
    except errors.BriefError as err:
        return {errors.CONFIG: "missing", errors.AUTH: "rejected"}.get(err.kind, "unreachable")
    return "verified"


def onboarding_bridge(args, bridge_factory=None):
    """(status, problem): the paired Bridge status, or None with token_missing / unreachable."""
    try:
        return make_bridge(args.bridge_url, args.token_file, bridge_factory).status(), None
    except errors.BriefError as err:
        return None, "token_missing" if err.kind in (errors.CONFIG, errors.AUTH) else "unreachable"


def onboarding_pairing(args, opener=None):
    """Stage of a pairing code waiting for the watch, or None when no code is pending. Read-only."""
    token = state.read_private_text(state.pending_token_file(args.token_file))
    from_env = False
    if not token and not state.read_private_text(state.bridge_token_file(args.token_file)):
        token = os.environ.get("WRIST_BRIDGE_TOKEN", "").strip()  # a host that keeps its token in Secrets
        from_env = True
    if not token:
        return None
    try:
        progress = pairing_progress(bridge_url(args.bridge_url, args.token_file), token,
                                    **({"opener": opener} if opener else {}))
    except errors.BriefError:
        return {"stage": "unreachable"}
    stage = progress["stage"]
    if from_env and stage in ("unknown", "watch_claimed", "watch_synced"):
        return None  # The Secrets token already works or predates the code: Bridge status tells the rest.
    if stage == "unknown":
        return {"stage": "unknown_code"}
    if stage == "watch_synced":
        stage = "watch_claimed"  # Synced, but `pair --wait` has not moved the token over yet.
    out = {"stage": stage}
    if stage == "code_issued":
        out["expires_in_min"] = max(0, -(-int(progress.get("expires_in") or 0) // 60))
    return out


def run_onboarding(args, garmin_factory=None, bridge_factory=None, opener=None):
    """Recompute setup progress from evidence; the assistant presents it in its own words."""
    source, origin = args.source, None
    if source is None and getattr(args, "start_message", None):
        origin = onboarding.start_origin(args.start_message)
        source = {"settings": "watch", "site": "site"}.get(origin)
    for report in args.user_reports:
        state.mark_onboarding(**{report + "_reported_at": int(time.time())})
    selection = services.saved_setup()
    tz = timezone_or_utc(args.tz)
    now = parse_now(args.now, tz)
    if args.host:
        state.write_private_text(state.DEFAULT_AGENT_HOST_FILE, args.host)
    marks = onboarding.load_marks(state.state_dir())
    pairing = onboarding_pairing(args, opener)
    channel = args.channel or (selection or {}).get("channel") or ("watch" if source == "watch" or origin == "store" else None)
    has_token = bool(os.environ.get("WRIST_BRIDGE_TOKEN", "").strip()
                     or state.bridge_token_file(args.token_file).exists() or pairing or marks.get("paired_at"))
    host = agent_host(args.host) or (selection or {}).get("host")
    if channel is None and not has_token and not args.once:
        return onboarding.choose_path(host)
    channel = channel or ("watch" if has_token else "chat")
    bridge = onboarding_bridge(args, bridge_factory) if channel == "watch" else (None, None)
    jobs = None
    if args.jobs:
        try:
            jobs = services.read_host_jobs(args.jobs, getattr(args, "stdin", None))
        except (OSError, ValueError) as err:
            raise config_error(f"invalid --jobs listing: {err}") from None
    ver = state.read_private_text(state.setup_card_file(args.token_file))

    def fmt_time(ts):
        return dt.datetime.fromtimestamp(ts, tz).isoformat(timespec="minutes")

    result = onboarding.build(
        channel=channel, once=args.once, garmin=onboarding_garmin(args.key_file, garmin_factory, opener),
        marks=marks, pairing=pairing, bridge=bridge, setup_card_ver=test_card_ref(ver)[1],
        selection=selection, jobs=jobs,
        gaps=services.service_gaps(selection, jobs) if jobs is not None else None,
        now_ts=int(now.timestamp()), fmt_time=fmt_time, host=host,
    )
    if source == "watch" and "install" in result["unconfirmed"]:
        result["install_note"] = (
            "The user started from PacePal settings. Skip installation questions and checks. "
            "The watch confirms installation automatically on its first sync."
        )
    # Remember what the watch showed, so a card that later expires from Bridge still counts.
    if channel == "watch" and bridge[0] is not None and pairing is None:
        seen = any(s["key"] == "pair" and (s["state"] == "done" or any(
            st["key"] == "first_card" and st["state"] == "done" for st in s.get("steps", ()))) for s in result["stages"])
        state.mark_onboarding(test_card_seen_at=int(now.timestamp()) if seen else None)
    if bridge[1] and pairing is None:
        result["bridge_problem"] = bridge[1]
    return result


def save_setup_note(filename, config, triggers):
    """Refresh the setup receipt in the selected workspace note, preserving its other text."""
    start, end = "<!-- pacepal-setup -->", "<!-- /pacepal-setup -->"
    lines = [
        start,
        "### Saved PacePal settings",
        f"- Channel: {config['channel']}",
        f"- Services: {', '.join(config['services'])}",
        f"- Trigger tier: {config['trigger_tier']}",
        f"- Wake time: {config['schedule']['wake']} ({config['timezone']})",
    ]
    first = services.morning_timing(config, triggers)["first_planned_check"]
    if first:
        lines.append(f"- First planned morning check: {first} ({config['timezone']})")
    if triggers:
        lines.extend(["- Next step: check these jobs in the host.",
                      f"- Required jobs: {', '.join(job['id'] for job in triggers)}"])
    else:
        lines.append("- This setup has no required host jobs.")
    receipt = "\n".join([*lines, end]) + "\n"
    try:
        note = pathlib.Path(filename).expanduser()
        # The caller supplies the workspace. Do not follow a note symlink or write into the checkout.
        note = note.parent.resolve(strict=True) / note.name
        checkout = pathlib.Path(__file__).resolve().parent.parent
        if note.name != "setup-note.md" or note.is_relative_to(checkout):
            return False

        def open_note(path, flags):
            return os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK)

        with state.locked(state.state_dir() / "setup-note"):
            try:
                with open(note, encoding="utf-8", newline="", opener=open_note) as handle:
                    info = os.fstat(handle.fileno())
                    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                        return False
                    previous = handle.read()
            except FileNotFoundError:
                previous = ""
            # Do not replace user text between ambiguous or incomplete markers.
            if start in previous or end in previous:
                if previous.count(start) != 1 or previous.count(end) != 1:
                    return False
                before, _, after = previous.partition(start)
                _, closing, rest = after.partition(end)
                if not closing:
                    return False
                updated = before + receipt.rstrip("\n") + rest
            else:
                updated = previous + "\n\n" + receipt if previous else "# PacePal setup\n\n" + receipt
            state.write_private_text(note, updated, normalize=False)  # also restore mode 0600 on a repeat
            return True
    except (OSError, UnicodeError, RuntimeError):
        return False


def run_setup(args, garmin_factory=None, bridge_factory=None):
    """Save the setup and print the host jobs to create; each job command carries every choice.

    On a watch whose pairing finished before any scheduled run (first_cards_due), today's first cards
    also run here, with the setup's choices, and come back as ``first_cards``."""
    saved = services.saved_setup()
    tz = timezone(args.tz)
    now = parse_now(args.now, tz)
    if args.plan and args.no_plan:
        raise errors.BriefError(errors.CONFIG, "--plan and --no-plan exclude each other")
    if args.no_plan and os.environ.get("GARMIN_COACH_PLAN", "").strip():
        raise errors.BriefError(errors.CONFIG, "GARMIN_COACH_PLAN still names a plan, and every run reads it: remove "
                                               "it from the host's environment and Secrets, then run setup --no-plan "
                                               "again")
    # Re-running setup keeps the saved choices that this run does not name.
    saved_sched = (saved or {}).get("schedule") or {}
    reused = False
    if args.wake:
        parse_hhmm(args.wake, "--wake")
        wake, wake_source = args.wake.strip(), "explicit"
    elif saved_sched.get("wake") and saved_sched.get("wake_source") in ("explicit", "garmin_median_14d"):
        # The time the user gave, or Garmin's that they were asked about: changing another choice keeps it.
        wake, wake_source, reused = saved_sched["wake"], saved_sched["wake_source"], True
    else:
        inferred = _infer_wake_from_garmin(args.key_file, tz, now, garmin_factory=garmin_factory)
        wake, wake_source = (inferred, "garmin_median_14d") if inferred else (services.DEFAULT_WAKE, "default")
    buffer_min = args.buffer if args.buffer is not None else saved_sched.get("buffer_min", services.DEFAULT_BUFFER_MIN)
    lead_min = args.lead if args.lead is not None else saved_sched.get("lead_min", services.DEFAULT_LEAD_MIN)
    # A time the user chose stays; one derived from the wake time follows it when the wake time changes.
    kept = saved_sched.get("evening_at") if saved_sched.get("evening_at_source") != "auto" else None
    evening_at = (args.evening_at or kept or services.default_evening_at(wake, buffer_min, lead_min)).strip()
    evening_at_source = "user" if args.evening_at or kept else "auto"
    parse_hhmm(evening_at, "--evening-at")
    enabled = list(dict.fromkeys(args.services or (
        services.WATCH_DEFAULT_SERVICES if args.channel == "watch" else services.CHAT_DEFAULT_SERVICES)))
    plan_path = None if args.no_plan else (args.plan or (saved or {}).get("plan_path")
                                           or os.environ.get("GARMIN_COACH_PLAN") or None)
    host = agent_host(args.host)
    # The card language the user chose over the watch's, kept until `--lang watch` drops it.
    lang = (saved or {}).get("lang") if args.lang is None else None if args.lang == services.FOLLOW_WATCH else args.lang
    # Watch cards also go to chat unless the user turned that off, now or in the saved setup.
    mirror = args.mirror_chat if args.mirror_chat is not None else (saved or {}).get("mirror_chat", True)
    config = {"schema_version": services.SCHEMA_VERSION, "channel": args.channel, "timezone": str(tz),
              "services": enabled, "trigger_tier": args.trigger,
              "schedule": {"wake": wake, "wake_source": wake_source, "buffer_min": buffer_min,
                           "lead_min": lead_min, "evening_at": evening_at,
                           "evening_at_source": evening_at_source},
              **({"plan_path": plan_path} if plan_path else {}), **({"host": host} if host else {}),
              **({"lang": lang} if lang else {}), **({"mirror_chat": mirror} if args.channel == "watch" else {})}
    local_fs_ok = True
    fresh = not services.has_setup_file()
    try:
        services.save_setup(config)
    except OSError:
        local_fs_ok = False
    try:  # the first scheduled run reports whether it finds this file (private_context_kept)
        private_context.ensure_file()
    except OSError:
        pass
    triggers = services.build_trigger_plan(args.channel, enabled, args.trigger, wake=wake, evening_at=evening_at,
                                           timezone=str(tz), buffer_min=buffer_min, lead_min=lead_min,
                                           plan=plan_path, host=host, lang=lang, mirror_chat=mirror)
    # Only new installations enter discovery. Reconfiguring an existing service never enrolls it.
    start = None
    if fresh and local_fs_ok:
        marks = onboarding.load_marks(state.state_dir())
        if not any(key in marks for key in ("setup_saved_on", "auto_run_at", "setup_verified_at")):
            start = int(now.timestamp())
    state.mark_onboarding(setup_saved_on=now.date().isoformat(), discovery_start=start)
    if args.channel == "watch":
        restart_setup_check(args, bridge_factory)
    result = {"kind": "setup_jobs", "status": "ok",
              "capabilities": {"trigger_tier": args.trigger, "local_fs_ok": local_fs_ok},
              "morning_timing": services.morning_timing(config, triggers),
              "config": config, "required_triggers": triggers, "host_guide": onboarding.HOST_GUIDES.get(host)}
    if args.note:
        result["setup_note_saved"] = local_fs_ok and save_setup_note(args.note, config, triggers)
    # Inferred, not asked: the jobs are set, and the user confirms or corrects the time.
    wake_say = wake_question(wake, wake_source, channel=args.channel, token_file=args.token_file, reused=reused)
    if args.channel == "watch" and first_cards_due(args.token_file):
        # A pairing that finished without a timezone sent no first cards; without this the first
        # scheduled run, often the next morning, would be the first card the user sees.
        options = orch.Options(channel="watch", tz=config["timezone"], services=tuple(enabled), wake=wake,
                               buffer=buffer_min, lead=lead_min, plan=plan_path, key_file=args.key_file,
                               bridge_url=args.bridge_url, token_file=args.token_file, host=host, lang=lang)
        result["first_cards"] = first_cards(options, args.now, garmin_factory, bridge_factory, command="setup")
        if result["first_cards"].get("status") == "needs_agent":
            say = FIRST_CARDS_SAY + " Then create the host jobs in required_triggers."
            result["next"] = nxt(f"{say} {wake_say}" if wake_say else say)
    if wake_say and "next" not in result:
        result["next"] = nxt(wake_say)
    return result


def restart_setup_check(args, bridge_factory=None):
    """New jobs get tested again: clear Bridge's record that the user heard the first scheduled run, so
    the next one reports. Best effort: a pairing the watch has not claimed yet has no record (it starts
    unverified), and when Bridge cannot be reached the earlier report stands."""
    state.mark_onboarding(reset=("setup_verified_at",))
    try:
        make_bridge(args.bridge_url, args.token_file, bridge_factory).set_setup(False)
    except errors.BriefError:
        pass


def run_teardown(args, bridge_factory=None):
    """Disable selected or all services while preserving shared webhooks when still needed."""
    if not args.all and not args.service:
        raise config_error("pass --all or at least one --service NAME to teardown")
    saved = services.saved_setup()
    if saved is None and not args.all:
        # Without the saved selection the remaining services are unknown; guessing would remove
        # jobs and the Wrist Bridge webhook that the user keeps.
        raise config_error("no saved setup on this machine: to keep some services, run setup again with them "
                           "and make the host jobs match its required_triggers; teardown --all stops everything")
    plan = services.teardown_selection(saved, remove_services=args.service, remove_all=args.all)
    triggers = []
    if saved is not None:
        if plan["remaining_services"]:
            updated = dict(saved, services=plan["remaining_services"], schema_version=services.SCHEMA_VERSION)
            services.save_setup(updated)
            # Kept jobs need the shorter --services list in their commands.
            triggers = services.plan_for(services.preference(updated))
        else:
            services.remove_setup()
    webhook_action = "keep" if plan["webhook_still_needed"] else "not_configured"
    if not plan["webhook_still_needed"] and not args.keep_bridge_wake:
        try:
            res = make_bridge(args.bridge_url, args.token_file, bridge_factory).set_wake("", None)
            webhook_action = "removed" if res.get("configured") is False else "remove_failed"
            if webhook_action == "removed":
                (state.state_dir() / WAKE_POLL_STATE).unlink(missing_ok=True)
        except errors.BriefError:
            webhook_action = "remove_skipped"
    elif not plan["webhook_still_needed"] and args.keep_bridge_wake:
        webhook_action = "remove_needed"
    result = {"kind": "teardown", "status": "ok", "removed_services": plan["removed_services"],
              "remaining_services": plan["remaining_services"],
              "webhook_still_needed": plan["webhook_still_needed"], "webhook_action": webhook_action,
              "host_slots_to_remove": plan["slots_to_remove"], "required_triggers": triggers}
    if args.all and not args.keep_pairing:
        result.update(remove_pairing(args.bridge_url, args.token_file, bridge_factory))
    return result


def restart_check(args, options, *, garmin_factory=None, bridge_factory=None):
    """What `restart` reports when the user asks to restart PacePal (the watch says the assistant
    stopped): the host jobs against the saved setup, one Garmin read and, on the watch path, Wrist
    Bridge. A failed check is reported, never raised, so every check runs; next_steps names the fix
    for each problem, then the report to the user."""
    selected = services.saved_setup()
    jobs = None
    if args.jobs:
        try:
            jobs = services.read_host_jobs(args.jobs, getattr(args, "stdin", None))
        except (OSError, ValueError) as err:
            raise errors.BriefError(errors.CONFIG, f"invalid --jobs listing: {err}") from None
    checks, steps = [], []
    expected = services.plan_for(selected) if selected is not None else None
    if expected is None or jobs is None:
        checks.append({"check": "jobs", "ok": None,
                       "expected": [t["id"] for t in expected] if expected is not None else None,
                       "reason": "no saved setup on this machine" if expected is None else "no --jobs listing"})
        steps.append("List the host's PacePal jobs and run `restart --jobs FILE`." if jobs is None and expected
                     else "Run `setup` again with the choices in the PacePal jobs' commands, then make the host "
                          "jobs match its `required_triggers` (references/setup.md, Change or stop).")
    else:
        found = services.job_check(expected, jobs)
        gaps = services.service_gaps(selected, jobs)
        ok = not (found["missing"] or found["disabled"] or found["unexpected"] or found["outdated"] or gaps)
        checks.append({"check": "jobs", "ok": ok, **found, "gaps": gaps})
        if found["missing"] or found["disabled"] or gaps:
            steps.append("Create each job in `missing` and enable each in `disabled` with the entry of the same id "
                         "that `setup` prints for the saved choices (references/setup.md, Change or stop).")
        if found["unexpected"]:
            steps.append("Delete each job in `unexpected`: the saved setup has no job with that id, so it is a "
                         "leftover of an earlier setup.")
        if found["outdated"]:
            steps.append("The jobs in `outdated` run commands from an older setup: set them up again "
                         "(references/setup.md, Set up again after an update).")
    unconfirmed = False
    ctx = orch.Context(options, args.now, garmin_factory=garmin_factory, bridge_factory=bridge_factory)
    try:
        ctx.garmin.heart_rate(ctx.today)
        checks.append({"check": "garmin", "ok": True})
    except errors.BriefError as err:
        checks.append({"check": "garmin", "ok": False, "error": err.kind, "message": str(err)})
        steps.append("Ask the user for a new Garmin key (references/setup.md)." if err.kind == errors.AUTH
                     else "Tell the user Garmin could not be reached now; the next run tries again.")
    if (selected or {}).get("channel", options.channel) == "watch":
        try:
            status = orch.watch_status(ctx)
            synced = status.get("last_sync_at")
            linked = onboarding.watch_linked(status)
            # Cards reach the watch only once it syncs after this pairing; None: Bridge cannot tell.
            # A sync long ago proves the watch was linked then, not that it still is: neither ok nor a problem.
            connection = onboarding.watch_connection(status, ctx.now)
            ok = {"recent": True, "never_synced": False}.get(connection["state"])
            unconfirmed = ok is None
            checks.append({"check": "bridge", "ok": ok, "watch_linked": linked, "connection": connection,
                           "app_version": status.get("app_version"),
                           "last_sync_local": ctx.local(synced) if type(synced) is int else None})
            if unconfirmed:
                steps.append(onboarding.UNCONFIRMED_SAY)
            elif ok:
                steps.append("If the user reinstalled PacePal or changed watches after last_sync_local, that sync is "
                             "the old installation's and PacePal is not known to be running: "
                             + onboarding.UNCONFIRMED_SAY)
            if linked is False:
                steps.append("The watch has not synced with Wrist Bridge since it was paired. It reaches the "
                             "internet through the phone: ask the user to open the Garmin Connect app with "
                             "Bluetooth on and keep PacePal as the current face; if it still does not sync, pair "
                             "the watch again with `pair`.")
        except errors.BriefError as err:
            checks.append({"check": "bridge", "ok": False, "error": err.kind, "message": str(err)})
            # A lost token is fixed by pairing again; a CONFIG error otherwise is an old checkout.
            steps.append("Pair the watch again with `pair` if the user agrees."
                         if err.kind == errors.AUTH or err.report == "token_missing"
                         else "Run `update`, then `restart` again." if err.kind == errors.CONFIG
                         else "Tell the user Wrist Bridge could not be reached now; the next run tries again.")
    steps.append("Explain the impact, verified fixes and any remaining action in plain language. "
                 "Give a next check time only from a verified schedule" + ("." if unconfirmed else "; with nothing wrong, and no reinstall "
                                                     "or change of watch since its last sync, say PacePal is running."))
    return {"kind": "restart_check", "selection": selected, "host_jobs": jobs, "checks": checks,
            "problems": [c["check"] for c in checks if c["ok"] is False], "next_steps": steps}
