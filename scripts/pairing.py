"""Watch pairing: the code, the stages a pairing moves through, the setup card and the first cards.

`pair` gets an 8-character code from Wrist Bridge for the user to type into PacePal settings.
`pair --wait` follows the watch through code_issued, watch_claimed, watch_synced and
test_card_seen, and says in ``next`` what to tell the user and what to run. At test_card_seen
it runs the first cards (orchestrator.first_cards) and returns them as ``first_cards``.
"""
from __future__ import annotations

import os
import time
import urllib.request

import errors
import evidence as ev
import onboarding
import orchestrator as orch
import state
from bridge_client import (BridgeClient, bridge_url, is_setup_card, issue_pairing, pairing_progress, slot_card,
                           slot_checked_in)
from cards import build_check_test_card, card_lang, expected_watch_sync_within_min, setup_card_headline
from protocol import SETUP_GUIDE, run_result

WAIT_DEFAULT_SECONDS = 90
POLL_SECONDS = 30
WAIT_MAX_SECONDS = 900
PAIR_COMMAND = "python3 scripts/brief.py pair"
WAIT_COMMAND = "python3 scripts/brief.py pair --wait"

TOKEN_PERSISTENCE = (
    "Every later scheduled run must read this token. Store it in the host's private credential storage "
    "(Secrets or a private file the host keeps between runs). Pairing is only done once a later scheduled "
    "run has reached Wrist Bridge with it."
)
SHOW_CODE = (
    "Show the user the code {code} and these steps, in their language: on the phone open the Connect IQ app "
    "(Garmin Connect has no settings button for Beta apps) → the watch → My Watch Faces → PacePal → Settings; "
    "turn on Agent Mode, type the 8 characters into the pairing code field and tap Save. PacePal must be the "
    "current watch face. The code works once and expires in {minutes} minutes. After Save the watch connects "
    "within about 5 minutes and the face shows Updating until then."
)
CODE_PENDING = (
    "A code from an earlier `pair` is still waiting for the watch; it was not replaced, because the user may "
    "already have typed it in. Run `pair --new` only if the user never saved that code or no longer has it."
)
WATCH_SYNC_MINUTES = onboarding.WATCH_SYNC_MINUTES
# After this long without the first sync, waiting longer will not help: the user checks the phone link.
SYNC_OVERDUE_MINUTES = 10
STAGE_SAY = {
    "code_issued": "The watch has not claimed the code yet. After the user taps Save it connects within about "
                   "{wait} minutes. Check the user saved the code in PacePal settings and that PacePal is the "
                   "current face.",
    "expired": "The code expired before the watch claimed it.",
    "watch_claimed": "The watch accepted the code. Its first sync comes in about {wait} minutes: a watch face "
                     "may sync only once every 5 minutes, so pressing the face does not speed it up. Until then "
                     "the face shows Updating, and PacePal settings on the phone show Paired only after that "
                     "sync. Ask the user to keep the phone near the watch.",
    "watch_synced": "The watch has synced. Ask the user to check that PacePal settings on their phone now read "
                    "Paired, hold the center of the PacePal face and tell you when {headline} appears. Send no "
                    "health data before they confirm.",
    "test_card_seen": "The watch has shown {headline}. Pairing is done.",
}
SETUP_CARD_ON_WATCH = " {headline} is already on the watch."
SETUP_CARD_NEXT_SYNC = " If it is not there yet, it comes with the next sync, within about {wait} minutes."
SYNC_OVERDUE = (
    " The watch has not synced in the {since} minutes since it claimed the code. It reaches the internet "
    "through the phone: ask the user to open the Garmin Connect app with Bluetooth on, keep PacePal as the "
    "current face and update PacePal in Connect IQ if an update is offered."
)


def minutes_since_claim():
    """Whole minutes since this copy saw the watch claim its code, or None when unknown."""
    try:
        paired_at = onboarding.load_marks(state.state_dir()).get("paired_at")
    except OSError:
        return None
    return int(max(0, time.time() - paired_at) // 60) if type(paired_at) is int else None


def expected_wait(stage, details, now):
    """(minutes the watch still needs, minutes since the claim when the first sync is overdue, else None)."""
    if stage == "code_issued":
        return WATCH_SYNC_MINUTES, None
    if stage == "watch_synced":
        if details.get("setup_card_on_watch"):
            return 0, None
        return expected_watch_sync_within_min(now, details.get("last_sync_at")), None
    if stage != "watch_claimed":
        return None, None
    since = minutes_since_claim()
    if since is None:
        return WATCH_SYNC_MINUTES, None
    if since >= SYNC_OVERDUE_MINUTES:
        return WATCH_SYNC_MINUTES, since
    return max(1, WATCH_SYNC_MINUTES - since), None


def nxt(say, command=None, *, when="now"):
    """What the agent does next: tell the user `say`, then run `command` (when: now, or after the user confirms)."""
    return {"say": say, "command": command, "run": when if command else None, "guide": SETUP_GUIDE}


def send_setup_card(bridge, now, lang=None):
    """Write the SETUP OK card so a new pairing shows its first card on the next watch sync."""
    status = bridge.status()
    today = now.date().isoformat()
    day = slot_card(status, "day", today)
    day_done = (day is not None and not is_setup_card(day)) or slot_checked_in(status, "day", today)
    wait_min = expected_watch_sync_within_min(now, status.get("last_sync_at"))
    lang = card_lang(lang, status)
    card = build_check_test_card(today, lang=lang, expires_in_min=max(40, wait_min + 20))
    result = bridge.put_card("day", card)
    if type(result.get("ver")) is not int:
        raise errors.BriefError(errors.TRANSIENT, "Wrist Bridge did not confirm the setup card")
    # A real workout card later today must not be skipped because of this test card.
    if not day_done:
        bridge.check_in("day", today, "not_synced", "setup_test")
    return status, {"last_sync_at": status.get("last_sync_at"), "watch_lang": status.get("watch_lang"),
                    "card_lang": lang, "test_card_ver": result["ver"], "test_card_headline": card["headline"],
                    "test_card_expires_in_min": card["expires_in_min"], "expected_watch_sync_within_min": wait_min}


def _unpair_previous(url, old_token, new_token, opener):
    """Delete the pairing an older token belongs to once a new one replaces it; None when there was none.

    Deleting the watch face never tells Bridge, so the old pairing would keep its cards until the
    inactivity sweep."""
    if not old_token or old_token == new_token:
        return None
    try:
        BridgeClient(url, old_token, opener=opener).unpair()
    except errors.BriefError as err:
        return "already_removed" if err.kind == errors.AUTH else "remove_failed"
    return "removed"


def _stage(conn, now, lang, bridge_factory):
    """(stage, details): read the pairing, move the token over once claimed and send the setup card once."""
    url, token_file = conn["url"], conn["token_file"]
    pending = state.pending_token_file(token_file)
    token = state.read_private_text(pending)
    from_env = False
    if not token and not state.read_private_text(state.bridge_token_file(token_file)):
        # A host that keeps no files stored the token from `pair --print-token` in its Secrets.
        token = os.environ.get("WRIST_BRIDGE_TOKEN", "").strip()
        from_env = bool(token)
    details = {}
    if token:
        progress = pairing_progress(url, token, opener=conn["opener"])
        stage = progress["stage"]
        if stage in ("code_issued", "expired", "unknown") and not (from_env and stage == "unknown"):
            if stage == "code_issued":
                details["expires_in_min"] = max(0, -(-int(progress.get("expires_in") or 0) // 60))
                return stage, details
            if not from_env:
                pending.unlink(missing_ok=True)
            return "expired", details
        if not from_env:
            old = (state.read_private_text(state.bridge_token_file(token_file))
                   or os.environ.get("WRIST_BRIDGE_TOKEN", "").strip())
            previous = _unpair_previous(url, old, token, conn["opener"])
            if previous is not None:
                details["previous_pairing"] = previous
            saved = state.write_private_text(state.bridge_token_file(token_file), token)
            pending.unlink(missing_ok=True)
            state.setup_card_file(token_file).unlink(missing_ok=True)
            state.mark_onboarding(reset=("paired_at", "test_card_ver", "test_card_seen_at", "first_card_seen_at"),
                                  paired_at=int(time.time()))
            details["token_file"] = str(saved)
        details["token_persistence"] = TOKEN_PERSISTENCE
    else:
        token = state.read_private_text(state.bridge_token_file(token_file))
        if not token:
            raise errors.BriefError(errors.CONFIG, f"no pairing in progress: run `{PAIR_COMMAND}` for a code")
    bridge = bridge_factory() if bridge_factory is not None else BridgeClient(url, token, opener=conn["opener"])
    status = bridge.status()
    stage = "watch_synced" if status.get("last_sync_at") is not None else "watch_claimed"
    details.update(last_sync_at=status.get("last_sync_at"), watch_lang=status.get("watch_lang"),
                   app_version=status.get("app_version"))
    ver_file = state.setup_card_file(token_file)
    ver = state.read_private_text(ver_file)
    if not ver.isdigit():
        try:
            _, setup = send_setup_card(bridge, now, lang)
        except errors.BriefError as err:
            details.update(setup_card="failed", setup_card_error=err.message)
            return stage, details
        state.write_private_text(ver_file, str(setup["test_card_ver"]))
        state.mark_onboarding(reset=("test_card_ver",), test_card_ver=setup["test_card_ver"])
        details.update(setup_card="sent", **setup)
        return stage, details
    day = status["cards"].get("day") or {}
    details["test_card_ver"] = int(ver)
    synced = status.get("last_sync_at")
    details["setup_card_on_watch"] = (day.get("ver") == int(ver) and type(synced) is int
                                      and type(day.get("show_at")) is int and synced >= day["show_at"])
    if day.get("ver") == int(ver) and type(day.get("views")) is int and day["views"] > 0:
        stage = "test_card_seen"
    details["test_card_headline"] = setup_card_headline(card_lang(lang, status))
    return stage, details


def issue(conn, *, host=None, new=False, print_token=False, lang=None, bridge_factory=None, now=None):
    """`pair`: a new code, or the code still waiting for the watch."""
    if host:
        state.write_private_text(state.DEFAULT_AGENT_HOST_FILE, host)
    pending = state.pending_token_file(conn["token_file"])
    if not new and state.read_private_text(pending):
        progress = pairing_progress(conn["url"], state.read_private_text(pending), opener=conn["opener"])
        if progress["stage"] == "code_issued":
            minutes = max(0, -(-int(progress.get("expires_in") or 0) // 60))
            return {"kind": "pair", "status": "code_pending", "stage": "code_issued", "paired": False,
                    "bridge_url": conn["url"], "expires_in_min": minutes,
                    "next": nxt(CODE_PENDING, WAIT_COMMAND)}
        if progress["stage"] in ("watch_claimed", "watch_synced"):
            return wait(conn, 0, lang=lang, bridge_factory=bridge_factory, now=now)
        pending.unlink(missing_ok=True)
    code, token, expires = issue_pairing(conn["url"], opener=conn["opener"])
    state.write_private_text(pending, token)
    minutes = max(1, expires // 60)
    result = {"kind": "pair", "status": "code_issued", "stage": "code_issued", "code": code,
              "expires_in_min": minutes, "paired": False, "bridge_url": conn["url"],
              "next": nxt(SHOW_CODE.format(code=code, minutes=minutes), WAIT_COMMAND)}
    if print_token:
        result.update(token=token, token_persistence=TOKEN_PERSISTENCE)
    if host:
        result["agent_host"] = host
    return result


def wait(conn, seconds, *, tz_name=None, plan=None, lang=None, key_file=None, now=None, garmin_factory=None,
         bridge_factory=None, sleep=time.sleep, clock=time.monotonic):
    """`pair --wait`: follow the pairing until its stage moves, at most `seconds`."""
    tz = ev.timezone_or_utc(tz_name)
    when = ev.parse_now(now, tz)
    deadline = clock() + max(0, min(int(seconds), WAIT_MAX_SECONDS))
    stage, details = _stage(conn, when, lang, bridge_factory)
    start = stage
    while stage == start and stage not in ("expired", "test_card_seen") and clock() + POLL_SECONDS <= deadline:
        sleep(POLL_SECONDS)
        stage, more = _stage(conn, when, lang, bridge_factory)
        details.update(more)
    if stage != "code_issued":
        details.pop("expires_in_min", None)
    headline = details.get("test_card_headline") or setup_card_headline(lang or "en")
    wait_min, overdue_since = expected_wait(stage, details, when)
    say = STAGE_SAY[stage].format(headline=headline, wait=wait_min)
    if stage == "watch_synced":
        say += (SETUP_CARD_ON_WATCH if wait_min == 0 else SETUP_CARD_NEXT_SYNC).format(headline=headline,
                                                                                      wait=wait_min)
    if overdue_since is not None:
        say += SYNC_OVERDUE.format(since=overdue_since)
    if stage == "expired":
        step = nxt(say, PAIR_COMMAND)
    elif stage == "watch_synced":
        step = nxt(say, WAIT_COMMAND, when="after_user_confirms")
    elif stage == "test_card_seen":
        step = nxt(say)
    else:
        step = nxt(say, WAIT_COMMAND)
    if details.get("setup_card") == "failed":
        step["say"] += " The SETUP OK card was not sent; the next `pair --wait` retries it."
        step.update(command=WAIT_COMMAND, run="now")
    result = {"kind": "pair", "status": stage, "stage": stage, "bridge_url": conn["url"], **details,
              "paired": stage in ("watch_synced", "test_card_seen"), "next": step}
    if wait_min is not None:
        result["wait_min"] = wait_min
    if stage == "test_card_seen":
        result["first_cards"] = first_cards(conn, tz_name, plan, lang, key_file, now, garmin_factory,
                                            bridge_factory)
        if result["first_cards"].get("status") == "needs_agent":
            step["say"] += " Handle the tasks in first_cards; each names its guide and submit command."
    return result


def first_cards(conn, tz_name, plan, lang, key_file, now, garmin_factory, bridge_factory):
    """Today's first cards for a new pairing, or why they could not run yet."""
    if not (tz_name or os.environ.get("GARMIN_BRIEF_TZ", "").strip()):
        return {"status": "skipped", "reason": "no timezone: run `pair --wait --tz <IANA name>` for today's "
                "first cards, or let the first scheduled run send them"}
    options = orch.Options(channel="watch", tz=tz_name, plan=plan, lang=lang, key_file=key_file,
                           bridge_url=conn["url"], token_file=conn["token_file"])
    try:
        ctx = orch.Context(options, now, garmin_factory=garmin_factory, bridge_factory=bridge_factory)
        return run_result("pair --wait", orch.first_cards(ctx))
    except errors.BriefError as err:
        return err.payload()


def connection(url=None, token_file=None, opener=None):
    return {"url": bridge_url(url), "token_file": token_file, "opener": opener or urllib.request.urlopen}


def remove_pairing(url=None, token_file=None, bridge_factory=None):
    """Unpair on Bridge and delete this machine's pairing files and setup marks; the Garmin key stays.

    Every local token is tried: the Secrets token, the token file and a pending token the watch may
    already have claimed can belong to different pairings."""
    tokens = []
    for token in (os.environ.get("WRIST_BRIDGE_TOKEN", "").strip(),
                  state.read_private_text(state.bridge_token_file(token_file)),
                  state.read_private_text(state.pending_token_file(token_file))):
        if token and token not in tokens:
            tokens.append(token)
    pairing = "no_token"
    if tokens:
        try:
            base = bridge_url(url)
        except errors.BriefError as err:
            return {"pairing": "remove_failed", "local_files_removed": [], "pairing_error": err.message}
        pairing = "already_removed"
        for token in tokens:
            client = bridge_factory() if bridge_factory is not None else BridgeClient(base, token)
            try:
                client.unpair()
                pairing = "removed"
            except errors.BriefError as err:
                if err.kind != errors.AUTH:
                    # Keep the local tokens so a later `teardown --all` can retry the unpair.
                    return {"pairing": "remove_failed", "local_files_removed": [], "pairing_error": err.message}
    removed = []
    for path in (state.bridge_token_file(token_file), state.pending_token_file(token_file),
                 state.setup_card_file(token_file), state.state_dir() / onboarding.MARKS_FILE):
        if path.exists():
            path.unlink()
            removed.append(path.name)
    out = {"pairing": pairing, "local_files_removed": removed}
    if os.environ.get("WRIST_BRIDGE_TOKEN", "").strip():
        out["secret_to_remove"] = "WRIST_BRIDGE_TOKEN"
    return out
