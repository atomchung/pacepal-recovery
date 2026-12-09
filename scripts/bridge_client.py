"""Wrist Bridge client: configuration, the agent HTTP endpoints and status helpers."""
from __future__ import annotations

import state

import ipaddress
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from errors import EXIT_CONFIG, EXIT_NETWORK, EXIT_RATE, EXIT_REFUSED, Outcome
from state import _read_private, bridge_token_file
from garmin_client import CLIENT_VERSION, USER_AGENT
from cards import MAX_CHECKIN_REASON, ascii_clean


DEFAULT_BRIDGE_URL = "https://wrist-bridge-production.up.railway.app"

AGENT_HOSTS = ("dot", "grok", "claude", "codex", "chatgpt", "gemini", "openclaw", "hermes", "other")

FAILURE_REPORT_TIMEOUT_SECONDS = 5

# Wrist Bridge contract limits (synced with bridge/contracts/limits.json)
BRIDGE_TIMEOUT_SECONDS = 15

BRIDGE_MAX_RETRIES = 2

BRIDGE_RETRY_BACKOFF = (0.5, 1.0)

def bridge_url_only(args):
    url = (getattr(args, "bridge_url", None) or os.environ.get("WRIST_BRIDGE_URL") or DEFAULT_BRIDGE_URL).strip().rstrip("/")
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise Outcome(EXIT_CONFIG, "error", "invalid Wrist Bridge URL; expected http(s)://...")
    return url

def bridge_config(args):
    url = bridge_url_only(args)
    token = (getattr(args, "bridge_token", None) or os.environ.get("WRIST_BRIDGE_TOKEN") or "").strip()
    if not token:
        tf = bridge_token_file(args)
        try:
            token = tf.read_text(encoding="utf-8").strip()
        except (FileNotFoundError, PermissionError, OSError):
            token = ""
    if not token:
        raise Outcome(
            EXIT_CONFIG,
            "error",
            f"no Wrist Bridge token in WRIST_BRIDGE_TOKEN or {bridge_token_file(args)}. "
            "If you stored the token in your host's private credential storage, make it available as "
            "WRIST_BRIDGE_TOKEN for this run. If a pairing is in progress, run `brief.py pair --wait`; if the "
            "token is lost, run `brief.py pair` for a new code for the user to type into PacePal settings",
            report="token_missing",
        )
    return url, token

def agent_host(args=None):
    """The assistant kind declared by --host, PACEPAL_AGENT_HOST or the file saved at pairing."""
    raw = (getattr(args, "host", None) or os.environ.get("PACEPAL_AGENT_HOST") or "").strip()
    if not raw:
        try:
            raw = state.DEFAULT_AGENT_HOST_FILE.read_text(encoding="utf-8").strip()
        except OSError:
            raw = ""
    raw = raw.lower()
    if not raw:
        return None
    return raw if raw in AGENT_HOSTS else "other"

def bridge_user_agent(args=None):
    host = agent_host(args)
    return f"{USER_AGENT} (agent={host})" if host else USER_AGENT

def report_failure(args, kind, *, opener=urllib.request.urlopen):
    """Tell Wrist Bridge, anonymously, that this run failed for ``kind``; never raises.

    Sends only the assistant kind, the failure kind and the client version: no token,
    pairing ID or Garmin data. Set PACEPAL_FAILURE_REPORT=0 to turn it off.
    """
    if os.environ.get("PACEPAL_FAILURE_REPORT", "").strip() == "0":
        return False
    try:
        url = bridge_url_only(args) + "/v1/agent/failures"
        body = json.dumps({"agent": agent_host(args) or "other", "code": kind,
                           "client": CLIENT_VERSION}).encode("utf-8")
        req = urllib.request.Request(url, data=body, method="POST", headers={
            "Content-Type": "application/json", "User-Agent": bridge_user_agent(args)})
        with opener(req, timeout=FAILURE_REPORT_TIMEOUT_SECONDS) as resp:
            resp.read()
        return True
    except Exception:
        return False

def _bridge_json(url, method, *, token=None, opener=urllib.request.urlopen, user_agent=None, what=""):
    """One unauthenticated-or-Bearer call for pairing; maps HTTP errors to Outcomes."""
    headers = {"Accept": "application/json", "User-Agent": user_agent or bridge_user_agent()}
    data = None
    if method == "POST":
        data = b"{}"
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = "Bearer " + token
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    for attempt in range(BRIDGE_MAX_RETRIES + 1):
        try:
            with opener(req, timeout=BRIDGE_TIMEOUT_SECONDS) as resp:
                parsed = json.loads(resp.read().decode("utf-8"))
            if not isinstance(parsed, dict):
                raise ValueError
            return parsed
        except urllib.error.HTTPError as err:
            err.close()
            if err.code == 401:
                raise Outcome(EXIT_CONFIG, "error", "Wrist Bridge no longer knows this pairing code: "
                              "run `brief.py pair` for a new code") from None
            if err.code == 429:
                raise Outcome(EXIT_RATE, "error", f"Wrist Bridge rate limit while {what}; retry in a minute") from None
            if 500 <= err.code < 600 and attempt < BRIDGE_MAX_RETRIES:
                time.sleep(BRIDGE_RETRY_BACKOFF[min(attempt, len(BRIDGE_RETRY_BACKOFF) - 1)])
                continue
            raise Outcome(EXIT_NETWORK, "error", f"Wrist Bridge returned HTTP {err.code} while {what}") from None
        except (urllib.error.URLError, TimeoutError, OSError):
            if attempt < BRIDGE_MAX_RETRIES:
                time.sleep(BRIDGE_RETRY_BACKOFF[min(attempt, len(BRIDGE_RETRY_BACKOFF) - 1)])
                continue
            raise Outcome(EXIT_NETWORK, "error", f"network error while {what}") from None
        except ValueError:
            raise Outcome(EXIT_NETWORK, "error", f"Wrist Bridge returned invalid JSON while {what}") from None

def unpair_previous(url, old_token, new_token, *, opener=urllib.request.urlopen, user_agent=None):
    """Delete the pairing an older token belongs to once a new one replaces it.

    Deleting the watch face first never tells Bridge, so the old pairing would keep its cards
    until the inactivity sweep. Returns None when there was no different older token.
    """
    if not old_token or old_token == new_token:
        return None
    try:
        _bridge_json(url + "/v1/agent/pair", "DELETE", token=old_token, opener=opener,
                     user_agent=user_agent, what="removing the previous pairing")
    except Outcome as err:
        return "already_removed" if err.code == EXIT_CONFIG else "remove_failed"
    return "removed"

def previous_token(args):
    """The token in use before a new pairing: the token file, else WRIST_BRIDGE_TOKEN."""
    return _read_private(bridge_token_file(args)) or os.environ.get("WRIST_BRIDGE_TOKEN", "").strip()

def claim_pairing_code(base_url, raw_code, *, opener=urllib.request.urlopen, timeout=BRIDGE_TIMEOUT_SECONDS,
                       user_agent=None):
    """Exchange an 8-character watch pairing code via POST /v1/pair/claim for a Bearer agent token."""
    code = re.sub(r"[\s\-]+", "", str(raw_code or "")).upper()
    if len(code) != 8:
        raise Outcome(EXIT_CONFIG, "error", "pairing code must be the 8 characters shown on PacePal")
    url = base_url.rstrip("/") + "/v1/pair/claim"
    body = json.dumps({"code": code}, ensure_ascii=True).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": user_agent or bridge_user_agent(),
        },
    )
    try:
        with opener(req, timeout=timeout) as resp:
            raw = resp.read()
        parsed = json.loads(raw.decode("utf-8"))
        token = str(parsed.get("token") or "").strip()
        if not token:
            raise Outcome(EXIT_NETWORK, "error", "Wrist Bridge returned no token for /v1/pair/claim")
        return token
    except urllib.error.HTTPError as err:
        detail = ""
        try:
            err_body = err.read()
            if err_body:
                parsed = json.loads(err_body.decode("utf-8", errors="replace"))
                if isinstance(parsed, dict):
                    detail = str(parsed.get("message") or parsed.get("error") or "")
        except Exception:
            detail = ""
        finally:
            err.close()
        if err.code == 429:
            raise Outcome(EXIT_RATE, "error", detail or "Wrist Bridge pairing rate limit (HTTP 429)") from None
        if err.code in (404, 409, 410, 422):
            raise Outcome(EXIT_CONFIG, "error", detail or f"pairing code rejected (HTTP {err.code})") from None
        raise Outcome(EXIT_NETWORK, "error", detail or f"Wrist Bridge returned HTTP {err.code} for /v1/pair/claim") from None
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        raise Outcome(EXIT_NETWORK, "error", "network error claiming pairing code from Wrist Bridge") from None

class BridgeClient:
    """Standard-library HTTP client for Wrist Bridge /v1/agent/* endpoints."""

    def __init__(
        self,
        base_url,
        token,
        *,
        opener=urllib.request.urlopen,
        timeout=BRIDGE_TIMEOUT_SECONDS,
        retries=BRIDGE_MAX_RETRIES,
        sleep=time.sleep,
    ):
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.opener = opener
        self.timeout = timeout
        self.retries = retries
        self.sleep = sleep

    def request(self, method, path, payload=None, *, status_outcomes=None, private_response=False, retry=True):
        url = self.base_url + path
        headers = {
            "Authorization": "Bearer " + self.token,
            "Accept": "application/json",
            "User-Agent": bridge_user_agent(),
        }
        data = None
        if payload is not None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        retries = self.retries if retry else 0
        for attempt in range(retries + 1):
            try:
                req = urllib.request.Request(url, data=data, method=method, headers=headers)
                with self.opener(req, timeout=self.timeout) as resp:
                    raw = resp.read()
                if not raw:
                    return {}
                try:
                    return json.loads(raw.decode("utf-8"))
                except ValueError:
                    raise Outcome(EXIT_NETWORK, "error", f"Wrist Bridge returned non-JSON for {path}") from None
            except urllib.error.HTTPError as err:
                err_detail = ""
                try:
                    err_body = err.read()
                    if err_body and not private_response:
                        parsed = json.loads(err_body.decode("utf-8", errors="replace"))
                        if isinstance(parsed, dict):
                            err_detail = str(parsed.get("detail") or parsed.get("error") or parsed.get("message") or "")
                            if isinstance(parsed.get("field"), str):
                                # A Bridge ValidationError names the rejected field.
                                err_detail = f"{parsed.get('message') or err_detail} [field={parsed['field']}]"
                except Exception:
                    err_detail = ""
                finally:
                    err.close()

                if status_outcomes and err.code in status_outcomes:
                    raise status_outcomes[err.code](err_detail) from None
                if err.code in (401, 403):
                    suffix = f": {err_detail}" if err_detail else "; re-pair watch and update WRIST_BRIDGE_TOKEN"
                    raise Outcome(EXIT_REFUSED, "error", f"Wrist Bridge refused token (HTTP {err.code}){suffix}",
                                  report="token_rejected") from None
                if err.code == 429:
                    suffix = f": {err_detail}" if err_detail else "; retry later"
                    raise Outcome(EXIT_RATE, "error", f"Wrist Bridge rate limit (HTTP 429){suffix}") from None
                if 500 <= err.code < 600:
                    if attempt < retries:
                        self.sleep(BRIDGE_RETRY_BACKOFF[min(attempt, len(BRIDGE_RETRY_BACKOFF) - 1)])
                        continue
                    suffix = f": {err_detail}" if err_detail else ""
                    raise Outcome(EXIT_NETWORK, "error", f"Wrist Bridge returned HTTP {err.code} for {path}{suffix}") from None
                suffix = f": {err_detail}" if err_detail else ""
                raise Outcome(EXIT_NETWORK, "error", f"Wrist Bridge rejected request (HTTP {err.code}) for {path}{suffix}") from None
            except ValueError:
                raise Outcome(EXIT_CONFIG, "error", "invalid Wrist Bridge URL or credential settings") from None
            except (urllib.error.URLError, TimeoutError, OSError):
                if attempt < retries:
                    self.sleep(BRIDGE_RETRY_BACKOFF[min(attempt, len(BRIDGE_RETRY_BACKOFF) - 1)])
                    continue
                raise Outcome(EXIT_NETWORK, "error", "network error reaching Wrist Bridge") from None

    def status(self):
        return self.request("GET", "/v1/agent/status", private_response=True)

    def unpair(self):
        """Delete this pairing on Bridge with its cards, webhook and readings."""
        return self.request("DELETE", "/v1/agent/pair", retry=False)

    def set_wake(self, url, authorization):
        # The payload contains the receiver credential, and the request header contains the Bridge token.
        target = urllib.parse.urlsplit(self.base_url)
        host = target.hostname
        loopback = host == "localhost"
        if target.scheme == "http" and host and not loopback:
            try:
                loopback = ipaddress.ip_address(host).is_loopback
            except ValueError:
                loopback = False
        if not host or target.username is not None or (target.scheme != "https" and not (target.scheme == "http" and loopback)):
            raise Outcome(EXIT_CONFIG, "error", "wake configuration requires an HTTPS Bridge or HTTP on loopback")
        # A repeated registration rotates the receiver's signing secret.
        return self.request(
            "PUT", "/v1/agent/webhook", {"url": url, "auth_header": authorization},
            private_response=True, retry=False,
            status_outcomes={422: lambda _: Outcome(EXIT_CONFIG, "error", "Wrist Bridge rejected the wake settings (HTTP 422)")},
        )

    def put_card(self, slot, card, status_outcomes=None):
        return self.request("PUT", f"/v1/agent/cards/{slot}", card, status_outcomes=status_outcomes)

    def check_in(self, slot, for_date, result, reason=None, *, until=None, recheck_at=None, host_next_run_at=None):
        body = {"slot": slot, "for_date": for_date, "result": result}
        if reason:
            cleaned = ascii_clean(reason, MAX_CHECKIN_REASON)
            if cleaned:
                body["reason"] = cleaned
        if until is not None:
            body["until"] = until
        if recheck_at:
            body["recheck_at"] = list(recheck_at)
        if host_next_run_at is not None:
            body["host_next_run_at"] = host_next_run_at
        return self.request("POST", "/v1/agent/checkins", body)

    def clear_card(self, slot, for_date, *, hold=False):
        body = {"for_date": for_date}
        if hold:
            body["hold"] = True
        return self.request("DELETE", f"/v1/agent/cards/{slot}", body)

def _extract_slot_card(status_data, slot):
    cards = (status_data or {}).get("cards")
    if isinstance(cards, dict):
        card = cards.get(slot)
        return card if isinstance(card, dict) else None
    if isinstance(cards, list):
        return next((c for c in cards if isinstance(c, dict) and c.get("slot") == slot), None)
    return None

def bridge_slot_done(status_data, slot, target_date):
    """Return (True, reason) if Wrist Bridge already has a card or completed checkin for slot/date."""
    card = _extract_slot_card(status_data, slot)
    if isinstance(card, dict) and card.get("for_date") == target_date:
        is_setup_card = (
            slot == "day"
            and card.get("headline") in ("SETUP OK", "連線成功", "连接成功")
            and card.get("state") == "payoff"
        )
        if not is_setup_card:
            return True, f"{slot} card for {target_date} already exists on Wrist Bridge"

    checkins = (status_data or {}).get("checkins")
    checkin = None
    if isinstance(checkins, dict):
        checkin = checkins.get(slot)
    elif isinstance(checkins, list):
        checkin = next((c for c in checkins if isinstance(c, dict) and c.get("slot") == slot), None)
    if (isinstance(checkin, dict)
            and checkin.get("for_date") == target_date
            and checkin.get("result") in ("card", "quiet")):
        return True, f"{slot} for {target_date} already completed on Wrist Bridge ({checkin['result']})"
    return False, None

def make_bridge(args, bridge_factory=None):
    if bridge_factory is not None:
        return bridge_factory()
    url, token = bridge_config(args)
    return BridgeClient(url, token)

def paired_watch_status(bridge):
    """Require the Bridge to confirm this agent's pairing before reporting success."""
    status = bridge.status()
    if not isinstance(status, dict) or status.get("paired") is not True:
        raise Outcome(EXIT_NETWORK, "error", "Wrist Bridge did not confirm a paired watch")
    return status
