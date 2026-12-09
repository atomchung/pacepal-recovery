"""Command line: argument parsing, dispatch and the printed result."""
from __future__ import annotations

import state

import argparse
import datetime as dt
import json
import os
import pathlib
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import coach
import journal
import onboarding
import services
from errors import EXIT_CONFIG, EXIT_OK, Outcome
from state import DEFAULT_BRIDGE_TOKEN_FILE, DEFAULT_KEY_FILE, bridge_token_file, mark_onboarding, pending_token_file, read_json, setup_card_file, state_dir, write_private, write_private_text
from garmin_client import FixtureGarmin, api_key, bearer_token, jwt_expiry, make_garmin
from evidence import bedtime, load_optional_plan, morning, optional_journal_signals, parse_now, timezone, timezone_or_utc
from cards import MAX_DETAIL, MAX_HEADLINE, MAX_PLAN, MAX_SUB, SUGGEST_MINUTES, render_text, suggestion_sub
from bridge_client import AGENT_HOSTS, BridgeClient, DEFAULT_BRIDGE_URL, bridge_url_only, bridge_user_agent, claim_pairing_code, make_bridge, paired_watch_status, previous_token, report_failure, unpair_previous
from pairing import PAIR_NEXT_STEP, PAIR_PERSISTENCE_NOTE, PAIR_WAIT_DEFAULT_SECONDS, pair_timezone, run_pair, send_setup_card
from orchestrator import run_channel, run_local, run_post, run_refresh, run_slot
from commands import configure_wake, run_coach, run_journal, run_onboarding, run_setup, run_teardown, wake_status_fields, watch_receipts


def uses_bridge(args):
    """True for runs that talk to Wrist Bridge anyway; chat-only runs never contact it."""
    if args.command == "run":
        return run_channel(args) == "watch"
    return (args.command in ("pair", "watch-status", "wake")
            or bool(getattr(args, "post", False)) or bool(getattr(args, "bridge", False))
            or bool(getattr(args, "refresh", False)))

def parse_args(argv):
    parser = argparse.ArgumentParser(prog="brief.py", description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    services.add_commands(sub.add_parser("services", help="select services and check host jobs"))

    setup_cmd = sub.add_parser("setup", help="save setup preferences and emit minimal triggers for this host's capability tier")
    setup_cmd.add_argument("--channel", required=True, choices=services.CHANNELS)
    setup_cmd.add_argument("--trigger", required=True, choices=services.TRIGGER_TIERS,
                           help="highest background trigger tier this host supports: webhook, timer, cron, or none")
    setup_cmd.add_argument("--tz", help="IANA timezone of the user, e.g. Asia/Taipei (or GARMIN_BRIEF_TZ)")
    setup_cmd.add_argument("--wake", help="usual wake time HH:MM (auto-inferred from Garmin sleep history if omitted)")
    setup_cmd.add_argument("--buffer", type=int,
                           help=f"minutes to fall asleep (default: saved setup, else {services.DEFAULT_BUFFER_MIN})")
    setup_cmd.add_argument("--lead", type=int,
                           help=f"minutes before bedtime to show reminder (default: saved setup, else {services.DEFAULT_LEAD_MIN})")
    setup_cmd.add_argument("--evening-at",
                           help=f"local HH:MM for daily evening run (default: saved setup, else {services.DEFAULT_EVENING_AT})")
    setup_cmd.add_argument("--plan", help="optional path to coach plan.json (or GARMIN_COACH_PLAN)")
    setup_cmd.add_argument("--services", nargs="+", choices=services.NAMES,
                           help="override default enabled services for the chosen channel")
    setup_cmd.add_argument("--key-file", help=f"file holding only the key (default {DEFAULT_KEY_FILE})")
    setup_cmd.add_argument("--now", help="pretend the local time is this ISO datetime (testing)")

    run_cmd = sub.add_parser("run", help="single deterministic entrypoint for scheduled and webhook runs")
    run_cmd.add_argument("slot", choices=("morning", "evening", "webhook"))
    run_cmd.add_argument("--tz", help="IANA timezone override (default: saved setup or GARMIN_BRIEF_TZ)")
    run_cmd.add_argument("--channel", choices=services.CHANNELS, help="channel override (default: saved setup or watch)")
    run_cmd.add_argument("--trigger", choices=services.TRIGGER_TIERS, help="trigger tier override (default: saved setup)")
    run_cmd.add_argument("--services", nargs="+", choices=services.NAMES,
                         help="enabled services override (default: saved setup, else the channel defaults)")
    run_cmd.add_argument("--wake", help="wake time HH:MM override (default: saved setup)")
    run_cmd.add_argument("--buffer", type=int, help="fall-asleep buffer override (default: saved setup)")
    run_cmd.add_argument("--lead", type=int, help="bedtime reminder lead override (default: saved setup)")
    run_cmd.add_argument("--plan", help="plan.json path override (default: saved setup or GARMIN_COACH_PLAN)")
    run_cmd.add_argument("--host-jobs", metavar="FILE", help="current host scheduler rows JSON, or -")
    run_cmd.add_argument("--reason", help="webhook event reason (for `run webhook`): activity_completed, morning_awaiting_sleep, step_goal, or ping")
    run_cmd.add_argument("--payload", metavar="FILE", help="webhook JSON payload file or - for stdin (for `run webhook`)")
    run_cmd.add_argument("--key-file", help=f"file holding only the key (default {DEFAULT_KEY_FILE})")
    run_cmd.add_argument("--now", help="pretend the local time is this ISO datetime (testing)")
    run_cmd.add_argument("--bridge-url", help=f"Wrist Bridge base URL (default {DEFAULT_BRIDGE_URL}, or WRIST_BRIDGE_URL)")
    run_cmd.add_argument("--bridge-token", help="Wrist Bridge agent token (or WRIST_BRIDGE_TOKEN)")
    run_cmd.add_argument("--token-file", help=f"file holding the Bridge token (default {DEFAULT_BRIDGE_TOKEN_FILE})")
    run_cmd.add_argument("--lang", help="watch card language override: en, zht, zhs")

    teardown_cmd = sub.add_parser("teardown", help="disable selected or all services while keeping shared webhooks intact when still needed")
    teardown_cmd.add_argument("--all", action="store_true", help="remove all saved services and unregister webhook")
    teardown_cmd.add_argument("--service", action="append", choices=services.NAMES, default=[],
                              help="service to disable (repeat for multiple)")
    teardown_cmd.add_argument("--keep-pairing", action="store_true",
                              help="with --all, keep the watch paired and this machine's pairing files")
    teardown_cmd.add_argument("--keep-bridge-wake", action="store_true",
                              help="do not call Bridge to delete the webhook even if no service needs it")
    teardown_cmd.add_argument("--bridge-url", help=f"Wrist Bridge base URL (default {DEFAULT_BRIDGE_URL}, or WRIST_BRIDGE_URL)")
    teardown_cmd.add_argument("--bridge-token", help="Wrist Bridge agent token (or WRIST_BRIDGE_TOKEN)")
    teardown_cmd.add_argument("--token-file", help=f"file holding the Bridge token (default {DEFAULT_BRIDGE_TOKEN_FILE})")
    wake_cmd = sub.add_parser("wake", help="register or remove the post-workout wake-up endpoint")
    wake_cmd.add_argument("operation", choices=("register", "remove"),
                          help="register reads PACEPAL_WAKE_URL and PACEPAL_WAKE_AUTHORIZATION from host Secrets")
    if argv[:1] == ["wake"] and argv[1:] not in (["register"], ["remove"], ["--help"], ["-h"]):
        parser.error("use wake register or wake remove; store endpoint credentials in host Secrets")
    status_cmd = sub.add_parser("watch-status", help="read the last version and sync time reported by the paired watch")
    status_cmd.add_argument("--receipts", action="store_true", help="include card versions, views, and per-date workout counts without card text")
    status_cmd.add_argument("--tz", help="timezone for last_sync_local (defaults to GARMIN_BRIEF_TZ or UTC)")
    status_cmd.add_argument("--bridge-url", help="Wrist Bridge base URL")
    status_cmd.add_argument("--token-file", help="file holding the Bridge token")
    for name in ("morning", "bedtime", "activity", "check"):
        cmd = sub.add_parser(name)
        cmd.add_argument("--tz", help="IANA timezone of the user, e.g. Asia/Taipei (or GARMIN_BRIEF_TZ)")
        cmd.add_argument("--key-file", help=f"file holding only the key (default {DEFAULT_KEY_FILE})")
        cmd.add_argument("--now", help="pretend the local time is this ISO datetime (testing)")
        cmd.add_argument("--bridge-url", help=f"Wrist Bridge base URL (default {DEFAULT_BRIDGE_URL}, or WRIST_BRIDGE_URL)")
        cmd.add_argument("--bridge-token", help="Wrist Bridge agent token (or WRIST_BRIDGE_TOKEN)")
        cmd.add_argument("--token-file", help=f"file holding the Bridge token (default {DEFAULT_BRIDGE_TOKEN_FILE})")
        cmd.add_argument("--lang", help="watch card language override: en, zht, zhs (or GARMIN_BRIEF_LANG; default: follow watch_lang)")
        if name != "check":
            cmd.add_argument("--force", action="store_true", help="run again even if already done for this day")
            cmd.add_argument("--text", action="store_true", help="print a short Traditional Chinese message instead of JSON")
            cmd.add_argument("--post", action="store_true", help="read dated evidence, or publish a final card to Wrist Bridge")
        if name in ("morning", "activity"):
            cmd.add_argument("--plan", help="optional path to coach plan.json (or GARMIN_COACH_PLAN)")
    activity_cmd = sub.choices["activity"]
    activity_cmd.add_argument("--preview", action="store_true", help="inspect the next activity without marking it delivered in the selected channel")
    activity_cmd.add_argument("--activity-id", help="select this Garmin activity for the local date")
    activity_cmd.add_argument("--record-only", action="store_true", help="mark this reviewed activity handled without publishing a card")
    for name in ("morning", "activity"):
        sub.choices[name].add_argument("--withdraw", action="store_true", help="withdraw this date's slot")
    sub.choices["morning"].add_argument("--host-jobs", metavar="FILE",
                                        help="current host scheduler rows (same JSON as `services status --jobs`, or -); "
                                             "reports the next scheduled morning run to Wrist Bridge while the card waits for sleep")
    sub.choices["morning"].add_argument("--coach-detail", help="final Today recommendation: at most 41 characters with Chinese, 80 otherwise (one watch page)")
    sub.choices["morning"].add_argument("--state", choices=("push", "easy", "rest"),
                                        help="watch card pose and tone override (defaults from --recovery-score when provided)")
    sub.choices["morning"].add_argument("--headline", help="watch face headline: today's conclusion, up to 18 characters (9 with Chinese); required unless --recovery-score or --refresh")
    sub.choices["morning"].add_argument("--sub", help="watch face second line, up to 26 characters (12 with Chinese); --sub or --suggest is required with --coach-detail")
    sub.choices["morning"].add_argument("--recovery-score", type=int, help="agent-assessed recovery, 0–100")
    sub.choices["morning"].add_argument("--suggest", nargs=2, metavar=("ACTIVITY", "MINUTES"),
                                        help="today's suggested activity and minutes (N or LOW-HIGH), "
                                             "shown as the watch card's second line, e.g. 'Easy run' 40")
    sub.choices["morning"].add_argument("--target-load", type=int, nargs=2, metavar=("LOW", "HIGH"),
                                        help="accepted for older prompts; the watch no longer shows a load range")
    sub.choices["morning"].add_argument("--coach-plan", help="final watch text for today's accepted plan")
    activity_cmd.add_argument("--night-action", action="store_true", help="mark a final action useful within 30 minutes of completion")
    activity_cmd.add_argument("--coach-plan", help="confirm the remaining session at its accepted time with this reviewed title (omit if cancelled or uncertain)")
    activity_cmd.add_argument("--coach-detail", help="one coach-authored detail line for the selected activity (at most 41 characters with Chinese, 80 otherwise; one watch page)")
    sub.choices["morning"].add_argument("--preview", action="store_true", help="show personal recovery baselines and available Garmin readings in chat without marking or posting a daily brief")
    sub.choices["morning"].add_argument("--full", action="store_true", help="compatibility alias; morning --preview already includes full personal baselines")
    sub.choices["morning"].add_argument("--hold", action="store_true", help="with --post, clear today's training advice before a safety hold")
    sub.choices["morning"].add_argument("--refresh", action="store_true",
                                        help="revise today's published morning card for the rest of the day: read facts, "
                                             "or with --post --coach-detail replace it quietly (long-press only)")
    sub.choices["bedtime"].add_argument("--preview", action="store_true", help="read tonight's estimated schedule without publishing or marking it sent")
    sub.choices["bedtime"].add_argument("--wake", help="planned wake time HH:MM (default: Garmin's optimal sleep window end)")
    sub.choices["bedtime"].add_argument("--buffer", type=int, default=30, help="minutes to fall asleep (default 30)")
    sub.choices["bedtime"].add_argument("--lead", type=int, default=60, help="minutes before tonight's estimated in-bed time (default 60)")
    sub.choices["bedtime"].add_argument("--workout-quiet", type=int, default=0,
                                        help="obsolete; accepted for compatibility and ignored")
    sub.choices["check"].add_argument("--bridge", action="store_true", help="verify Wrist Bridge connection and send a 40-minute SETUP OK test card")

    ob_cmd = sub.add_parser("onboarding", help="setup progress from evidence, as structured stages and steps")
    ob_cmd.add_argument("--channel", choices=services.CHANNELS,
                        help="chat or watch (default: saved setup, else watch when a Bridge token exists, else chat)")
    ob_cmd.add_argument("--once", action="store_true", help="the user wants a single reading; leave out daily delivery")
    ob_cmd.add_argument("--jobs", metavar="FILE", help="current host scheduler rows in JSON (as for services status), or -")
    ob_cmd.add_argument("--user-reports", choices=onboarding.USER_REPORTS, action="append", default=[],
                        help="record what the user says they did; it stays unconfirmed until the watch reports")
    ob_cmd.add_argument("--tz", help="IANA timezone (or GARMIN_BRIEF_TZ, else the saved setup)")
    ob_cmd.add_argument("--now", help="pretend the local time is this ISO datetime (testing)")
    ob_cmd.add_argument("--key-file", help=f"file holding only the key (default {DEFAULT_KEY_FILE})")
    ob_cmd.add_argument("--bridge-url", help=f"Wrist Bridge base URL (default {DEFAULT_BRIDGE_URL}, or WRIST_BRIDGE_URL)")
    ob_cmd.add_argument("--bridge-token", help="Wrist Bridge agent token (or WRIST_BRIDGE_TOKEN)")
    ob_cmd.add_argument("--token-file", help=f"file holding the Bridge token (default {DEFAULT_BRIDGE_TOKEN_FILE})")

    pair_cmd = sub.add_parser("pair", help="get a pairing code for the user to type into PacePal settings, "
                              "then follow the watch with --wait")
    pair_mode = pair_cmd.add_mutually_exclusive_group()
    pair_mode.add_argument("--wait", type=int, nargs="?", const=PAIR_WAIT_DEFAULT_SECONDS, metavar="SECONDS",
                           help="check the pairing in progress; keep checking up to SECONDS "
                                f"(default {PAIR_WAIT_DEFAULT_SECONDS}) until it moves to the next stage")
    pair_mode.add_argument("--code", help="older PacePal faces only: the 8-character code the watch shows")
    pair_mode.add_argument("--new", action="store_true", help="discard a code still waiting for the watch and get a new one")
    pair_cmd.add_argument("--print-token", action="store_true",
                          help="also return the token, for a host that keeps no files between runs to store in its "
                               "Secrets as WRIST_BRIDGE_TOKEN (never show it in chat)")
    pair_cmd.add_argument("--bridge-url", help=f"Wrist Bridge base URL (default {DEFAULT_BRIDGE_URL}, or WRIST_BRIDGE_URL)")
    pair_cmd.add_argument("--token-file", help=f"where to save the claimed token (mode 600; default {DEFAULT_BRIDGE_TOKEN_FILE})")
    pair_cmd.add_argument("--tz", help="IANA timezone of the user for the setup card's sync estimate (or GARMIN_BRIEF_TZ; default UTC)")
    pair_cmd.add_argument("--now", help="pretend the local time is this ISO datetime (testing)")
    pair_cmd.add_argument("--lang", help="setup card language override: en, zht, zhs (default: follow watch_lang)")
    pair_cmd.add_argument("--host", choices=AGENT_HOSTS,
                          help=f"which assistant runs this copy; saved to {state.DEFAULT_AGENT_HOST_FILE} "
                               "and sent to Wrist Bridge as the only identifying detail (or PACEPAL_AGENT_HOST)")

    coach_cmd = sub.add_parser("coach")
    coach_sub = coach_cmd.add_subparsers(dest="coach_command", required=True)
    c_hist = coach_sub.add_parser("history")
    c_hist.add_argument("--days", type=int, default=28, help="days of training history to aggregate (7-84, default 28)")
    c_hist.add_argument("--tz", help="IANA timezone of the user, e.g. Asia/Taipei (or GARMIN_BRIEF_TZ)")
    c_hist.add_argument("--key-file", help=f"file holding only the key (default {DEFAULT_KEY_FILE})")
    c_hist.add_argument("--now", help="pretend the local time is this ISO datetime (testing)")

    c_rec = coach_sub.add_parser("reconcile")
    c_rec.add_argument("--plan", help="path to coach plan.json (or GARMIN_COACH_PLAN)")
    c_rec.add_argument("--days", type=int, default=14, help="minimum lookback days when fetching activities (default 14)")
    c_rec.add_argument("--tz", help="IANA timezone of the user, e.g. Asia/Taipei (or GARMIN_BRIEF_TZ)")
    c_rec.add_argument("--key-file", help=f"file holding only the key (default {DEFAULT_KEY_FILE})")
    c_rec.add_argument("--now", help="pretend the local time is this ISO datetime (testing)")

    c_val = coach_sub.add_parser("validate")
    c_val.add_argument("--plan", help="path to coach plan.json (or GARMIN_COACH_PLAN)")

    journal_cmd = sub.add_parser("journal")
    j_sub = journal_cmd.add_subparsers(dest="journal_command", required=True)
    j_lib = j_sub.add_parser("library")
    j_lib.add_argument("--lang", help="zht, zhs or en (default zht)")
    for name in ("validate", "today", "record", "review"):
        jc = j_sub.add_parser(name)
        jc.add_argument("--journal", help="path to the personal journal.json (or GARMIN_BRIEF_JOURNAL; default: library defaults)")
        if name != "validate":
            jc.add_argument("--tz", help="IANA timezone of the user, e.g. Asia/Taipei (or GARMIN_BRIEF_TZ)")
            jc.add_argument("--now", help="pretend the local time is this ISO datetime (testing)")
    j_sub.choices["today"].add_argument("--date", help="past question-set anchor date YYYY-MM-DD (default yesterday)")
    j_sub.choices["today"].add_argument("--force", action="store_true", help="print the set even if this date is already answered")
    j_sub.choices["record"].add_argument("--set-digest", help="fingerprint returned by today; reject if the set changed")
    j_sub.choices["record"].add_argument("--date", help="day the answers describe, YYYY-MM-DD (default yesterday)")
    j_sub.choices["record"].add_argument("--answer", action="append", default=[], help="one answer as id=value; repeat per question")
    j_sub.choices["record"].add_argument("--note", help=f"free-text note, up to {journal.MAX_NOTE_CHARS} characters")
    j_sub.choices["review"].add_argument("--days", type=int, default=journal.INSIGHT_WINDOW_DAYS, help="window in days (7-365, default 90)")
    return parser.parse_args(argv)

def run(args, garmin_factory=None, bridge_factory=None, opener=None):
    if args.command == "onboarding":
        return run_onboarding(args, garmin_factory=garmin_factory, bridge_factory=bridge_factory, opener=opener)
    if args.command == "setup":
        result = run_setup(args, garmin_factory=garmin_factory)
        mark_onboarding(setup_saved_on=parse_now(args.now, timezone_or_utc(result["config"]["timezone"])).date().isoformat())
        return result
    if args.command == "run":
        result = run_slot(args, garmin_factory=garmin_factory, bridge_factory=bridge_factory)
        if getattr(args, "trigger", None):
            # Host jobs always pass --trigger; a completed one proves the schedule runs on its own.
            mark_onboarding(auto_run_at=int(time.time()))
        return result
    if args.command == "teardown":
        return run_teardown(args, bridge_factory=bridge_factory)
    if args.command == "services":
        try:
            return services.run(args, state_dir() / "services.json", write_private, timezone)
        except (OSError, ValueError) as err:
            raise Outcome(EXIT_CONFIG, "error", str(err)) from None
    if args.command == "wake":
        return configure_wake(args, bridge_factory)
    if args.command == "watch-status":
        tz = timezone(args) if args.tz or os.environ.get("GARMIN_BRIEF_TZ") else dt.timezone.utc
        status = paired_watch_status(make_bridge(args, bridge_factory))
        synced = status.get("last_sync_at")
        return {
            "kind": "watch_status",
            "paired": True,
            "watch_linked": onboarding.watch_linked(status),
            **wake_status_fields(status),
            **(watch_receipts(status) if args.receipts else {}),
            "app_version": status.get("app_version"),
            "last_sync_at": synced,
            "last_sync_local": dt.datetime.fromtimestamp(synced, tz).isoformat() if synced is not None else None,
        }
    if args.command == "pair" and not args.code:
        return run_pair(args, opener=opener or urllib.request.urlopen, bridge_factory=bridge_factory)
    if args.command == "pair":
        url = bridge_url_only(args)
        token = claim_pairing_code(url, args.code, opener=opener or urllib.request.urlopen,
                                   user_agent=bridge_user_agent(args))
        previous = unpair_previous(url, previous_token(args), token, opener=opener or urllib.request.urlopen,
                                   user_agent=bridge_user_agent(args))
        saved_path = write_private_text(bridge_token_file(args), token)
        setup_card_file(args).unlink(missing_ok=True)
        pending_token_file(args).unlink(missing_ok=True)
        mark_onboarding(reset=("paired_at", "test_card_ver", "test_card_seen_at", "first_card_seen_at"),
                        paired_at=int(time.time()))
        result = {
            "kind": "pair",
            "status": "paired",
            "bridge_url": url,
            "token_file": str(saved_path),
            "token_persistence": PAIR_PERSISTENCE_NOTE,
        }
        if previous is not None:
            result["previous_pairing"] = previous
        if getattr(args, "host", None):
            write_private_text(state.DEFAULT_AGENT_HOST_FILE, args.host)
            result["agent_host"] = args.host
        # The pairing is already claimed and saved; a failed setup card must not hide that.
        try:
            tz = pair_timezone(args)
            bridge = bridge_factory() if bridge_factory is not None else BridgeClient(url, token)
            setup = send_setup_card(bridge, parse_now(getattr(args, "now", None), tz), args)
        except Outcome as err:
            result.update({
                "setup_card": "failed",
                "setup_card_error": err.reason,
                "next_step": "Run `python3 scripts/brief.py check --bridge` to send the setup card before any other step.",
            })
            return result
        linked = onboarding.watch_linked(setup.pop("bridge_status", None))
        mark_onboarding(reset=("test_card_ver",), test_card_ver=setup["test_card_ver"])
        result.update({"setup_card": "sent", **setup, "watch_linked": linked,
                       "next_step": PAIR_NEXT_STEP.format(headline=setup["test_card_headline"])})
        return result
    if args.command == "coach":
        return run_coach(args, garmin_factory=garmin_factory)
    if args.command == "journal":
        try:
            return run_journal(args)
        except (journal.JournalError, OSError, UnicodeError) as err:
            raise Outcome(EXIT_CONFIG, "invalid_journal", str(err)) from None
    tz = timezone(args)
    now = parse_now(args.now, tz)
    if args.command == "check":
        fixture = os.environ.get("GARMIN_BRIEF_FIXTURE", "").strip()
        token = None
        if fixture:
            FixtureGarmin.from_path(fixture)
            key_source = "fixture"
        else:
            key_source = "env" if os.environ.get("GARMIN_PERSONAL_API_KEY", "").strip() else "file"
            # One real token exchange proves Garmin accepts the key; it also refreshes the token cache.
            token = bearer_token(api_key(args.key_file), opener=opener or urllib.request.urlopen, force=True)
        cached = {}
        state_path = None
        try:
            state_path = str(state_dir())
            cached = read_json(pathlib.Path(state_path) / "token.json") or {}
        except OSError:
            pass
        expires_at = jwt_expiry(token) if token else cached.get("expires_at", 0)
        result = {
            "kind": "check",
            "status": "ok",
            "timezone": str(tz),
            "key_source": key_source,
            "state_dir": state_path,
            "token_cached_hours_left": round(max(0, expires_at - time.time()) / 3600, 1),
        }
        if token or fixture:
            if token:
                result["key_verified"] = True
            mark_onboarding(garmin_verified_at=int(time.time()))
        if args.bridge:
            result.update(send_setup_card(make_bridge(args, bridge_factory), now, args))
            mark_onboarding(reset=("test_card_ver",), test_card_ver=result["test_card_ver"])
        return result

    if getattr(args, "withdraw", False):
        if (not args.post or args.preview or args.coach_detail or getattr(args, "hold", False)
                or getattr(args, "activity_id", None) is not None):
            raise Outcome(EXIT_CONFIG, "error", "--withdraw requires a separate final --post")
    if args.command == "morning":
        if args.full and not args.preview:
            raise Outcome(EXIT_CONFIG, "error", "--full requires morning --preview")
        if args.recovery_score is not None and not 0 <= args.recovery_score <= 100:
            raise Outcome(EXIT_CONFIG, "error", "--recovery-score must be between 0 and 100")
        if args.target_load is not None and not 0 <= args.target_load[0] <= args.target_load[1] <= 9999:
            raise Outcome(EXIT_CONFIG, "error", "--target-load requires an ordered range from 0 to 9999")
        if args.suggest is not None:
            if args.sub is not None:
                raise Outcome(EXIT_CONFIG, "error", "use either --sub or --suggest for the watch card's second line")
            activity_text, minutes = args.suggest[0].strip(), args.suggest[1].strip()
            span = SUGGEST_MINUTES.fullmatch(minutes)
            if not span or not 1 <= int(span[1]) <= int(span[2] or span[1]) <= 600:
                raise Outcome(EXIT_CONFIG, "error", "--suggest MINUTES must be N or LOW-HIGH between 1 and 600")
            if (not activity_text or not coach.is_printable_watch_text(activity_text)
                    or len(suggestion_sub(activity_text, minutes, "en")) > MAX_SUB):
                raise Outcome(EXIT_CONFIG, "error",
                              f"--suggest ACTIVITY and MINUTES must fit {MAX_SUB} printable BMP characters with the unit")
        if (args.recovery_score is not None or args.target_load is not None or args.suggest is not None
                or args.state is not None or args.headline is not None or args.sub is not None) and not args.coach_detail:
            raise Outcome(EXIT_CONFIG, "error", "publish score, state, headline, subtitle, and suggestion alongside the agent's final --coach-detail")
        for name, text, limit in (("--coach-detail", args.coach_detail, MAX_DETAIL),
                                  ("--coach-plan", args.coach_plan, MAX_PLAN),
                                  ("--headline", args.headline, MAX_HEADLINE),
                                  ("--sub", args.sub, MAX_SUB)):
            if text is not None and (not text.strip() or len(text.strip()) > limit
                                     or not coach.is_printable_watch_text(text)):
                raise Outcome(EXIT_CONFIG, "error", f"{name} requires 1–{limit} printable BMP characters")
            if text is not None and name in ("--coach-detail", "--coach-plan"):
                over = coach.reader_limit_error(name, text)
                if over:
                    raise Outcome(EXIT_CONFIG, "error", over)
            if text is not None and name in ("--headline", "--sub"):
                over = coach.face_line_error(name, text, limit)
                if over:
                    raise Outcome(EXIT_CONFIG, "error", over)
        if args.coach_detail is not None and (not args.post or args.hold or args.preview or args.text):
            raise Outcome(EXIT_CONFIG, "error", "--coach-detail requires a final morning --post")
        # The agent writes both face lines itself; the script never fills them from the detail.
        if args.coach_detail is not None and args.sub is None and args.suggest is None:
            raise Outcome(EXIT_CONFIG, "error",
                          "morning --post needs the face's second line: --sub TEXT or --suggest ACTIVITY MINUTES")
        if (args.coach_detail is not None and not args.refresh and args.headline is None
                and args.recovery_score is None):
            raise Outcome(EXIT_CONFIG, "error",
                          "morning --post needs the face headline: --headline TEXT (today's conclusion) "
                          "or --recovery-score N")
        if args.coach_plan is not None and not args.coach_detail:
            raise Outcome(EXIT_CONFIG, "error", "--coach-plan requires --coach-detail")
    if args.command == "activity" and args.coach_plan is not None:
        if not args.coach_detail:
            raise Outcome(EXIT_CONFIG, "error", "--coach-plan requires a final --coach-detail")
        if (not args.coach_plan.strip() or len(args.coach_plan.strip()) > MAX_PLAN
                or not coach.is_printable_watch_text(args.coach_plan)):
            raise Outcome(EXIT_CONFIG, "error", "--coach-plan requires 1–72 printable BMP characters including the label and time")
        over = coach.reader_limit_error("--coach-plan", args.coach_plan)
        if over:
            raise Outcome(EXIT_CONFIG, "error", over)
    if args.command == "activity" and args.night_action and not args.coach_detail:
        raise Outcome(EXIT_CONFIG, "error", "--night-action requires a final --coach-detail")
    if args.command == "activity" and args.record_only:
        if not args.post or not args.activity_id or args.preview or args.withdraw or args.coach_detail is not None:
            raise Outcome(EXIT_CONFIG, "error", "--record-only requires --post and --activity-id as a separate final action")
    if args.command == "activity" and (args.preview or args.activity_id is not None or args.coach_detail is not None):
        if args.force or args.text:
            raise Outcome(EXIT_CONFIG, "error", "activity review cannot use --force or --text")
        if args.activity_id is not None and not re.fullmatch(r"[1-9][0-9]*", args.activity_id):
            raise Outcome(EXIT_CONFIG, "error", "--activity-id must be a positive Garmin activity ID")
        if args.coach_detail is not None:
            detail = args.coach_detail.strip()
            if args.preview or not args.post or not args.activity_id:
                raise Outcome(EXIT_CONFIG, "error", "--coach-detail requires --activity-id and a final post")
            if not detail or len(detail) > MAX_DETAIL or not coach.is_printable_watch_text(args.coach_detail):
                raise Outcome(EXIT_CONFIG, "error", "--coach-detail requires 1–120 printable BMP characters")
            over = coach.reader_limit_error("--coach-detail", detail)
            if over:
                raise Outcome(EXIT_CONFIG, "error", over)
    if args.command == "morning" and args.refresh:
        if args.preview or args.full or args.hold or args.withdraw or args.force or args.text:
            raise Outcome(EXIT_CONFIG, "error",
                          "--refresh cannot be combined with --preview, --hold, --withdraw, --force or --text")
        if args.post and not args.coach_detail:
            raise Outcome(EXIT_CONFIG, "error", "morning --refresh --post requires the revised --coach-detail")
        return run_refresh(args, tz, now, garmin_factory=garmin_factory, bridge_factory=bridge_factory)
    if args.command == "morning" and args.preview:
        if args.post or args.hold or args.force:
            raise Outcome(EXIT_CONFIG, "error", "--preview cannot be combined with --post, --hold or --force")
        garmin = make_garmin(args, garmin_factory)
        facts = morning(garmin, tz, now, {}, force=True)
        facts["planned_sessions"] = coach.find_today_sessions(load_optional_plan(args), facts["date"])
        j_signals = optional_journal_signals(args, now.date())
        if j_signals is not None:
            facts["journal_signals"] = j_signals
        mark_onboarding(first_summary_at=int(time.time()))
        return facts
    if args.command == "bedtime" and args.preview:
        if args.post or args.force:
            raise Outcome(EXIT_CONFIG, "error", "bedtime preview cannot publish or replace a card")
        return bedtime(make_garmin(args, garmin_factory), tz, now, args.wake, args.buffer,
                       args.lead, {}, force=False, post=True)
    if getattr(args, "hold", False) and not args.post:
        raise Outcome(EXIT_CONFIG, "error", "--hold requires morning --post")
    if getattr(args, "post", False):
        return run_post(args, tz, now, garmin_factory=garmin_factory, bridge_factory=bridge_factory)

    return run_local(args, tz, now, garmin_factory=garmin_factory)


def main(argv=None, garmin_factory=None, bridge_factory=None, opener=None):
    args = parse_args(sys.argv[1:] if argv is None else argv)
    try:
        facts = run(args, garmin_factory=garmin_factory, bridge_factory=bridge_factory, opener=opener)
    except Outcome as outcome:
        if (outcome.report and opener is None and bridge_factory is None and garmin_factory is None
                and uses_bridge(args)):
            report_failure(args, outcome.report)
        print(json.dumps({"status": outcome.status, "reason": outcome.reason, **outcome.details}, ensure_ascii=False))
        return outcome.code
    print(render_text(facts) if getattr(args, "text", False) else json.dumps(facts, ensure_ascii=False, indent=2))
    return EXIT_OK
