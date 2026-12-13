"""Overlapping runs on one machine keep each other's state; `pair --wait` follows the clock."""
import datetime as dt
import threading
import time
import unittest
from unittest.mock import patch

import support
import onboarding
import pairing
import state

TZ = dt.timezone(dt.timedelta(hours=8))


def slow(read):
    """read, then pause, so two writers that do not wait for each other both read the old file."""
    def wrapper(*args, **kwargs):
        value = read(*args, **kwargs)
        time.sleep(0.02)
        return value
    return wrapper


def together(calls):
    threads = [threading.Thread(target=call) for call in calls]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()


class StateWritersTest(support.CliCase):
    def test_overlapping_chat_records_keep_every_slot(self):
        slots = [f"slot{n}" for n in range(8)]
        with patch.object(state, "chat_ledger", slow(state.chat_ledger)):
            together([lambda s=s: state.record_chat("2026-01-10", s) for s in slots])
        self.assertEqual(sorted(k for k, v in state.chat_ledger()["2026-01-10"].items() if v is True), slots)

    def test_overlapping_onboarding_marks_keep_every_mark(self):
        marks = [f"mark{n}" for n in range(8)]
        with patch.object(onboarding, "load_marks", slow(onboarding.load_marks)):
            together([lambda m=m: state.mark_onboarding(**{m: 1}) for m in marks])
        saved = onboarding.load_marks(state.state_dir())
        self.assertEqual(sorted(k for k in saved if k.startswith("mark")), marks)


class PairWaitClockTest(unittest.TestCase):
    def run_wait(self, rounds):
        """pair --wait over `rounds` of (stage, details); returns the result and each round's time."""
        seen, replies = [], iter(rounds)
        times = iter(dt.datetime(2026, 1, 10, 23, 59, 30, tzinfo=TZ) + dt.timedelta(seconds=30 * n)
                     for n in range(len(rounds) + 1))
        ticks = [0]

        def stage(conn, when, lang, bridge_factory):
            seen.append(when)
            return next(replies)

        def sleep(seconds):
            ticks[0] += seconds

        real = pairing.ev.parse_now
        conn = {"url": "https://bridge.test", "token_file": None}
        with patch.object(pairing, "_stage", stage), \
                patch.object(pairing.ev, "parse_now", lambda text, tz: next(times) if not text else real(text, tz)), \
                patch.object(pairing.services, "saved_setup", lambda: {"timezone": "Asia/Taipei"}):
            result = pairing.wait(conn, 30 * (len(rounds) - 1), sleep=sleep, clock=lambda: ticks[0])
        return result, seen

    def test_each_round_reads_the_time_again_across_midnight(self):
        claimed = ("watch_claimed", {"last_sync_at": None})
        result, seen = self.run_wait([claimed, claimed, claimed])
        self.assertEqual([w.date().isoformat() for w in seen], ["2026-01-10", "2026-01-11", "2026-01-11"])
        self.assertEqual(len(set(seen)), 3)

    def test_a_later_round_that_sent_the_card_clears_the_earlier_failure(self):
        failed = ("watch_synced", {"last_sync_at": 1, "setup_card": "failed", "setup_card_error": "Bridge down"})
        sent = ("watch_synced", {"last_sync_at": 1, "setup_card": "sent", "test_card_ver": 7})
        result, _ = self.run_wait([failed, sent])
        self.assertEqual(result["setup_card"], "sent")
        self.assertNotIn("setup_card_error", result)
        self.assertNotIn("not sent", result["next"]["say"])


if __name__ == "__main__":
    unittest.main()
