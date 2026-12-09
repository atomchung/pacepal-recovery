"""Watch pairing: pairing codes, the stages a pairing moves through and the setup card."""
from __future__ import annotations

import state

import datetime as dt
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import onboarding
from errors import EXIT_CONFIG, EXIT_NETWORK, EXIT_REFUSED, Outcome
from state import _read_private, bridge_token_file, mark_onboarding, pending_token_file, setup_card_file, state_dir, write_private_text
from evidence import parse_now, timezone
from cards import build_check_test_card, expected_watch_sync_within_min, extract_ver, resolve_card_lang, setup_card_headline
from bridge_client import BridgeClient, _bridge_json, bridge_slot_done, bridge_url_only, bridge_user_agent, paired_watch_status, previous_token, unpair_previous


PAIR_WAIT_DEFAULT_SECONDS = 90

PAIR_POLL_SECONDS = 30

PAIR_STAGES = ("code_issued", "watch_claimed", "watch_synced", "test_card_seen")

PAIR_CODE_NEXT_STEP = (
    "Show the user the code {code} and these steps, in their language: on the phone open the Connect IQ app "
    "(Garmin Connect has no settings button for Beta apps) → the watch → My Watch Faces → PacePal → Settings; "
    "turn on Agent Mode, type the 8 characters into the pairing code field and tap Save. PacePal must be the "
    "current watch face. The code works once and expires in {minutes} minutes. Then run "
    "`brief.py pair --wait` and tell the user each stage it reports."
)

PAIR_CODE_PENDING_NEXT_STEP = (
    "A code from an earlier `pair` is still waiting for the watch; it was not replaced, because the user may "
    "already have typed it in. Run `brief.py pair --wait`. Run `brief.py pair --new` only if the user never "
    "saved that code or no longer has it."
)

PAIR_STAGE_NEXT_STEP = {
    "code_issued": "The watch has not claimed the code yet. Check the user saved the code in PacePal settings and "
                   "that PacePal is the current face; the watch connects within about 5 minutes. Run "
                   "`brief.py pair --wait` again.",
    "expired": "The code expired before the watch claimed it. Run `brief.py pair` for a new code.",
    "watch_claimed": "The watch accepted the code. Pairing is not done until the watch syncs: ask the user to keep "
                     "the phone near the watch, then run `brief.py pair --wait` again.",
    "watch_synced": "The watch has synced. Ask the user to check that PacePal settings on their own phone now "
                    "read Paired, hold the center of the PacePal face and tell you when {headline} appears; then "
                    "run `brief.py pair --wait` to confirm. Send no health data before they confirm.",
    "test_card_seen": "The watch has shown {headline}. Setup can continue.",
}

def _pair_stage(args, url, opener, bridge_factory, user_agent):
    """Read the pairing stage, promote the token once claimed and send the setup card once."""
    pending = pending_token_file(args)
    token = _read_private(pending)
    from_env = False
    if not token and not _read_private(bridge_token_file(args)):
        # A host that keeps no files stored the token from `pair --print-token` in its Secrets.
        token = os.environ.get("WRIST_BRIDGE_TOKEN", "").strip()
        from_env = bool(token)
    result = {}
    if from_env:
        try:
            progress = _bridge_json(url + "/v1/agent/pairing", "GET", token=token, opener=opener,
                                    user_agent=user_agent, what="checking the pairing")
        except Outcome as err:
            if err.code != EXIT_CONFIG:
                raise
            progress = {}  # Bridge has dropped the code row: the pairing is older than the code.
        if progress.get("stage") in ("code_issued", "expired"):
            if progress["stage"] == "code_issued":
                result["expires_in_min"] = max(0, -(-int(progress.get("expires_in") or 0) // 60))
            return progress["stage"], result
    elif token:
        progress = _bridge_json(url + "/v1/agent/pairing", "GET", token=token, opener=opener,
                                user_agent=user_agent, what="checking the pairing")
        stage = progress.get("stage")
        if stage not in ("code_issued", "expired", "watch_claimed", "watch_synced"):
            raise Outcome(EXIT_NETWORK, "error", "Wrist Bridge returned an unknown pairing stage")
        if stage in ("code_issued", "expired"):
            if stage == "expired":
                pending.unlink(missing_ok=True)
            else:
                result["expires_in_min"] = max(0, -(-int(progress.get("expires_in") or 0) // 60))
            return stage, result
        previous = unpair_previous(url, previous_token(args), token, opener=opener, user_agent=user_agent)
        if previous is not None:
            result["previous_pairing"] = previous
        saved = write_private_text(bridge_token_file(args), token)
        pending.unlink(missing_ok=True)
        setup_card_file(args).unlink(missing_ok=True)
        mark_onboarding(reset=("paired_at", "test_card_ver", "test_card_seen_at", "first_card_seen_at"),
                        paired_at=int(time.time()))
        result.update({"token_file": str(saved), "token_persistence": PAIR_PERSISTENCE_NOTE})
    else:
        token = _read_private(bridge_token_file(args))
        if not token:
            raise Outcome(EXIT_CONFIG, "error", "no pairing in progress: run `brief.py pair` for a code")
    if from_env:
        result["token_persistence"] = PAIR_PERSISTENCE_NOTE
    bridge = bridge_factory() if bridge_factory is not None else BridgeClient(url, token)
    status = paired_watch_status(bridge)
    stage = "watch_synced" if status.get("last_sync_at") is not None else "watch_claimed"
    result.update({"last_sync_at": status.get("last_sync_at"), "watch_lang": status.get("watch_lang"),
                   "app_version": status.get("app_version")})
    card = setup_card_file(args)
    ver = _read_private(card)
    if not ver.isdigit():
        try:
            tz = pair_timezone(args)
            setup = send_setup_card(bridge, parse_now(getattr(args, "now", None), tz), args)
        except Outcome as err:
            result.update({"setup_card": "failed", "setup_card_error": err.reason})
            return stage, result
        write_private_text(card, str(setup["test_card_ver"]))
        for key in ("bridge_status", "paired", "watch_delivery_note"):
            setup.pop(key, None)
        result.update({"setup_card": "sent", **setup})
        return stage, result
    day = ((status.get("cards") or {}).get("day") or {})
    result["test_card_ver"] = int(ver)
    if day.get("ver") == int(ver) and type(day.get("views")) is int and day["views"] > 0:
        stage = "test_card_seen"
    result["test_card_headline"] = setup_card_headline(resolve_card_lang(args, status))
    return stage, result

def run_pair(args, *, opener=urllib.request.urlopen, bridge_factory=None, sleep=time.sleep, clock=time.monotonic):
    """`pair` asks Wrist Bridge for a code; `pair --wait` follows the watch until the next stage."""
    url = bridge_url_only(args)
    user_agent = bridge_user_agent(args)
    if getattr(args, "host", None):
        write_private_text(state.DEFAULT_AGENT_HOST_FILE, args.host)
    first = None
    if args.wait is None and not getattr(args, "new", False) and _read_private(pending_token_file(args)):
        # A code from an earlier `pair` may already be typed into the watch: follow it, do not replace it.
        try:
            stage, details = _pair_stage(args, url, opener, bridge_factory, user_agent)
        except Outcome as err:
            if err.code != EXIT_CONFIG:
                raise
            stage, details = "expired", {}
            pending_token_file(args).unlink(missing_ok=True)
        if stage == "code_issued":
            return {"kind": "pair", "status": "code_pending", "stage": stage, "paired": False, "bridge_url": url,
                    **details, "next_step": PAIR_CODE_PENDING_NEXT_STEP}
        if stage != "expired":
            args.wait, first = 0, (stage, details)
    if args.wait is None:
        issued = _bridge_json(url + "/v1/agent/pairings", "POST", opener=opener, user_agent=user_agent,
                              what="requesting a pairing code")
        code, token = str(issued.get("code") or ""), str(issued.get("token") or "")
        if not re.fullmatch(r"[A-Z0-9]{8}", code) or not token:
            raise Outcome(EXIT_NETWORK, "error", "Wrist Bridge returned no usable pairing code")
        write_private_text(pending_token_file(args), token)
        minutes = max(1, int(issued.get("expires_in") or 900) // 60)
        result = {"kind": "pair", "status": "code_issued", "stage": "code_issued", "code": code,
                  "expires_in_min": minutes, "paired": False, "bridge_url": url,
                  "next_step": PAIR_CODE_NEXT_STEP.format(code=code, minutes=minutes)}
        if getattr(args, "print_token", False):
            result.update(token=token, token_persistence=PAIR_PERSISTENCE_NOTE)
        if getattr(args, "host", None):
            result["agent_host"] = args.host
        return result
    deadline = clock() + max(0, min(int(args.wait), 900))
    stage, details = first or _pair_stage(args, url, opener, bridge_factory, user_agent)
    start = stage
    while stage == start and stage not in ("expired", "test_card_seen") and clock() + PAIR_POLL_SECONDS <= deadline:
        sleep(PAIR_POLL_SECONDS)
        stage, more = _pair_stage(args, url, opener, bridge_factory, user_agent)
        details.update(more)
    if stage != "code_issued":
        details.pop("expires_in_min", None)
    headline = details.get("test_card_headline") or setup_card_headline(getattr(args, "lang", None) or "en")
    result = {"kind": "pair", "status": stage, "stage": stage, "bridge_url": url, **details,
              "paired": stage in ("watch_synced", "test_card_seen"),
              "next_step": PAIR_STAGE_NEXT_STEP[stage].format(headline=headline)}
    if details.get("setup_card") == "failed":
        result["next_step"] += " The SETUP OK card was not sent: run `brief.py pair --wait` again to retry it."
    return result

def send_setup_card(bridge, now, args):
    """Write the SETUP OK test card so a new pairing shows its first card on the next watch sync."""
    status_data = paired_watch_status(bridge)
    today_str = now.date().isoformat()
    day_already_done, _ = bridge_slot_done(status_data, "day", today_str)
    last_sync_at = status_data.get("last_sync_at")
    wait_min = expected_watch_sync_within_min(now, last_sync_at)
    card_lang = resolve_card_lang(args, status_data)
    test_card = build_check_test_card(today_str, lang=card_lang, expires_in_min=max(40, wait_min + 20))
    version = extract_ver(bridge.put_card("day", test_card))
    if type(version) is not int or version < 1:
        raise Outcome(EXIT_NETWORK, "error", "Wrist Bridge did not return a valid setup card version")
    # Avoid poisoning today's `day` check-in with result="card" from the setup test card,
    # so a real post-workout `activity --post` later today is never skipped.
    if not day_already_done:
        bridge.check_in("day", today_str, "not_synced", "setup test card")
    expires_min = test_card["expires_in_min"]
    return {
        "bridge_status": status_data,
        "paired": True,
        "last_sync_at": last_sync_at,
        "watch_lang": status_data.get("watch_lang"),
        "card_lang": card_lang,
        "test_card_ver": version,
        "test_card_headline": test_card["headline"],
        "test_card_expires_in_min": expires_min,
        "expected_watch_sync_within_min": wait_min,
        "watch_delivery_note": (
            f"{test_card['headline']} card expires in {expires_min} minutes; "
            f"expect the watch to fetch it within {wait_min} minutes "
            f"(or hold the center of the watch face to trigger a sync within 5 minutes)."
        ),
    }

PAIR_PERSISTENCE_NOTE = (
    "Every later scheduled run must read this token. Store it in the host's private credential "
    "storage (Secrets or a private file the host keeps between runs). Pairing is only done once a "
    "later scheduled run has reached Wrist Bridge with it."
)

PAIR_NEXT_STEP = (
    "Ask the user to hold the center of the PacePal face and confirm it shows the setup card ({headline}). "
    "If the face still shows the pairing code or no card after that sync, the watch did not receive its "
    "credential: have the user turn Agent Mode off and back on in PacePal Settings and run pair with the new code. "
    "Tell the user pairing is done only once `watch_linked` is true or `onboarding` shows the pair step done."
)

def pair_timezone(args):
    """Pairing must not fail for a missing timezone; fall back to UTC for the setup card's sync estimate."""
    if (getattr(args, "tz", None) or os.environ.get("GARMIN_BRIEF_TZ") or "").strip():
        return timezone(args)
    return dt.timezone.utc

def remove_pairing(args, bridge_factory=None):
    """Unpair on Bridge and delete this machine's pairing and setup progress; the Garmin key stays.

    Every local token is tried: the Secrets token, the token file and a pending token the watch
    may already have claimed can belong to different pairings.
    """
    tokens = []
    for token in (os.environ.get("WRIST_BRIDGE_TOKEN", "").strip(), _read_private(bridge_token_file(args)),
                  _read_private(pending_token_file(args))):
        if token and token not in tokens:
            tokens.append(token)
    pairing = "no_token"
    if tokens:
        try:
            url = bridge_url_only(args)
        except Outcome as err:
            return {"pairing": "remove_failed", "local_files_removed": [], "pairing_error": err.reason}
        pairing = "already_removed"
        for token in tokens:
            client = bridge_factory() if bridge_factory is not None else BridgeClient(url, token)
            try:
                client.unpair()
                pairing = "removed"
            except Outcome as err:
                if err.code != EXIT_REFUSED:
                    # Keep the local tokens so a later `teardown --all` can retry the unpair.
                    return {"pairing": "remove_failed", "local_files_removed": [], "pairing_error": err.reason}
    removed = []
    for path in (bridge_token_file(args), pending_token_file(args), setup_card_file(args),
                 state_dir() / onboarding.MARKS_FILE):
        if path.exists():
            path.unlink()
            removed.append(path.name)
    out = {"pairing": pairing, "local_files_removed": removed}
    if os.environ.get("WRIST_BRIDGE_TOKEN", "").strip():
        out["secret_to_remove"] = "WRIST_BRIDGE_TOKEN"
    return out
