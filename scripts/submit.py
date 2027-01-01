"""`brief.py submit --task ID`: apply the agent's answer to a task, then run what follows it.

The answer is one JSON object on stdin (schemas/submit_input.schema.json). Every length limit
comes from the Bridge contract (limits.py); face and reader page limits from coach.py. The card is
built from the evidence stored with the task, so Garmin is not read again for it. Follow-ups run
here: the bedtime card after the morning card, and the next workout after a workout card. A
workout answer may also rewrite today's advice and tonight's bedtime card. A chat task is recorded as delivered only
on submit: in a job run after the agent sent the message; in a conversation, whose final reply is the message and
goes out after the last submit, the message comes with the submit and returns in the result's reply.
"""
from __future__ import annotations

import dataclasses
import datetime as dt
import json
import os
import time

import apple_health
import coach
import errors
import evidence as ev
import jsonschema_lite
import orchestrator as orch
import private_context
import state
from cards import (MORNING_STATES, NO_OVERNIGHT_DATA, NO_OVERNIGHT_OPENING, SUGGEST_MINUTES, activity_codes,
                   build_morning_card, check_sync_size, default_morning_headline,
                   fit_plan_to_watch, morning_recovery_data, name_activities, resolve_morning_card_style,
                   suggestion_sub)
from bridge_client import make_bridge, slot_card
from errors import done
from limits import MAX_DETAIL, MAX_HEADLINE, MAX_PLAN, MAX_SUB
from protocol import CHAT_KINDS, TASK_KINDS, Step, action, in_conversation, run_result


def invalid(field, message):
    return errors.BriefError(errors.CONFIG, message, field=field, details={"field": field})


def parse_input(raw, kind, conversation=False, intro=None):
    """The submitted JSON object, checked against the schema and the task kind's decisions.

    conversation: a chat task a conversation handed out (protocol.in_conversation)."""
    try:
        data = json.loads(raw) if raw.strip() else None
    except ValueError as err:
        raise errors.BriefError(errors.CONFIG, f"submit input is not JSON: {err}") from None
    try:
        jsonschema_lite.validate(data, "submit_input")
    except ValueError as err:
        raise errors.BriefError(errors.CONFIG, f"submit input does not match schemas/submit_input.schema.json: {err}") from None
    _, decisions, default = TASK_KINDS[kind]
    decision = data.get("decision", default)
    if decision not in decisions:
        raise invalid("decision", f"a {kind} task accepts decision {', '.join(decisions)}")
    allowed = set()
    if kind == "activity_card":
        allowed = {"bedtime"} | ({"detail", "plan", "night_action"} if decision == "publish" else set())
    elif kind == "bedtime_card" and decision == "publish":
        allowed = {"detail", "headline", "sub"}
    elif decision == "publish":
        # recovery_score is accepted and ignored: the program computes the score.
        allowed = {"detail", "headline", "recovery_score", "sub", "suggest", "state", "plan"}
    elif conversation and decision == "delivered":
        allowed = {"message"}
    if intro and decision == "publish" and kind in ("morning_card", "activity_card"):
        allowed.add("skip_intro")
    extra = sorted(set(data) - allowed - {"decision"})
    if extra:
        raise invalid(extra[0], f"{', '.join(extra)} not used with decision {decision} on a {kind} task")
    if "message" in allowed and not data.get("message", "").strip():
        raise invalid("message", "in a conversation delivered needs message: the whole chat message, which the "
                                 "result hands back as reply for your final reply")
    return decision, data


CARD_TEXT = ("headline", "sub", "detail", "plan")


def in_card_language(data, task, prefix=""):
    """The answer with every Garmin activity type key in its card text (`running` in `sub`, say) named
    in the card language, before any length check (cards.name_activities); a type key with no name
    is refused. Chat tasks and English cards pass unchanged."""
    lang = (task.get("snapshot") or {}).get("card_lang")
    if lang not in ("zht", "zhs", "fr", "ja"):
        return data
    codes = activity_codes(task.get("evidence"))
    named = dict(data)
    for field, value in data.items():
        try:
            if field in CARD_TEXT and isinstance(value, str):
                named[field] = name_activities(value, lang, codes)
            elif field == "suggest" and isinstance(value, dict) and isinstance(value.get("activity"), str):
                named[field] = dict(value, activity=name_activities(value["activity"], lang, codes))
        except ValueError as err:
            raise invalid(prefix + field, f"{prefix + field} has {err}: name the activity in the card's language "
                                          f"({lang}), such as 輕鬆跑 for running") from None
        if field == "bedtime" and isinstance(value, dict):
            named[field] = in_card_language(value, task, prefix=f"{field}.")
    return named


def watch_text(data, field, limit, *, face=False, reader=False):
    """A stripped text field within the limit, or None when absent."""
    if field not in data:
        return None
    text = data[field].strip()
    if not text or len(text) > limit or not coach.is_printable_watch_text(text):
        raise invalid(field, f"{field} needs 1-{limit} printable BMP characters")
    problem = (coach.face_line_error(field, text, limit) if face else None) or (
        coach.reader_limit_error(field, text) if reader else None)
    if problem:
        raise invalid(field, problem)
    return text


def second_line(data, lang):
    """sub, or the suggestion with the unit in the card language."""
    sub = watch_text(data, "sub", MAX_SUB, face=True)
    suggest = data.get("suggest")
    if sub is not None and suggest is not None:
        raise invalid("suggest", "give either sub or suggest for the face's second line")
    if suggest is None:
        if sub is None:
            raise invalid("sub", "the face needs its second line: sub or suggest")
        return sub
    activity, minutes = suggest["activity"].strip(), suggest["minutes"].strip()
    span = SUGGEST_MINUTES.fullmatch(minutes)
    if not span or not 1 <= int(span[1]) <= int(span[2] or span[1]) <= 600:
        raise invalid("suggest", "suggest.minutes must be N or LOW-HIGH between 1 and 600")
    if not activity or not coach.is_printable_watch_text(activity):
        raise invalid("suggest", "suggest.activity needs printable BMP characters")
    text = suggestion_sub(activity, minutes, lang)
    problem = coach.face_line_error("suggest", text, MAX_SUB)
    if problem:
        raise invalid("suggest", problem)
    return text


def without_overnight_data(detail, lang):
    """detail behind the opening that says last night has no data, still one reader page."""
    opening = NO_OVERNIGHT_OPENING[lang]
    text = opening + detail
    room = coach.reader_limit(text) - len(opening)
    if len(detail) > room or len(text) > MAX_DETAIL:
        raise invalid("detail", f"detail has {len(detail)} characters; after the opening '{opening.strip()}' "
                                f"{room} fit on the watch page, rewrite it shorter")
    return text


POSE_ORDER = {"rest": 0, "easy": 1, "push": 2}


def morning_input(data, lang, sessions, current=None, unworn=False, score=None):
    """The validated morning card fields; current: today's card when this is a refresh; unworn:
    the card has no overnight data, so the program writes the second line and opens the detail;
    score: the program's recovery score for a new morning card (a refresh keeps the card's).

    The day's score sets the highest pose: state may only be easier, with a headline saying why."""
    detail = watch_text(data, "detail", MAX_DETAIL, reader=True)
    if detail is None:
        raise invalid("detail", "publish needs detail")
    if unworn:
        detail, sub = without_overnight_data(detail, lang), NO_OVERNIGHT_DATA[lang]
    else:
        sub = second_line(data, lang)
    headline = watch_text(data, "headline", MAX_HEADLINE, face=True)
    if unworn and headline is None:
        raise invalid("headline", "publish needs headline: without last night's data the face shows "
                                  "your conclusion, not a recovery score")
    plan = watch_text(data, "plan", MAX_PLAN, reader=True)
    if plan is not None and not sessions:
        raise invalid("plan", "plan needs an accepted session for this date")
    pose = data.get("state")
    day_score = score if score is not None else ((current or {}).get("recovery_data") or {}).get("score")
    band = resolve_morning_card_style(None, day_score)[0] if day_score is not None else None
    if POSE_ORDER.get(pose, -1) > POSE_ORDER[band or "easy"]:
        raise invalid("state", f"state {pose} is above the pose of today's recovery score {day_score} ({band}); "
                               f"the score sets the highest pose, so send {band} or an easier one"
                      if band else f"state {pose} needs a recovery score: without one today, send easy or rest")
    keeps_pose = current is not None and pose == current.get("state")
    if pose is not None and band is not None and pose != band and headline is None and not keeps_pose:
        raise invalid("headline", f"state {pose} is easier than the pose of today's recovery score ({band}); "
                                  "write the headline that says why")
    if current is not None and current.get("state") in MORNING_STATES and pose is None:
        state_, tone = current["state"], current.get("tone") or resolve_morning_card_style(current["state"], None)[1]
    else:
        state_, tone = resolve_morning_card_style(pose, score)
    if headline is None:
        if current is not None:
            if state_ != current.get("state"):
                raise invalid("headline", "the pose changes; write the headline that goes with it")
            kept = str(current.get("headline") or "").strip()
            headline = (default_morning_headline(state_, lang, score) if score is not None
                        else kept if kept and kept.upper() not in coach.EMPTY_HEADLINES
                        else default_morning_headline(state_, lang, None))
        elif score is not None:
            headline = default_morning_headline(state_, lang, score)
        else:
            raise invalid("headline", "publish needs headline (today's conclusion): there is no recovery score today")
    return {"detail": detail, "sub": sub, "headline": headline, "state": state_, "tone": tone,
            "recovery_score": score, **({"plan": plan} if plan else {})}


def morning_card(ctx, task, decision, data):
    snap, today = task["snapshot"], task["for_date"]
    update = orch.SLEEP_UPDATE in task["evidence"]
    if decision == "skip" and update:
        state.record_chat(today, orch.SLEEP_UPDATE)
        return Step([action("morning", "unchanged")])
    if decision == "skip":
        ctx.bridge.check_in("morning", today, "quiet", "skipped")
        return Step([action("morning", "skipped")])
    if ctx.today != today:
        return Step.stopped("morning", done("expired", f"the morning card for {today} can no longer be published"))
    lang = snap["card_lang"]
    unworn = bool(task["evidence"].get("no_overnight_data"))
    score = None if unworn else (task["evidence"].get("recovery_score") or {}).get("score")
    fields = morning_input(data, lang, task["evidence"].get("planned_sessions"), unworn=unworn, score=score)
    # The Recovery data page is last night's numbers, so a card without them has no page.
    numbers = None if unworn else morning_recovery_data(task["evidence"], fields["recovery_score"])
    card, plan_fit = build_morning_card(fields, lang, ctx.tz, ctx.now, today, numbers=numbers)
    payload = dict(card, expected_slot_ver=snap["expected_slot_ver"], **({"replace": True} if snap.get("replace") else {}))
    looks = ev.late_sleep_times(ctx.now, ctx.tz) if unworn else []
    sleep = task["evidence"].get("sleep") or {}
    arrived = sleep.get("minutes") is not None or sleep.get("end") is not None
    # Wrist Bridge wakes the host at these. None ends the earlier card's, so it goes only with the sleep.
    if snap.get("rechecks") and (looks or (snap.get("replace") and arrived)):
        payload["recheck_at"] = looks
    outcome, ver = orch.publish(ctx.bridge, "morning", payload)
    if isinstance(outcome, errors.Stop):
        step = Step.stopped("morning", outcome)
        step.retry_at = orch.next_late_look(ctx)
        return step
    # A host with no schedule of its own looks again only when Wrist Bridge wakes it.
    looked_for = looks and (snap.get("rechecks") or ctx.options.trigger in ("timer", "cron"))
    late_sleep = "arrived" if update else "pending" if looked_for else None
    step = Step([action("morning", outcome, ver=ver, state=card["state"], plan_fit=plan_fit, card=card,
                        late_sleep=late_sleep)])
    if looks and ctx.options.trigger == "timer":
        step.retry_at = ctx.local(looks[0])
    return step


def published_score(task, step):
    """The recovery score the morning card put on the watch, with the score's version and calibrating
    flag, for the readings log; None when no card went out or it carried no score."""
    computed = task["evidence"].get("recovery_score") or {}
    for act in step.actions:
        if act.get("step") != "morning" or act.get("result") != "published":
            continue
        score = ((act.get("card") or {}).get("recovery_data") or {}).get("score")
        if score is not None and computed.get("version") is not None:
            return {"recovery_score": score, "score_version": computed["version"],
                    "calibrating": bool(computed.get("calibrating"))}
    return None


def morning_refresh(ctx, task, decision, data):
    """Replace today's morning card: quietly (long-press only) when another card carries it,
    otherwise as a card the face shows."""
    snap, today = task["snapshot"], task["for_date"]
    if decision == "skip":
        return Step([action("morning_refresh", "unchanged")])
    quiet, sessions = snap.get("quiet", True), task["evidence"].get("planned_sessions")
    if ctx.today != today:
        return Step.stopped("morning_refresh", done("expired", f"the morning card for {today} has ended"))
    lang, current = snap["card_lang"], snap["current"]
    fields = morning_input(data, lang, sessions, current=current)
    card, plan_fit = build_morning_card(fields, lang, ctx.tz, ctx.now, today, current=current, quiet=quiet)
    payload = dict(card, expected_slot_ver=snap["expected_slot_ver"], replace=True, **({"quiet": True} if quiet else {}))
    try:
        outcome, ver = orch.publish(ctx.bridge, "morning", payload)
    except errors.BriefError as err:
        # Bridge refuses a quiet card when today has no morning card to replace.
        if err.field == "quiet":
            return Step.stopped("morning_refresh", done("no_morning_card", f"no morning card for {today} to refresh"))
        raise
    if isinstance(outcome, errors.Stop):
        return Step.stopped("morning_refresh", outcome)
    return Step([action("morning_refresh", outcome, ver=ver, state=card["state"], plan_fit=plan_fit,
                        on_face=not quiet, card=card)])


def bedtime_rewrite(night_of, data, current):
    """The rewritten bedtime card, checked: the agent's words, the current card's window and tone."""
    detail = watch_text(data, "detail", MAX_DETAIL, reader=True)
    if detail is None:
        raise invalid("detail", "a bedtime rewrite needs detail")
    headline = watch_text(data, "headline", MAX_HEADLINE, face=True) or current["headline"]
    sub = watch_text(data, "sub", MAX_SUB, face=True) or current["sub"]
    card = {"for_date": night_of, "state": "bedtime", "tone": current.get("tone") or "calm", "headline": headline,
            "sub": sub, "detail": detail, "show_at": current["show_at"], "expires_at": current["expires_at"]}
    check_sync_size("bedtime", card)
    return card


def rewrite_bedtime(ctx, night_of, data, snap):
    """Replace tonight's bedtime card with the agent's words; its in-bed time and window stay.

    The night's record then holds the new version as finished; a rewrite that did not land (the card
    ended, Bridge kept a newer one) leaves it as it was."""
    current = snap["current"]
    card = bedtime_rewrite(night_of, data, current)
    if current["expires_at"] <= ctx.now_ts:
        return Step.stopped("bedtime", done("expired", f"the bedtime card for {night_of} has ended"))
    outcome, ver = orch.publish(ctx.bridge, "bedtime", dict(card, expected_slot_ver=snap["expected_slot_ver"],
                                                            replace=True))
    if isinstance(outcome, errors.Stop):
        return Step.stopped("bedtime", outcome)
    if outcome == "published":
        known = state.bedtime_record(night_of).get("ver") == current.get("ver")
        state.save_bedtime_record(night_of, ver=ver, coached_ver=ver, **({} if known else {"in_bed_ts": None,
                                                                                              "now": False}))
    return Step([action("bedtime", "rewritten" if outcome == "published" else outcome, ver=ver, card=card)])


def bedtime_card(ctx, task, decision, data):
    night_of, snap = task["for_date"], task["snapshot"]
    if decision == "skip":
        # Finished only while the card the agent read is still the one on Wrist Bridge.
        live = slot_card(ctx.bridge.status(), "bedtime", night_of, ctx.now_ts)
        if live is not None and live.get("ver") == snap["current"].get("ver"):
            state.save_bedtime_record(night_of, coached_ver=live["ver"])
        return Step([action("bedtime", "unchanged")])
    return rewrite_bedtime(ctx, night_of, data, snap)


def activity_card(ctx, task, decision, data):
    """The workout review, then tonight's bedtime card when the answer rewrites it."""
    snap = task["snapshot"]
    if "bedtime" in data and snap.get("bedtime_card") is None:
        raise invalid("bedtime", "bedtime needs tonight's bedtime card on Wrist Bridge (bedtime_context)")
    # Check the rewrite before the review is written, so a wrong answer leaves nothing half done.
    if "bedtime" in data:
        night = snap["bedtime_card"]
        bedtime_rewrite(night["for_date"], data["bedtime"], night)
    review = activity_review(ctx, task, decision, data)
    actions = list(review.actions)
    if "bedtime" in data:
        night = snap["bedtime_card"]
        actions += rewrite_bedtime(ctx, night["for_date"], data["bedtime"],
                                   {"current": night, "expected_slot_ver": snap["expected_bedtime_ver"]}).actions
    return Step(actions, stop=review.stop if len(actions) == len(review.actions) else None)


def activity_review(ctx, task, decision, data):
    snap, facts, today = task["snapshot"], task["evidence"], task["for_date"]
    item = facts["activity"]
    if decision == "record_only":
        return Step([orch.record_only(ctx, today, item, snap["activity_key"])])
    detail = watch_text(data, "detail", MAX_DETAIL, reader=True)
    if detail is None:
        raise invalid("detail", "publish needs detail")
    plan_text = watch_text(data, "plan", MAX_PLAN, reader=True)
    night = data.get("night_action", False)
    if ctx.today != today:
        return Step.stopped("activity", done("expired", f"workouts of {today} can no longer get a card"),
                            activity_id=str(item["id"]))
    deadline = orch.card_deadline(item["activity_end_at"], ctx.now, ctx.tz, night)
    if deadline is None:
        raise invalid("night_action", "night_action needs the workout's end time")
    if deadline <= ctx.now_ts:
        raise invalid("night_action", "the 30 minutes after this workout are over; leave out night_action")
    card = None
    if snap.get("plan") is not None:
        card = coach.build_planned_activity_card(facts, snap["plan"], lang=snap["card_lang"], timezone=ctx.tz,
                                                 morning_card=snap.get("morning_card"), coach_plan=plan_text)
    if card is None and plan_text is not None:
        raise invalid("plan", "plan goes on the card only when the coach plan has a next session today")
    card = dict(card or snap["default_card"], detail=detail)
    if card.get("plan"):
        problem = coach.reader_limit_error("plan", card["plan"])
        if problem:
            raise invalid("plan", f"{problem} (the limit counts the label and time)")
    for key in ("show_in_min", "expires_in_min"):
        card.pop(key, None)
    card.update(show_at=ctx.now_ts, expires_at=deadline)
    if item["activity_end_at"] is not None:
        card["activity_end_at"] = item["activity_end_at"]
    if night:
        card["night_action"] = True
    plan_fit = fit_plan_to_watch("day", card)
    check_sync_size("day", card)
    outcome, ver = orch.publish(ctx.bridge, "day", dict(card, activity_key=snap["activity_key"]))
    if isinstance(outcome, errors.Stop):
        return Step.stopped("activity", outcome, activity_id=str(item["id"]))
    if outcome != "published":
        return Step([action("activity", "recorded", activity_id=str(item["id"]), disposition=outcome)])
    return Step([action("activity", "published", activity_id=str(item["id"]), ver=ver, plan_fit=plan_fit,
                        card=card)])


def followed_morning(task, decision):
    """The weekly review and daily questions a morning chat or journal_chat carried are not offered
    again today; the set's changes count as announced once the questions went out."""
    facts = task["evidence"]
    if facts.get("weekly_review"):
        state.record_chat(task["for_date"], "weekly_review")
        if decision == "delivered" and facts["weekly_review"].get("apple_health_prompt"):
            apple_health.record_prompt_shown(dt.date.fromisoformat(task["for_date"]))
    if facts.get("journal_ask"):
        state.record_chat(task["for_date"], "journal")
        if decision == "delivered":
            ev.mark_questions_delivered(facts["journal_ask"])
        if decision == "delivered" and facts["journal_ask"].get("changes"):
            ev.announce_journal_changes(facts["journal_ask"]["changes"])
        if decision == "delivered" and facts["journal_ask"].get("first"):
            state.mark_onboarding(journal_first_card_at=int(time.time()))


def chat(ctx, task, decision):
    kind, facts = task["kind"], task["evidence"]
    if kind == "morning_chat":
        state.record_chat(task["for_date"], "morning")
        followed_morning(task, decision)
    elif kind == "bedtime_chat":
        state.record_chat(task["for_date"], "bedtime")
    elif kind == "journal_chat":
        followed_morning(task, decision)
    else:
        state.record_chat(task["for_date"], "activities", facts["activity"]["id"])
    step = kind.split("_")[0]
    done_step = Step([action(step, decision, **({"activity_id": str(facts["activity"]["id"])}
                                               if kind == "activity_chat" else {}))])
    if (kind == "morning_chat" and facts.get("no_overnight_data") and decision == "delivered"
            and task["for_date"] == ctx.today):
        # Today's summary went out without last night's sleep: keep the times to look for it again.
        state.save_late_sleep(ctx.today, ev.late_sleep_times(ctx.now, ctx.tz))
        done_step.retry_at = orch.next_late_look(ctx)
    elif kind == "morning_chat":
        state.clear_late_sleep(task["for_date"])
    elif kind == "journal_chat":  # a timer host schedules from the run's last result, which this may be
        done_step.retry_at = orch.next_late_look(ctx)
    return done_step


# A conversation's submits are minutes apart; a message older than this belongs to one that ended
# without its last submit, and the user has moved on from it.
REPLY_WINDOW_SECONDS = 30 * 60


def ask_about_notes(ctx, task, decision, primary):
    """The daily chat asks once whether an undated fact in the user's notes still holds: a chat message
    the agent sent (its task marked those facts review), or on the watch path the morning card's chat
    copy, whose question this returns. Either way the facts are marked asked, so it is never repeated;
    a question that never reaches the user only means the fact expires unasked. Best effort: the card
    or message is already out, so nothing here may fail the submit."""
    if task["kind"] in CHAT_KINDS and decision == "delivered":
        facts = (task["evidence"].get("private_context") or {}).get("facts") or []
        private_context.mark_asked([f for f in facts if f.get("review")], ctx.now)
    elif task["kind"] == "morning_card" and primary.mirror and primary.stop is None:
        due = private_context.claim_review(ctx.now)
        if due:
            return orch.review_questions(due, task["snapshot"].get("card_lang"))
    return None


def owed_replies(for_date):
    """The messages of this date's conversation chat tasks that no result has handed back yet, submitted
    within REPLY_WINDOW_SECONDS, oldest first, as one reply; they count as handed back from here on. None
    when there are none."""
    since = time.time() - REPLY_WINDOW_SECONDS
    owed = sorted((r for r in state.stored_tasks() if r.get("for_date") == for_date and r.get("replied") is False
                   and r.get("submitted_at", 0) >= since),
                  key=lambda r: r["submitted_at"])
    for record in owed:
        state.save_task(dict(record, replied=True))
    return "\n\n".join(r["message"] for r in owed) or None


def run(task_id, raw, *, now=None, garmin_factory=None, bridge_factory=None):
    """Apply one submitted answer; returns the run_result, or a Stop when there is nothing to do."""
    task = state.load_task(task_id)
    if task is None:
        raise errors.BriefError(errors.CONFIG, f"no task {task_id} on this machine; tasks live in the state "
                                "directory of the run that handed them out, for two days. Run the command again "
                                "for a new task", details={"task_id": task_id})
    if task["status"] != "open":
        return done("already_submitted", f"task {task_id} was already submitted", task_id=task_id,
                    previous=task.get("result"))
    kind = task["kind"]
    conversation = in_conversation(kind, task.get("options"))
    offered = task["evidence"].get("chat_intro")
    decision, data = parse_input(raw, kind, conversation, offered)
    skip_intro = data.pop("skip_intro", False)
    data = in_card_language(data, task)
    if kind == orch.REPLACED:
        # Unpairing the replaced token tells Wrist Bridge the user was told, so later runs stay quiet;
        # the ledger keeps today quiet if Wrist Bridge cannot be reached.
        state.record_chat(task["for_date"], orch.REPLACED)
        options = orch.Options.from_dict(task["options"])
        orch.acknowledge_replaced(make_bridge(options.bridge_url, options.token_file, bridge_factory))
        primary = Step([action("setup", decision)])
        state.save_task(dict(task, status="submitted", result=primary.actions))
        return run_result("submit", [primary], task_id=task_id)
    if kind == orch.BLOCKED:
        # Runs on this machine stay quiet about the same reason until one completes past it.
        state.record_blocked_notice(task["evidence"]["reason"])
        primary = Step([action("setup", decision)])
        state.save_task(dict(task, status="submitted", result=primary.actions))
        return run_result("submit", [primary], task_id=task_id)
    if kind == orch.VERIFIED:
        # The user heard how the first scheduled run went: Bridge records it, so runs on any machine
        # stay quiet, unless the run read a token that a fresh machine would not find.
        state.record_chat(task["for_date"], orch.VERIFIED)
        kept = task["evidence"]["token"]["kept"]
        if kept:
            options = orch.Options.from_dict(task["options"])
            make_bridge(options.bridge_url, options.token_file, bridge_factory).set_setup(True)
            state.mark_onboarding(setup_verified_at=int(time.time()))
        primary = Step([action("setup", decision, verified=kept)])
        state.save_task(dict(task, status="submitted", result=primary.actions))
        return run_result("submit", [primary], task_id=task_id, retry_at=task["evidence"].get("retry_at"))
    if kind == orch.OUTDATED:
        # The update notice: the old jobs do not hand it out again for this job version.
        state.record_update_notice(task["evidence"]["current_jobs_version"])
        primary = Step([action("setup", decision)])
        state.save_task(dict(task, status="submitted", result=primary.actions))
        return run_result("submit", [primary], task_id=task_id)
    options = orch.Options.from_dict(task["options"])
    if options.host:
        os.environ["PACEPAL_AGENT_HOST"] = options.host  # as `run --host` did for the run
    ctx = orch.Context(options, now, garmin_factory=garmin_factory, bridge_factory=bridge_factory)
    if kind == "morning_card":
        primary = morning_card(ctx, task, decision, data)
    elif kind == "morning_refresh":
        primary = morning_refresh(ctx, task, decision, data)
    elif kind == "activity_card":
        primary = activity_card(ctx, task, decision, data)
    elif kind == "bedtime_card":
        primary = bedtime_card(ctx, task, decision, data)
    else:
        primary = chat(ctx, task, decision)
    primary.mirror = orch.chat_mirror(ctx, primary.actions, task["snapshot"].get("card_lang"))
    question = ask_about_notes(ctx, task, decision, primary)
    record = dict(task, status="submitted", result=primary.actions)
    if "message" in data:
        record.update(message=data["message"].strip(), replied=False, submitted_at=time.time())
    state.save_task(record)
    if kind in ("morning_card", "morning_chat"):
        ev.record_morning_readings(task["for_date"], task["evidence"], score=published_score(task, primary))
    intro = None
    if (kind in ("morning_card", "morning_chat", "activity_card", "activity_chat")
            and not task["snapshot"].get("first_card") and task["for_date"] == ctx.today):
        workout = kind.startswith("activity")
        completed = (kind.endswith("_chat") and (decision == "delivered" or workout)) or any(
            a["step"] == ("activity" if workout else "morning") and
            a["result"] in (("published", "recorded") if workout else ("published",)) for a in primary.actions)
        if completed:
            stage = orch.discovery(ctx, task["evidence"], workout=workout, commit=True)
            if primary.mirror and stage == offered and not skip_intro and decision == "publish":
                intro = stage
    followups = []
    if kind == "morning_card":
        followups = orch.after_morning_card(ctx, task, stopped=primary.stop is not None, intro=intro)
    elif kind in ("activity_card", "activity_chat"):
        followups = orch.after_activity_card(ctx, task)
    steps = [primary, *followups]
    if question:
        steps.append(Step([], mirror=question))  # last, after every card copy, for the user to answer
    if intro and not any(t["kind"] == "journal_chat" for s in followups for t in s.tasks):
        lang = task["snapshot"].get("card_lang")
        steps.append(Step([], mirror=orch.intro_line(intro, lang)))
    # The reply waits for the last task, so the final reply carries every message of the conversation.
    reply = owed_replies(task["for_date"]) if conversation and not any(s.tasks for s in steps) else None
    result = run_result("submit", steps, task_id=task_id, **({"reply": reply} if reply else {}))
    if primary.stop is not None and not result["tasks"]:
        result.pop("delivery_order", None)
        result.pop("chat_mirror", None)  # a stopped run stays quiet, whatever else it published
        return dataclasses.replace(primary.stop, details={**primary.stop.details, "run_result": result})
    return result
