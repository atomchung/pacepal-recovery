"""Watch pairing: the code, the stages a pairing moves through, the setup card and the first cards.

`pair` gets a 6-digit code from Wrist Bridge for the user to type into PacePal settings.
`pair --wait` follows the watch through code_issued, watch_claimed, watch_synced and
test_card_seen, and says in ``next`` what to tell the user and what to run. At test_card_seen
it runs the first cards (orchestrator.first_cards) and returns them as ``first_cards``; `setup`
runs them too while first_cards_due says so.
"""
from __future__ import annotations

import hashlib
import os
import time
import urllib.request

import bridge_client
import coach
import errors
import evidence as ev
import limits
import face_update
import onboarding
import orchestrator as orch
import services
import state
from bridge_client import (BridgeClient, agent_host, assistant_name, bridge_url, is_setup_card, issue_pairing,
                           pairing_progress, slot_card, slot_checked_in)
from cards import build_check_test_card, card_lang, expected_watch_sync_within_min, setup_card_headline
from protocol import SETUP_GUIDE, run_result

WAIT_DEFAULT_SECONDS = 90
POLL_SECONDS = 30
WAIT_MAX_SECONDS = limits.PAIRING_CODE_TTL_SECONDS
PAIR_COMMAND = "python3 scripts/brief.py pair"
WAIT_COMMAND = "python3 scripts/brief.py pair --wait"

TOKEN_PERSISTENCE = (
    "Every later scheduled run must read this token. Store it in the host's private credential storage "
    "(Secrets or a private file the host keeps between runs). Pairing is only done once a later scheduled "
    "run has reached Wrist Bridge with it."
)
SHOW_CODE = (
    "Show the user the code {code} and these steps, in their language: on the phone open the Connect IQ app "
    "(not Garmin Connect) → the watch → My Watch Faces → PacePal → Settings; "
    "turn on step 2 (AI Assistant Mode), enter the code exactly as shown in the pairing field and tap Save. "
    "PacePal must be the current watch face. The code works once and expires in {minutes} minutes. After Save "
    "the watch takes the "
    "code within about 5 minutes; until then the face shows its pairing screen. A watch pairs with one assistant "
    "at a time: once it takes this code, an assistant it was paired with before stops sending it cards. Ask them "
    "to keep the code to themselves: the first watch that enters it receives their cards."
)
CODE_PENDING = (
    "A code from an earlier `pair` is still waiting for the watch; it was not replaced, because the user may "
    "already have typed it in. Run `pair --new` only if the user never saved that code or no longer has it."
)
CODE_PENDING_KNOWN = (
    "The code {code} from an earlier `pair` still waits for the watch; it was not replaced, because the user may "
    "already have typed it in. If they have not seen it yet, show it now. " + SHOW_CODE + " Run `pair --new` only "
    "if the user never saved that code or no longer has it."
)
FIRST_READING_SAY = ("Use first_reading for one practical suggestion before the code. "
                     "Explain what matters in plain words.")
WATCH_SYNC_MINUTES = onboarding.WATCH_SYNC_MINUTES
# PhonePairConnected in the face settings is independent of the title on the setup card.
PHONE_CONNECTED = {"en": "Connected", "zht": "連線成功", "zhs": "连接成功", "ja": "接続済み", "fr": "Connecté"}
STAGE_SAY = {
    "code_issued": "The watch has not taken the code yet. After the user taps Save it does within about "
                   "{wait} minutes, while the face shows its pairing screen. Check the user saved the code in "
                   "PacePal settings and that PacePal is the current face.",
    "expired": "The code expired before the watch claimed it.",
    "watch_claimed": "Some watches sync immediately: if the user already sees it, run `pair --wait` again at once. "
                     "If that still says watch_claimed, the watch has not synced. "
                     "Send only the complete reply once, in the user's language. Keep the minutes and exact title.",
    "watch_synced": "The watch has synced. Ask the user to check that PacePal settings on their phone now read "
                    "{connected}, hold the center of the PacePal face and tell you when {headline} appears.",
    "test_card_seen": "The watch has shown {headline}. Pairing is done.",
}
REPLACED_ANOTHER = (" In the same reply, tell the user this watch was paired with {assistant} before: {assistant} "
                    "no longer sends it cards and says so on its next scheduled run.")
REPLACED_SAME = (" In the same reply, tell the user this replaced the watch's earlier pairing, also with {assistant}: "
                 "if another copy of PacePal ran there, it no longer sends cards.")
SETUP_CARD_ON_WATCH = (" {headline} is already on the watch. If the user already said they see it, do not ask again: "
                       "that the watch showed it reaches Wrist Bridge with a later sync. Say the watch is connected, "
                       "go on with the next setup step, and run `pair --wait` again after it.")
SETUP_CARD_NEXT_SYNC = (" If it is not there yet, holding the center asks the watch to fetch it within about "
                        "{wait} minutes; then the user holds the center again.")
SETUP_CARD_FAILED = ("The watch has synced, but the {headline} card was not sent, so there is nothing to look at "
                     "yet. The next `pair --wait` retries it.")
SYNC_OVERDUE = (
    " The watch has not synced in the {since} minutes since it claimed the code. It reaches the internet "
    "through the phone: ask the user to open the Garmin Connect app with Bluetooth on, keep PacePal as the "
    "current face and update PacePal in Connect IQ if an update is offered."
)


CLAIM_REPLY = {
    "zht": ("手錶已收到配對碼，還在等首次同步。請把手機放在手錶附近，等約 {wait} 分鐘，"
            "再長按 PacePal 錶面中央找「{title}」。如果沒看到，請開啟藍牙和 Garmin Connect，"
            "保持 PacePal 為目前錶面，再告訴我，我會重新檢查。"),
    "zhs": ("手表已收到配对码，正在等待首次同步。请把手机放在手表附近，等约 {wait} 分钟，"
            "再长按 PacePal 表盘中央找“{title}”。如果没看到，请打开蓝牙和 Garmin Connect，"
            "保持 PacePal 为当前表盘，再告诉我，我会重新检查。"),
    "en": ("Your watch accepted the code and is waiting for its first sync. Keep your phone nearby "
           "for about {wait} minutes, then hold the center of the PacePal face and look for “{title}”. "
           "If it is missing, turn on Bluetooth, open Garmin Connect with PacePal as the current face "
           "and let me know so I can check again."),
    "fr": ("La montre a accepté le code et attend la première synchronisation. Gardez le téléphone à proximité "
           "pendant environ {wait} minutes, puis appuyez longuement au centre du cadran PacePal pour voir "
           "« {title} ». Si rien ne s’affiche, activez le Bluetooth, ouvrez Garmin Connect, gardez PacePal "
           "comme cadran actif et dites-le-moi pour que je vérifie à nouveau."),
    "ja": ("時計がコードを受け取り、初回の同期を待っています。スマホを近くに置いて約{wait}分待ち、"
           "PacePal の文字盤の中央を長押しして「{title}」を確認してください。表示されない場合は、"
           "PacePal の文字盤のまま Bluetooth をオンにして Garmin Connect を開いてください。"
           "もう一度確認するので、お知らせください。"),
}


def expected_wait(stage, details, now):
    """(minutes the watch still needs, minutes since the claim when the first sync is overdue, else None)."""
    if stage == "code_issued":
        return WATCH_SYNC_MINUTES, None
    if stage == "watch_claimed":
        return onboarding.first_sync_wait(details.get("paired_at"), now.timestamp())
    if stage == "watch_synced" and details.get("setup_card") != "failed":
        # The user holds the face to open the card, which queues a sync if it is not there yet.
        return (0 if details.get("setup_card_on_watch") else WATCH_SYNC_MINUTES), None
    return None, None
FIRST_CARDS_SAY = "Handle the tasks in first_cards; each names its guide and submit command."
FIRST_CARDS_WITH_CODE = ("Submit the first_cards tasks in this turn before showing the code so the first sync "
                         "can fetch today's card. The card is queued until the watch syncs. Never claim it reached the face at code issue. "
                         "Put any caveats before the pairing steps. "
                         "End with the code and ask the user to tell you once they tap Save. "
                         "The final line is that request alone. Move any status note above the steps.")

CODE_PENDING_WITH_CARDS = (
    "Today's first cards now go with the same code. If the user has not seen the code yet, show it to them. "
    + SHOW_CODE)
FIRST_CARDS_LATER = ("Today's first card could not go with this code ({reason}); `pair --wait` prepares it once "
                     "the watch shows its first card.")
FIRST_CARDS_NEED_TZ = ("No timezone is set, so today's first card did not go with this code. Run `pair --tz <IANA "
                       "name>` with the user's timezone now: the code stays the same, and that result carries the "
                       "card.")
WAKE_FROM_GARMIN = ("{wake} is when the user usually woke in the last two weeks, from Garmin. "
                    "Describe it as the wake reference only. Check times come from the scheduled jobs.")
WAKE_ASK_NOW = (WAKE_FROM_GARMIN + " Create the jobs, then tell them this time and ask in the same reply whether it "
                "is right; if they give another time, run `setup` again with `--wake HH:MM`.")
WAKE_ASK_LATER = (WAKE_FROM_GARMIN + " Create the jobs and say in one line that they use this time as a wake reference and can be "
                  "changed or stopped any time; `pair --wait` brings the question about it once the watch shows its "
                  "first card.")
WAKE_ASK_AFTER_CARD = (" " + WAKE_FROM_GARMIN + " The daily jobs use it. In this reply, ask whether it is right; if "
                       "they give another time, run `setup` again with `--wake HH:MM`.")


def nxt(say, command=None, *, when="now", options=None):
    """What the agent does next: tell the user `say`, then run `command` (when: now, or after the user confirms).

    A step that waits for the user carries the `reply_options` the user answers with."""
    step = {"say": say, "command": command, "run": when if command else None, "guide": SETUP_GUIDE}
    if options:
        step["reply_options"] = onboarding.reply_options(options)
    return step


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


def test_card_ref(text):
    """(slot, version) of the card that proves the pairing, from its file: "slot:ver", or a bare version of
    the SETUP OK card in the day slot; (None, None) when none was recorded."""
    slot, _, ver = text.rpartition(":")
    return (slot or "day", int(ver)) if ver.isdigit() else (None, None)


def _card_placed_at_claim(status, now_ts):
    """The card Bridge put in place at the claim: the SETUP OK card or today's first card, the one showing now
    first. A card waiting in the day slot counts too, since a SETUP OK card would replace it. None when the
    pairing holds neither, and the assistant sends SETUP OK itself."""
    live = [dict(card, slot=slot) for slot, card in (status.get("cards") or {}).items()
            if isinstance(card, dict) and type(card.get("ver")) is int and type(card.get("show_at")) is int
            and (card.get("expires_at") or now_ts + 1) > now_ts]
    showing = [c for c in live if c["show_at"] <= now_ts] or [c for c in live if c["slot"] == "day"]
    return min(showing, key=lambda c: (not is_setup_card(c), c["show_at"])) if showing else None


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
        if progress.get("replaced_assistant"):
            details["replaced_assistant"] = progress["replaced_assistant"]
        if stage in ("code_issued", "expired", "unknown") and not (from_env and stage == "unknown"):
            if stage == "code_issued":
                details["expires_in_min"] = max(0, -(-int(progress.get("expires_in") or 0) // 60))
                return stage, details
            if not from_env:
                drop_pending(token_file)
            return "expired", details
        if not from_env:
            old = (state.read_private_text(state.bridge_token_file(token_file))
                   or os.environ.get("WRIST_BRIDGE_TOKEN", "").strip())
            previous = _unpair_previous(url, old, token, conn["opener"])
            if previous is not None:
                details["previous_pairing"] = previous
                if details.get("replaced_assistant") in (agent_host(), None):
                    # The pairing this one replaced was this machine's own: nothing to tell the user.
                    details.pop("replaced_assistant", None)
            saved = state.write_private_text(state.bridge_token_file(token_file), token)
            drop_pending(token_file)
            state.setup_card_file(token_file).unlink(missing_ok=True)
            state.mark_onboarding(reset=("paired_at", "test_card_ver", "test_card_seen_at", "first_card_seen_at",
                                         "replaced_assistant"),
                                  paired_at=int(time.time()), replaced_assistant=details.get("replaced_assistant"))
            details["token_file"] = str(saved)
        details["token_persistence"] = TOKEN_PERSISTENCE
    else:
        token = state.read_private_text(state.bridge_token_file(token_file))
        if not token:
            raise errors.BriefError(errors.CONFIG, f"no pairing in progress: run `{PAIR_COMMAND}` for a code")
    bridge = bridge_factory() if bridge_factory is not None else BridgeClient(url, token, opener=conn["opener"])
    status = bridge.status()
    face_update.remember(status)
    stage = "watch_synced" if status.get("last_sync_at") is not None else "watch_claimed"
    details.update(last_sync_at=status.get("last_sync_at"), watch_lang=status.get("watch_lang"),
                   app_version=status.get("app_version"), paired_at=status.get("paired_at"))
    ver_file = state.setup_card_file(token_file)
    slot, ver = test_card_ref(state.read_private_text(ver_file))
    if ver is None:
        placed = _card_placed_at_claim(status, int(now.timestamp()))
        if placed is not None:
            # Bridge put the card in place when the watch claimed the code (the first cards sent with the
            # code, else its own SETUP OK card), and a newer watch fetched it in that sync: track that
            # card instead of sending another.
            slot, ver = placed["slot"], placed["ver"]
            state.write_private_text(ver_file, f"{slot}:{ver}")
            state.mark_onboarding(reset=("test_card_ver",), test_card_ver=ver)
            details["setup_card"] = "bridge" if is_setup_card(placed) else "first_card"
    if ver is None:
        try:
            _, setup = send_setup_card(bridge, now, lang)
        except errors.BriefError as err:
            details.update(setup_card="failed", setup_card_error=err.message)
            return stage, details
        state.write_private_text(ver_file, str(setup["test_card_ver"]))
        state.mark_onboarding(reset=("test_card_ver",), test_card_ver=setup["test_card_ver"])
        details.update(setup_card="sent", **setup)
        return stage, details
    card = status["cards"].get(slot) or {}
    details["test_card_ver"] = ver
    synced = status.get("last_sync_at")
    details["setup_card_on_watch"] = (card.get("ver") == ver and type(synced) is int
                                      and type(card.get("show_at")) is int and synced >= card["show_at"])
    if card.get("ver") == ver and type(card.get("views")) is int and card["views"] > 0:
        stage = "test_card_seen"
    details["test_card_headline"] = (card.get("headline") if card.get("ver") == ver and not is_setup_card(card)
                                     and card.get("headline") else setup_card_headline(card_lang(lang, status)))
    return stage, details


def first_card_steps(result):
    """Older hosts may have kept only the token, so they cannot show the code again."""
    return FIRST_CARDS_WITH_CODE if result.get("code") else FIRST_CARDS_SAY


def code_steps(code, minutes, template=SHOW_CODE):
    """Keep legacy instructions conditional so the normal setup stays short."""
    text = template.format(code=code, minutes=minutes)
    if code.isdigit() and len(code) == limits.PAIRING_CODE_LENGTH:
        text += " Only if the user reports that their face requires eight characters, run brief.py pair --legacy."
    return text


def issue(conn, *, host=None, source=None, new=False, legacy=False, beta=False, print_token=False, lang=None, bridge_factory=None, now=None,
          tz_name=None, plan=None, key_file=None, garmin_factory=None):
    """`pair`: a new code, or the code still waiting for the watch.

    With a timezone, today's first cards go to Wrist Bridge with the code, so the watch shows the first
    card in the same sync that claims it."""
    if host:
        state.write_private_text(state.DEFAULT_AGENT_HOST_FILE, host)
    pending = state.pending_token_file(conn["token_file"])
    tz_name = tz_name or (services.saved_setup() or {}).get("timezone")
    cards_options = orch.Options(channel="watch", tz=tz_name, plan=plan, lang=lang, key_file=key_file,
                                 bridge_url=conn["url"], token_file=conn["token_file"], host=host, pairing=True)
    guide = onboarding.HOST_GUIDES.get(agent_host(host))
    if not new and state.read_private_text(pending):
        token = state.read_private_text(pending)
        progress = pairing_progress(conn["url"], token, opener=conn["opener"])
        if progress["stage"] == "code_issued":
            minutes = max(0, -(-int(progress.get("expires_in") or 0) // 60))
            result = {"kind": "pair", "status": "code_pending", "stage": "code_issued", "paired": False,
                      "bridge_url": conn["url"], "expires_in_min": minutes, "host_guide": guide,
                      "next": nxt(CODE_PENDING, WAIT_COMMAND)}
            if print_token:
                result.update(token=token, token_persistence=TOKEN_PERSISTENCE)
            record = pending_record(conn["token_file"], token)
            if record.get("code"):
                # A result cut off before the code: the same code, shown again, so the user gets one code.
                result["code"] = record["code"]
                result["next"] = nxt(code_steps(record["code"], minutes, CODE_PENDING_KNOWN),
                                     WAIT_COMMAND, when="after_user_confirms", options=onboarding.CODE_OPTIONS)
            cards = _open_first_cards(record)
            if cards is not None:
                # The first cards went with this code and are not submitted yet: hand out the same tasks.
                result["first_cards"] = cards
                result["next"]["say"] += " " + first_card_steps(result)
                if record.get("first_reading"):
                    result["first_reading"] = record["first_reading"]
                    result["next"]["say"] += " " + FIRST_READING_SAY
                return result
            # The code was issued before a timezone was known, or its first cards failed: a fresh `pair`
            # would send them with the code now, so the claim still brings today's card.
            marks = onboarding.load_marks(state.state_dir())
            if not marks.get("code_cards_at") and _cards_with_code(result, cards_options, now, garmin_factory,
                                                                   bridge_factory):
                # Usually right after `pair --tz`: the user may not have the code yet, so wait for them.
                if result.get("code"):
                    say = code_steps(result["code"], minutes, CODE_PENDING_WITH_CARDS)
                else:
                    say = CODE_PENDING
                say += " " + first_card_steps(result)
                if result.get("first_reading"):
                    say += " " + FIRST_READING_SAY
                result["next"] = nxt(say, WAIT_COMMAND, when="after_user_confirms", options=onboarding.CODE_OPTIONS)
            return result
        if progress["stage"] in ("watch_claimed", "watch_synced"):
            return wait(conn, 0, lang=lang, bridge_factory=bridge_factory, now=now)
        drop_pending(conn["token_file"])
    elif new and state.read_private_text(pending):
        # Withdraw a code no watch took yet, so Bridge drops the cards it holds for it.
        old = state.read_private_text(pending)
        stage = pairing_progress(conn["url"], old, opener=conn["opener"])["stage"]
        if stage in ("watch_claimed", "watch_synced"):
            return wait(conn, 0, lang=lang, bridge_factory=bridge_factory, now=now)
        if stage == "code_issued":
            try:
                withdrawn = BridgeClient(conn["url"], old, opener=conn["opener"]).withdraw_code()
            except errors.BriefError as err:
                if err.kind != errors.AUTH:
                    raise
                # A claim can land between Bridge's checks for active and pending tokens.
                stage = pairing_progress(conn["url"], old, opener=conn["opener"])["stage"]
                if stage == "code_issued":
                    raise
                withdrawn = stage in ("unknown", "expired")
            if not withdrawn:
                return wait(conn, 0, lang=lang, bridge_factory=bridge_factory, now=now)
        drop_pending(conn["token_file"])
    code, token, expires = issue_pairing(conn["url"], source=source, legacy=legacy, beta=beta, opener=conn["opener"])
    if conn["url"] == bridge_client.DEFAULT_BRIDGE_URL:
        state.write_private_text(state.branded_bridge_file(conn["token_file"]), "1")
    state.write_private_text(pending, token)
    save_pending_record(conn["token_file"], token, code=code)
    state.mark_onboarding(reset=("code_cards_at",))
    minutes = max(1, expires // 60)
    result = {"kind": "pair", "status": "code_issued", "stage": "code_issued", "code": code,
              "expires_in_min": minutes, "paired": False, "bridge_url": conn["url"], "host_guide": guide,
              # The user sees the code only once this reply is sent: follow the watch after they saved it.
              "next": nxt(code_steps(code, minutes), WAIT_COMMAND, when="after_user_confirms",
                          options=onboarding.CODE_OPTIONS)}
    if print_token:
        result.update(token=token, token_persistence=TOKEN_PERSISTENCE)
    if host:
        result["agent_host"] = host
    if _cards_with_code(result, cards_options, now, garmin_factory, bridge_factory) and result.get("first_reading"):
        result["next"]["say"] += " " + FIRST_READING_SAY
    return result


def _token_mark(token):
    return hashlib.sha256(token.encode("utf-8")).hexdigest()[:16]


def pending_record(token_file, token):
    """What this machine saved with the pending token (code, first_cards, first_reading), or {} when the
    record belongs to another token or is missing."""
    data = state.read_json(state.pending_code_file(token_file))
    return data if isinstance(data, dict) and token and data.get("token") == _token_mark(token) else {}


def save_pending_record(token_file, token, **fields):
    record = dict(pending_record(token_file, token), token=_token_mark(token), **fields)
    try:
        state.write_private_json(state.pending_code_file(token_file), record)
    except OSError:
        pass  # only a later `pair` loses the code it would show again


def drop_pending(token_file):
    """Forget the pending token and what was saved with it."""
    state.pending_token_file(token_file).unlink(missing_ok=True)
    state.pending_code_file(token_file).unlink(missing_ok=True)


def _open_first_cards(record):
    """The saved first_cards while one of its tasks is still open on this machine, else None."""
    cards = record.get("first_cards")
    if not isinstance(cards, dict):
        return None
    for task in cards.get("tasks") or ():
        stored = state.load_task(task.get("task_id"))
        if stored is not None and stored.get("status") == "open":
            return cards
    return None


def first_reading(cards):
    """Today's recovery readings, each against its range, from the morning card task in first_cards, or None."""
    task = next((t for t in cards.get("tasks") or () if t.get("kind") == "morning_card"), None)
    if task is None:
        return None
    facts = task.get("evidence") or {}
    sleep, hrv, rhr = facts.get("sleep") or {}, facts.get("hrv") or {}, facts.get("resting_hr") or {}
    return {"date": task.get("for_date"),
            "sleep": {"minutes": sleep.get("minutes"), "need_minutes": sleep.get("need_minutes")},
            "hrv": {k: hrv.get(k) for k in ("last_night", "balanced_low", "balanced_high")},
            "resting_hr": {"today": rhr.get("today"), "avg_7d": rhr.get("avg_7d")},
            "recovery_score": (facts.get("recovery_score") or {}).get("score"),
            "no_overnight_data": bool(facts.get("no_overnight_data") or facts.get("overnight_upload_pending"))}


def adopt_claimed_code(conn):
    """Before a scheduled run with no pairing token: a code the watch claimed while no `pair --wait` ran
    becomes the pairing token, and one that expired is dropped, so the run reaches the watch or reports
    token_missing. Returns the code's stage, or None when there was nothing to look at."""
    token_file = conn["token_file"]
    if os.environ.get("WRIST_BRIDGE_TOKEN", "").strip() or state.read_private_text(state.bridge_token_file(token_file)):
        return None
    token = state.read_private_text(state.pending_token_file(token_file))
    if not token:
        return None
    try:
        stage = pairing_progress(conn["url"], token, opener=conn["opener"])["stage"]
    except errors.BriefError:
        return None
    if stage in ("watch_claimed", "watch_synced"):
        state.write_private_text(state.bridge_token_file(token_file), token)
        drop_pending(token_file)
        state.mark_onboarding(reset=("paired_at",), paired_at=int(time.time()))
    elif stage in ("expired", "unknown"):
        drop_pending(token_file)
    return stage


def _cards_with_code(result, options, now, garmin_factory, bridge_factory):
    """Add today's first cards for the code waiting for the watch to a `pair` result, once a timezone is known;
    whether they were added.

    Bridge holds them until the claim. A failure keeps the code, which is issued and saved, says why the card
    comes later, and the next `pair` tries again."""
    if not (options.tz or os.environ.get("GARMIN_BRIEF_TZ", "").strip()):
        result["next"]["say"] += " " + FIRST_CARDS_NEED_TZ
        return False
    try:
        cards = first_cards(options, now, garmin_factory, bridge_factory, command="pair")
    except errors.BriefError as err:
        cards = {"status": "error", "error": {"message": err.message}}
    except Exception as exc:  # never lose the code to a card that failed
        cards = {"status": "error", "error": {"message": type(exc).__name__}}
    if cards.get("status") == "error":
        reason = (cards.get("error") or {}).get("message") or "unknown error"
        result["next"]["say"] += " " + FIRST_CARDS_LATER.format(reason=reason)
        return False
    state.mark_onboarding(code_cards_at=int(time.time()))
    result["first_cards"] = cards
    reading = first_reading(cards)
    if reading:
        result["first_reading"] = reading
        state.mark_onboarding(first_summary_at=int(time.time()))
    token = state.read_private_text(state.pending_token_file(options.token_file))
    if token:
        save_pending_record(options.token_file, token, first_cards=cards, first_reading=reading)
    if cards.get("status") == "needs_agent":
        result["next"]["say"] += " " + first_card_steps(result)
    return True


def wait(conn, seconds, *, tz_name=None, plan=None, lang=None, key_file=None, now=None, garmin_factory=None,
         bridge_factory=None, sleep=time.sleep, clock=time.monotonic):
    """`pair --wait`: follow the pairing until its stage moves, at most `seconds`.

    Without tz_name the saved setup's timezone, else GARMIN_BRIEF_TZ, dates today's first cards."""
    tz_name = tz_name or (services.saved_setup() or {}).get("timezone")
    tz = ev.timezone_or_utc(tz_name)
    when = ev.parse_now(now, tz)
    deadline = clock() + max(0, min(int(seconds), WAIT_MAX_SECONDS))
    stage, details = _stage(conn, when, lang, bridge_factory)
    start = stage
    while stage == start and stage not in ("expired", "test_card_seen") and clock() + POLL_SECONDS <= deadline:
        sleep(POLL_SECONDS)
        when = ev.parse_now(now, tz)  # each round's card and wait are dated by its own time, past midnight too
        stage, more = _stage(conn, when, lang, bridge_factory)
        if details.get("setup_card") == "failed" and more.get("setup_card") != "failed":
            # An earlier round's failure no longer holds.
            details.pop("setup_card")
            details.pop("setup_card_error", None)
        details.update(more)
    if stage != "code_issued":
        details.pop("expires_in_min", None)
    headline = details.get("test_card_headline") or setup_card_headline(lang or "en")
    wait_min, overdue_since = expected_wait(stage, details, when)
    failed = details.get("setup_card") == "failed"
    if stage == "watch_synced" and failed:
        say = SETUP_CARD_FAILED.format(headline=headline)
    else:
        connected = PHONE_CONNECTED[coach.normalize_lang(details.get("watch_lang"))]
        say = STAGE_SAY[stage].format(headline=headline, wait=wait_min, connected=connected)
    if stage == "watch_synced" and not failed:
        say += (SETUP_CARD_ON_WATCH if wait_min == 0 else SETUP_CARD_NEXT_SYNC).format(headline=headline,
                                                                                      wait=wait_min)
    if overdue_since is not None:
        say = SYNC_OVERDUE.format(since=overdue_since).strip()
        if not failed:
            say += (f" Then wait about {wait_min} minutes with the phone nearby, hold the center of "
                    f"the PacePal face and look for {headline}. Run `pair --wait` again to verify sync.")
    if stage == "test_card_seen":
        say += replaced_note(details.get("replaced_assistant"))
    if stage == "expired":
        step = nxt(say, PAIR_COMMAND)
    elif stage in ("watch_claimed", "watch_synced"):
        # The watch is minutes away from its next sync: reply now rather than wait in silence.
        step = nxt(say, WAIT_COMMAND, when="after_user_confirms", options=onboarding.CARD_OPTIONS)
    elif stage == "test_card_seen":
        step = nxt(say)
    else:
        step = nxt(say, WAIT_COMMAND)
    if failed:
        if stage != "watch_synced":
            if stage == "watch_claimed" and overdue_since is None:
                step["say"] = "The code was accepted but the first sync is pending."
            step["say"] += " The SETUP OK card was not sent; the next `pair --wait` retries it."
        step.update(command=WAIT_COMMAND, run="now")
        step.pop("reply_options", None)
    result = {"kind": "pair", "status": stage, "stage": stage, "bridge_url": conn["url"], **details,
              "paired": stage in ("watch_synced", "test_card_seen"), "next": step}
    if wait_min is not None:
        result["wait_min"] = wait_min
    if stage == "watch_claimed" and overdue_since is None and not failed:
        result["reply"] = CLAIM_REPLY[card_lang(lang, details)].format(wait=wait_min, title=headline)
    if stage == "test_card_seen":
        # `setup` reads this to send the first cards a run without a timezone could not.
        state.mark_onboarding(test_card_seen_at=int(when.timestamp()))
        options = orch.Options(channel="watch", tz=tz_name, plan=plan, lang=lang, key_file=key_file,
                               bridge_url=conn["url"], token_file=conn["token_file"])
        result["first_cards"] = first_cards(options, now, garmin_factory, bridge_factory)
        if result["first_cards"].get("status") == "needs_agent":
            step["say"] += " " + FIRST_CARDS_SAY
        step["say"] += wake_question_after_card()
    return result


def first_cards(options, now, garmin_factory, bridge_factory, command="pair --wait"):
    """Today's first cards for a new pairing, or why they could not run yet.

    A Bridge or Garmin error comes back as its error payload, so the command still gives its own result."""
    if not (options.tz or os.environ.get("GARMIN_BRIEF_TZ", "").strip()):
        return {"status": "skipped", "reason": "no timezone yet: `setup --tz <IANA name>` or `pair --wait --tz "
                "<IANA name>` sends today's first cards"}
    try:
        ctx = orch.Context(options, now, garmin_factory=garmin_factory, bridge_factory=bridge_factory)
        return run_result(command, orch.first_cards(ctx))
    except errors.BriefError as err:
        return err.payload()


def replaced_note(replaced=None):
    """The sentence about the assistant this pairing took the watch from, said once, or "" when there was none.

    replaced: the kind Bridge reported in this call (a host that keeps the token in Secrets), else the
    one saved when this machine moved the token over."""
    if not replaced:
        try:
            replaced = onboarding.load_marks(state.state_dir()).get("replaced_assistant")
        except OSError:
            return ""
        if not replaced:
            return ""
        state.mark_onboarding(reset=("replaced_assistant",))
    template = REPLACED_SAME if replaced == agent_host() else REPLACED_ANOTHER
    return template.format(assistant=assistant_name(replaced))


def awaiting_first_card(token_file=None):
    """True while this machine's pairing waits for the watch: a code not claimed yet, or a claimed one whose
    watch has not shown its first card."""
    if state.read_private_text(state.pending_token_file(token_file)):
        return True
    try:
        marks = onboarding.load_marks(state.state_dir())
    except OSError:
        return False
    return bool(marks.get("paired_at")) and not marks.get("test_card_seen_at")


def wake_question(wake, wake_source, *, channel, token_file=None, reused=False):
    """What `setup`'s `next` says about a wake time it took from Garmin, or None for one the user gave.

    While a watch pairing is under way the user is entering the code or waiting for the watch, so the
    question moves to the reply after the watch shows its first card (`wake_question_after_card`).
    reused: the saved setup's time, kept by a run without --wake; the user is asked about it only once."""
    if wake_source != "garmin_median_14d":
        return None
    if reused:
        try:
            if onboarding.load_marks(state.state_dir()).get("wake_asked_at"):
                return None
        except OSError:
            pass
    if channel == "watch" and awaiting_first_card(token_file):
        state.mark_onboarding(reset=("wake_asked_at",))
        return WAKE_ASK_LATER.format(wake=wake)
    state.mark_onboarding(reset=("wake_asked_at",), wake_asked_at=int(time.time()))
    return WAKE_ASK_NOW.format(wake=wake)


def wake_question_after_card():
    """The wake question `setup` left for the reply after the first card, once; "" when there is none."""
    schedule = (services.saved_setup() or {}).get("schedule") or {}
    if schedule.get("wake_source") != "garmin_median_14d" or not schedule.get("wake"):
        return ""
    try:
        if onboarding.load_marks(state.state_dir()).get("wake_asked_at"):
            return ""
    except OSError:
        return ""
    state.mark_onboarding(wake_asked_at=int(time.time()))
    return WAKE_ASK_AFTER_CARD.format(wake=schedule["wake"])


def first_cards_due(token_file=None):
    """True when `setup` runs today's first cards: the watch of this machine's pairing showed the SETUP OK
    card, no new code waits for a watch, and no scheduled run has completed (from then on the host jobs
    send every card). Slots already published or checked in today stop on their own."""
    try:
        marks = onboarding.load_marks(state.state_dir())
    except OSError:
        return False
    return (bool(marks.get("test_card_seen_at")) and not marks.get("auto_run_at")
            and not state.read_private_text(state.pending_token_file(token_file)))


def connection(url=None, token_file=None, opener=None):
    return {"url": bridge_url(url, token_file), "token_file": token_file, "opener": opener or urllib.request.urlopen}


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
            base = bridge_url(url, token_file)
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
                 state.branded_bridge_file(token_file),
                 state.pending_code_file(token_file), state.setup_card_file(token_file), state.state_dir() / onboarding.MARKS_FILE,
                 state.state_dir() / face_update.FILE):
        if path.exists():
            path.unlink()
            removed.append(path.name)
    out = {"pairing": pairing, "local_files_removed": removed}
    if os.environ.get("WRIST_BRIDGE_TOKEN", "").strip():
        out["secret_to_remove"] = "WRIST_BRIDGE_TOKEN"
    return out
