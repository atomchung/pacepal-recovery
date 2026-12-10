"""Exit codes and the error contract.

Every exit code comes from EXITS below; nothing else in brief.py returns or exits with a number.

  code  kind           retryable  meaning
  0     ok             -          the JSON result is the answer (facts, a task, or a finished action)
  1     internal       no         a bug in brief.py; report it with the JSON message
  2     config         no         a setting, flag, input JSON or plan file is wrong; fix what the message names
  3     auth           no         Garmin or Wrist Bridge refused the credentials
  4     rate_limit     yes        HTTP 429; stop until later (``retry_after`` seconds when known)
  5     transient      yes        network error, timeout, 5xx or an unreadable answer; the next run retries
  10    not_ready      yes        not yet: last night's sleep or a workout has not reached Garmin
  11    nothing_to_do  no         already done, held, superseded, expired, or the day's window closed

A non-zero exit prints one JSON object of this shape, plus the fields named in ``details``:

  {"status": "error", "error": {"kind": "...", "message": "...", "retryable": true|false}}

For exit 10 and 11 ``status`` names the outcome instead of "error" (for example "awaiting_sleep" or
"already_sent"), because those are normal results, not failures.

Errors raise BriefError. Normal outcomes that end a step without facts (not_ready, nothing_to_do) are
returned as Stop values, never raised.
"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class ExitKind:
    name: str
    code: int
    retryable: bool
    error: bool


OK = "ok"
INTERNAL = "internal"
CONFIG = "config"
AUTH = "auth"
RATE_LIMIT = "rate_limit"
TRANSIENT = "transient"
NOT_READY = "not_ready"
NOTHING_TO_DO = "nothing_to_do"

EXITS = {kind.name: kind for kind in (
    ExitKind(OK, 0, False, False),
    ExitKind(INTERNAL, 1, False, True),
    ExitKind(CONFIG, 2, False, True),
    ExitKind(AUTH, 3, False, True),
    ExitKind(RATE_LIMIT, 4, True, True),
    ExitKind(TRANSIENT, 5, True, True),
    ExitKind(NOT_READY, 10, True, False),
    ExitKind(NOTHING_TO_DO, 11, False, False),
)}
ERROR_KINDS = tuple(name for name, kind in EXITS.items() if kind.error)
STOP_KINDS = (NOT_READY, NOTHING_TO_DO)


def exit_code(kind):
    """The process exit code for an EXITS kind."""
    return EXITS[kind].code


class BriefError(Exception):
    """A failure: the run cannot produce its result.

    ``report`` names an anonymous failure kind for Wrist Bridge (see bridge_client.report_failure);
    ``http_status``, ``field`` and ``retry_after`` describe an HTTP refusal when there was one.
    """

    def __init__(self, kind, message, *, details=None, report=None, http_status=None, field=None,
                 retry_after=None):
        if kind not in ERROR_KINDS:
            raise ValueError(f"unknown error kind {kind!r}")
        super().__init__(message)
        self.kind, self.message = kind, message
        self.details = dict(details or {})
        self.report, self.http_status, self.field, self.retry_after = report, http_status, field, retry_after

    @property
    def code(self):
        return exit_code(self.kind)

    def payload(self):
        extra = dict(self.details)
        if self.retry_after is not None:
            extra.setdefault("retry_after", self.retry_after)
        return {**extra, "status": "error", "error": {
            "kind": self.kind, "message": self.message, "retryable": EXITS[self.kind].retryable}}


@dataclass
class Stop:
    """A normal outcome without facts: not ready yet, or nothing to do. Returned, never raised."""

    kind: str
    status: str
    reason: str
    details: dict = field(default_factory=dict)
    checkin_reason: str = None  # the code Wrist Bridge records with a check-in (limits.json checkin_reasons)

    def __post_init__(self):
        if self.kind not in STOP_KINDS:
            raise ValueError(f"unknown stop kind {self.kind!r}")

    @property
    def code(self):
        return exit_code(self.kind)

    def payload(self):
        return {**self.details, "status": self.status, "error": {
            "kind": self.kind, "message": self.reason, "retryable": EXITS[self.kind].retryable}}


def later(status, reason, *, checkin_reason=None, **details):
    """Stop: not ready yet (exit 10)."""
    return Stop(NOT_READY, status, reason, details, checkin_reason)


def done(status, reason, *, checkin_reason=None, **details):
    """Stop: nothing to do (exit 11)."""
    return Stop(NOTHING_TO_DO, status, reason, details, checkin_reason)


def internal_payload(message):
    return {"status": "error", "error": {"kind": INTERNAL, "message": message,
                                         "retryable": EXITS[INTERNAL].retryable}}
