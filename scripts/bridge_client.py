"""Wrist Bridge client: configuration, the agent endpoints and the anonymous failure report.

The token comes from WRIST_BRIDGE_TOKEN or the token file (--token-file, WRIST_BRIDGE_TOKEN_FILE,
else ~/.config/garmin/wrist-bridge-token). Every answer is checked against the shapes Bridge sends
today; anything else is reported as a transient error.
"""
from __future__ import annotations

import ipaddress
import json
import os
import time
import urllib.parse
import urllib.request

import errors
import http_client
import state
from garmin_client import CLIENT_VERSION, USER_AGENT
import limits
from limits import CHECKIN_REASONS

DEFAULT_BRIDGE_URL = "https://pacepal.paceandstaystrong.com"
LEGACY_BRIDGE_URL = "https://wrist-bridge-production.up.railway.app"
AGENT_HOSTS = ("dot", "grok", "muse", "claude", "codex", "chatgpt", "gemini", "openclaw", "hermes", "other")
ASSISTANT_NAMES = {"dot": "OpenAI Dot", "grok": "Grok Bot", "muse": "Meta Muse", "claude": "Claude", "codex": "Codex",
                   "chatgpt": "ChatGPT", "gemini": "Gemini", "openclaw": "OpenClaw", "hermes": "Hermes"}


def assistant_name(kind):
    """A person-facing name for an assistant kind; an unknown kind is "another assistant"."""
    return ASSISTANT_NAMES.get(kind, "another assistant")


def replaced_message(notice):
    """What to tell the agent when Bridge says another assistant took over the watch."""
    since = notice.get("replaced_at")
    when = time.strftime("%Y-%m-%d", time.gmtime(since)) if type(since) is int else "recently"
    return (f"the watch has been paired with {assistant_name(notice.get('replaced_by'))} since {when} (UTC), so "
            "no card reaches it from here. Tell the user; run `brief.py pair` only if they want the watch back "
            "here, and `brief.py teardown --all` stops PacePal here")
TIMEOUT_SECONDS = 15
FAILURE_REPORT_TIMEOUT_SECONDS = 5
SLOTS = ("morning", "day", "bedtime")
REPAIR_HINT = "run `brief.py pair` for a new code for the user to type into PacePal settings"


def bridge_url(explicit=None, token_file=None):
    """Keep old file-based pairings on the host their scheduled jobs already approved."""
    url = explicit or os.environ.get("WRIST_BRIDGE_URL")
    if not url:
        existing = state.bridge_token_file(token_file).is_file() or state.pending_token_file(token_file).is_file()
        legacy = existing and not state.branded_bridge_file(token_file).is_file()
        url = LEGACY_BRIDGE_URL if legacy else DEFAULT_BRIDGE_URL
    url = url.strip().rstrip("/")
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise errors.BriefError(errors.CONFIG, "invalid Wrist Bridge URL; expected http(s)://...")
    return url


def bridge_token(token_file=None):
    """The agent token from WRIST_BRIDGE_TOKEN, else the token file."""
    token = os.environ.get("WRIST_BRIDGE_TOKEN", "").strip() or state.read_private_text(state.bridge_token_file(token_file))
    if not token:
        raise errors.BriefError(
            errors.CONFIG,
            f"no Wrist Bridge token in WRIST_BRIDGE_TOKEN or {state.bridge_token_file(token_file)}. If the host "
            "keeps the token in private credential storage, expose it as WRIST_BRIDGE_TOKEN for this run. If a "
            f"pairing is in progress, run `brief.py pair --wait`; if the token is lost, {REPAIR_HINT}",
            report="token_missing")
    return token


def token_source():
    """Where bridge_token finds the token: "secrets" (WRIST_BRIDGE_TOKEN) or "file"."""
    return "secrets" if os.environ.get("WRIST_BRIDGE_TOKEN", "").strip() else "file"


# Hosts whose runs can start on a fresh machine (references/host-grok.md and host-dot.md): a run there
# finds the token only in Secrets.
SECRETS_HOSTS = ("grok", "dot")


def token_kept(host, source):
    """True when a run on a fresh machine of this host finds the token where this run read it."""
    return source == "secrets" or host not in SECRETS_HOSTS


def agent_host(explicit=None):
    """The assistant kind from --host, PACEPAL_AGENT_HOST or the file saved at pairing."""
    raw = (explicit or os.environ.get("PACEPAL_AGENT_HOST") or "").strip()
    if not raw:
        raw = state.read_private_text(state.DEFAULT_AGENT_HOST_FILE)
    raw = raw.lower()
    if not raw:
        return None
    return raw if raw in AGENT_HOSTS else "other"


def user_agent(host=None):
    kind = agent_host(host)
    return f"{USER_AGENT} (agent={kind})" if kind else USER_AGENT


# Where the user started setup: a start message whose link has from=site came from the site; PacePal's
# settings message links to this repo without it.
PAIRING_SOURCES = ("site", "watch")


def base_headers():
    """The headers every Wrist Bridge request carries: the User-Agent naming this assistant's kind."""
    return {"User-Agent": user_agent()}


def report_failure(url, kind, *, token_file=None, opener=urllib.request.urlopen):
    """Tell Wrist Bridge, anonymously, that this run failed for ``kind``; never raises.

    Sends only the assistant kind, the failure kind and the client version: no token, pairing ID
    or Garmin data. Set PACEPAL_FAILURE_REPORT=0 to turn it off."""
    if os.environ.get("PACEPAL_FAILURE_REPORT", "").strip() == "0":
        return False
    try:
        body = json.dumps({"agent": agent_host() or "other", "code": kind, "client": CLIENT_VERSION}).encode()
        http_client.request("POST", bridge_url(url, token_file) + "/v1/agent/failures", service="Wrist Bridge",
                            what="reporting a failure", body=body, opener=opener,
                            timeout=FAILURE_REPORT_TIMEOUT_SECONDS,
                            headers={"Content-Type": "application/json", **base_headers()})
        return True
    except Exception:
        return False


def _call(method, url, *, what, token=None, payload=None, retry, opener, sleep=time.sleep, private=False, pairing_format=None):
    """(parsed JSON object, Reply) for one Bridge call."""
    headers = {"Accept": "application/json", **base_headers()}
    if pairing_format:
        headers["X-PacePal-Pairing"] = pairing_format
    body = None
    if payload is not None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = "Bearer " + token
    reply = http_client.request(method, url, service="Wrist Bridge", what=what, headers=headers, body=body,
                                timeout=TIMEOUT_SECONDS, retry=retry, opener=opener, sleep=sleep,
                                private_errors=private, report_auth="token_rejected" if token else None)
    return http_client.json_object(reply, service="Wrist Bridge", what=what), reply


def bad_answer(what):
    return errors.BriefError(errors.TRANSIENT, f"Wrist Bridge sent an unexpected answer while {what}")


def issue_pairing(url, *, source=None, legacy=False, beta=False, opener=urllib.request.urlopen):
    """POST /v1/agent/pairings: a new code and the token it will activate. Never repeated.

    ``source`` (site or watch) tells Bridge where the user started, for the funnel."""
    payload = {"source": source} if source in PAIRING_SOURCES else {}
    issued, _ = _call("POST", url + "/v1/agent/pairings", what="requesting a pairing code", payload=payload,
                      retry=False, opener=opener, pairing_format=None if legacy else ("beta-1.2.2" if beta else "digits"))
    code, token = issued.get("code"), issued.get("token")
    # Keep the code as text to preserve leading zeros.
    numeric = isinstance(code, str) and len(code) == limits.PAIRING_CODE_LENGTH and all(
        ch in limits.PAIRING_CODE_ALPHABET for ch in code)
    old = isinstance(code, str) and len(code) == limits.LEGACY_CODE_LENGTH and all(
        ch.upper() in limits.LEGACY_CODE_ALPHABET for ch in code) and code.isascii()
    if not ((numeric or old) and isinstance(token, str) and token):
        raise bad_answer("requesting a pairing code")
    expires = issued.get("expires_in")
    return code, token, expires if type(expires) is int and expires > 0 else (limits.LEGACY_CODE_TTL if old else limits.PAIRING_CODE_TTL_SECONDS)


def pairing_progress(url, token, *, opener=urllib.request.urlopen):
    """GET /v1/agent/pairing for a code's token: its stage, or "unknown" when Bridge no longer has it."""
    try:
        progress, _ = _call("GET", url + "/v1/agent/pairing", what="checking the pairing", token=token,
                            retry=True, opener=opener)
    except errors.BriefError as err:
        if err.kind == errors.AUTH:
            return {"stage": "unknown"}
        raise
    if progress.get("stage") not in ("code_issued", "expired", "watch_claimed", "watch_synced"):
        raise bad_answer("checking the pairing")
    return progress


class BridgeClient:
    """The /v1/agent/* endpoints for one pairing token.

    ``last_attempts`` is how many times the latest call was sent; a card write sent more than once
    may have been applied by an attempt whose answer was lost."""

    def __init__(self, base_url, token, *, opener=urllib.request.urlopen, sleep=time.sleep):
        self.base_url, self.token, self.opener, self.sleep = base_url.rstrip("/"), token, opener, sleep
        self.last_attempts = 0

    def _request(self, method, path, payload=None, *, what, retry, private=False):
        try:
            parsed, reply = _call(method, self.base_url + path, what=what, token=self.token, payload=payload,
                                  retry=retry, opener=self.opener, sleep=self.sleep, private=private)
        except errors.BriefError as err:
            if err.kind == errors.AUTH:
                replaced = err.details.get("replaced")
                hint = replaced_message(replaced) if replaced is not None else f"the pairing is gone: {REPAIR_HINT}"
                err.message = f"{err.message}; {hint}"
                err.args = (err.message,)
            raise
        self.last_attempts = reply.attempts
        return parsed

    def status(self):
        """GET /v1/agent/status, checked: cards and checkins by slot, slot revisions, receipts."""
        status = self._request("GET", "/v1/agent/status", what="reading the watch status", retry=True,
                               private=True)
        cards, checkins = status.get("cards"), status.get("checkins")
        revisions, receipts = status.get("slot_revisions"), status.get("activity_receipts")
        if (status.get("paired") is not True or not isinstance(cards, dict) or not isinstance(checkins, dict)
                or not isinstance(revisions, dict) or not isinstance(receipts, list)
                or not all(isinstance(cards.get(s), (dict, type(None))) for s in SLOTS)
                or not all(isinstance(checkins.get(s), (dict, type(None))) for s in SLOTS)
                or not all(type(revisions.get(s, 0)) is int for s in SLOTS)
                or not all(isinstance(r, dict) and isinstance(r.get("for_date"), str)
                           and isinstance(r.get("delivery_key"), str) for r in receipts)):
            raise bad_answer("reading the watch status")
        return status

    def withdraw_code(self):
        """Never use the live-pair deletion endpoint to replace a pending code."""
        result = self._request("DELETE", "/v1/agent/pairing", what="withdrawing the code", retry=False)
        if not isinstance(result.get("withdrawn"), bool):
            raise bad_answer("withdrawing the code")
        return result["withdrawn"]

    def unpair(self):
        """Delete this pairing on Bridge with its cards, webhook and readings."""
        return self._request("DELETE", "/v1/agent/pair", what="removing the pairing", retry=False)

    def set_wake(self, url, authorization, *, poll=False):
        """PUT /v1/agent/webhook; never repeated, because each registration rotates the signing secret
        and sends a test wake. poll: register poll delivery (the assistant fetches its wakes), with no
        URL; a blank URL without poll removes the registration."""
        target = urllib.parse.urlsplit(self.base_url)
        host = target.hostname
        loopback = host == "localhost"
        if target.scheme == "http" and host and not loopback:
            try:
                loopback = ipaddress.ip_address(host).is_loopback
            except ValueError:
                loopback = False
        if not host or target.username is not None or (
                target.scheme != "https" and not (target.scheme == "http" and loopback)):
            raise errors.BriefError(errors.CONFIG, "wake configuration requires an HTTPS Bridge or HTTP on loopback")
        payload = {"delivery": "poll"} if poll else {"url": url, "auth_header": authorization}
        return self._request("PUT", "/v1/agent/webhook", payload, what="saving the wake settings", retry=False,
                             private=True)

    def set_setup(self, verified):
        """PUT /v1/agent/setup: whether the user heard that the first scheduled run after setup worked.

        Safe to repeat (true keeps the first time, false clears it). Returns setup_verified_at."""
        answer = self._request("PUT", "/v1/agent/setup", {"verified": bool(verified)},
                               what="recording the setup check", retry=True)
        at = answer.get("setup_verified_at")
        if not (at is None or type(at) is int):
            raise bad_answer("recording the setup check")
        return at

    def wakes(self):
        """GET /v1/agent/wakes: the wakes Bridge keeps for a poll registration, [{id, reason, at}].
        Not repeated: the hook asks again at its next run."""
        answer = self._request("GET", "/v1/agent/wakes", what="reading the wakes", retry=False)
        wakes = answer.get("wakes")
        if not isinstance(wakes, list) or not all(
                isinstance(w, dict) and isinstance(w.get("id"), str) and w["id"]
                and isinstance(w.get("reason"), str) and w["reason"] and type(w.get("at")) is int for w in wakes):
            raise bad_answer("reading the wakes")
        return [{"id": w["id"], "reason": w["reason"], "at": w["at"]} for w in wakes]

    def put_weekly(self, payload):
        """Retry an immutable Monday projection only with the identical body."""
        what = "writing the weekly review"
        result = self._request("PUT", "/v1/agent/weekly", payload, what=what, retry=True, private=True)
        if result.get("ok") is not True or result.get("for_date") != payload["for_date"]:
            raise bad_answer(what)

    def put_card(self, slot, card):
        """PUT a card; repeated on failure, since expected_slot_ver or activity_key make a repeat safe."""
        result = self._request("PUT", f"/v1/agent/cards/{slot}", card, what=f"writing the {slot} card", retry=True)
        ver, disposition = result.get("ver"), result.get("disposition")
        if not ((type(ver) is int and ver >= 1) or disposition in (
                "superseded", "recorded", "expired", "suppressed")):
            raise bad_answer(f"writing the {slot} card")
        return result

    def check_in(self, slot, for_date, result, reason=None, *, until=None, recheck_at=None, host_next_run_at=None):
        body = {"slot": slot, "for_date": for_date, "result": result}
        if reason is not None:
            if reason not in CHECKIN_REASONS:
                raise ValueError(f"check-in reason {reason!r} is not in limits.json checkin_reasons")
            body["reason"] = reason
        if until is not None:
            body["until"] = until
        if recheck_at:
            body["recheck_at"] = list(recheck_at)
        if host_next_run_at is not None:
            body["host_next_run_at"] = host_next_run_at
        return self._request("POST", "/v1/agent/checkins", body, what=f"checking in the {slot} slot", retry=True)

    def clear_card(self, slot, for_date):
        body = {"for_date": for_date}
        receipt = self._request("DELETE", f"/v1/agent/cards/{slot}", body, what=f"clearing the {slot} card",
                                retry=True)
        if not (receipt.get("cleared") is True and receipt.get("slot") == slot
                and receipt.get("for_date") == for_date and receipt.get("result") == "quiet"):
            raise bad_answer(f"clearing the {slot} card")
        return receipt


def make_bridge(url=None, token_file=None, factory=None, pairing=False):
    """The Bridge client for this run: an injected factory, or the configured URL and token.

    pairing: write to the pairing in progress. Before a watch claims the code its token is still the
    pending one, and Bridge holds the cards for that code until the claim."""
    if factory is not None:
        return factory()
    if pairing:
        pending = state.read_private_text(state.pending_token_file(token_file))
        if pending:
            return BridgeClient(bridge_url(url, token_file), pending)
    return BridgeClient(bridge_url(url, token_file), bridge_token(token_file))


def slot_card(status, slot, for_date=None, now_ts=None):
    """The status card in a slot, optionally only for a date and still showing at now_ts."""
    card = status["cards"].get(slot)
    if card is None or (for_date is not None and card.get("for_date") != for_date):
        return None
    if now_ts is not None and (card.get("expires_at") or 0) <= now_ts:
        return None
    return card


def slot_checked_in(status, slot, for_date, results=("quiet",)):
    checkin = status["checkins"].get(slot)
    return checkin if checkin and checkin.get("for_date") == for_date and checkin.get("result") in results else None


def is_setup_card(card):
    """The pairing test card, which Bridge stores with kind "setup"."""
    return bool(card) and card.get("kind") == "setup"
