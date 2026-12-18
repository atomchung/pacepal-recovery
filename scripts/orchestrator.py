"""What runs when: the steps for each slot, the host-job entry point and the first cards after pairing.

A step reads Bridge and Garmin, publishes what needs no agent words (bedtime card, record-only
workouts, check-ins) and hands out a task for the rest. Steps return protocol.Step values; a step
that ends without doing anything carries a Stop (not ready yet, or nothing to do).
"""
from __future__ import annotations

import dataclasses
import datetime as dt
import hashlib
import hmac
import os

import apple_health
import coach
import errors
import evidence as ev
import face_update
import onboarding
import services
import private_context
import state
import limits
import weekly_review as wr
import weekly_page
import weekly_report
from bridge_client import (agent_host, assistant_name, is_setup_card, make_bridge, slot_card, slot_checked_in,
                           token_kept, token_source)
from cards import NO_OVERNIGHT_DATA, build_activity_card, build_bedtime_card, card_lang, morning_wait_limits
from errors import done, later
from garmin_client import make_garmin
from protocol import Step, action, new_task, run_result

NIGHT_ACTION_MINUTES = 30
BEDTIME_RESIZE_MINUTES = 15  # a bedtime card is sized again when the in-bed time moves by this much
OUTDATED = "setup_outdated"  # the update notice task kind
REPLACED = "pairing_replaced"  # the task kind: another assistant took over the watch
VERIFIED = "setup_verified"  # the task kind, and its slot in the chat ledger: the first scheduled run's report
SLEEP_UPDATE = "sleep_update"  # in a morning task's evidence: the sleep came after today's advice went out
BLOCKED = "job_blocked"  # the task kind: a scheduled run stopped on something only the user can fix
# The failure reports (errors.BriefError.report) a scheduled run cannot get past on its own, and the
# client whose first use in a run shows each one fixed.
BLOCKED_REASONS = {"garmin_key_rejected": "garmin", "garmin_key_missing": "garmin", "token_missing": "bridge",
                   "token_rejected": "bridge"}
_WATCH_SERVICES = services.WATCH_DEFAULT_SERVICES
_BUFFER_MIN, _LEAD_MIN = services.DEFAULT_BUFFER_MIN, services.DEFAULT_LEAD_MIN


@dataclasses.dataclass
class Options:
    """The choices a run carries; stored with each task so submit runs follow-ups the same way."""

    channel: str = "watch"
    tz: str = None
    services: tuple = _WATCH_SERVICES
    trigger: str = None
    wake: str = None
    buffer: int = _BUFFER_MIN
    lead: int = _LEAD_MIN
    plan: str = None
    lang: str = None
    key_file: str = None
    bridge_url: str = None
    token_file: str = None
    host: str = None  # the assistant kind from --host; submit names it to Bridge as the run did
    pairing: bool = False  # cards for the pairing in progress, held by Bridge until the watch claims it
    mirror_chat: bool = True  # a host job also sends each watch card it publishes to chat (chat_mirror)
    apple_health: str = None  # optional host-supplied Apple Health JSON file (Garmin remains primary)
    apple_health_status: str = None  # optional host-reported Apple Health connector status

    def to_dict(self):
        return {k: list(v) if isinstance(v, tuple) else v for k, v in dataclasses.asdict(self).items()}

    @classmethod
    def from_dict(cls, data):
        fields = {f.name for f in dataclasses.fields(cls)}
        values = {k: v for k, v in (data or {}).items() if k in fields}
        if "services" in values:
            values["services"] = tuple(values["services"])
        return cls(**values)


class Context:
    """One run: its options, the local time, and Garmin and Bridge clients made on first use."""

    def __init__(self, options, now=None, *, garmin_factory=None, bridge_factory=None, tz=None):
        self.options = options
        self.tz = tz or ev.timezone(options.tz)
        self.now = ev.parse_now(now, self.tz)
        self._garmin_factory, self._bridge_factory = garmin_factory, bridge_factory
        self._garmin = self._bridge = None
        self.status = None  # the last Bridge status this run read (watch_status)

    @property
    def today(self):
        return self.now.date().isoformat()

    @property
    def now_ts(self):
        return int(self.now.timestamp())

    @property
    def garmin(self):
        if self._garmin is None:
            self._garmin = make_garmin(self.options.key_file, self._garmin_factory)
        return self._garmin

    @property
    def bridge(self):
        if self._bridge is None:
            self._bridge = make_bridge(self.options.bridge_url, self.options.token_file, self._bridge_factory,
                                       pairing=self.options.pairing)
        return self._bridge

    def plan(self):
        return ev.load_plan(self.options.plan)

    def local(self, ts):
        return dt.datetime.fromtimestamp(ts, self.tz).isoformat(timespec="minutes")

    def task(self, kind, for_date, evidence, **snapshot):
        if kind in ("morning_card", "morning_chat", "activity_card", "activity_chat") and not snapshot.get("first_card"):
            intro = discovery(self, evidence, workout=kind.startswith("activity"))
            if intro:
                evidence = dict(evidence, chat_intro=intro)
        return new_task(kind, for_date=for_date, evidence=evidence, options=self.options.to_dict(),
                        snapshot=snapshot)


def watch_status(ctx):
    """Bridge status, refusing a Bridge older than this checkout's contract version.

    A newer Bridge is accepted: it only adds to the contract, so a checkout released before a
    Bridge deploy keeps writing cards until it updates.
    """
    status = ctx.bridge.status()
    version = status.get("contract_version")
    if type(version) is not int or version < limits.CONTRACT_VERSION:
        raise errors.BriefError(
            errors.CONFIG,
            f"Wrist Bridge reports contract version {version}; this assistant needs {limits.CONTRACT_VERSION} or later")
    ctx.status = status
    face_update.remember(status)
    return status


def visible_card(card):
    """The card as the face shows it; a morning card adds its recovery score, which caps the day's pose."""
    shown = {k: card[k] for k in ("ver", "state", "tone", "headline", "sub", "detail", "plan") if card.get(k) is not None}
    score = (card.get("recovery_data") or {}).get("score")
    return dict(shown, recovery_score=score) if score is not None else shown


def discovery(ctx, facts, *, workout=False, commit=False):
    """Private chat only. Advance even when a reason to stay quiet applies."""
    if (not workout and not ctx.options.trigger) or SLEEP_UPDATE in facts:
        return None
    end = facts["activity"].get("activity_end_at") if workout else None
    if workout and end is None:
        return None
    step = state.discovery_step(ctx.today, workout_end=end, commit=commit,
                                reserve=not commit and ctx.options.channel == "chat")
    if step not in ("goal", "plan", "workout"):
        return None
    if ctx.options.channel == "watch" and (not ctx.options.trigger or not ctx.options.mirror_chat):
        return None
    if step == "plan" and (ctx.options.plan or os.environ.get("GARMIN_COACH_PLAN") or facts.get("planned_sessions")):
        return None
    notes = facts.get("private_context") or {}
    if any(f.get("kind") in ("illness", "injury") for f in notes.get("facts", [])):
        return None
    signals = ev.optional_journal_signals(ctx.now.date()) if workout else facts.get("journal_signals")
    if any(item["id"] == "symptoms" for item in (signals or {}).get("yesterday_unusual", [])):
        return None
    return step


def journal_evidence(ctx, facts):
    """Daily-question signals and the private notes: what the user told PacePal, for advice tasks."""
    signals = ev.optional_journal_signals(ctx.now.date())
    if signals is not None:
        facts["journal_signals"] = signals
    return context_evidence(ctx, facts)


def context_evidence(ctx, facts, chat=False, claim=False):
    """The facts from the user's private notes still in force (private_context). chat: a chat task,
    whose message asks once about the undated facts due for review; delivering it records the question.
    claim: a reply with no submit (a --preview the agent answers in chat), so the question is recorded now."""
    claimed = {f["id"]: dict(f, review=True) for f in private_context.claim_review(ctx.now)} if claim else {}
    notes = private_context.evidence(ctx.now, review=chat)
    # A claimed fact is shown as the claim recorded it, even if the notes changed or failed since.
    shown = [claimed.pop(f["id"], f) for f in notes["facts"]] + list(claimed.values())
    for fact in shown:
        if fact.get("review"):
            fact["question"] = review_questions([fact], card_lang(ctx.options.lang, None))
    facts["private_context"] = dict(notes, facts=shown, status="ok" if shown else notes["status"])
    return facts


def deviation_opening(ctx, facts):
    """Last night's readings outside the user's range, for the daily questions to open with, or None.

    Only the first night of a run of such nights opens with them; every night of the run is kept in
    the chat ledger, so the next morning knows the run goes on."""
    deviation = facts.get("overnight_deviation")
    if deviation is None or deviation["count"] < ev.DEVIATION_SIGNAL:
        return None
    yesterday = (ctx.now.date() - dt.timedelta(days=1)).isoformat()
    first = not state.chat_delivered(yesterday, "deviation")
    state.record_chat(ctx.today, "deviation")
    return deviation if first else None


def weekly_review(ctx, facts):
    """Build Monday’s review once from available records, including partial weeks."""
    if not wr.is_review_day(ctx.now.date()) or state.chat_delivered(ctx.today, "weekly_review"):
        return None
    page = {"muse": "Space", "grok": "Page"}.get(agent_host(ctx.options.host), "text")
    for task in state.stored_tasks():
        if task.get("for_date") == ctx.today:
            previous = task.get("evidence", {}).get("weekly_review")
            if previous and previous.get("report"):
                return previous if previous.get("page") == page else dict(previous, page="text")
    marks = onboarding.load_marks(state.state_dir())
    connected = marks.get("garmin_verified_at")
    start = dt.datetime.fromtimestamp(connected, ctx.tz).date().isoformat() if connected else None
    if start and start >= ctx.today:
        return None
    hrv = facts.get("hrv") or {}
    given = ((hrv["balanced_low"], hrv["balanced_high"])
             if hrv.get("balanced_low") is not None and hrv.get("balanced_high") is not None else None)
    inputs = ev.weekly_review_inputs(ctx.garmin, ctx.now.date(), ctx.plan(),
                                     with_journal="journal" in ctx.options.services)
    if start:
        inputs["nights"] = {day: row for day, row in inputs["nights"].items() if day >= start}
        if start in inputs["nights"]:
            inputs["nights"][start] = {k: v for k, v in inputs["nights"][start].items() if k != "sleep_minutes"}
    review = wr.review(ctx.now.date(), inputs["nights"], inputs.get("questions", ()), inputs.get("by_date"),
                       link_entries=inputs.get("link_entries"), hrv_range=given, loads=inputs.get("loads"),
                       typical_load=inputs.get("typical_load"), plan_sessions=inputs.get("plan_sessions"))
    week = wr.last_week(ctx.now.date())
    review["report"] = weekly_report.report(week, ctx.now, inputs["nights"],
                                            inputs.get("activities"), inputs.get("summaries", {}), start)
    review["report"].update(weekly_report.comparable_run(inputs.get("runs", ()), week, start))
    # Use the same rounded display figures in the conversation and in the host projection.
    summary = review["report"]["summary"]
    sleep = next((s.get("sleep_minutes") for s in review["sections"] if s["name"] == "body"), None)
    if sleep:
        sleep["week_avg"] = summary["sleep"]
        sleep["change"] = summary["delta"].get("sleep")
        sleep["previous_week_avg"] = summary["sleep"] - sleep["change"] if sleep["change"] is not None else None
    review["page"] = page
    if facts.get("apple_health"):
        review["apple_health"] = facts["apple_health"]
    elif apple_health.should_prompt(ctx.options.apple_health_status, ctx.now.date(), is_weekly_review=True):
        review["apple_health_prompt"] = apple_health.prompt_copy(card_lang(ctx.options.lang, ctx.status))
    try:
        weekly_page.enqueue(review)
    except (ValueError, OSError):
        review["page"] = "text"
    return review


def daily_chat(ctx, facts, *, first_card=False, failed=None):
    """What follows the morning advice in chat, in order: Monday's weekly review, then the daily
    questions (with the journal service on, once a day). They come with a scheduled run's morning, or
    with a first card made from the chat, which that run then finds published. {} when nothing does.
    failed: a list that gets an error action when Garmin fails for the review."""
    if not (ctx.options.trigger or first_card):
        return {}
    out = {}
    # A first card made in the setup chat brings the questions but not a review of a week before setup.
    try:
        review = weekly_review(ctx, facts) if ctx.options.trigger else None
    except errors.BriefError as err:
        review = None  # best effort: a Garmin failure leaves this week's review out, not the questions
        if failed is not None:
            failed.append(action("journal", "error", kind=err.kind, reason=f"weekly review: {err.message}"))
    if review is not None:
        out["weekly_review"] = review
    if "journal" in ctx.options.services and not state.chat_delivered(ctx.today, "journal"):
        deviation = deviation_opening(ctx, facts)  # tracked even when nothing is left to ask
        ask = ev.daily_questions(ctx.now.date())
        if ask is not None:
            if deviation is not None:
                ask["overnight_deviation"] = deviation
            out["journal_ask"] = ask
    return out


def weekly_watch(ctx, review=None, lang=None):
    """Try once per job, independently of chat. Retry only today's original pairing and payload."""
    if ctx.options.channel != "watch" or ctx.options.pairing or not wr.is_review_day(ctx.now.date()):
        return
    try:
        path = state.state_dir() / "weekly-watch.json"
        if review is None and not path.exists():
            return
        with state.locked(path, wait=1):
            saved = state.read_json(path) if path.exists() else {}
            if not isinstance(saved, dict):
                return
            if saved.get("date") != ctx.today:
                if not review or not review.get("report"):
                    return
                body = weekly_report.watch_projection(review["report"], ctx.now.date(), ctx.tz,
                                                       lang or card_lang(ctx.options.lang, ctx.status))
                saved = dict(date=ctx.today, binding=activity_key(ctx.bridge.token, ctx.today, "weekly"), body=body)
                state.write_private_json(path, saved)
            if not saved.get("body") or saved["binding"] != activity_key(ctx.bridge.token, ctx.today, "weekly"):
                return
            if ctx.now_ts < saved["body"]["expires_at"]:
                ctx.bridge.put_weekly(saved["body"])
                state.write_private_json(path, {"date": ctx.today})
    except (errors.BriefError, OSError, ValueError, TypeError, KeyError):
        # A pre-weekly Bridge or an unavailable watch must never suppress the chat task.
        return


def add_daily_chat(ctx, step, facts, *, first_card=False, intro=None):
    """Add the chat that follows a morning card: a watch setup reaches the user only through a chat
    task, so the weekly review and the daily questions come as journal_chat. facts: the card's evidence."""
    follow = daily_chat(ctx, facts, first_card=first_card, failed=step.actions)
    if not follow:
        return
    evidence = {"date": ctx.today, **follow,
                "private_context": facts.get("private_context") or private_context.evidence(ctx.now)}
    if "overnight_deviation" in follow.get("journal_ask", {}):
        # Yesterday's training may explain the night; then the questions skip the numbers.
        evidence.update(yesterday_activities=facts["yesterday_activities"],
                        personal_training_load=facts["personal_training_load"])
    if intro:
        evidence["chat_intro"] = intro
    question = ctx.task("journal_chat", ctx.today, evidence)
    step.actions.append(action("journal", "awaiting_agent", task_id=question["task_id"]))
    step.tasks.append(question)
    if "weekly_review" in follow:
        weekly_watch(ctx, follow["weekly_review"], facts.get("card_lang"))


# ---------- publishing ----------

def _ours(live, payload):
    return live is not None and all(live.get(k) == payload.get(k) for k in ("for_date", "headline", "sub", "detail"))


def publish(bridge, slot, payload):
    """PUT a card and return ("published", ver), (<disposition>, None) or (Stop, None).

    A write sent more than once may have landed on an attempt whose answer was lost; when the last
    answer says superseded or duplicate, the status tells whether the live card is this one."""
    result = bridge.put_card(slot, payload)
    disposition = result.get("disposition")
    if result.get("duplicate") is True or disposition == "superseded":
        if getattr(bridge, "last_attempts", 1) > 1:
            live = bridge.status()["cards"].get(slot)
            if _ours(live, payload):
                return "published", live["ver"]
        if result.get("duplicate") is True:
            return done("already_sent", f"Wrist Bridge already has this {slot} card"), None
        return done("superseded", "Wrist Bridge kept a newer decision for this slot"), None
    if disposition is not None:
        return disposition, None
    return "published", result["ver"]


def slot_revision(status, slot):
    return status["slot_revisions"].get(slot, 0)


# ---------- morning ----------

def end_morning_window(ctx, today):
    """From just before the cutoff a usual wearer gets no morning card; end the day quietly."""
    ctx.bridge.check_in("morning", today, "quiet", "sleep_missing")
    return done("sleep_missing", f"the morning card window closed at {ev.SLEEP_WAIT_HOUR}:00 local; "
                f"no morning card for {today}", date=today)


def wait_for_sleep(ctx, status, history, host_jobs=None, settle_at=None):
    """Report the wait for last night's sleep to Bridge; the Stop carries the planned rechecks.

    settle_at: when a night that looks empty in Garmin settles (ev.night_off_wrist), one of the rechecks.
    host_jobs: the host's job listing (services status --jobs). The earliest enabled scheduled watch
    morning run before the cutoff goes to Bridge as host_next_run_at, so Bridge knows a run picks
    the wait up without a wake."""
    today = ctx.now.date()
    until = ev.sleep_cutoff(today, ctx.tz)
    max_rechecks, max_ahead = morning_wait_limits()
    anchor = ev.raise_anchor(status, today.isoformat())
    if anchor is None:
        anchor = ev.usual_wake_at(history["nights"], ctx.tz, today)
    lags = ev.hrv_lag_history(ctx.garmin, ctx.tz, today, history["nights"]) if anchor is not None else []
    recheck = ev.recheck_times(ctx.now_ts, until, anchor, lags, max_rechecks, settle_at)
    details = {"date": today.isoformat(), "until_local": ctx.local(until),
               "recheck_local": [ev.hhmm(dt.datetime.fromtimestamp(t, ctx.tz)) for t in recheck]}
    if settle_at is not None and ev.empty_night_reported_at(status, today) is not None:
        pass  # Bridge has this wait with its rechecks; reporting it again would lose when it began
    elif until - ctx.now_ts <= max_ahead:
        host_next = services.next_host_morning_run(host_jobs, ctx.now_ts, until)
        ctx.bridge.check_in("morning", today.isoformat(), "awaiting_sleep",
                            ev.EMPTY_NIGHT_REASON if settle_at is not None else None, until=until,
                            recheck_at=recheck, host_next_run_at=host_next)
        details["checkin"] = {"result": "awaiting_sleep", "until": until, "recheck_at": recheck,
                              **({"host_next_run_at": host_next} if host_next is not None else {})}
    # Otherwise (before 01:00 on a day whose clocks fall back) the cutoff is beyond what Bridge
    # accepts; the first wrist raise or a later run reports the wait.
    stop = later("awaiting_sleep", f"last night's sleep is not in Garmin yet; no morning card until it is, "
                 f"at the latest {ev.SLEEP_WAIT_HOUR}:00", **details)
    return stop, recheck


def late_sleep_task(ctx, status, current):
    """The task that updates today's card now that last night's sleep is in Garmin, or None.

    The card's second line says it lacks the night. After a workout rewrote its text Wrist Bridge's
    record of the looks does (late_looks), unless the card has the minutes slept. A failed read, of
    the sleep or of today's workouts while there is another look, leaves the update to the next look."""
    lacks_night = (current.get("sub") in NO_OVERNIGHT_DATA.values()
                   or (late_looks(ctx) is not None
                       and (current.get("recovery_data") or {}).get("sleep_min") is None))
    if (not lacks_night or ev.morning_window_closed(ctx.now, ctx.tz, ctx.now.date())
            or state.chat_delivered(ctx.today, SLEEP_UPDATE)):
        return None
    try:
        history = ev.sleep_history(ctx.garmin, ctx.now.date())
        if not ev.sleep_arrived(history["last"]):
            return None
        step, _ = morning_card_task(ctx, status, history, replace=True, update=visible_card(current))
    except errors.BriefError as err:
        if err.kind not in SWEEP_DROPPED_KINDS or err.report in BLOCKED_REASONS:
            raise
        return None
    return step


def late_looks(ctx):
    """The times still ahead to look for last night's sleep, or None when today's advice does not lack it.

    Wrist Bridge keeps them with the watch card and wakes the host at each; for a user without a watch
    this machine keeps them."""
    if ctx.options.channel == "watch":
        record = (ctx.status or watch_status(ctx)).get("morning_recheck")
        mine = isinstance(record, dict) and record.get("for_date") == ctx.today
        times = record["recheck_at"] if mine else None
    else:
        times = state.late_sleep(ctx.today)
    return None if times is None else [t for t in times if t > ctx.now_ts]


def next_late_look(ctx):
    """When a timer host runs the morning job again for a late sleep (local time), or None."""
    if ctx.options.trigger != "timer":
        return None
    try:
        times = late_looks(ctx)
    except errors.BriefError as err:
        if err.kind not in SWEEP_DROPPED_KINDS:
            raise
        return None
    return ctx.local(times[0]) if times else None


def morning_watch(ctx, *, force=False, host_jobs=None, first_card=False):
    """Morning card evidence for the agent, after the wait for last night's sleep.

    first_card: the user is setting up and looking at the watch, so a night that shows no data now gets
    its labelled card now."""
    status = watch_status(ctx)
    today = ctx.today
    current = slot_card(status, "morning", today)
    if current and not force:
        update = late_sleep_task(ctx, status, current)
        if update is not None:
            return update
        step = Step.stopped("morning", done("already_published", "today's morning card is on Wrist Bridge"),
                            ver=current.get("ver"), card=visible_card(current))
        step.retry_at = next_late_look(ctx)
        return step
    if not force and slot_checked_in(status, "morning", today):
        return Step.stopped("morning", done("already_done", f"the morning slot for {today} is closed"))
    garmin = ctx.garmin
    history = ev.sleep_history(garmin, ctx.now.date())
    off_wrist = None
    # A card already published today is revised, not waited on: the cutoff only gates a first card.
    if current is None and ev.usual_wearer(history["recorded_prev_7"]):
        if ev.morning_window_closed(ctx.now, ctx.tz, ctx.now.date()):
            return Step.stopped("morning", end_morning_window(ctx, today))
        if not ev.sleep_arrived(history["last"]):
            settle_at = None
            if not first_card:
                off_wrist, settle_at = ev.night_off_wrist(garmin, ctx.tz, ctx.now, status)
            elif ev.no_overnight_data(garmin, ctx.tz, ctx.now.date(), status):
                off_wrist = "first_card"
            if off_wrist is None:
                stop, recheck = wait_for_sleep(ctx, status, history, host_jobs, settle_at)
                step = Step.stopped("morning", stop)
                if ctx.options.trigger == "timer" and recheck:
                    step.retry_at = ctx.local(recheck[0])
                return step
    step, _ = morning_card_task(ctx, status, history, replace=force, unworn=off_wrist is not None)
    if off_wrist is not None:
        step.actions[0]["night_off_wrist"] = off_wrist  # what settled it, for a report of a wrong label
    return step


def chat_recheck_times(ctx, settle_at=None):
    """When a timer host runs the chat morning job again while last night's sleep is missing: the
    watch path's rechecks around the usual wake time, without a wrist raise or Bridge wake."""
    today = ctx.now.date()
    history = ev.sleep_history(ctx.garmin, today)
    anchor = ev.usual_wake_at(history["nights"], ctx.tz, today)
    max_rechecks, _ = morning_wait_limits()
    return ev.recheck_times(ctx.now_ts, ev.sleep_cutoff(today, ctx.tz), anchor, [], max_rechecks, settle_at)


def morning_chat(ctx, *, force=False):
    """Morning summary evidence for a chat message."""
    today = ctx.today
    update, history = False, None
    if not force and state.chat_delivered(today, "morning"):
        if state.late_sleep(today) is not None and not ev.morning_window_closed(ctx.now, ctx.tz, ctx.now.date()):
            history = ev.sleep_history(ctx.garmin, ctx.now.date())
            update = ev.sleep_arrived(history["last"])
        if not update:
            step = Step.stopped("morning", done("already_sent", f"the morning summary for {today} was delivered"))
            step.retry_at = next_late_look(ctx)
            return step
    facts = ev.morning(ctx.garmin, ctx.tz, ctx.now, history=history, withhold=False,
                       apple_health_path=ctx.options.apple_health,
                       apple_health_status=ctx.options.apple_health_status)
    facts["planned_sessions"] = coach.find_today_sessions(ctx.plan(), today)
    # Same wait as the watch card: a usual wearer gets no summary while last night's sleep may still come.
    unworn = False
    if facts["overnight_upload_pending"] and ev.usual_wearer(facts["sleep"]["recorded_prev_7"]):
        if ev.morning_window_closed(ctx.now, ctx.tz, ctx.now.date()):
            state.record_chat(today, "morning")
            return Step.stopped("morning", done("sleep_missing", f"last night's sleep did not reach Garmin before "
                                                f"{ev.SLEEP_WAIT_HOUR}:00; no morning summary today"))
        off_wrist, settle_at = ev.night_off_wrist(ctx.garmin, ctx.tz, ctx.now)
        if off_wrist is None:
            step = Step.stopped("morning", later("awaiting_sleep", "last night's sleep is not in Garmin yet"))
            if ctx.options.trigger == "timer":
                recheck = chat_recheck_times(ctx, settle_at)
                step.retry_at = ctx.local(recheck[0]) if recheck else None
            return step
        unworn = True
    # Readings withheld below still count as data having arrived.
    arrived = (facts["sleep"]["minutes"], facts["sleep"]["end"], facts["hrv"]["last_night"],
               facts["resting_hr"]["today"], facts["respiration"]["last_night"], facts["spo2_avg_sleep"],
               facts["body_battery"]["now"])
    ev.withhold_partial_readings(facts)
    if unworn:
        ev.mark_no_overnight_data(facts)
    if not any(v is not None for v in arrived) and not (facts["yesterday_activities"] or facts["planned_sessions"]):
        return Step.stopped("morning", later("awaiting_data", "Garmin has no readings for this morning yet"))
    journal_evidence(ctx, facts)
    context_evidence(ctx, facts, chat=True)
    facts.update({SLEEP_UPDATE: {}} if update else daily_chat(ctx, facts))
    task = ctx.task("morning_chat", today, facts)
    return Step([action("morning", "awaiting_agent", task_id=task["task_id"])], [task])


def morning_card_task(ctx, status, history=None, *, replace=False, unworn=False, first_card=False, update=None):
    """The morning card task and its evidence; unworn: the card says last night's sleep has not arrived.
    update: the card as it went out without that sleep, which this one replaces.
    first_card: made in the chat before the morning run, which then finds it published."""
    facts = ev.morning(ctx.garmin, ctx.tz, ctx.now, history=history,
                       apple_health_path=ctx.options.apple_health,
                       apple_health_status=ctx.options.apple_health_status)
    # A card carries no sync hint: a usual wearer waited for sleep already, and someone
    # who rarely records sleep, or a card made from the chat, goes without it.
    facts.pop("overnight_upload_pending")
    if unworn:
        facts["no_overnight_data"] = True
    if update is not None:
        if not facts["activities_complete"] and late_looks(ctx):
            raise errors.BriefError(errors.TRANSIENT, "today's workouts could not be read for the sleep update")
        facts[SLEEP_UPDATE] = {"current_card": update}
    facts["planned_sessions"] = coach.find_today_sessions(ctx.plan(), ctx.today)
    journal_evidence(ctx, facts)
    task = ctx.task("morning_card", ctx.today, facts, expected_slot_ver=slot_revision(status, "morning"),
                    card_lang=card_lang(ctx.options.lang, status), replace=replace,
                    **({"rechecks": True} if "morning_recheck" in status else {}),
                    **({"first_card": True} if first_card else {}))
    return Step([action("morning", "awaiting_agent", task_id=task["task_id"])], [task]), facts


def refresh(ctx, *, first_card=False, on_face=False, status=None):
    """Evidence for a rewrite of today's advice for the rest of the day.

    on_face: no other card carries the rewrite (the chat changed the day), so it goes on the face
    as a new card; otherwise it is quiet, for the long-press only. With first_card, a day without
    a morning card gets its first card now, without the wait for sleep: the morning run then finds
    it published, whatever that run can read of the chat. status: the Bridge status just read."""
    status = status if status is not None else watch_status(ctx)
    today = ctx.today
    current = slot_card(status, "morning", today)
    if current is None:
        if first_card:
            history = ev.sleep_history(ctx.garmin, ctx.now.date())
            unworn = (ev.usual_wearer(history["recorded_prev_7"]) and not ev.sleep_arrived(history["last"])
                      and ev.no_overnight_data(ctx.garmin, ctx.tz, ctx.now.date(), status))
            step, _ = morning_card_task(ctx, status, history, unworn=unworn, first_card=True)
            return step
        return Step.stopped("morning_refresh", done("no_morning_card", f"no morning card for {today} to refresh"))
    garmin = ctx.garmin
    _, _, complete, done_today = ev.fetch_morning_activities(garmin, ctx.tz, ctx.now)
    facts = {"kind": "morning_refresh", "date": today, "timezone": str(ctx.tz), "checked_at": ev.hhmm(ctx.now),
             "current_card": visible_card(current), "today_activities": done_today,
             "activities_complete": complete, "today_load": ev.read_today_load(garmin, ctx.now.date()),
             "planned_sessions": coach.find_today_sessions(ctx.plan(), today), "requests": garmin.requests}
    journal_evidence(ctx, facts)
    task = ctx.task("morning_refresh", today, facts, expected_slot_ver=slot_revision(status, "morning"),
                    card_lang=card_lang(ctx.options.lang, status), current=current, quiet=not on_face)
    return Step([action("morning_refresh", "awaiting_agent", task_id=task["task_id"])], [task])


def withdraw(ctx, slot):
    for_date = ctx.today if slot != "bedtime" else ev.bedtime_anchor(ctx.now, watch=True).isoformat()
    receipt = ctx.bridge.clear_card(slot, for_date)
    return Step([action("activity" if slot == "day" else slot, "withdrawn", for_date=receipt["for_date"])])


# ---------- bedtime ----------

def recommended_in_bed(card, night):
    """The in-bed time a bedtime card on Wrist Bridge was sized to (Unix seconds): the one this
    machine kept for that card, else the card's end."""
    record = state.bedtime_record(night)
    if record.get("ver") == card.get("ver") and record.get("in_bed_ts") is not None:
        return record["in_bed_ts"]
    return card["expires_at"]


def bedtime_watch(ctx, *, force=False, unworn=False, resize=False, status=None):
    """Publish tonight's bedtime card; it needs no words from the agent.

    resize: size tonight again from today's readings. A card on Wrist Bridge whose in-bed time is
    still ahead stays unless the new in-bed time is BEDTIME_RESIZE_MINUTES or more away from the one
    it was sized to, then it is replaced; a night without a card gets one, unless a card was shown
    tonight and has ended. status: the Bridge status this run already read."""
    status = status if status is not None else watch_status(ctx)
    night = ev.bedtime_anchor(ctx.now, watch=True).isoformat()
    current = slot_card(status, "bedtime", night)
    open_card = slot_card(status, "bedtime", night, ctx.now_ts) if resize else None
    if not force:
        if current and (open_card is None or not resize):
            return Step.stopped("bedtime", done("already_published", f"the bedtime card for {night} is on Wrist Bridge"))
        # Bridge drops a card once it has ended but keeps the night's check-in: that night is over.
        if not current and slot_checked_in(status, "bedtime", night, results=("quiet", "card")):
            return Step.stopped("bedtime", done("already_done", f"the bedtime slot for {night} is closed"))
    opts = ctx.options
    if opts.wake:
        ev.parse_hhmm(opts.wake, "--wake")
    try:
        facts = ev.bedtime(ctx.garmin, ctx.tz, ctx.now, opts.wake, opts.buffer, opts.lead, watch=True, unworn=unworn)
    except errors.BriefError as err:
        if open_card is None or err.kind not in SWEEP_DROPPED_KINDS or err.report in BLOCKED_REASONS:
            raise
        return Step([action("bedtime", "error", kind=err.kind, reason=err.message)])  # the card on the watch stays
    card, lang = None, card_lang(opts.lang, status)
    if not isinstance(facts, errors.Stop):
        card = build_bedtime_card(facts, ctx.tz, ctx.now, dt.datetime.fromtimestamp(facts["in_bed_ts"], ctx.tz),
                                  dt.datetime.fromtimestamp(facts["remind_ts"], ctx.tz), lang=lang)
    stop = facts if isinstance(facts, errors.Stop) else card if isinstance(card, errors.Stop) else None
    if stop is not None:
        if open_card is not None:
            return Step.stopped("bedtime", done("already_published", f"the bedtime card for {night} stays: {stop.reason}"))
        ctx.bridge.check_in("bedtime", night, "not_synced" if stop.kind == errors.NOT_READY else "quiet",
                            stop.checkin_reason)
        return Step.stopped("bedtime", stop)
    replace = force
    if open_card is not None and not force:
        if abs(facts["in_bed_ts"] - recommended_in_bed(open_card, night)) < BEDTIME_RESIZE_MINUTES * 60:
            return Step.stopped("bedtime", done("already_published", f"the bedtime card for {night} still fits"))
        replace = True
    payload = dict(card, expected_slot_ver=slot_revision(status, "bedtime"), **({"replace": True} if replace else {}))
    outcome, ver = publish(ctx.bridge, "bedtime", payload)
    if isinstance(outcome, errors.Stop):
        return Step.stopped("bedtime", outcome)
    if outcome == "published":
        # The agent writes the new card's words: nothing is finished for this version yet.
        state.save_bedtime_record(night, ver=ver, in_bed_ts=facts["in_bed_ts"], now=facts["in_bed_ts"] <= ctx.now_ts,
                                  coached_ver=None)
    step = Step([action("bedtime", outcome, ver=ver, in_bed_by=facts["in_bed_by"], remind_at=facts["remind_at"],
                        show_at_local=ctx.local(card["show_at"]), card=card)])
    step.mirror = chat_mirror(ctx, step.actions, lang)
    return step


def resize_bedtime(ctx, status):
    """Size tonight's bedtime card again before a workout review, when one is on Wrist Bridge
    (bedtime_watch with resize): the agent rewrites the card as sized now.

    Returns (the step or None, the Bridge status after it): the status is read again when the card
    changed or Bridge kept a newer one. A failure that is not about credentials or another assistant's
    watch is recorded as an error action and leaves the card as it is: a workout review never waits on
    the bedtime card."""
    if tonight_bedtime_card(ctx, status) is None:
        return None, status
    try:
        step = bedtime_watch(ctx, resize=True, status=status)
    except errors.BriefError as err:
        if err.kind == errors.AUTH or err.report in BLOCKED_REASONS or err.details.get("replaced") is not None:
            raise
        return Step([action("bedtime", "error", kind=err.kind, reason=err.message)]), status
    if any(a["result"] == "published" for a in step.actions) or (step.stop and step.stop.status == "superseded"):
        status = watch_status(ctx)
    return step, status


def bedtime_chat(ctx, *, force=False, for_tonight=False):
    """Tonight's schedule for a chat reminder, once it is due.

    for_tonight: the night of the watch card (from 06:00) rather than of the chat (from 12:00), for a
    wake time the user just gave."""
    opts = ctx.options
    night = ev.bedtime_anchor(ctx.now, watch=for_tonight).isoformat()
    if not force and state.chat_delivered(night, "bedtime"):
        return Step.stopped("bedtime", done("already_sent", f"the bedtime reminder for {night} was delivered"))
    facts = ev.bedtime(ctx.garmin, ctx.tz, ctx.now, opts.wake, opts.buffer, opts.lead, for_tonight=for_tonight)
    if isinstance(facts, errors.Stop):
        return Step.stopped("bedtime", facts)
    context_evidence(ctx, facts, chat=True)
    task = ctx.task("bedtime_chat", facts["night_of"], facts)
    return Step([action("bedtime", "awaiting_agent", task_id=task["task_id"])], [task])


def bedtime_coach(ctx):
    """The evening run hands tonight's bedtime card to the agent, to rewrite it with today's
    context, until the agent finished that version of the card; the card sized in the morning
    stays when the agent writes nothing."""
    status = watch_status(ctx)
    night = tonight_bedtime_card(ctx, status)
    if night is None:
        return Step([])
    record = state.bedtime_record(night["for_date"])
    if record.get("coached_ver") == night["ver"]:
        return Step.stopped("bedtime", done("already_done", f"the bedtime card for {night['for_date']} "
                                                 "was already rewritten"))
    today = ctx.today
    garmin = ctx.garmin
    _, _, complete, done_today = ev.fetch_morning_activities(garmin, ctx.tz, ctx.now)
    morning = slot_card(status, "morning", today, ctx.now_ts)
    sized = record.get("in_bed_ts") if record.get("ver") == night["ver"] else None
    in_bed_ts = night["expires_at"] if sized is None else sized
    facts = {"kind": "bedtime_card", "date": today, "night_of": night["for_date"], "timezone": str(ctx.tz),
             "checked_at": ev.hhmm(ctx.now), "current_card": visible_card(night),
             "in_bed_by": ev.hhmm(dt.datetime.fromtimestamp(in_bed_ts, ctx.tz)),
             "shows_at": ev.hhmm(dt.datetime.fromtimestamp(night["show_at"], ctx.tz)),
             "today_activities": done_today, "activities_complete": complete,
             "today_load": ev.read_today_load(garmin, ctx.now.date()),
             "morning_context": visible_card(morning) if morning else None, "requests": garmin.requests}
    if record.get("ver") == night["ver"] and record.get("now"):
        facts["go_to_bed_now"] = True  # the card says to go to bed at once; in_bed_by has passed
    journal_evidence(ctx, facts)
    task = ctx.task("bedtime_card", night["for_date"], facts, card_lang=card_lang(ctx.options.lang, status),
                    current=night, expected_slot_ver=slot_revision(status, "bedtime"))
    return Step([action("bedtime", "awaiting_agent", task_id=task["task_id"])], [task])


# ---------- workouts ----------

def activity_key(token, for_date, activity_id):
    """The per-workout delivery key Bridge keeps; derived from the token so it reveals no Garmin ID."""
    return hmac.new(token.encode(), f"{for_date}:{activity_id}".encode(), hashlib.sha256).hexdigest()[:32]


def card_deadline(end_at, now, tz, night_action=False):
    """Until when a workout card stays readable: local midnight (Bridge also ends it when tonight's
    bedtime card starts), or 30 minutes after the end for a night action. None: a night action
    without an end time."""
    if night_action:
        return None if end_at is None else end_at + NIGHT_ACTION_MINUTES * 60
    midnight = dt.datetime.combine(now.date() + dt.timedelta(days=1), dt.time(), tzinfo=tz)
    return int(midnight.timestamp())


def record_only(ctx, today, item, key):
    payload = {"state": "payoff", "for_date": today, "record_only": True, "activity_key": key}
    if item.get("activity_end_at") is not None:
        payload["activity_end_at"] = item["activity_end_at"]
    outcome, _ = publish(ctx.bridge, "day", payload)
    if isinstance(outcome, errors.Stop):
        return action("activity", outcome.status, activity_id=str(item["id"]), reason=outcome.reason)
    return action("activity", "recorded", activity_id=str(item["id"]),
                  disposition=None if outcome == "recorded" else outcome)


def activity_context(ctx, status, facts, plan):
    """What the agent needs besides the workout: today's load and plan, and the other cards."""
    today = ctx.today
    facts["today_load"] = ev.read_today_load(ctx.garmin, ctx.now.date())
    facts["planned_sessions"] = coach.find_today_sessions(plan, today)
    session = coach.find_activity_session(plan, facts) if plan is not None else None
    if session is not None:
        facts["planned_session"] = session
    morning = slot_card(status, "morning", today, ctx.now_ts) if status else None
    facts["morning_context"] = visible_card(morning) if morning else None
    night = tonight_bedtime_card(ctx, status) if status else None
    facts["bedtime_context"] = ({k: night[k] for k in ("ver", "headline", "sub", "detail") if k in night}
                                if night else None)
    context_evidence(ctx, facts)
    return morning, night


def tonight_bedtime_card(ctx, status):
    """Tonight's bedtime card on Wrist Bridge, still before its in-bed time, or None."""
    night = slot_card(status, "bedtime", ev.bedtime_anchor(ctx.now, watch=True).isoformat(), ctx.now_ts)
    return night if night and night.get("state") == "bedtime" else None


def activity_watch(ctx, *, activity_id=None, catch_up=False, status=None):
    """The oldest workout not handled yet goes to the agent; the rest follow as further tasks.

    The task also carries tonight's bedtime card when Wrist Bridge has one, so the agent rewrites it
    together with the review; today's advice follows as its own task (after_activity_card). catch_up: after pairing or a submit, say
    nothing to Bridge when no workout is new."""
    status = status if status is not None else watch_status(ctx)
    today = ctx.today
    handled = {r["delivery_key"] for r in status["activity_receipts"] if r["for_date"] == today}
    token = ctx.bridge.token

    def key(activity):
        return activity_key(token, today, activity)

    facts = ev.activity(ctx.garmin, ctx.tz, ctx.now, handled, key_for_id=key, requested_id=activity_id,
                        await_new=True)
    if isinstance(facts, errors.Stop):
        if catch_up:
            return Step([])  # a follow-up with no new workout has nothing to report
        if facts.status == "awaiting_activity":
            # Bridge rechecks on a long press and once on its own; the watch shows the sync hint.
            ctx.bridge.check_in("day", today, "awaiting_activity")
            facts.details["checkin"] = {"result": "awaiting_activity"}
        return Step.stopped("activity", facts)
    pending = facts.pop("pending")
    item = pending[0]
    end = item.get("activity_end_at")
    item["ended_minutes_ago"] = None if end is None else max(0, (ctx.now_ts - int(end)) // 60)
    facts.update(activity=item, remaining_activities=len(pending) - 1)
    plan = ctx.plan()
    resized = None
    if "bedtime" in ctx.options.services:
        resized, status = resize_bedtime(ctx, status)  # the agent rewrites the card as sized now
    morning, night = activity_context(ctx, status, facts, plan)
    lang = card_lang(ctx.options.lang, status)
    # The answer rewrites only the cards of services this job runs.
    wanted = ctx.options.services
    task = ctx.task("activity_card", today, facts, card_lang=lang, plan=plan,
                    # for_date stays: the planned card names the next session only under today's card.
                    morning_card=dict(visible_card(morning), for_date=today) if morning else None,
                    refresh_today=morning is not None and "morning" in wanted,
                    bedtime_card=night if "bedtime" in wanted else None,
                    expected_bedtime_ver=slot_revision(status, "bedtime"),
                    activity_key=key(item["id"]),
                    default_card=build_activity_card(facts, lang=lang))
    actions = [action("activity", "awaiting_agent", activity_id=str(item["id"]), task_id=task["task_id"])]
    if resized is not None and any(a["result"] in ("published", "error") for a in resized.actions):
        return Step(resized.actions + actions, [task], mirror=resized.mirror)
    return Step(actions, [task])


def activity_chat(ctx, *, activity_id=None, catch_up=False):
    """The next workout this machine has not reviewed in chat yet."""
    today = ctx.today
    handled = {i for i in (state.chat_ledger().get(today) or {}).get("activities") or []}
    facts = ev.activity(ctx.garmin, ctx.tz, ctx.now, handled, requested_id=activity_id)
    if isinstance(facts, errors.Stop):
        return Step([]) if catch_up else Step.stopped("activity", facts)
    facts.pop("pending")
    activity_context(ctx, None, facts, ctx.plan())
    context_evidence(ctx, facts, chat=True)
    task = ctx.task("activity_chat", today, facts)
    return Step([action("activity", "awaiting_agent", activity_id=str(facts["activity"]["id"]),
                        task_id=task["task_id"])], [task])


# ---------- flows ----------

def weekly_fallback(ctx, step):
    """Use the existing final Bridge wake or timer. Do not reopen a card or ask a question."""
    if not ctx.options.trigger or not wr.is_review_day(ctx.now.date()) or not step.stop:
        return
    if state.chat_delivered(ctx.today, "weekly_review"):
        return
    cutoff = ev.sleep_cutoff(ctx.now.date(), ctx.tz)
    if ctx.now_ts < cutoff:
        if ctx.options.trigger == "timer" and not step.retry_at:
            step.retry_at = ctx.local(cutoff)
        return
    try:
        review = weekly_review(ctx, {})
    except errors.BriefError as err:
        if err.kind not in SWEEP_DROPPED_KINDS:
            raise
        review = {"kind": "weekly_review", "unavailable": True, "sections": []}
    if review:
        task = ctx.task("journal_chat", ctx.today, {"date": ctx.today, "weekly_review": review})
        weekly_watch(ctx, review)
        step.actions.append(action("journal", "awaiting_agent", task_id=task["task_id"]))
        step.tasks.append(task)


def morning_flow(ctx, host_jobs=None):
    """The morning job: the card (or chat summary), the bedtime card when the morning is settled,
    and a catch-up check for today's completed workouts so midday workouts are reviewed on the next
    check rather than waiting until evening (#102). Triggers decide when to check, not which enabled
    service to ignore."""
    watch = ctx.options.channel == "watch"
    if not watch:
        steps = [morning_chat(ctx)]
    else:
        step = morning_watch(ctx, host_jobs=host_jobs)
        steps = [step]
        if any(SLEEP_UPDATE in t["evidence"] for t in step.tasks):
            return steps  # a workout task would hold the version of the card this one replaces
        settled = step.stop is not None and step.stop.status in ("sleep_missing", "already_published", "already_done")
        if settled and "bedtime" in ctx.options.services:
            steps.append(bedtime_watch(ctx))
    weekly_fallback(ctx, steps[0])
    if "activity" in ctx.options.services:
        # Reuse the run's Bridge status when morning_watch read it and bedtime_watch did not write.
        cached = ctx.status if watch and len(steps) == 1 else None
        sweep(steps, "activity", lambda: [activity_watch(ctx, catch_up=True, status=cached) if watch
                                          else activity_chat(ctx, catch_up=True)])
    return steps


# A sweep that fails on one of these is dropped and the job's own step still goes out; any other
# failure (a refused Garmin key or Bridge token, a bug) ends the run as before.
SWEEP_DROPPED_KINDS = (errors.TRANSIENT, errors.RATE_LIMIT)


def sweep(steps, slot, run):
    """Append the steps of an extra check (run: () -> [Step]) after the job's own steps.

    A transient failure in it is recorded as an error action, like a failed bedtime in evening_flow,
    and the run still succeeds: the job's own steps (a task, a check-in, a timer's retry_at) go out,
    and the next run sweeps again."""
    try:
        steps.extend(run())
    except errors.BriefError as err:
        if (err.kind not in SWEEP_DROPPED_KINDS or err.report in BLOCKED_REASONS
                or err.details.get("replaced") is not None):
            raise
        steps.append(Step([action(slot, "error", kind=err.kind, reason=err.message)]))


def _ready_morning_catchup(ctx):
    """During an activity wake, also hand out today's morning card when last night's sleep is ready
    and no morning card or closed check-in exists yet (#102). Never sends an awaiting_sleep check-in
    or forces a card before sleep arrives: someone whose sleep is not in Garmin, usual wearer or not,
    gets the card from their own morning job, and a wake just after midnight is not a morning."""
    if ctx.options.channel != "watch" or "morning" not in ctx.options.services:
        return []
    status = ctx.status if ctx.status is not None else watch_status(ctx)
    today = ctx.today
    if slot_card(status, "morning", today) or slot_checked_in(status, "morning", today):
        return []
    if ev.morning_window_closed(ctx.now, ctx.tz, ctx.now.date()):
        return []
    history = ev.sleep_history(ctx.garmin, ctx.now.date())
    if not ev.sleep_arrived(history["last"]):
        return []
    step, _ = morning_card_task(ctx, status, history)
    return [step]


def evening_flow(ctx):
    """Bedtime first, so a missing workout never skips it, and a failed bedtime never skips the review."""
    watch = ctx.options.channel == "watch"
    steps, failure = [], None
    if "bedtime" in ctx.options.services:
        try:
            steps.append(bedtime_watch(ctx, resize=True) if watch else bedtime_chat(ctx))
            if watch:
                steps.append(bedtime_coach(ctx))
        except errors.BriefError as err:
            if err.details.get("replaced") is not None:
                raise  # another assistant has the watch: `run` turns this into the user's notice
            failure = err
            steps.append(Step([action("bedtime", "error", kind=err.kind, reason=err.message)]))
    if "activity" in ctx.options.services:
        steps.append(activity_watch(ctx) if watch else activity_chat(ctx))
        one_bedtime_rewrite(steps)
    if failure is not None and not any(s.tasks for s in steps):
        # Nothing is left for the agent: fail with the bedtime error and show every step taken.
        failure.details["actions_taken"] = [a for s in steps for a in s.actions]
        raise failure
    return steps


def one_bedtime_rewrite(steps):
    """A workout review that carries tonight's bedtime card (bedtime_context) is the run's only task
    to rewrite it: a second task would hold the same card version, and the later submit would be
    refused as superseded."""
    if not any(t["kind"] == "activity_card" and t["evidence"].get("bedtime_context") for s in steps for t in s.tasks):
        return
    for step in steps:
        dropped = {t["task_id"] for t in step.tasks if t["kind"] == "bedtime_card"}
        step.tasks = [t for t in step.tasks if t["task_id"] not in dropped]
        step.actions = [a for a in step.actions if a.get("task_id") not in dropped]


def first_cards(ctx):
    """After pairing: today's workouts, then the morning card before the cutoff,
    or tonight's bedtime card after it or when last night's sleep never arrived. A service the
    options leave out is skipped; a slot already published or closed today stops on its own."""
    wanted = ctx.options.services
    steps = [activity_watch(ctx, catch_up=True)] if "activity" in wanted else []
    if "morning" in wanted and not ev.morning_window_closed(ctx.now, ctx.tz, ctx.now.date()):
        morning = morning_watch(ctx, first_card=True)
        steps.append(morning)
        if not (morning.stop and morning.stop.status == "sleep_missing"):
            return steps
    if "bedtime" in wanted:
        steps.append(bedtime_watch(ctx))
    return steps


def after_morning_card(ctx, task, *, stopped=False, intro=None):
    """Follow-ups of a submitted morning card: tonight's bedtime card, then the weekly review and the
    daily questions. They come from the card's submit, so the chat gets the card's copy first. A card
    that did not go out (stopped) leaves them to the submit of the card that did. Each is a sweep: a
    transient Garmin failure in one leaves the card's copy and the other in the result."""
    steps = []
    late = SLEEP_UPDATE in task["evidence"]  # tonight's time was sized without the night; the questions went out then
    if ctx.options.channel == "watch" and "bedtime" in ctx.options.services:
        unworn = bool(task["evidence"].get("no_overnight_data"))
        sweep(steps, "bedtime", lambda: [bedtime_watch(ctx, unworn=unworn, resize=late)])
    if late:
        return steps
    if not stopped and ctx.today == task["for_date"]:
        def chat():
            step = Step([])
            add_daily_chat(ctx, step, task["evidence"], first_card=bool(task["snapshot"].get("first_card")),
                           intro=intro)
            return [step] if step.tasks or step.actions else []
        sweep(steps, "journal", chat)
    return steps


def after_activity_card(ctx, task):
    """Follow-up of a submitted workout: the next workout not handled yet; after the last one, today's
    advice for what is left of the day. A failed read there leaves the advice as it is."""
    if ctx.options.channel != "watch":
        return [activity_chat(ctx)]
    steps = [activity_watch(ctx, catch_up=True)]
    if not steps[0].tasks and task["snapshot"].get("refresh_today"):
        sweep(steps, "morning_refresh", lambda: refresh_after_workout(ctx))
    return steps


def refresh_after_workout(ctx):
    """The rewrite of today's advice: quiet while a workout review is on the watch, else on the face."""
    status = watch_status(ctx)
    if slot_card(status, "morning", ctx.today, ctx.now_ts) is None:
        return []
    review = slot_card(status, "day", ctx.today, ctx.now_ts)
    return [refresh(ctx, on_face=review is None or is_setup_card(review), status=status)]


def update_notice(ctx, slot, mismatch, choices):
    """A host job whose command an older setup made still runs; once per job version, a chat task tells
    the user what the update changed and offers to set the jobs up again. None when already told or
    when no change reaches this user's channel.

    The run's options apply each change's default (a flag the old command lacks); setting the jobs up
    again only keeps the commands current. This machine keeps the job version the user was told about;
    a host whose runs start on fresh machines hands the task out again, and the conversation shows it
    was sent. mismatch: services.job_mismatch; choices: the job's flags for setup."""
    # Announce only what changed since the later of the job's version and the version already told,
    # so a job left on an old version never repeats a notice the user heard.
    told = state.update_notice_version()
    since = max(mismatch["jobs_version"] or 0, told if type(told) is int else 0)
    changes = services.job_changes(since, choices.get("--channel"))
    if not changes:
        return None  # nothing this user would notice, or already told
    evidence = {"kind": OUTDATED, "date": ctx.today, "job": slot, **mismatch, "job_choices": choices,
                "changes": changes}
    task = new_task(OUTDATED, for_date=ctx.today, evidence=evidence, options={})
    return Step([action("setup", "awaiting_agent", task_id=task["task_id"])], [task])


def pairing_replaced(slot, notice, options, *, now=None):
    """A job whose watch another assistant took over: a chat task until the user was told, then quiet.

    Submitting the task unpairs the old token, which Wrist Bridge records as `notified`, so the user
    hears it once on any host, including one whose runs start on a fresh machine. The local chat
    ledger also keeps the rest of that day quiet when Wrist Bridge could not be told.
    notice: http_client.replaced_notice."""
    if notice.get("notified"):
        step = Step.stopped("setup", done("pairing_replaced", "the watch is paired with another assistant and this "
                                          "assistant already told the user; this job no longer reaches it"))
        return run_result(f"run {slot}", [step])
    tz, today = _run_day(options, now)
    if state.chat_delivered(today, REPLACED):  # told today, but Wrist Bridge has not heard yet
        step = Step.stopped("setup", done("already_sent", f"the user was told on {today} that another assistant "
                                          "has the watch"))
        return run_result(f"run {slot}", [step])
    since = notice.get("replaced_at")
    evidence = {"kind": REPLACED, "date": today, "job": slot, "assistant": assistant_name(notice.get("replaced_by")),
                "replaced_on": dt.datetime.fromtimestamp(since, tz or dt.timezone.utc).date().isoformat()
                if type(since) is int else None}
    # The run's options let submit reach the same Bridge with the same token.
    task = new_task(REPLACED, for_date=today, evidence=evidence, options=options.to_dict())
    return run_result(f"run {slot}", [Step([action("setup", "awaiting_agent", task_id=task["task_id"])], [task])])


def _run_day(options, now):
    """The run's time zone (None when the options name none that works) and its local date."""
    try:
        tz = ev.timezone(options.tz) if ev.timezone_name(options.tz) else None
    except errors.BriefError:
        tz = None
    return tz, ev.parse_now(now, tz or dt.datetime.now().astimezone().tzinfo).date().isoformat()


def job_blocked(slot, reason, options, *, now=None):
    """A job that stopped on something only the user can fix (BLOCKED_REASONS): a chat task until the
    user was told, then quiet until a run shows the reason fixed (forget_blocked_notice)."""
    if state.blocked_notice_sent(reason):
        step = Step.stopped("setup", done("already_sent", f"the user was already told that scheduled runs stop "
                                          f"on {reason}"))
        return run_result(f"run {slot}", [step])
    _, today = _run_day(options, now)
    evidence = {"kind": BLOCKED, "date": today, "job": slot, "reason": reason}
    task = new_task(BLOCKED, for_date=today, evidence=evidence, options=options.to_dict())
    return run_result(f"run {slot}", [Step([action("setup", "awaiting_agent", task_id=task["task_id"])], [task])])


def forget_blocked_notice(ctx):
    """After a completed run: each client it opened works, so the notice about that client is forgotten."""
    opened = {"garmin": ctx._garmin is not None, "bridge": ctx._bridge is not None}
    state.clear_blocked_notice({reason for reason, client in BLOCKED_REASONS.items() if opened[client]})


def acknowledge_replaced(bridge):
    """Tell Wrist Bridge the user heard that another assistant has the watch, by unpairing the token.

    Only while Bridge still answers this token with `pairing_replaced`: a token the user paired again
    since then is live, and unpairing it would drop the watch."""
    try:
        bridge.status()
    except errors.BriefError as err:
        replaced = err.details.get("replaced") if err.kind == errors.AUTH else None
        if replaced is None:
            if err.kind != errors.AUTH:  # an AUTH without the notice: Bridge already swept it
                raise
            return
        if replaced.get("notified"):
            return
        try:
            bridge.unpair()
        except errors.BriefError as unpair_err:
            if unpair_err.kind != errors.AUTH:  # AUTH: swept between the two calls
                raise


def setup_report(ctx, slot, reason, steps):
    """The last setup test: the first watch job that ran on its own and reached Wrist Bridge tells the
    user how it went, once, through a chat task. None when there is nothing to report.

    Bridge keeps whether the user was told (setup_verified_at, null until then and after setup runs
    again), so a run on a fresh machine knows too. Only a run that read Bridge status counts: it found
    the Bridge token and Bridge accepted it. On a host whose runs start on fresh machines a token read
    from a file is not kept, so submit leaves the setup unverified and the next run reports again; the
    chat ledger keeps the rest of the day quiet. The run's retry_at moves to the report: a timer host
    schedules it from the submit result, the one that ends with status done."""
    status = ctx.status
    if ctx.options.channel != "watch" or not isinstance(status, dict):
        return None
    if status.get("setup_verified_at") is not None or state.chat_delivered(ctx.today, VERIFIED):
        return None
    source = token_source()
    retry_at = next((s.retry_at for s in steps if s.retry_at), None)
    evidence = {"kind": VERIFIED, "date": ctx.today, "job": slot, **({"wake": reason} if reason else {}),
                "ran_at": ctx.local(ctx.now_ts), **({"retry_at": retry_at} if retry_at else {}),
                "token": {"read_from": source, "kept": token_kept(ctx.options.host or agent_host(), source)},
                "private_context_kept": private_context.readable(),
                "outcome": [a for s in steps for a in s.actions],
                "card_tasks": [t["task_id"] for s in steps for t in s.tasks]}
    task = ctx.task(VERIFIED, ctx.today, evidence)
    return Step([action("setup", "awaiting_agent", task_id=task["task_id"])], [task])


def run_job(ctx, slot, event=None, host_jobs=None, outdated=None):
    """A host job: `run morning`, `run evening`, or `run webhook` with Bridge's event.

    outdated: (mismatch, choices) for a job an older setup made; it runs all the same and may add the
    update notice (update_notice)."""
    reason = None
    if slot == "webhook":
        reason = event["reason"]
        if reason == "ping":
            return run_result("run webhook", [Step([action("webhook", "pong")])], reason=reason, pong=True)
        if reason not in limits.WEBHOOK_REASONS:
            return run_result("run webhook", [Step([action("webhook", "ignored")])], reason=reason)
    wanted = ("morning" if slot == "morning" or reason in ("morning_awaiting_sleep", "step_goal")
              else "activity" if reason == "activity_completed" else None)
    if wanted and wanted not in ctx.options.services:
        # A shared job or webhook can outlive a stopped service; do nothing for it.
        steps = [Step([action(wanted, "disabled")])]
    elif slot == "morning" or reason == "morning_awaiting_sleep":
        steps = morning_flow(ctx, host_jobs)
    elif reason == "step_goal":
        steps = [refresh(ctx) if ctx.options.channel == "watch"
                 else Step([action("morning_refresh", "ignored", reason="a refresh revises the watch card")])]
        if ctx.options.channel == "watch" and "activity" in ctx.options.services:
            sweep(steps, "activity", lambda: [activity_watch(ctx, catch_up=True, status=ctx.status)])
    elif reason == "activity_completed":
        steps = [activity_watch(ctx) if ctx.options.channel == "watch" else activity_chat(ctx)]
        sweep(steps, "morning", lambda: _ready_morning_catchup(ctx))
    elif slot == "evening":
        steps = evening_flow(ctx)
    else:
        # A contract reason or slot added without its flow here.
        raise errors.BriefError(errors.INTERNAL, f"run {slot} has no flow" + (f" for {reason}" if reason else ""))
    if "morning" in ctx.options.services and not any(
            t["evidence"].get("weekly_review") for step in steps for t in step.tasks):
        weekly_watch(ctx)
    report = setup_report(ctx, slot, reason, steps)
    # The notice is a chat message, so it belongs to the morning chat, never to a step-goal or workout wake.
    morning_chat = slot == "morning" or reason in face_update.MORNING_WAKES
    notice = update_notice(ctx, slot, *outdated) if outdated and morning_chat else None
    return run_result(f"run {slot}", steps + [s for s in (report, notice) if s], reason=reason)


# ---------- chat mirror ----------

_MIRROR_TITLES = {"morning": {"fr": "Aujourd’hui", "ja": "今日の提案", "en": "Today", "zht": "今日建議", "zhs": "今日建议"},
                  "day": {"fr": "Bilan de séance", "ja": "運動の振り返り", "en": "Workout review", "zht": "練後回顧", "zhs": "练后回顾"},
                  "bedtime": {"fr": "Coucher", "ja": "就寝", "en": "Bedtime", "zht": "睡前", "zhs": "睡前"}}
_MIRROR_PLAN = {"morning": {"fr": "Séance du jour", "ja": "今日のメニュー", "en": "Today's plan", "zht": "今日課表", "zhs": "今日课表"},
                "day": {"fr": "À suivre", "ja": "次の予定", "en": "Up next", "zht": "接下來", "zhs": "接下来"}}
# The Recovery data page's labels as the watch shows them, then the word before the card version.
_MIRROR_DATA = {"ja": ("回復", "安静時心拍", "睡眠", "カード"),
                "fr": ("Récupération", "FC au repos", "Sommeil", "Carte"),
                "en": ("Recovery", "Resting HR", "Sleep", "Card"), "zht": ("恢復", "靜息心率", "睡眠", "卡片"),
                "zhs": ("恢复", "静息心率", "睡眠", "卡片")}


def mirror_text(slot, card, ver, lang):
    """The chat copy of a watch card: its title and face lines, the long-press text, the morning
    card's Recovery data and the card version Wrist Bridge gave it."""
    lang = lang if lang in _MIRROR_DATA else "en"
    colon = " : " if lang == "fr" else ": " if lang == "en" else "："
    lines = [f"{_MIRROR_TITLES[slot][lang]}{' | ' if lang in ('en', 'fr') else '｜'}{card['headline']}", card["sub"],
             card["detail"]]
    if card.get("plan") and slot in _MIRROR_PLAN:
        lines.append(f"{_MIRROR_PLAN[slot][lang]}{colon}{card['plan']}")
    score_label, rhr_label, sleep_label, card_label = _MIRROR_DATA[lang]
    data = (card.get("recovery_data") or {}) if slot == "morning" else {}
    numbers = []
    if data.get("score") is not None:
        numbers.append(f"{score_label} {data['score']}/100")
    if data.get("hrv_ms") is not None:
        numbers.append(f"HRV {data['hrv_ms']} ms")
    if data.get("rhr_bpm") is not None:
        numbers.append(f"{rhr_label} {data['rhr_bpm']} bpm")
    if data.get("sleep_min") is not None:
        hours, minutes = divmod(data["sleep_min"], 60)
        numbers.append(f"{sleep_label} {hours}h {minutes:02d}m")
    if numbers:
        lines.append(" · ".join(numbers))
    lines.append(f"{card_label} v{ver}")
    return "\n".join(line for line in lines if line)


_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
_REVIEW_QUESTION = {
    "ja": "{said}に「{words}」とお聞きしました。今も同じですか？返信がなければ{ends}からは参考にしません。",
    "fr": "Le {said}, vous avez dit « {words} ». Toujours valable ? Sans réponse, je n’en tiendrai plus compte dès le {ends}.",
    "zht": "你 {said} 說「{words}」，現在還是這樣嗎？沒回覆的話，{ends} 起就不再參考。",
    "zhs": "你 {said} 说“{words}”，现在还是这样吗？没回复的话，{ends} 起就不再参考。",
    "en": 'On {said} you said "{words}". Is that still so? Without a reply it stops counting from {ends}.',
}


def review_questions(facts, lang):
    """One line per undated fact due for review, asking once whether it still holds (the watch
    path's daily chat is the morning card's chat copy)."""
    lang = lang if lang in _REVIEW_QUESTION else "en"

    def day(text):
        d = dt.date.fromisoformat(text)
        if lang == "fr":
            return d.strftime("%d/%m")
        return f"{_MONTHS[d.month - 1]} {d.day}" if lang == "en" else f"{d.month}/{d.day}"

    return "\n".join(_REVIEW_QUESTION[lang].format(said=day(f["said_on"]), words=f["words"], ends=day(f["expires_on"]))
                     for f in facts)


_SLEEP_PENDING = {"ja": "昨夜の睡眠データが届いたら更新します。",
                  "fr": "Je mettrai ces conseils à jour dès réception des données de sommeil.",
                  "en": "I'll update this when last night's sleep arrives.", "zht": "收到昨晚的睡眠後會再更新。",
                  "zhs": "收到昨晚的睡眠后会再更新。"}
_SLEEP_ARRIVED = {"ja": "昨夜の睡眠データが届いたので、今日の提案を更新しました。",
                  "fr": "Données de sommeil reçues. Voici mes conseils actualisés.",
                  "en": "Last night's sleep has arrived. Today's advice is now:",
                  "zht": "收到昨晚的睡眠了，今天的建議更新為：", "zhs": "收到昨晚的睡眠了，今天的建议更新为："}


def late_sleep_copy(text, late_sleep, options, lang):
    """A morning card's chat copy, saying that the night is still to come or has now arrived. Only a host
    whose jobs look again promises the update."""
    lang = lang if lang in _SLEEP_PENDING else "en"
    if late_sleep == "pending" and options.trigger in ("webhook", "hook", "timer", "cron"):
        return f"{text}\n{_SLEEP_PENDING[lang]}"
    return f"{_SLEEP_ARRIVED[lang]}\n{text}" if late_sleep == "arrived" else text


# (action step, result) of a card put on the watch -> the card's slot in the chat copy. A quiet
# rewrite of today's advice (morning_refresh) stays on the long-press and is not copied.
_MIRRORED = {("morning", "published"): "morning", ("activity", "published"): "day",
             ("bedtime", "published"): "bedtime", ("bedtime", "rewritten"): "bedtime"}


def intro_line(intro, lang):
    """A single line in the existing private mirror when no journal task accompanies it."""
    lines = {
        "goal": {"en": "What would you like to achieve, perhaps two walks a week?",
                 "zht": "最近有沒有想做到的事？例如每週走兩次。", "zhs": "最近有没有想做到的事？比如每周走两次。",
                 "fr": "Quel objectif te ferait plaisir, par exemple deux marches par semaine ?",
                 "ja": "週に2回歩くなど、最近やってみたいことはありますか？"},
        "plan": {"en": "I can plan a week around your free days. Just say “Plan my week”.",
                 "zht": "我也能按你有空的日子排一週運動。想試時，跟我說「幫我排這週」就好。",
                 "zhs": "我也能按你有空的日子安排一周运动。想试时，跟我说「帮我安排这周」就好。",
                 "fr": "Je peux organiser tes séances selon tes disponibilités. Dis-moi « Planifie ma semaine ».",
                 "ja": "空いている日に合わせて運動を組めます。「今週の予定を立てて」と伝えてください。"},
        "workout": {"en": "How did that session feel — easy, just right, or hard?",
                    "zht": "剛才這次感覺如何？輕鬆、剛好，還是有點吃力？",
                    "zhs": "刚才这次感觉如何？轻松、刚好，还是有点吃力？",
                    "fr": "Cette séance était facile, bien dosée ou difficile ?",
                    "ja": "今回の運動は楽でしたか、ちょうどよかったですか、それともきつかったですか？"},
    }
    return lines[intro].get(lang, lines[intro]["en"])


def chat_mirror(ctx, actions, lang):
    """The chat copy of the cards these actions put on Wrist Bridge, one after another, or None.

    Every morning card, workout review and bedtime card a host job puts on Wrist Bridge is copied as
    it goes up, so the copy never waits for a later job: tonight's bedtime card goes with the morning
    card that publishes it, and again only when it is rewritten. Conversations reply in chat
    themselves, and a user who turned the copy off (`setup --no-mirror-chat`) gets none."""
    options = ctx.options
    if options.channel != "watch" or not options.trigger or not options.mirror_chat:
        return None
    texts = [late_sleep_copy(mirror_text(_MIRRORED[(a["step"], a["result"])], a["card"], a["ver"], lang),
                             a.get("late_sleep"), options, lang)
             for a in actions if (a["step"], a["result"]) in _MIRRORED and a.get("card") and a.get("ver")]
    return "\n\n".join(texts) or None
