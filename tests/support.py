"""Shared synthetic fixtures for the brief.py tests: fake Garmin and Wrist Bridge, and a CLI harness.

Nothing here touches the network or a real account; every reading is made up.
"""
import contextlib
import datetime as dt
import io
import json
import os
import pathlib
import sys
import tempfile
import time
import unittest
from unittest import mock

# Never send anonymous failure reports to the real Wrist Bridge from tests.
os.environ["PACEPAL_FAILURE_REPORT"] = "0"

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import bridge_client  # noqa: E402
import cli  # noqa: E402
import face_update  # noqa: E402
import garmin_client  # noqa: E402
import protocol  # noqa: E402
import services  # noqa: E402

protocol.CHECK_SCHEMAS = True  # every run_result and task the tests produce is checked against schemas/

LIMITS_PATH = ROOT / "bridge" / "contracts" / "limits.json"
SAMPLE_FIXTURE = ROOT / "tests" / "fixture_sample.json"
# No test reads or writes the notes file in this checkout (private_context.DEFAULT_PATH).
# Set, not defaulted: a developer's own GARMIN_BRIEF_CONTEXT must never reach a test.
os.environ["GARMIN_BRIEF_CONTEXT"] = str(pathlib.Path(tempfile.mkdtemp(prefix="pacepal-test-")) / "context.json")
TZ = "Asia/Taipei"
# The jobs version every command `setup` prints carries; a `run` without it gets the update notice.
JOB = ("--jobs-version", str(services.JOBS_VERSION))
DAY = "2026-01-10"
UNREACHABLE_BRIDGE_URL = "http://127.0.0.1:9"
# No test reaches the production Bridge, even one that clears the environment: the default address
# becomes a closed local port for the whole test run.
bridge_client.DEFAULT_BRIDGE_URL = UNREACHABLE_BRIDGE_URL
bridge_client.LEGACY_BRIDGE_URL = UNREACHABLE_BRIDGE_URL
ENV_UNSET = ("GARMIN_BRIEF_TZ", "GARMIN_PERSONAL_API_KEY", "GARMIN_ACCESS_TOKEN", "GARMIN_BRIEF_FIXTURE", "GARMIN_COACH_PLAN",
             "GARMIN_BRIEF_LANG", "GARMIN_BRIEF_JOURNAL", "WRIST_BRIDGE_URL", "WRIST_BRIDGE_TOKEN",
             "PACEPAL_AGENT_HOST", "PACEPAL_WAKE_URL", "PACEPAL_WAKE_AUTHORIZATION",
             "PACEPAL_WAKE_SIGNING_SECRET_FILE")


def local_ms(text):
    """Encode a local wall-clock time the way Garmin's *Local fields do (as if it were UTC)."""
    return int(dt.datetime.fromisoformat(text).replace(tzinfo=dt.timezone.utc).timestamp() * 1000)


def epoch(local_iso, tz=TZ):
    from zoneinfo import ZoneInfo
    return int(dt.datetime.fromisoformat(local_iso).replace(tzinfo=ZoneInfo(tz)).timestamp())


def night(day, minutes, need=450, resp=14.0, next_need=460, start=None, end=None):
    return {"calendarDate": day, "sleepTimeSeconds": minutes * 60, "averageRespirationValue": resp,
            "sleepNeed": {"actual": need, "baseline": need, "feedback": "NO_CHANGE"},
            "nextSleepNeed": {"actual": next_need, "feedback": "INCREASED", "trainingFeedback": "INCREASED"},
            "sleepScores": {"overall": {"value": 72}},
            "sleepStartTimestampLocal": local_ms(start) if start else None,
            "sleepEndTimestampLocal": local_ms(end) if end else None,
            "sleepAlignment": {"optimalSleepWindowEndMins": 450}}


NIGHTS = [night(f"2026-01-{d:02d}", 420) for d in range(3, 10)] + [
    night("2026-01-10", 360, start="2026-01-10T00:30:00", end="2026-01-10T06:30:00")]
NIGHTS_BEFORE_SYNC = NIGHTS[:-1]  # last night's sleep has not reached Garmin yet
READY_HRV = {"hrvSummary": {"calendarDate": "2026-01-10", "lastNightAvg": 70, "weeklyAvg": 72,
                            "baseline": {"balancedLow": 65, "balancedUpper": 85}, "status": "BALANCED",
                            "createTimeStamp": "2026-01-10T00:30:00.0"}}


def workout(aid, start, kind="running", minutes=30, day=DAY):
    """A Garmin activity row that started at local HH:MM on day."""
    return {"activityId": aid, "activityName": kind.replace("_", " ").title(),
            "startTimeLocal": f"{day} {start}:00", "duration": minutes * 60, "elapsedDuration": minutes * 60,
            "activityType": {"typeKey": kind}}


class FakeGarmin:
    """Garmin Personal API double; counts requests."""

    def __init__(self, hrv=READY_HRV, nights=NIGHTS, rhr=None, acts=None, activities_error=None):
        self.requests, self._hrv, self._nights = 0, hrv, nights
        self._rhr = rhr if rhr is not None else {"restingHeartRate": 50, "lastSevenDaysAvgRestingHeartRate": 48}
        self._acts = acts if acts is not None else []
        self._activities_error = activities_error
        self.sleep_calls = []

    def __call__(self):
        return self

    def _count(self, value):
        self.requests += 1
        return value

    def hrv(self, day):
        return self._count(self._hrv)

    def sleep_nights(self, start, end):
        self.sleep_calls.append((start, end))
        return self._count([n for n in self._nights if start <= n["calendarDate"] <= end])

    def heart_rate(self, day):
        return self._count(self._rhr)

    def spo2(self, day):
        return self._count({"avgSleepSpO2": None, "lowestSpO2": None})

    def summary(self, day):
        return self._count({"data": [{"bodyBattery": {"latestValue": 60, "chargedValue": 40}}]})

    def activities(self, start_date, end_date, start=0, limit=20):
        self.requests += 1
        if self._activities_error is not None:
            raise self._activities_error
        matched = [a for a in self._acts
                   if (garmin_client.activity_local_date(a) or start_date) >= start_date
                   and (garmin_client.activity_local_date(a) or end_date) <= end_date]
        return matched[start:start + limit]


FullFakeGarmin = FakeGarmin


class FakeBridge:
    """In-memory Wrist Bridge client double with the /v1/agent/* semantics brief.py relies on."""

    token = "synthetic-local-only"

    def __init__(self, *, paired=True, last_sync_at=1796083200, cards=None, checkins=None, lang=None,
                 paired_at=None, morning_wait=None):
        self.paired = paired
        self.last_sync_at = last_sync_at
        self.paired_at = paired_at
        self.cards = {"morning": None, "day": None, "bedtime": None, **(cards or {})}
        self.checkins = {"morning": None, "day": None, "bedtime": None, **(checkins or {})}
        self.revisions = {"morning": 0, "day": 0, "bedtime": 0}
        self.receipts = []
        self.ver = 1
        self.clock = None  # epoch the test pretends is now; set by CliCase.call from --now
        self.watch_lang = lang
        self.watch_units = self.watch_pace_units = None
        self.app_version = "1.1.14"
        self.latest_face_version = "1.1.14"
        self.morning_wait = morning_wait
        self.status_calls = 0
        self.weekly_calls = []
        self.put_calls = []
        self.checkin_calls = []
        self.clear_calls = []
        self.put_answers = []  # queued replies for put_card, e.g. {"disposition": "superseded"}
        self.last_attempts = 1
        self.webhook = None
        # The user already heard how the first scheduled run went; None: not verified yet.
        self.setup_verified_at = 1767000000
        self.setup_calls = []

    def __call__(self):
        return self

    def now(self):
        return self.clock if self.clock is not None else int(time.time())

    def status(self):
        self.status_calls += 1
        if self.clock is not None:  # Bridge drops a card once it has ended
            for slot, card in self.cards.items():
                if card is not None and card.get("expires_at") is not None and card["expires_at"] <= self.clock:
                    self.cards[slot] = None
        out = {"paired": self.paired, "contract_version": 3, "last_sync_at": self.last_sync_at,
               "app_version": self.app_version, "latest_face_version": self.latest_face_version,
               "watch_lang": self.watch_lang, "watch_units": self.watch_units,
               "watch_pace_units": self.watch_pace_units, "cards": dict(self.cards),
               "checkins": dict(self.checkins), "slot_revisions": dict(self.revisions),
               "activity_receipts": list(self.receipts), "morning_wait": self.morning_wait}
        if self.paired_at is not None:
            out["paired_at"] = self.paired_at
        out["setup_verified_at"] = self.setup_verified_at
        return out

    def put_weekly(self, payload):
        self.weekly_calls.append(payload)

    def set_setup(self, verified):
        self.setup_calls.append(verified)
        if not verified:
            self.setup_verified_at = None
        elif not isinstance(self.setup_verified_at, int):
            self.setup_verified_at = self.now()
        return self.setup_verified_at

    def put_card(self, slot, card):
        self.put_calls.append((slot, card))
        if self.put_answers:
            return self.put_answers.pop(0)
        if "activity_key" in card:
            self.receipts.append({"for_date": card["for_date"], "delivery_key": card["activity_key"]})
            if card.get("record_only"):
                return {"disposition": "recorded"}
        self.ver += 1
        now = self.now()
        saved = {k: v for k, v in card.items() if k not in ("show_in_min", "expires_in_min", "expected_slot_ver")}
        saved.update(slot=slot, ver=self.ver)
        saved.setdefault("show_at", now + 60 * card.get("show_in_min", 0))
        saved.setdefault("expires_at", now + 60 * card.get("expires_in_min", 600))
        self.cards[slot] = saved
        self.revisions[slot] += 1
        self.checkins[slot] = {"for_date": card["for_date"], "result": "card", "at": now}
        return {"ver": self.ver}

    def check_in(self, slot, for_date, result, reason=None, *, until=None, recheck_at=None, host_next_run_at=None):
        entry = {"slot": slot, "for_date": for_date, "result": result, "reason": reason, "at": self.now()}
        if until is not None:
            entry.update(until=until, recheck_at=list(recheck_at or []))
        if host_next_run_at is not None:
            entry["host_next_run_at"] = host_next_run_at
        self.checkins[slot] = entry
        self.checkin_calls.append(entry)
        return {"ok": True, **entry}

    def clear_card(self, slot, for_date):
        self.clear_calls.append((slot, for_date))
        self.cards[slot] = None
        self.revisions[slot] += 1
        self.check_in(slot, for_date, "quiet")
        return {"slot": slot, "for_date": for_date, "result": "quiet", "cleared": True}

    def set_wake(self, url, authorization, *, poll=False):
        if poll:
            self.webhook = ("poll", None)
            self.kept_wakes = [{"id": "msg_" + "0" * 32, "reason": "ping", "at": self.now()}]
            return {"configured": True, "delivery": "poll"}
        self.webhook = (url, authorization) if url else None
        if not url:
            return {"configured": False}
        return {"configured": True, "delivery": "push", "url": url, "signing_secret": "synthetic-signing",
                "test": {"result": "http_accepted", "http_status": 204}}

    def wakes(self):
        """The wakes a poll registration keeps: [{id, reason, at}]."""
        return list(getattr(self, "kept_wakes", []))

    def unpair(self):
        self.paired = False
        return {"unpaired": True}


def load_limits():
    return json.loads(LIMITS_PATH.read_text(encoding="utf-8"))


def assert_card_valid(test, slot, card, now_ts=None):
    """A card brief.py sent satisfies the Bridge contract in limits.json."""
    import coach
    limits = load_limits()
    max_len = limits["max_lengths"]
    test.assertIn(slot, limits["slots"])
    test.assertIn(card["state"], limits["states"])
    test.assertIn(card["tone"], limits["tones"])
    for field in ("headline", "sub", "detail"):
        text = card[field]
        test.assertTrue(isinstance(text, str) and text and coach.is_printable_watch_text(text), f"bad {field}: {text!r}")
        test.assertLessEqual(len(text), max_len[field])
    test.assertEqual(card["headline"], card["headline"].upper())
    if "expires_in_min" in card:
        test.assertGreater(card["expires_in_min"], 0)
        test.assertLessEqual(card["expires_in_min"] * 60, limits["max_card_ttl_seconds"])
    else:
        test.assertGreater(card["expires_at"], card["show_at"])
        if now_ts is not None:
            test.assertGreater(card["expires_at"], now_ts)
            test.assertLessEqual(card["expires_at"] - now_ts, limits["max_card_ttl_seconds"])
    wire = {k: v for k, v in card.items() if k not in ("for_date", "show_in_min", "expires_in_min", "activity_key",
                                                       "expected_slot_ver", "record_only")}
    wire.setdefault("show_at", 1796083200)
    wire.setdefault("expires_at", 1796095800)
    wire["ver"] = 999
    raw = json.dumps({"ver": 999, "card": wire, "next_at": 1796134500, "agent_seen_at": 1796083300},
                     separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    test.assertLessEqual(len(raw), limits["max_sync_response_bytes"])


@contextlib.contextmanager
def unset(name):
    saved = os.environ.pop(name, None)
    try:
        yield
    finally:
        if saved is not None:
            os.environ[name] = saved


def _now_of(argv):
    argv = list(argv)
    if "--now" in argv:
        return argv[argv.index("--now") + 1]
    return None


class CliCase(unittest.TestCase):
    """A temporary state directory, a clean environment and helpers that run brief.py in-process."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = pathlib.Path(self.tmp.name)
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        for name in ENV_UNSET:
            stack.enter_context(unset(name))
        os.environ["GARMIN_BRIEF_STATE_DIR"] = self.tmp.name
        # Tests never reach the production Bridge: a request a test did not stub goes to a closed
        # local port and fails there. A test that needs a Bridge passes a stub or a local server.
        os.environ["WRIST_BRIDGE_URL"] = UNREACHABLE_BRIDGE_URL
        self.addCleanup(os.environ.pop, "WRIST_BRIDGE_URL", None)
        os.environ["WRIST_BRIDGE_TOKEN_FILE"] = str(self.root / "no-token")
        os.environ["GARMIN_ACCESS_TOKEN_FILE"] = str(self.root / "no-garmin-token")
        stack.enter_context(unset("GARMIN_BRIEF_CONTEXT"))
        notes = tempfile.TemporaryDirectory()
        self.addCleanup(notes.cleanup)
        self.context_file = pathlib.Path(notes.name) / "context.json"
        os.environ["GARMIN_BRIEF_CONTEXT"] = str(self.context_file)
        self.addCleanup(os.environ.pop, "GARMIN_BRIEF_STATE_DIR", None)
        self.addCleanup(os.environ.pop, "GARMIN_ACCESS_TOKEN_FILE", None)
        self.addCleanup(os.environ.pop, "WRIST_BRIDGE_TOKEN_FILE", None)
        self.garmin = FakeGarmin()
        self.bridge = FakeBridge()

    def call(self, *argv, garmin=None, bridge=None, stdin=None, opener=None, factories=True):
        """Run one command; returns (exit code, parsed JSON)."""
        garmin = garmin if garmin is not None else self.garmin
        bridge = bridge if bridge is not None else self.bridge
        now = _now_of(argv)
        if isinstance(bridge, FakeBridge):
            bridge.clock = epoch(now) if now else None
        out = io.StringIO()
        kwargs = {"stdin": io.StringIO(stdin if isinstance(stdin, str) else json.dumps(stdin) if stdin is not None else ""),
                  "stdout": out, "opener": opener}
        if factories:
            kwargs.update(garmin_factory=garmin, bridge_factory=bridge)
        code = cli.main(list(argv), **kwargs)
        text = out.getvalue()
        return code, json.loads(text)

    def ok(self, *argv, **kwargs):
        code, out = self.call(*argv, **kwargs)
        self.assertEqual(code, 0, out)
        return out

    def after_card(self, result, now, **kwargs):
        """result with what its morning card's submit hands out added, the card skipped: the weekly
        review and the daily questions follow the card, so they come from that submit."""
        card = [t for t in result["tasks"] if t["kind"] == "morning_card"]
        if not card:
            return result
        after = self.ok("submit", "--task", card[0]["task_id"], "--now", now, stdin={"decision": "skip"}, **kwargs)
        return dict(result, tasks=result["tasks"] + after["tasks"])

    def pin_score(self, value):
        """Make the program's morning recovery score `value` (None: no score) for the rest of the test."""
        import evidence
        import recovery_score
        result = None if value is None else {
            "score": value, "band": recovery_score.band(value), "version": recovery_score.VERSION,
            "used": [], "missing": [], "calibrating": False, "capped": False}
        patcher = mock.patch.object(evidence, "morning_recovery_score", lambda *args, **kwargs: result)
        patcher.start()
        self.addCleanup(patcher.stop)

    def submit(self, task, answer=None, now=None, **kwargs):
        """Hand back an answer for a task (dict or task_id); returns (exit code, output)."""
        task_id = task["task_id"] if isinstance(task, dict) else task
        argv = ["submit", "--task", task_id] + (["--now", now] if now else [])
        return self.call(*argv, stdin=answer if answer is not None else {}, **kwargs)

    def task(self, result, kind=None):
        """The single task of a run_result (of kind, when given)."""
        self.assertEqual(result.get("kind"), "run_result", result)
        tasks = [t for t in result["tasks"] if kind is None or t["kind"] == kind]
        self.assertEqual(len(tasks), 1, result)
        return tasks[0]

    def sent(self, slot=None, bridge=None):
        bridge = bridge or self.bridge
        calls = [card for s, card in bridge.put_calls if slot is None or s == slot]
        return calls[-1] if calls else None
