"""Synthetic private chat imports only."""
import datetime as dt
import json

from support import CliCase, DAY, TZ, FakeGarmin, workout
import external_records as records

NOW = dt.datetime.fromisoformat(DAY + "T19:00:00+08:00")


def sample(kind="activity", day=DAY, source="Example App"):
    row = dict(source=source, kind=kind, start_time=day + "T05:00:00+08:00",
               end_time=day + "T06:00:00+08:00")
    if kind == "activity":
        return dict(row, sport="running", distance_m=5000)
    if kind == "sleep":
        return dict(row, asleep_minutes=48)
    sets = [dict(type="warmup", weight_kg=None, reps=None),
            dict(type="normal", weight_kg=0, reps=8), dict(type="normal", weight_kg=0, reps=6)]
    return dict(row, title="Private title", exercises=[dict(title="Private exercise", sets=sets)])


class Records(CliCase):
    def save(self, row):
        return self.ok("records", "save", "--confirmed", stdin=json.dumps(row))

    def test_preview_save_duplicate_conflict_and_removal(self):
        row = sample()
        raw = json.dumps(row)
        self.assertFalse(self.ok("records", "preview", stdin=raw)["saved"])
        self.assertNotEqual(self.call("records", "save", stdin=raw)[0], 0)
        self.assertFalse(records.path().exists())
        saved = self.save(row)
        self.assertTrue(saved["saved"])
        self.assertEqual(records.path().stat().st_mode & 0o777, 0o600)
        replay = dict(row, start_time="2026-01-09T21:00:00Z", source="example app", distance_m=5000.0)
        self.assertTrue(self.save(replay)["duplicate"])
        self.assertNotEqual(self.call("records", "save", "--confirmed",
                                      stdin=json.dumps(dict(row, distance_m=5100)))[0], 0)
        self.assertEqual(self.ok("records", "show", saved["id"])["record"], row)
        self.assertEqual(len(self.ok("records", "list")["records"]), 1)
        self.assertNotEqual(self.call("records", "remove", saved["id"])[0], 0)
        self.assertTrue(self.ok("records", "remove", saved["id"], "--confirmed")["removed"])
        self.assertEqual(self.ok("records", "list")["records"], [])
        self.assertEqual(self.garmin.requests, 0)

    def test_sanitized_failures_and_unreadable_storage(self):
        for raw in ['{"kind":"private-note","kind":"sleep"}', 'x' * (records.LIMIT + 1),
                    *map(json.dumps, [dict(sample(), token="private-note"), dict(sample(), distance_m=True),
                                      dict(sample(), start_time=DAY+"T03:00"), dict(sample(), distance_m=-1),
                                      dict(sample(), distance_m=float("nan")), dict(sample("sleep"), asleep_minutes=61),
                                      dict(sample("sleep"), asleep_minutes=None), sample("activity", "2999-01-01"),
                                      dict(sample("strength"), exercises=[None])])]:
            code, out = self.call("records", "save", "--confirmed", stdin=raw)
            self.assertNotEqual(code, 0)
            self.assertNotIn("private-note", str(out))
        self.assertFalse(records.path().exists())
        records.path().write_text("private-note")
        facts = {}
        records.enrich(facts, NOW)
        self.assertTrue(facts["external_review_unavailable"])
        self.assertNotEqual(self.call("records", "save", "--confirmed", stdin=json.dumps(sample()))[0], 0)
        self.assertEqual(records.path().read_text(), "private-note")

    def test_chat_only_no_garmin_score_or_schedule_change(self):
        args = ("--tz", TZ, "--now", NOW.isoformat())
        original = self.ok("morning", "--preview", *args)
        row = sample("strength")
        saved = self.save(row)
        self.assertEqual(self.ok("records", "show", saved["id"])["record"], row)
        facts = self.ok("morning", "--preview", *args)
        self.assertNotIn("external_review", original)
        self.assertNotIn("reply_guide", facts)
        self.assertEqual(facts.get("recovery_score"), original.get("recovery_score"))
        self.assertEqual(facts["planned_sessions"], original["planned_sessions"])
        self.assertTrue(facts["external_review"][0]["same_load_end_drop"])
        self.assertNotIn("Private", str(facts["external_review"]))
        morning = self.task(self.ok("morning", "--channel", "chat", "--tz", TZ,
                                    "--now", DAY + "T09:00+08:00"), "morning_chat")
        self.assertEqual(morning["evidence"]["external_review"], facts["external_review"])
        self.assertNotIn("reply_guide", morning["evidence"])
        garmin = FakeGarmin(acts=[workout(8801, "16:00")])
        task = self.task(self.ok("activity", "--channel", "chat", *args, garmin=garmin))
        self.assertEqual(task["evidence"]["external_review"], facts["external_review"])
        self.assertNotIn("Private", str(task))
        self.assertNotIn("external_review", str(self.ok("morning", "--channel", "watch", "--tz", TZ,
                                                         "--now", DAY + "T09:00+08:00")))
        self.assertNotIn("external_review", str(self.ok("activity", "--channel", "watch", *args, garmin=garmin)))
        self.ok("records", "remove", saved["id"], "--confirmed")
        self.assertNotIn("external_review", self.ok("morning", "--preview", *args))
        self.assertNotIn(saved["id"], records.path().read_text())
        self.assertNotIn("Private", records.path().read_text())
        self.assertNotEqual(self.call("records", "show", saved["id"])[0], 0)

    def test_public_permissions_and_symlinks_cannot_expose_or_overwrite_data(self):
        saved = self.save(sample("strength"))
        target = records.path()
        before = target.read_bytes()
        target.chmod(0o644)
        for mode in ("public", "link"):
            if mode == "link":
                original = target.with_suffix(".original")
                target.rename(original)
                original.chmod(0o600)
                target.symlink_to(original)
            with self.subTest(mode=mode):
                code, error = self.call("records", "show", saved["id"])
                self.assertNotEqual(code, 0)
                self.assertNotIn("Private", str(error))
                self.assertNotEqual(self.call("records", "remove", saved["id"], "--confirmed")[0], 0)
                self.assertEqual(target.read_bytes(), before)

    def test_same_source_and_method_only(self):
        for kind, field, value in [("activity", "distance_delta_m", 0), ("sleep", "asleep_delta_minutes", 0),
                                   ("strength", "comparable_rep_deltas", [0])]:
            last, old = sample(kind), sample(kind, "2026-01-08")
            self.assertEqual(records.compare([last, old], NOW)[0][field], value)
            other = dict(old, source="Other")
            self.assertNotIn(field, records.compare([last, other], NOW)[0])
            self.assertTrue(records.compare([last, dict(last, source="Other")], NOW)[0]["overlap_unresolved"])
            self.assertEqual(records.compare([last], NOW + dt.timedelta(days=10)), [])
        old["exercises"][0]["sets"][1]["weight_kg"] = None
        self.assertNotIn("comparable_rep_deltas", records.compare([last, old], NOW)[0])

    def test_other_sport_stays_visible_without_comparing_different_activities(self):
        last = dict(sample(), sport="other")
        old = dict(sample(day="2026-01-08"), sport="other", distance_m=100)
        self.assertEqual(records.compare([last, old], NOW),
                         [{"kind": "activity", "date": DAY, "sport": "other"}])
        duplicate = dict(last, source="Another service")
        self.assertTrue(records.compare([last, old, duplicate], NOW)[0]["overlap_unresolved"])

    def test_incomplete_last_occurrence_blocks_only_that_exercise(self):
        last = sample("strength")
        partial = sample("strength", "2026-01-09")
        partial["exercises"][0]["sets"][1]["weight_kg"] = None
        older = sample("strength", "2026-01-08")
        older["exercises"][0]["sets"][-1]["reps"] = 2
        self.assertNotIn("comparable_rep_deltas", records.compare([last, partial, older], NOW)[0])
        for row in (last, older):
            row["exercises"].append(dict(title="Squat", sets=[
                dict(type="normal", weight_kg=20, reps=8 if row is last else 6)]))
        self.assertEqual(records.compare([last, partial, older], NOW)[0]["comparable_rep_deltas"], [2])

    def test_alternating_strength_and_nested_overlaps(self):
        last = sample("strength")
        legs = sample("strength", "2026-01-09")
        legs["exercises"][0]["title"] = "Squat"
        prior = sample("strength", "2026-01-08")
        prior["exercises"][0]["sets"][-1]["reps"] = 2
        rows = [last, legs, prior]
        self.assertEqual(records.compare(rows, NOW)[0]["comparable_rep_deltas"], [4])
        nested = dict(prior, source="Other", end_time="2026-01-08T05:20:00+08:00")
        self.assertNotIn("comparable_rep_deltas", records.compare(rows + [nested], NOW)[0])
        changed = sample("strength", "2026-01-07")
        prior["exercises"][0]["sets"][-1]["weight_kg"] = 1
        self.assertNotIn("comparable_rep_deltas", records.compare(rows + [changed], NOW)[0])
