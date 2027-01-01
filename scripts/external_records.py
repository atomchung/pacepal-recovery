"""Optional, local evidence from a file or an already authorized host.

One user per private state directory, as for the chat ledger. No provider calls.
Only fixed labels and derived comparisons enter chat evidence.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import math
import re

import state

LIMIT = 131_072  # 128 KiB per private JSON record
COMMON = {"source", "kind", "start_time", "end_time"}
FIELDS = {"activity": {"sport", "distance_m"}, "sleep": {"asleep_minutes"},
          "strength": {"title", "exercises"}}
SPORTS = ("running", "cycling", "swimming", "walking", "other")
TYPES = ("normal", "warmup", "dropset", "failure")
UTC = dt.timezone.utc


class RecordError(ValueError):
    """Safe to show without echoing user input."""


def require(condition, message="Invalid external record; check the fields and units."):
    if not condition:
        raise RecordError(message)


def unique(pairs):
    data = dict(pairs)
    require(len(data) == len(pairs), "Duplicate JSON fields.")
    return data


def stamp(value):
    require(isinstance(value, str) and len(value) <= 45 and
            re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d(?::\d\d(?:\.\d+)?)?(?:Z|[+-]\d\d:\d\d)", value),
            "Use ISO timestamps with a time zone.")
    return dt.datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(UTC)


def title(text, limit):
    require(isinstance(text, str) and 0 < len(text.strip()) <= limit and text.isprintable()
            and "@" not in text and "://" not in text)


def number(value, limit, integer=False):
    if value is not None:
        require((type(value) is int or (not integer and type(value) is float))
                and 0 <= value <= limit and math.isfinite(value))


def validate(row):
    require(isinstance(row, dict))
    kind = row.get("kind")
    require(isinstance(kind, str) and kind in FIELDS and set(row) == COMMON | FIELDS[kind],
            "Supply one activity, sleep or strength record without extra fields.")
    source = row["source"]
    require(isinstance(source, str) and re.fullmatch(r"[a-zA-Z][a-zA-Z0-9 ._-]{0,39}", source))
    row["source"] = " ".join(source.split())
    start, end = stamp(row["start_time"]), stamp(row["end_time"])
    require(start < end, "End time must follow start time.")
    if kind == "sleep":
        minutes = row["asleep_minutes"]
        require(type(minutes) is int and 0 < minutes <= 1440 and
                dt.timedelta(minutes=minutes) <= end - start <= dt.timedelta(days=1))
    elif kind == "activity":
        require(row["sport"] in SPORTS)
        number(row["distance_m"], 10000000)
    else:
        title(row["title"], 160)
        exercises = row["exercises"]
        require(isinstance(exercises, list) and 1 <= len(exercises) <= 100)
        count = 0
        for ex in exercises:
            require(isinstance(ex, dict) and set(ex) == {"title", "sets"})
            title(ex["title"], 150)
            require(isinstance(ex["sets"], list) and ex["sets"])
            count += len(ex["sets"])
            require(count <= 500)
            for item in ex["sets"]:
                require(isinstance(item, dict) and set(item) == {"type", "weight_kg", "reps"}
                        and item["type"] in TYPES)
                number(item["weight_kg"], 10000)
                number(item["reps"], 100000, integer=True)
    return row


def identity(row):
    return row["source"].lower(), row["kind"], stamp(row["start_time"]).isoformat()


def record_id(row):
    canonical = dict(row, source=identity(row)[0], start_time=identity(row)[2],
                     end_time=stamp(row["end_time"]).isoformat())
    # JSON numbers 10 and 10.0 represent the same measurement.
    if row["kind"] == "activity" and row["distance_m"] is not None:
        canonical["distance_m"] = float(row["distance_m"]) or 0.0
    if row["kind"] == "strength":
        canonical["exercises"] = [
            dict(ex, sets=[dict(s, weight_kg=float(s["weight_kg"]) or 0.0)
                           if s["weight_kg"] is not None else s for s in ex["sets"]])
            for ex in row["exercises"]]
    return hashlib.sha256(json.dumps(canonical, sort_keys=True).encode()).hexdigest()[:24]


def load(path):
    require(not path.is_symlink())
    if not path.exists():
        return {}
    require(not path.stat().st_mode & 0o077)
    rows = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique)
    require(isinstance(rows, dict) and all(key == record_id(validate(row)) for key, row in rows.items()))
    return rows


def path():
    return state.state_dir() / "external-records.json"


def describe(key, row):
    return {"id": key, "source": row["source"], "kind": row["kind"],
            "start_time": row["start_time"], "end_time": row["end_time"]}


def run(args, now):
    target = path()
    action = args.records_command
    if action in ("preview", "save"):
        raw = args.stdin.read(LIMIT + 1)
        require(len(raw.encode()) <= LIMIT, "Limit input to 128 KiB.")
        row = validate(json.loads(raw, object_pairs_hook=unique))
        require(stamp(row["end_time"]) <= now, "Import completed records only.")
        key = record_id(row)
    with state.locked(target):
        rows = load(target)
        if action == "list":
            return {"records": [describe(k, r) for k, r in rows.items()]}
        if action == "review":
            return {"external_review": compare(rows.values(), now)}
        if action in ("show", "remove"):
            require(args.id in rows, "Unknown record ID.")
            if action == "show":
                return {"record": rows[args.id]}
            del rows[args.id]
            state.write_private_json(target, rows)
            return {"removed": True}
        duplicate = key in rows
        require(duplicate or all(identity(r) != identity(row) for r in rows.values()),
                "Conflicting record at this start time. Check the original before removing it.")
        saved = action == "save" and not duplicate
        if saved:
            rows[key] = row
            state.write_private_json(target, rows)
        return dict(describe(key, row), saved=saved, duplicate=duplicate,
                    record=row if action == "preview" else None)


def strength(row):
    groups = {}
    for ex in row["exercises"]:
        name = ex["title"]
        sets = [s for s in ex["sets"] if s["type"] != "warmup"]
        if (name in groups or not sets or any(s["type"] != "normal" or s["weight_kg"] is None
                                              or not s["reps"] for s in sets)):
            groups[name] = None
        else:
            groups[name] = ([s["weight_kg"] for s in sets], [s["reps"] for s in sets])
    return groups


def overlapping(rows):
    """Mark both sides, including short sessions nested in a longer recording."""
    conflicts = set()
    latest = None
    for row in sorted(rows, key=lambda r: stamp(r["start_time"])):
        if latest and stamp(row["start_time"]) < stamp(latest["end_time"]):
            conflicts.update((id(latest), id(row)))
        if latest is None or stamp(row["end_time"]) > stamp(latest["end_time"]):
            latest = row
    return conflicts


def compare(rows, now):
    """At most one result per kind. Ambiguous overlaps cannot establish a baseline."""
    results = []
    for kind in FIELDS:
        recent = sorted((r for r in rows if r["kind"] == kind and
                         now - dt.timedelta(days=28) <= stamp(r["end_time"]) <= now),
                        key=lambda r: stamp(r["end_time"]), reverse=True)
        if not recent or stamp(recent[0]["end_time"]) < now - dt.timedelta(days=7):
            continue
        last = recent[0]
        result = {"kind": kind, "date": stamp(last["end_time"]).astimezone(now.tzinfo).date().isoformat()}
        results.append(result)
        conflicts = overlapping(recent)
        if id(last) in conflicts:
            result["overlap_unresolved"] = True
            continue
        earlier = [r for r in recent[1:] if identity(r)[0] == identity(last)[0]
                   and r.get("sport") == last.get("sport")]
        old = earlier[0] if earlier and id(earlier[0]) not in conflicts else None
        if kind == "strength":
            working = {name: sets for name, sets in strength(last).items() if sets}
            # A leg day between two upper-body sessions is not a new baseline for a press.
            prior = {}
            for previous in earlier:
                if id(previous) in conflicts:
                    continue
                # A missing load on the last attempt rules out a comparison with an older one.
                for name, sets in strength(previous).items():
                    prior.setdefault(name, sets)
                if working.keys() <= prior.keys():
                    break
            deltas = [sum(reps) - sum(prior[name][1]) for name, (loads, reps) in working.items()
                      if prior.get(name) and loads == prior[name][0]]
            if deltas:
                result["comparable_rep_deltas"] = deltas
            uniform = [reps for loads, reps in working.values() if len(loads) > 1 and len(set(loads)) == 1]
            if uniform:
                result["same_load_end_drop"] = any(reps[-1] < reps[0] for reps in uniform)
        elif kind == "activity":
            result["sport"] = last["sport"]
            if old and last["sport"] != "other":
                def elapsed(r):
                    return (stamp(r["end_time"]) - stamp(r["start_time"])).total_seconds()
                result["elapsed_delta_s"] = elapsed(last) - elapsed(old)
                if None not in (last["distance_m"], old["distance_m"]):
                    result["distance_delta_m"] = last["distance_m"] - old["distance_m"]
        elif old:
            result["asleep_delta_minutes"] = last["asleep_minutes"] - old["asleep_minutes"]
    return results


def enrich(facts, now):
    try:
        review = compare(load(path()).values(), now)
    except (OSError, ValueError, OverflowError, RecursionError):
        facts["external_review_unavailable"] = True
    else:
        if review:
            facts["external_review"] = review
