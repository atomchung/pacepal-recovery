"""Command line: argument parsing, dispatch and the printed result.

Every command prints one JSON object. Exit codes and the error shape are in errors.py; commands
that hand work to the agent print a run_result (protocol.py).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time

import apple_health
import coach
import distance_units
import errors
import evidence as ev
import external_records
import face_update
import journal
import journal_changes
import onboarding
import orchestrator as orch
import pairing
import private_context
import services
import state
import submit
import update
from bridge_client import AGENT_HOSTS, DEFAULT_BRIDGE_URL, PAIRING_SOURCES, report_failure
from commands import (local_delivery, check, restart_check, configure_wake, end_wake_poll_pause, finish_wake,
                      finish_wake_task, poll_wake, run_apple_health, run_coach, run_context, run_journal, run_onboarding, run_setup,
                      run_teardown, watch_status)
from protocol import run_result


TZ_HELP = "IANA timezone of the user, e.g. Asia/Taipei (default: the saved setup's, else GARMIN_BRIEF_TZ)"
LANG_HELP = "card language: en, fr, ja, zht, zhs (default: the saved setup's, else GARMIN_BRIEF_LANG, else the watch's)"


class Parser(argparse.ArgumentParser):
    """Usage errors exit 2 with the JSON error shape, like every other config error.

    The message never repeats argument values: a secret passed on the command line by mistake
    (a wake URL or header, a token) must not reach the output."""

    def error(self, message):
        if message.startswith("unrecognized arguments:"):
            names = [a.split("=", 1)[0] for a in message.split(":", 1)[1].split() if a.startswith("-")]
            message = "unrecognized arguments" + (f": {' '.join(names)}" if names else "")
        message = re.sub(r"(invalid (?:choice|\w+ value)): '.*?'", r"\1", message)
        raise errors.BriefError(errors.CONFIG, f"{self.prog}: {message}")


def _garmin_options(cmd):
    cmd.add_argument("--key-file", help=f"file holding only the Garmin key (default {state.DEFAULT_KEY_FILE})")
    cmd.add_argument("--now", help="pretend the local time is this ISO datetime (testing)")


def _bridge_options(cmd):
    cmd.add_argument("--bridge-url", help=f"Wrist Bridge base URL (default {DEFAULT_BRIDGE_URL}, or WRIST_BRIDGE_URL)")
    cmd.add_argument("--token-file", help=f"file holding the Bridge token (default {state.DEFAULT_BRIDGE_TOKEN_FILE})")


def _card_options(cmd, *, plan=True):
    cmd.add_argument("--tz", help=TZ_HELP)
    cmd.add_argument("--lang", help=LANG_HELP)
    if plan:
        cmd.add_argument("--plan", help="coach plan.json (or GARMIN_COACH_PLAN)")
    _garmin_options(cmd)
    _bridge_options(cmd)


def _schedule_options(cmd):
    cmd.add_argument("--wake", help="usual wake time HH:MM")
    cmd.add_argument("--buffer", type=int,
                     help=f"minutes to fall asleep (default: the saved setup's, else {services.DEFAULT_BUFFER_MIN})")
    cmd.add_argument("--lead", type=int,
                     help=f"minutes before the in-bed time to show the reminder (default: the saved setup's, "
                          f"else {services.DEFAULT_LEAD_MIN})")


def parse_args(argv):
    parser = Parser(prog="brief.py", description="PacePal assistant: Garmin recovery readings and watch cards.")
    sub = parser.add_subparsers(dest="command", required=True, parser_class=Parser)

    records = sub.add_parser("records", help="optional activity, sleep and strength evidence in private chat")
    actions = records.add_subparsers(dest="records_command", required=True, parser_class=Parser)
    for name in ("preview", "save", "list", "show", "review", "remove"):
        command = actions.add_parser(name, help="one JSON record on stdin" if name in ("preview", "save") else name)
        if name in ("show", "remove"):
            command.add_argument("id")
        if name in ("save", "remove"):
            command.add_argument("--confirmed", action="store_true", required=True,
                                 help="the user explicitly requested this change")
        if name == "review":
            command.add_argument("--tz", help=TZ_HELP)

    setup = sub.add_parser("setup", help="save the setup and print the host jobs to create; on a watch paired "
                                         "before any scheduled run, also today's first cards")
    setup.add_argument("--channel", required=True, choices=services.CHANNELS)
    setup.add_argument("--trigger", required=True, choices=services.TRIGGER_TIERS,
                       help="highest background trigger this host supports: webhook, timer, cron or none")
    setup.add_argument("--tz", help=TZ_HELP)
    setup.add_argument("--wake", help="usual wake time HH:MM (default: the saved time, else Garmin's 14-day median)")
    setup.add_argument("--buffer", type=int, help=f"minutes to fall asleep (default {services.DEFAULT_BUFFER_MIN})")
    setup.add_argument("--lead", type=int, help=f"reminder lead in minutes (default {services.DEFAULT_LEAD_MIN})")
    setup.add_argument("--evening-at", help=f"local HH:MM of the evening job (default {services.DEFAULT_EVENING_AT})")
    setup.add_argument("--lang", choices=(*services.CARD_LANGS, services.FOLLOW_WATCH),
                       help="cards in en, fr, ja, zht or zhs instead of the watch's language; watch follows the watch again "
                            "(default: keep the saved choice)")
    setup.add_argument("--plan", help="coach plan.json (or GARMIN_COACH_PLAN; default: the saved plan)")
    setup.add_argument("--no-plan", action="store_true", help="drop the saved plan: the jobs run without one")
    setup.add_argument("--note", metavar="FILE", help="record saved settings in the private workspace setup-note.md")
    setup.add_argument("--services", nargs="+", choices=services.NAMES, help="services to run (default: by channel)")
    setup.add_argument("--host", choices=AGENT_HOSTS,
                       help="which assistant runs the jobs (default: PACEPAL_AGENT_HOST or the kind saved at pairing)")
    setup.add_argument("--mirror-chat", action=argparse.BooleanOptionalAction,
                       help="watch path: also send each card a job puts on the watch to chat (default: the saved "
                            "choice, else on)")
    _garmin_options(setup)
    _bridge_options(setup)

    run = sub.add_parser("run", help="a host job: the command `setup` printed for it")
    run.add_argument("slot", choices=("morning", "evening", "webhook"),
                     help="webhook reads the event JSON Wrist Bridge sent on stdin")
    # Not required here: a job an older setup made lacks some of them and runs with their defaults.
    run.add_argument("--jobs-version", type=int, metavar="N",
                     help=f"the job command version setup printed ({services.JOBS_VERSION})")
    run.add_argument("--channel", choices=services.CHANNELS)
    run.add_argument("--trigger", choices=services.TRIGGER_TIERS)
    run.add_argument("--tz", help="IANA timezone of the user")
    run.add_argument("--services", nargs="+", choices=services.NAMES)
    _schedule_options(run)
    run.add_argument("--plan", help="coach plan.json")
    run.add_argument("--lang", help=LANG_HELP)
    run.add_argument("--host-jobs", metavar="FILE",
                     help="the host's job listing (as for `services status --jobs`, or -); while the morning card "
                          "waits for sleep, the next scheduled morning run is reported to Wrist Bridge")
    run.add_argument("--host", choices=AGENT_HOSTS, help="which assistant runs this job")
    run.add_argument("--no-mirror-chat", dest="mirror_chat", action="store_false",
                     help="keep the watch cards this job publishes off chat (no chat_mirror)")
    run.add_argument("--apple-health", metavar="FILE",
                     help="optional host-supplied Apple Health JSON (Garmin remains primary)")
    run.add_argument("--apple-health-status", choices=apple_health.HOST_STATUSES,
                     help="optional host-reported Apple Health connector status")
    _garmin_options(run)
    _bridge_options(run)

    sub.add_parser("update", help="fast-forward this checkout to its published branch (main for users); host jobs run it first")

    sub_cmd = sub.add_parser("submit", help="hand back the agent's answer to a task as JSON on stdin")
    sub_cmd.add_argument("--task", required=True, help="the task_id from the run result")
    sub_cmd.add_argument("--now", help="pretend the local time is this ISO datetime (testing)")

    morning = sub.add_parser("morning", help="today's morning card or chat summary")
    mode = morning.add_mutually_exclusive_group(required=True)
    mode.add_argument("--preview", action="store_true",
                      help="recovery readings for chat; marks nothing but a notes question it hands over")
    mode.add_argument("--channel", choices=services.CHANNELS, help="prepare today's card (watch) or summary (chat)")
    mode.add_argument("--refresh", action="store_true", help="prepare a rewrite of today's card for the face, or its first card when there is none")
    mode.add_argument("--withdraw", action="store_true", help="withdraw today's morning card")
    morning.add_argument("--force", action="store_true", help="with --channel: prepare again although done today")
    morning.add_argument("--apple-health", metavar="FILE",
                         help="optional host-supplied Apple Health JSON (Garmin remains primary)")
    morning.add_argument("--apple-health-status", choices=apple_health.HOST_STATUSES,
                         help="optional host-reported Apple Health connector status")
    _card_options(morning)

    bedtime = sub.add_parser("bedtime", help="tonight's bedtime card or chat reminder")
    mode = bedtime.add_mutually_exclusive_group(required=True)
    mode.add_argument("--preview", action="store_true", help="tonight's schedule; publishes nothing")
    mode.add_argument("--channel", choices=services.CHANNELS, help="publish the card (watch) or prepare the reminder (chat)")
    mode.add_argument("--withdraw", action="store_true", help="withdraw tonight's bedtime card")
    bedtime.add_argument("--force", action="store_true", help="with --channel: again although done tonight")
    _schedule_options(bedtime)
    _card_options(bedtime, plan=False)

    activity = sub.add_parser("activity", help="today's workout cards or chat reviews")
    mode = activity.add_mutually_exclusive_group(required=True)
    mode.add_argument("--preview", action="store_true", help="today's completed workouts; marks nothing")
    mode.add_argument("--channel", choices=services.CHANNELS, help="prepare the next workout review")
    mode.add_argument("--withdraw", action="store_true", help="withdraw today's workout card")
    activity.add_argument("--activity-id", help="with --channel: this Garmin activity of today")
    _card_options(activity)

    teardown = sub.add_parser("teardown", help="stop services; --all also unpairs")
    teardown.add_argument("--all", action="store_true", help="stop every service, unregister the wake, unpair")
    teardown.add_argument("--service", action="append", choices=services.NAMES, default=[], help="service to stop")
    teardown.add_argument("--keep-pairing", action="store_true", help="with --all, keep the watch paired")
    teardown.add_argument("--keep-bridge-wake", action="store_true", help="leave the Bridge wake registration alone")
    _bridge_options(teardown)

    services.add_commands(sub.add_parser("services", help="saved services and host job gaps"))

    wake = sub.add_parser("wake", help="register or remove Wrist Bridge's wakes, or poll for one (host hook)")
    wake.add_argument("operation", choices=("register", "remove", "poll"),
                      help="register reads PACEPAL_WAKE_URL and PACEPAL_WAKE_AUTHORIZATION from the environment; "
                           "poll prints one line, `wake <event JSON>` or `silent <code>`, for a host hook")
    wake.add_argument("--poll", action="store_true",
                      help="with register: the assistant fetches its wakes (a host hook), no URL")
    _bridge_options(wake)

    status = sub.add_parser("watch-status", help="the paired watch's version, last sync and wake deliveries")
    status.add_argument("--receipts", action="store_true", help="card versions, views and workout counts per date")
    status.add_argument("--tz", help="timezone for last_sync_local (default: the saved setup's, else GARMIN_BRIEF_TZ, else UTC)")
    _bridge_options(status)

    rst = sub.add_parser("restart", help="the user asks to restart PacePal: check the host jobs, Garmin and "
                                         "Wrist Bridge and list the fixes")
    rst.add_argument("--jobs", metavar="FILE", help="the host's PacePal jobs as for `services status --jobs`, or -")
    rst.add_argument("--tz", help=TZ_HELP)
    _garmin_options(rst)
    _bridge_options(rst)

    chk = sub.add_parser("check", help="verify the Garmin key; --bridge also sends the SETUP OK card")
    chk.add_argument("--bridge", action="store_true", help="send a 40-minute SETUP OK test card")
    _card_options(chk, plan=False)

    ob = sub.add_parser("onboarding", help="setup progress from evidence, as stages and steps")
    ob.add_argument("--channel", choices=services.CHANNELS,
                    help="chat or watch (default: saved setup, else by token, else the user picks)")
    ob.add_argument("--once", action="store_true", help="the user wants a single reading; leave out daily delivery")
    ob.add_argument("--source", choices=PAIRING_SOURCES,
                    help="where the user started, as for pair; watch (PacePal's settings message) means the "
                         "watch path")
    ob.add_argument("--start-message", metavar="TEXT",
                    help="the user's start message; a settings or Connect IQ store message means the watch path")
    ob.add_argument("--jobs", metavar="FILE", help="the host's job listing in JSON, or -")
    ob.add_argument("--user-reports", choices=onboarding.USER_REPORTS, action="append", default=[],
                    help="what the user says they did")
    ob.add_argument("--host", choices=AGENT_HOSTS, help="which assistant runs this copy: where the Garmin key goes "
                                                         "depends on it")
    ob.add_argument("--tz", help=TZ_HELP)
    _garmin_options(ob)
    _bridge_options(ob)

    pair = sub.add_parser("pair", help="a pairing code for PacePal settings; then follow the watch with --wait")
    mode = pair.add_mutually_exclusive_group()
    mode.add_argument("--wait", type=int, nargs="?", const=pairing.WAIT_DEFAULT_SECONDS, metavar="SECONDS",
                      help=f"follow the pairing up to SECONDS (default {pairing.WAIT_DEFAULT_SECONDS}) until its "
                           "stage moves; when the watch has shown the setup card, prepare today's first cards")
    mode.add_argument("--new", action="store_true", help="discard a code still waiting for the watch")
    pair.add_argument("--beta", action="store_true", help="request six digits only for an explicit 1.2.2 Beta user")
    mode.add_argument("--legacy", action="store_true", help="replace the current code for a face requiring eight characters")
    pair.add_argument("--print-token", action="store_true",
                      help="also return the token, for a host without files to keep in its Secrets as "
                           "WRIST_BRIDGE_TOKEN (never show it in chat)")
    pair.add_argument("--host", choices=AGENT_HOSTS, help="which assistant runs this copy (or PACEPAL_AGENT_HOST)")
    pair.add_argument("--source", choices=PAIRING_SOURCES,
                      help="where the user started: site when the start message's link has from=site; watch "
                           "for PacePal's settings message, which links to this repo without from=site")
    _card_options(pair)

    coach_cmd = sub.add_parser("coach")
    coach_sub = coach_cmd.add_subparsers(dest="coach_command", required=True, parser_class=Parser)
    c_hist = coach_sub.add_parser("history")
    c_hist.add_argument("--days", type=int, default=28, help="days of training history (7-84, default 28)")
    c_hist.add_argument("--tz", help=TZ_HELP)
    _garmin_options(c_hist)
    c_rec = coach_sub.add_parser("reconcile")
    c_rec.add_argument("--plan", help="coach plan.json (or GARMIN_COACH_PLAN)")
    c_rec.add_argument("--days", type=int, default=14, help="minimum lookback days (default 14)")
    c_rec.add_argument("--tz", help=TZ_HELP)
    _garmin_options(c_rec)
    c_val = coach_sub.add_parser("validate")
    c_val.add_argument("--plan", help="coach plan.json (or GARMIN_COACH_PLAN)")

    journal_cmd = sub.add_parser("journal")
    j_sub = journal_cmd.add_subparsers(dest="journal_command", required=True, parser_class=Parser)
    j_lib = j_sub.add_parser("library")
    j_lib.add_argument("--lang", help="zht, zhs, fr, ja or en (default zht)")
    for name in ("validate", "today", "record", "review", "change", "scores"):
        jc = j_sub.add_parser(name)
        jc.add_argument("--journal", help="personal journal.json (or GARMIN_BRIEF_JOURNAL; default: library defaults)")
        if name != "validate":
            jc.add_argument("--tz", help=TZ_HELP)
            jc.add_argument("--now", help="pretend the local time is this ISO datetime (testing)")
    j_sub.choices["today"].add_argument("--date", help="past day YYYY-MM-DD (default yesterday)")
    j_sub.choices["today"].add_argument("--force", action="store_true", help="print the set although answered")
    j_sub.choices["record"].add_argument("--set-digest", help="fingerprint from today; refused if the set changed")
    j_sub.choices["record"].add_argument("--date", help="day the answers describe, YYYY-MM-DD (default yesterday)")
    j_sub.choices["record"].add_argument("--answer", action="append", default=[], help="id=value; repeat per question")
    j_sub.choices["record"].add_argument("--reply", help="the user's reply as sent: tap values, one line of "
                                         "option numbers, or for one --question its number or label")
    j_sub.choices["record"].add_argument("--question", help="the one question a --reply answers")
    j_sub.choices["record"].add_argument("--note", help=f"free text, up to {journal.MAX_NOTE_CHARS} characters")
    j_change = j_sub.choices["change"]
    j_change.add_argument("--kind", required=True, choices=journal_changes.CHANGE_KINDS,
                          help="misfit: the options do not fit; not_applicable: the question does not apply; "
                               "add: a question the user brought up; rewrite: new options; revert: undo a change")
    j_change.add_argument("--question", help="question id (for add: a library id)")
    j_change.add_argument("--custom", help="for add: a custom question as JSON, id starting with custom_")
    j_change.add_argument("--options", help='for rewrite: JSON list of {"value", "label"}')
    j_change.add_argument("--usual", help="for rewrite: comma-separated values of an ordinary day")
    j_sub.choices["review"].add_argument("--days", type=int, default=journal.INSIGHT_WINDOW_DAYS,
                                         help="window in days (7-365, default 90)")
    j_sub.choices["scores"].add_argument("--days", type=int, default=14,
                                         help="the last days to list, today included (1-120, default 14)")

    context_cmd = sub.add_parser("context", help="the user's private notes: facts they said that affect recovery "
                                                 "or scheduling")
    k_sub = context_cmd.add_subparsers(dest="context_command", required=True, parser_class=Parser)
    k_list = k_sub.add_parser("list", help="the facts in force (--all: also those past their dates)")
    k_list.add_argument("--all", action="store_true", dest="include_past")
    for name in ("add", "replace"):
        kc = k_sub.add_parser(name, help="keep a fact in the user's own words" if name == "add"
                              else "a correction: the fact keeps its id and takes these words and dates")
        if name == "replace":
            kc.add_argument("fact_id", metavar="ID", help="the fact's id from context list")
        kc.add_argument("--kind", required=name == "add", choices=private_context.KINDS)
        kc.add_argument("--words", required=True,
                        help=f"what the user said, in their words, up to {private_context.MAX_WORDS} characters")
        kc.add_argument("--said-on", help="YYYY-MM-DD the user said it (default today)")
        kc.add_argument("--starts", help="YYYY-MM-DD it begins, for a trip or race still ahead")
        kc.add_argument("--until", help="YYYY-MM-DD last applicable day from a date or duration the user gave; a race "
                                        "ends on its day")
    k_rm = k_sub.add_parser("remove", help="drop facts the user no longer wants kept")
    k_rm.add_argument("fact_ids", metavar="ID", nargs="*")
    k_rm.add_argument("--all", action="store_true", dest="remove_all")
    for kc in k_sub.choices.values():
        kc.add_argument("--tz", help=TZ_HELP)
        kc.add_argument("--now", help="pretend the local time is this ISO datetime (testing)")

    ah_cmd = sub.add_parser("apple-health", help="optional Apple Health enrichment status and progressive onboarding")
    ah_sub = ah_cmd.add_subparsers(dest="apple_health_command", required=True, parser_class=Parser)
    ah_status = ah_sub.add_parser("status", help="check saved Apple Health state and whether to invite connection")
    ah_status.add_argument("--host-status", choices=apple_health.HOST_STATUSES,
                           help="host-reported Apple Health connector status")
    ah_status.add_argument("--weekly-review", action="store_true",
                           help="check invitation eligibility at the end of a weekly review")
    ah_status.add_argument("--lang", choices=services.CARD_LANGS, help="language for the invitation copy")
    ah_set = ah_sub.add_parser("set", help="record the user's Apple Health connection choice")
    ah_set.add_argument("--status", required=True, choices=apple_health.USER_STATUSES)
    ah_sub.add_parser("prompted", help="record that the weekly-review invitation was shown")
    for ahc in ah_sub.choices.values():
        ahc.add_argument("--tz", help=TZ_HELP)
        ahc.add_argument("--now", help="pretend the local time is this ISO datetime (testing)")
    args, unknown = parser.parse_known_args(argv)
    # A job an older setup made may carry flags this version dropped; they are ignored.
    if unknown and not (args.command == "run" and services.job_mismatch(args)):
        parser.error(f"unrecognized arguments: {' '.join(unknown)}")
    if args.command == "pair" and args.beta and (args.wait is not None or args.legacy):
        parser.error("--beta cannot be used with --wait or --legacy")
    return args


def job_choices(args):
    """The choices a `run` command carried, as `setup` flags, for setting the jobs up again.

    Older jobs named the assistant in PACEPAL_AGENT_HOST on the command line instead of --host."""
    host = args.host or os.environ.get("PACEPAL_AGENT_HOST", "").strip().lower() or None
    carried = {"--channel": args.channel, "--trigger": args.trigger, "--tz": args.tz, "--services": args.services,
               "--wake": args.wake, "--plan": args.plan,
               "--host": host if host is None or host in AGENT_HOSTS else "other"}
    if args.buffer != services.DEFAULT_BUFFER_MIN:
        carried["--buffer"] = args.buffer
    if args.lead != services.DEFAULT_LEAD_MIN:
        carried["--lead"] = args.lead
    if args.mirror_chat is False:
        carried["--no-mirror-chat"] = True
    if args.lang:
        carried["--lang"] = args.lang
    return {flag: value for flag, value in carried.items() if value is not None}


def schedule_choice(args, name, saved_name, default):
    """A schedule choice: the command's flag, else the saved setup's, else the default."""
    value = getattr(args, name, None)
    if value is not None:
        return value
    saved = ev.saved_schedule().get(saved_name)
    return saved if isinstance(saved, int) and not isinstance(saved, bool) else default


def options(args):
    """The run options from a command's arguments."""
    return orch.Options(
        channel=getattr(args, "channel", None) or "watch", tz=getattr(args, "tz", None),
        services=tuple(getattr(args, "services", None) or services.WATCH_DEFAULT_SERVICES),
        trigger=getattr(args, "trigger", None), wake=getattr(args, "wake", None),
        buffer=schedule_choice(args, "buffer", "buffer_min", services.DEFAULT_BUFFER_MIN),
        lead=schedule_choice(args, "lead", "lead_min", services.DEFAULT_LEAD_MIN),
        plan=getattr(args, "plan", None), lang=getattr(args, "lang", None), key_file=getattr(args, "key_file", None),
        bridge_url=getattr(args, "bridge_url", None), token_file=getattr(args, "token_file", None),
        host=getattr(args, "host", None), mirror_chat=getattr(args, "mirror_chat", None) is not False,
        apple_health=getattr(args, "apple_health", None),
        apple_health_status=getattr(args, "apple_health_status", None))


def single(command, step):
    """A prepare command's answer: the run_result, or the Stop when it ended without doing anything."""
    if step.stop is not None and not step.tasks and len(step.actions) == 1:
        return step.stop
    return run_result(command, [step])


# The reason scripts/muse_hook.sh gives Muse; Bridge's own reason is in the payload.
HOOK_WAKE_REASON = "bridge_wake"


def read_event(stdin):
    """Bridge's webhook event from stdin: a JSON object with a reason.

    A host hook can hand over its own record with Bridge's event inside `payload`, as an object or as
    text: Muse sends {"decision": "wake", "reason": "bridge_wake", "payload": {...}}. The event inside
    is the one that counts, so a run works whichever of the two the assistant pipes in."""
    try:
        event = json.loads(stdin.read() or "null")
    except ValueError as err:
        raise errors.BriefError(errors.CONFIG, f"the webhook event on stdin is not JSON: {err}") from None
    if isinstance(event, dict) and event.get("reason") in (None, HOOK_WAKE_REASON):
        inner = event.get("payload")
        if isinstance(inner, str):
            try:
                inner = json.loads(inner)
            except ValueError:
                inner = None
        if not isinstance(inner, dict) or not isinstance(inner.get("reason"), str) or not inner["reason"].strip():
            raise errors.BriefError(errors.CONFIG, "the event on stdin has no Wrist Bridge event: pipe in the JSON "
                                    "object the hook's payload holds, with its reason, at and id")
        event = inner
    if not isinstance(event, dict) or not isinstance(event.get("reason"), str) or not event["reason"].strip():
        raise errors.BriefError(errors.CONFIG, "the webhook event on stdin must be a JSON object with a reason")
    return dict(event, reason=event["reason"].strip())


def run_morning(args, ctx):
    if args.force and not args.channel:
        raise errors.BriefError(errors.CONFIG, "--force goes with --channel")
    if args.preview:
        facts = ev.morning(ctx.garmin, ctx.tz, ctx.now,
                           apple_health_path=ctx.options.apple_health,
                           apple_health_status=ctx.options.apple_health_status)
        if (facts["overnight_upload_pending"] and ev.usual_wearer(facts["sleep"]["recorded_prev_7"])
                and ev.no_overnight_data(ctx.garmin, ctx.tz, ctx.now.date())):
            ev.mark_no_overnight_data(facts)
        facts["planned_sessions"] = coach.find_today_sessions(ctx.plan(), ctx.today)
        orch.journal_evidence(ctx, facts)
        external_records.enrich(facts, ctx.now)
        orch.context_evidence(ctx, facts, claim=True)  # the agent's reply asks the day-7 question
        state.mark_onboarding(first_summary_at=int(time.time()))
        return dict(facts, delivery=local_delivery())
    if args.refresh:
        return single("morning --refresh", orch.refresh(ctx, first_card=True, on_face=True))
    if args.withdraw:
        return single("morning --withdraw", orch.withdraw(ctx, "morning"))
    step = orch.morning_watch(ctx, force=args.force) if args.channel == "watch" else orch.morning_chat(ctx, force=args.force)
    return single(f"morning --channel {args.channel}", step)


def run_bedtime(args, ctx):
    if args.force and not args.channel:
        raise errors.BriefError(errors.CONFIG, "--force goes with --channel")
    if args.wake:
        wake_time = ev.parse_hhmm(args.wake, "--wake")
    if args.preview:
        # A time typed here is a one-off for tonight; the preview keeps nothing.
        return ev.bedtime(ctx.garmin, ctx.tz, ctx.now, args.wake, ctx.options.buffer, ctx.options.lead, watch=True,
                          wake_override=wake_time if args.wake and not ev.saved_wake_is_users(args.wake) else None)
    if args.withdraw:
        return single("bedtime --withdraw", orch.withdraw(ctx, "bedtime"))
    watch = args.channel == "watch"
    night = ev.bedtime_anchor(ctx.now, watch=True).isoformat()
    if args.wake:
        # The wake time the user gave for tonight only: kept for this night, and the card or reminder
        # sized again with it, even when tonight's reminder was already delivered in chat.
        ev.store_wake_override(night, args.wake)
    if watch:
        step = orch.bedtime_watch(ctx, force=args.force, resize=bool(args.wake))
    else:
        again = bool(args.wake) and state.chat_delivered(night, "bedtime")
        step = orch.bedtime_chat(ctx, force=args.force or again, for_tonight=bool(args.wake))
    return single(f"bedtime --channel {args.channel}", step)


def run_activity(args, ctx):
    if args.activity_id is not None and (not args.channel or not args.activity_id.isdigit()):
        raise errors.BriefError(errors.CONFIG, "--activity-id takes a positive Garmin activity ID with --channel")
    if args.preview:
        facts = ev.activity(ctx.garmin, ctx.tz, ctx.now, set())
        if not isinstance(facts, errors.Stop):
            external_records.enrich(facts, ctx.now)
            facts["today_load"] = ev.read_today_load(ctx.garmin, ctx.now.date())
        return facts
    if args.withdraw:
        return single("activity --withdraw", orch.withdraw(ctx, "day"))
    step = (orch.activity_watch(ctx, activity_id=args.activity_id) if args.channel == "watch"
            else orch.activity_chat(ctx, activity_id=args.activity_id))
    return single(f"activity --channel {args.channel}", step)


def dispatch(args, *, garmin_factory=None, bridge_factory=None, opener=None, stdin=None):
    command = args.command
    args.stdin = stdin or sys.stdin
    if command == "records":
        try:
            return external_records.run(args, ev.parse_now(None, ev.timezone_or_utc(getattr(args, "tz", None))))
        except external_records.RecordError as err:
            raise errors.BriefError(errors.CONFIG, str(err)) from None
        except (ValueError, OverflowError, RecursionError, OSError):
            raise errors.BriefError(errors.CONFIG, "Check the record JSON and private storage.") from None
    if command == "setup":
        return run_setup(args, garmin_factory=garmin_factory, bridge_factory=bridge_factory)
    if command == "update":
        return update.run()
    if command == "run":
        mismatch = services.job_mismatch(args)
        # A job an older setup made runs all the same; the result may add the update notice.
        outdated = (mismatch, job_choices(args)) if mismatch is not None else None
        if args.host:
            os.environ["PACEPAL_AGENT_HOST"] = args.host
        host_jobs = None
        if args.slot == "webhook" and args.host_jobs == "-":
            raise errors.BriefError(errors.CONFIG, "run webhook reads the event on stdin: give --host-jobs a file")
        if args.host_jobs:
            try:
                host_jobs = services.read_host_jobs(args.host_jobs, args.stdin)
            except (OSError, ValueError) as err:
                raise errors.BriefError(errors.CONFIG, f"invalid --host-jobs listing: {err}") from None
        event = read_event(args.stdin) if args.slot == "webhook" else None
        if getattr(args, "channel", None) == "watch" and bridge_factory is None:
            try:  # a code the watch claimed while nobody followed it becomes this run's pairing
                pairing.adopt_claimed_code(pairing.connection(args.bridge_url, args.token_file, opener))
            except Exception:
                pass  # the run itself reports a token it cannot find
        ctx = orch.Context(options(args), args.now, garmin_factory=garmin_factory, bridge_factory=bridge_factory)
        try:
            result = orch.run_job(ctx, args.slot, event, host_jobs, outdated)
        except errors.BriefError as err:
            replaced = err.details.get("replaced") if err.kind == errors.AUTH else None
            if replaced is None:
                raise
            return orch.pairing_replaced(args.slot, replaced, options(args), now=args.now)
        if event is not None:
            finish_wake(event, result)
        # A completed host job proves the schedule runs on its own.
        state.mark_onboarding(auto_run_at=int(time.time()))
        orch.forget_blocked_notice(ctx)
        return result
    if command == "submit":
        result = submit.run(args.task, args.stdin.read(), now=args.now, garmin_factory=garmin_factory,
                            bridge_factory=bridge_factory)
        finish_wake_task(args.task, result)
        return result
    if command == "teardown":
        return run_teardown(args, bridge_factory=bridge_factory)
    if command == "services":
        return services.run(args)
    if command == "wake":
        return configure_wake(args, bridge_factory)
    if command == "watch-status":
        return watch_status(args, bridge_factory)
    if command == "restart":
        return restart_check(args, options(args), garmin_factory=garmin_factory,
                             bridge_factory=bridge_factory)
    if command == "check":
        return check(args, garmin_factory=garmin_factory, bridge_factory=bridge_factory, opener=opener)
    if command == "onboarding":
        return run_onboarding(args, garmin_factory=garmin_factory, bridge_factory=bridge_factory, opener=opener)
    if command == "pair":
        end_wake_poll_pause()  # the hook asks with the new token as soon as the watch claims it
        conn = pairing.connection(args.bridge_url, args.token_file, opener)
        if args.wait is None:
            return pairing.issue(conn, host=args.host, source=args.source, new=args.new or args.legacy, legacy=args.legacy,
                                 beta=args.beta,
                                 print_token=args.print_token, lang=args.lang, bridge_factory=bridge_factory,
                                 now=args.now, tz_name=args.tz, plan=args.plan, key_file=args.key_file,
                                 garmin_factory=garmin_factory)
        if args.host:
            state.write_private_text(state.DEFAULT_AGENT_HOST_FILE, args.host)
        return pairing.wait(conn, args.wait, tz_name=args.tz, plan=args.plan, lang=args.lang, key_file=args.key_file,
                            now=args.now, garmin_factory=garmin_factory, bridge_factory=bridge_factory)
    if command == "coach":
        return run_coach(args, garmin_factory=garmin_factory)
    if command == "journal":
        try:
            return run_journal(args)
        except (journal.JournalError, OSError, UnicodeError) as err:
            raise errors.BriefError(errors.CONFIG, f"invalid journal: {err}") from None
    if command == "context":
        try:
            return run_context(args)
        except (private_context.ContextError, OSError, UnicodeError) as err:
            raise errors.BriefError(errors.CONFIG, f"context: {err}") from None
    if command == "apple-health":
        return run_apple_health(args)
    ctx = orch.Context(options(args), args.now, garmin_factory=garmin_factory, bridge_factory=bridge_factory)
    if command == "morning":
        return run_morning(args, ctx)
    if command == "bedtime":
        return run_bedtime(args, ctx)
    return run_activity(args, ctx)


def uses_bridge(args):
    """True for runs that talk to Wrist Bridge; chat-only runs never report a failure to it.

    submit follows the channel stored with its task, teardown the saved setup's channel; teardown
    without a saved setup may still unpair, so it counts as a watch run. Call it before the command
    runs: teardown deletes the saved setup."""
    if args.command in ("pair", "watch-status", "wake"):
        return True
    if args.command == "submit":
        task = state.load_task(args.task)
        return task is not None and (task.get("options") or {}).get("channel") == "watch"
    if args.command == "teardown":
        saved = services.saved_setup()
        return saved is None or saved["channel"] == "watch"
    if args.command in ("run", "morning", "bedtime", "activity"):
        return getattr(args, "channel", None) == "watch" or any(
            getattr(args, flag, False) for flag in ("refresh", "withdraw"))
    return bool(getattr(args, "bridge", False))


def poll_line(args, bridge_factory, out):
    """Print `wake poll`'s one plain line for the host hook. A failure is a `silent` line, the run
    exits 0, and no failure report goes to Bridge (the hook runs every few minutes)."""
    try:
        line = poll_wake(args, bridge_factory)
    except Exception:  # a bug or an unwritable state file: the hook still gets its one line
        line = "silent internal"
    print(line, file=out)


def blocked_run(args, err):
    """The chat notice for a scheduled run that stopped on something only the user can fix
    (orch.job_blocked), or None when the error stands."""
    if args is None or args.command != "run" or err.report not in orch.BLOCKED_REASONS:
        return None
    try:
        return orch.job_blocked(args.slot, err.report, options(args), now=args.now)
    except Exception:  # without the notice the run still ends with its own error
        return None


def main(argv=None, garmin_factory=None, bridge_factory=None, opener=None, stdin=None, stdout=None):
    """Run one command, print its JSON and return the exit code (errors.EXITS)."""
    out = stdout or sys.stdout
    report = False
    args = None
    try:
        args = parse_args(sys.argv[1:] if argv is None else argv)
        if args.command == "wake" and args.operation == "poll":
            poll_line(args, bridge_factory, out)
            return errors.exit_code(errors.OK)
        injected = opener is not None or bridge_factory is not None or garmin_factory is not None
        report = not injected and uses_bridge(args)
        result = dispatch(args, garmin_factory=garmin_factory, bridge_factory=bridge_factory, opener=opener,
                          stdin=stdin)
    except errors.BriefError as err:
        if err.report and report:
            report_failure(getattr(args, "bridge_url", None), err.report, token_file=getattr(args, "token_file", None))
        result = blocked_run(args, err)
        if result is None:
            print(json.dumps(err.payload(), ensure_ascii=False), file=out)
            return err.code
    except Exception as exc:  # a bug: still answer in the documented shape
        print(json.dumps(errors.internal_payload(f"{type(exc).__name__}: {exc}"), ensure_ascii=False), file=out)
        return errors.exit_code(errors.INTERNAL)
    if isinstance(result, errors.Stop):
        print(json.dumps(result.payload(), ensure_ascii=False), file=out)
        return result.code
    try:
        result = face_update.attach(args.command, result, getattr(args, "lang", None))
    except Exception:  # the reminder never costs the result it rides on
        pass
    if args.command != "records":
        result = distance_units.localize(result, face_update.watch_units())
    print(json.dumps(result, ensure_ascii=False, indent=2), file=out)
    return errors.exit_code(errors.OK)
