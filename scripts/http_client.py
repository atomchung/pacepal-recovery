"""The one HTTP layer for Garmin and Wrist Bridge calls.

Every call has a timeout. Only calls the caller marks ``retry`` (a read, or a write the server keys
so a repeat changes nothing) are repeated, after a jittered backoff, on a network error, a timeout,
HTTP 408, 5xx or 429. A Retry-After header sets the minimum wait; one longer than MAX_RETRY_AFTER
is not waited for. Other 4xx answers are validation errors and are never repeated.

Failures raise errors.BriefError: 401/403 -> auth, 429 -> rate_limit, 408/5xx/network -> transient,
other 4xx -> config.
"""
from __future__ import annotations

import email.utils
import json
import random
import socket
import time
import urllib.error
import urllib.request
from dataclasses import dataclass

import errors

DEFAULT_TIMEOUT_SECONDS = 15
MAX_RETRIES = 2
BACKOFF_BASE_SECONDS = 0.5
BACKOFF_CAP_SECONDS = 8.0
MAX_RETRY_AFTER = 30


@dataclass
class Reply:
    status: int
    body: bytes
    attempts: int

    @property
    def retried(self):
        return self.attempts > 1


def retry_after_seconds(value, now=None):
    """Seconds from a Retry-After header (delta seconds or an HTTP date), or None."""
    if value is None:
        return None
    text = str(value).strip()
    if text.isdigit():
        return int(text)
    try:
        when = email.utils.parsedate_to_datetime(text)
    except (TypeError, ValueError):
        return None
    if when is None:
        return None
    return max(0, int(when.timestamp() - (time.time() if now is None else now)))


def backoff_seconds(attempt, rand=random.random):
    """Equal-jitter exponential backoff for the given 0-based attempt."""
    ceiling = min(BACKOFF_CAP_SECONDS, BACKOFF_BASE_SECONDS * (2 ** attempt))
    return ceiling / 2 + rand() * ceiling / 2


def error_detail(raw):
    """(message, field) from a JSON error body; ('', None) when it has none."""
    try:
        parsed = json.loads(raw.decode("utf-8", errors="replace")) if raw else None
    except ValueError:
        return "", None
    if not isinstance(parsed, dict):
        return "", None
    message = str(parsed.get("detail") or parsed.get("message") or parsed.get("error") or "")
    field = parsed.get("field") if isinstance(parsed.get("field"), str) else None
    return message, field


REPLACED_FIELDS = ("replaced_by", "replaced_at", "first_notice")


def replaced_notice(raw):
    """The fields of Wrist Bridge's 401 `pairing_replaced` (the watch now has another assistant), else None."""
    try:
        parsed = json.loads(raw.decode("utf-8", errors="replace")) if raw else None
    except ValueError:
        return None
    if not isinstance(parsed, dict) or parsed.get("error") != "pairing_replaced":
        return None
    return {key: parsed[key] for key in REPLACED_FIELDS if key in parsed}


def classify(status, service, what, detail, field, retry_after, report_auth=None, replaced=None):
    """The BriefError for an HTTP refusal; ``replaced`` is a 401's replaced_notice."""
    suffix = f": {detail}" if detail else ""
    if status in (401, 403):
        return errors.BriefError(errors.AUTH, f"{service} refused the credentials (HTTP {status}) while {what}{suffix}",
                                 http_status=status, report=report_auth if replaced is None else None,
                                 details={"replaced": replaced} if replaced is not None else None)
    if status == 429:
        return errors.BriefError(errors.RATE_LIMIT, f"{service} rate limit (HTTP 429) while {what}{suffix}",
                                 http_status=status, retry_after=retry_after)
    if status == 408 or status >= 500:
        return errors.BriefError(errors.TRANSIENT, f"{service} returned HTTP {status} while {what}{suffix}",
                                 http_status=status, retry_after=retry_after)
    return errors.BriefError(errors.CONFIG, f"{service} rejected the request (HTTP {status}) while {what}{suffix}",
                             http_status=status, field=field)


def request(method, url, *, service, what, headers=None, body=None, timeout=DEFAULT_TIMEOUT_SECONDS,
            retry=False, retries=MAX_RETRIES, opener=urllib.request.urlopen, sleep=time.sleep,
            rand=random.random, private_errors=False, report_auth=None):
    """Send one request and return its Reply, repeating it only when ``retry`` allows.

    private_errors: never copy the error body into the message (it may echo a credential).
    report_auth: failure kind to report anonymously when the credentials are refused.
    """
    attempts = (retries if retry else 0) + 1
    for attempt in range(attempts):
        last = attempt == attempts - 1
        try:
            req = urllib.request.Request(url, data=body, method=method, headers=dict(headers or {}))
            with opener(req, timeout=timeout) as resp:
                return Reply(getattr(resp, "status", None) or 200, resp.read(), attempt + 1)
        except urllib.error.HTTPError as err:
            try:
                raw = err.read() if err.fp is not None else b""
            except Exception:
                raw = b""
            finally:
                if err.fp is not None:  # Python 3.9 cannot close an HTTPError made without a body
                    err.close()
            detail, field = ("", None) if private_errors else error_detail(raw)
            if private_errors:
                _, field = error_detail(raw)
            wait = retry_after_seconds(err.headers.get("Retry-After") if err.headers else None)
            failure = classify(err.code, service, what, detail, field, wait, report_auth,
                               replaced=replaced_notice(raw) if err.code == 401 else None)
            repeatable = failure.kind in (errors.TRANSIENT, errors.RATE_LIMIT)
            if not repeatable or last or (wait is not None and wait > MAX_RETRY_AFTER):
                raise failure from None
            sleep(max(wait or 0, backoff_seconds(attempt, rand)))
        except ValueError:
            raise errors.BriefError(errors.CONFIG, f"invalid {service} URL while {what}") from None
        except (urllib.error.URLError, TimeoutError, socket.timeout, OSError):
            if last:
                raise errors.BriefError(errors.TRANSIENT, f"network error reaching {service} while {what}") from None
            sleep(backoff_seconds(attempt, rand))
    raise AssertionError("unreachable")


def json_object(reply, *, service, what, empty_ok=True):
    """The reply body as a JSON object; an empty body is {} when empty_ok."""
    if not reply.body:
        if empty_ok:
            return {}
        raise errors.BriefError(errors.TRANSIENT, f"{service} sent an empty answer while {what}")
    try:
        parsed = json.loads(reply.body.decode("utf-8"))
    except ValueError:
        raise errors.BriefError(errors.TRANSIENT, f"{service} sent an answer that is not JSON while {what}") from None
    if not isinstance(parsed, dict):
        raise errors.BriefError(errors.TRANSIENT, f"{service} sent an unexpected answer while {what}")
    return parsed
