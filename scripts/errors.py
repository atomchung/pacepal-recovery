"""Exit codes and the outcome raised for a non-fact result."""
from __future__ import annotations



EXIT_OK, EXIT_LATER, EXIT_DONE = 0, 10, 11

EXIT_CONFIG, EXIT_REFUSED, EXIT_RATE, EXIT_NETWORK = 2, 3, 4, 5

class Outcome(Exception):
    """A non-fact result: wait, already done, or stop with an exit code.

    ``details`` adds fields to the printed JSON; ``report`` names an anonymous failure kind sent to
    Wrist Bridge (see report_failure).
    """

    def __init__(self, code, status, reason, details=None, report=None):
        super().__init__(reason)
        self.code, self.status, self.reason = code, status, reason
        self.details, self.report = details or {}, report
