import datetime as dt
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo

import support  # noqa: F401
import evidence
import garmin_client
import weekly_page
import weekly_report
import weekly_review

NOW = dt.datetime(2026, 12, 14, 8, tzinfo=ZoneInfo("Asia/Taipei"))
WEEK = weekly_review.last_week(NOW.date())


def example():
    steps = [8190, 9680, 6245, 8450, 8720, 10460, 5680]
    sleep = [423, 451, 430, 462, 415, 440, 433]
    sessions = {day: [] for day in WEEK}
    for i, minutes in [(1, 30), (3, 20), (5, 30)]:
        sessions[WEEK[i]] = [("健走" if i != 3 else "重訓", minutes * 60)]
    nights = {day: dict(sleep_minutes=n) for day, n in zip(weekly_report.sleep_dates(WEEK), sleep)}
    targets = {day: dict(steps=n, step_goal=8000) for day, n in zip(WEEK, steps)}
    return weekly_report.report(WEEK, NOW, nights, sessions, targets)


class ReportTest(unittest.TestCase):
    def test_example_and_zero_sleep(self):
        r = example()
        self.assertEqual(r["summary"], dict(ac=7, active=3, minutes=80, nights=7, sleep=436,
                                            hits=5, count=7, delta={}))
        self.assertEqual(r["days"][6]["sleep"], 433)
        r = weekly_report.report(WEEK, NOW, {}, None, {}, WEEK[4])
        self.assertEqual(r["days"][:4], [None] * 4)
        self.assertIsNone(r["summary"]["minutes"])
        self.assertIsNone(r["summary"]["sleep"])
        self.assertEqual(weekly_review.review(NOW.date(), {})["sleep_nights"], 0)

    def test_provider_filters_duplicates_partial_days_and_timers(self):
        item = dict(activityId=1, duration=1800, activityType="running", startTimeLocal=WEEK[0])
        g = garmin_client.FixtureGarmin(dict(activities=[item, item, dict(item, activityId=2, parentActivityId=1),
                                                        dict(item, activityId=3, activityType="timer")],
            weekly_summaries=[dict(calendarDate=d, totalSteps=7000, dailyStepGoal=goal, isComplete=i != 1)
                              for i, (d, goal) in enumerate(zip(WEEK, [7000, 1000, 0, 9000]))]))
        data = evidence.weekly_review_inputs(g, NOW.date(), with_journal=False)
        r = weekly_report.report(WEEK, NOW, {}, data["activities"], data["summaries"])
        self.assertEqual((r["summary"]["minutes"], r["summary"]["count"], r["summary"]["hits"]), (30, 2, 1))

    def test_run_comparison_uses_evidence_and_never_shares_course_id(self):
        run = dict(activityType="running", courseId="secret", distance=5000, duration=1500,
                   averageHR=145, startTimeLocal=WEEK[2])
        previous = dict(run, duration=1550, startTimeLocal="2026-11-30")
        def insight(other):
            return weekly_report.comparable_run(evidence.weekly_runs([run, other]), WEEK)
        self.assertEqual(insight(previous)["key"], "快了 10 秒")
        self.assertNotIn("secret", str(insight(previous)))
        for different in [dict(courseId="other"), dict(distance=4000), dict(averageHR=158), dict(duration=1490)]:
            self.assertFalse(insight(dict(previous, **different)))

    def test_private_page_retry_and_binding(self):
        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, GARMIN_BRIEF_STATE_DIR=root):
            report = example()
            review = dict(report=report, page="Page")
            task = dict(evidence=dict(weekly_review=review, journal_ask={"private": True}))
            request = dict(owner="a", viewer="a", private=True, page="one", complete=True,
                           reports=[{"weekStart": "2026-11-30"}])
            review["page"] = "Space"
            self.assertEqual(weekly_page.prepare(task, request), dict(action="upsertWeeklyReport", report=report))
            request["reports"].append(report)
            self.assertEqual(weekly_page.prepare(task, request)["action"], "verified")
            for changes in [dict(viewer="b"), dict(viewer="b", owner="b"), dict(page="two"), dict(private=False),
                            dict(complete=False), dict(reports=[]), dict(reports=[report, report])]:
                with self.assertRaises(ValueError):
                    weekly_page.prepare(task, dict(request, **changes))

    def test_grok_persistent_history_and_receipts(self):
        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, PACEPAL_GROK_STORE=root):
            report = example()
            review = dict(report=report, page="Page")
            task = dict(evidence=dict(weekly_review=review, journal_ask={"private": True}))
            request = dict(owner="a", viewer="a", private=True, page="one")
            def send(**kw):
                return weekly_page.prepare(task, dict(request, **kw))
            def ack(result):
                return send(receipt=dict(page="one", revision=result["revision"], success=True))
            with self.assertRaises(ValueError):
                send()
            first = send(newEmptyPage=True)
            self.assertEqual(first["reports"], [report])
            self.assertEqual(send(), first)
            self.assertEqual(ack(first)["action"], "acknowledged")
            self.assertEqual(send()["action"], "acknowledged")
            for changes in [dict(viewer="b"), dict(viewer="b", owner="b"), dict(page="two"), dict(private=False)]:
                with self.assertRaises(ValueError):
                    send(**changes)
            next_week = dict(report, weekStart="2026-12-14", asOf="2026-12-21T08:00:00+08:00")
            review["report"] = next_week
            second = send()
            self.assertEqual(second["reports"], [report, next_week])
            with self.assertRaises(ValueError):
                ack(first)
            ack(second)
            review["report"] = dict(next_week, note="B", asOf="2026-12-21T09:00:00+08:00")
            with self.assertRaises(ValueError):
                send()
            path = Path(root) / "pacepal-weekly-v1.json"
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            path.write_text("{}")
            with self.assertRaises(KeyError):
                send()
            self.assertEqual(path.read_text(), "{}")

    def test_outbox_survives_expired_task_and_retries_older_week_first(self):
        with tempfile.TemporaryDirectory() as root, patch.dict(
                os.environ, GARMIN_BRIEF_STATE_DIR=root, PACEPAL_GROK_STORE=root):
            first = example()
            last = dict(first, weekStart="2026-12-14", asOf="2026-12-21T08:00:00+08:00")
            for host in ("Space", "Page"):
                review = dict(page=host, report=first)
                task = dict(evidence=dict(weekly_review=review))
                request = dict(page="one", private=True, owner="a", viewer="a",
                               complete=True, reports=[], newEmptyPage=True)
                pending = Path(root) / "weekly-outbox" / host
                weekly_page.enqueue(review)
                self.assertFalse(list(pending.glob("*.json")))
                weekly_page.deliver(task, request)
                review["report"] = last
                weekly_page.enqueue(review)
                for changes in [dict(owner="b", viewer="b"), dict(page="two")]:
                    with self.assertRaises(ValueError):
                        weekly_page.deliver(task, dict(request, **changes))
                with self.assertRaises(ValueError):
                    weekly_page.deliver(task, dict(request, private=False))
                self.assertEqual(len(list(pending.glob("*.json"))), 2)
                for report in (first, last):
                    result = weekly_page.deliver(task, request)
                    if host == "Space":
                        self.assertEqual(result["report"], report)
                        request["reports"].append(report)
                    else:
                        self.assertEqual(result["reports"][-1], report)
                        request["receipt"] = dict(page="one", revision=result["revision"], success=True)
                self.assertEqual(weekly_page.deliver(task, request)["weekStart"], last["weekStart"])
                self.assertFalse(list(pending.glob("*.json")))

    def test_workout_category_excludes_private_titles(self):
        items = [dict(activityName=name, activityType="running", startTimeLocal=WEEK[0],
                      activityId=i, duration=1200) for i, name in enumerate(["Intervals", "Private address"])]
        sessions = evidence.weekly_sessions(items, NOW.date() - dt.timedelta(days=7), NOW.date())
        self.assertEqual(sessions[WEEK[0]], [("間歇跑", 1200), ("跑步", 1200)])

    def test_unknown_step_coverage(self):
        rows = [dict(calendarDate=d, totalSteps=5000, dailyStepGoal=4000) for d in WEEK[:2]]
        rows[1]["isComplete"] = None
        self.assertEqual(evidence.weekly_steps(type("Source", (), {"summaries": lambda *_: rows})(),
                                               WEEK[0], WEEK[-1]), {})
