"""Prepare and verify owner-private host writes from a saved task. No host credentials or HTTP."""
import datetime as dt
import hashlib
import os
from pathlib import Path
import json
import sys

import state


def digest(value):
    payload = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(payload.encode()).hexdigest()


def grok_update(request, identity, page, report):
    """Keep history in the owner's persistent store. Only a host receipt acknowledges delivery."""
    root = Path(os.environ.get("PACEPAL_GROK_STORE", ""))
    if not root.is_absolute() or not root.is_dir():
        raise ValueError
    path = root / "pacepal-weekly-v1.json"
    week = report["weekStart"]
    stamp = dt.datetime.fromisoformat(report["asOf"].replace("Z", "+00:00"))
    if stamp.tzinfo is None or report.get("schemaVersion") != 1 or dt.date.fromisoformat(week).weekday() != 0:
        raise ValueError
    with state.locked(path, wait=5):
        if path.is_symlink():
            raise ValueError
        if path.exists():
            saved = state.read_json(path)
            if saved["owner"] != identity or saved["page"] != page or saved["version"] != 1:
                raise ValueError
            rows = saved["weeks"]
            if not rows or saved["revision"] != digest(rows) or any(
                    k != v["weekStart"] or v["schemaVersion"] != 1 for k, v in rows.items()):
                raise ValueError
        else:
            if request.get("newEmptyPage") is not True or request.get("receipt") is not None:
                raise ValueError
            saved = dict(version=1, owner=identity, page=page, weeks={})
            rows = saved["weeks"]
        receipt = request.get("receipt")
        if receipt is not None:
            if (receipt["page"] != page or receipt["revision"] != saved["revision"]
                    or receipt.get("success") is not True or rows.get(week) != report):
                raise ValueError
            saved["ack"] = saved["revision"]
        elif week in rows and rows[week] != report:
            # The report is a snapshot. Late device syncs cannot change a sent week.
            raise ValueError
        rows[week] = report
        revision = saved["revision"] = digest(rows)
        done = saved.get("ack") == revision
        state.write_private_json(path, saved)
        if state.read_json(path) != saved:
            raise ValueError
        if done:
            return {"action": "acknowledged", "weekStart": week, "revision": revision}
        return {"action": "replaceData", "page": page, "revision": revision,
                "reports": [rows[key] for key in sorted(rows)]}


def enqueue(review):
    """Persist only the page projection, independently of task expiry and chat receipts."""
    host = review.get("page")
    if host not in ("Page", "Space"):
        return
    report = review["report"]
    directory = state.state_dir() / "weekly-outbox" / host
    binding = state.read_json(directory / "binding")
    if not binding:
        return  # First use waits for host-confirmed ownership.
    path = directory / (report["weekStart"] + ".json")
    record = dict(binding=binding, report=report)
    with state.locked(path, wait=5):
        if not path.exists():
            state.write_private_json(path, record)
        if state.read_json(path) != record:
            raise ValueError


def deliver(task, request):
    """Drain this host's earlier snapshots before linking the current week."""
    review = task["evidence"]["weekly_review"]
    host = review["page"]
    if host not in ("Page", "Space"):
        raise ValueError
    directory = state.state_dir() / "weekly-outbox" / host
    with state.locked(directory / "delivery", wait=5):
        identity, page = destination(host, request)
        binding = digest([identity, page])
        key = directory / "binding"
        if not key.exists() and not any(directory.glob("*.json")):
            state.write_private_json(key, binding)
        if state.read_json(key) != binding:
            raise ValueError
        enqueue(review)
        for path in sorted(directory.glob("*.json")):
            if path.stem > review["report"]["weekStart"]:
                break
            record = state.read_json(path)
            if not record or record.get("binding") != binding:
                raise ValueError
            report = record["report"]
            if not report or report["weekStart"] != path.stem:
                raise ValueError
            pending = {"evidence": {"weekly_review": {"page": host, "report": report}}}
            result = prepare(pending, request)
            if result["action"] not in ("verified", "acknowledged"):
                return result
            path.unlink()
            if report == review["report"]:
                return result
            request = {k: v for k, v in request.items() if k not in ("receipt", "newEmptyPage")}
        return prepare(task, request)


def destination(host, request):
    """Check the host's private owner and stable destination before persisting any payload."""
    owner, page = request["owner"], request["page"]
    if host not in ("Space", "Page") or request.get("private") is not True:
        raise ValueError
    if not all(isinstance(key, str) and key.strip() for key in (owner, page)):
        raise ValueError
    if owner != request["viewer"]:
        raise ValueError
    identity = hashlib.sha256(json.dumps([host, owner]).encode()).hexdigest()
    return identity, page


def prepare(task, request):
    """Require host-supplied owner, private access and a complete read before replacing a collection."""
    review = task["evidence"]["weekly_review"]
    report, host = review["report"], review["page"]
    identity, page = destination(host, request)
    if host == "Page":
        return grok_update(request, identity, page, report)
    if request.get("complete") is not True:
        raise ValueError
    rows = request["reports"]
    if not isinstance(rows, list):
        raise ValueError
    by_week = {row["weekStart"]: row for row in rows}
    if len(by_week) != len(rows):
        raise ValueError
    directory = state.state_dir() / "weekly-pages"
    # Each local assistant installation serves a single user. Refuse account switches.
    path = directory / (host + ".json")
    with state.locked(path):
        saved = state.read_json(path) if path.exists() else {"owner": identity, "page": page, "weeks": []}
        if not saved or saved["owner"] != identity or saved["page"] != page or not set(saved["weeks"]).issubset(by_week):
            raise ValueError
        week = report["weekStart"]
        confirmed = by_week.get(week) == report
        if (week in saved["weeks"] or week in by_week) and not confirmed:
            raise ValueError
        if confirmed:
            saved["weeks"] = sorted(by_week)
        elif not path.exists():
            saved["weeks"] = sorted(set(by_week) - {week})
        state.write_private_json(path, saved)
        if confirmed:
            return {"action": "verified", "weekStart": week}
        return {"action": "upsertWeeklyReport", "report": report}


if __name__ == "__main__":
    try:
        result = deliver(state.load_task(sys.argv[1]), json.load(sys.stdin))
    except (KeyError, IndexError, ValueError, TypeError, OSError, AttributeError):
        result = {"action": "textOnly"}
    print(json.dumps(result, ensure_ascii=False, allow_nan=False))
