"""Changes the assistant makes to the user's daily questions, and the rules that call for them.

The assistant changes the set on its own and says so on that day's question card; nothing waits for
the user to confirm. A question is swapped for the next candidate when its last SAME_ANSWER_RUN
answers are identical, when NO_LINK_DAYS of answers show no visible link to the next mornings'
readings, or the day after the user says it does not apply to them. Its options are rewritten after
the second "options don't fit" within MISFIT_WINDOW_DAYS. Something the user brings up in chat is
added, replacing the question with the weakest link when the set is full. Whatever the user asks to
have back comes back.

Every function works on the personal set (the dict in journal.json) in place. Next to the questions
it keeps:

- retired: [{item, on, reason}], the questions that left the set, worded as they were asked;
- changes: [{on, kind, ..., announced}], for the next question card to announce;
- mentioned: question ids the user brought up, most recent first, at the front of the candidates;
- misfits: {id: [dates]} on which the user said the options do not fit;
- drop: {id: date} on which the user said a question does not apply to them.

Standard library only.
"""
from __future__ import annotations

import copy
import datetime as dt
import secrets

import journal
import weekly_review

SAME_ANSWER_RUN = 14
NO_LINK_DAYS = 90
MISFIT_WINDOW_DAYS = 14
MISFITS_FOR_REWRITE = 2
KEEP_RETIRED = 30
KEEP_CHANGES = 30

SWAP_REASONS = ("user_said", "same_answer", "no_link")
# What the assistant reports from the chat (journal change --kind).
CHANGE_KINDS = ("misfit", "not_applicable", "add", "rewrite", "revert")


class ChangeError(journal.JournalError):
    """The change does not apply to this set."""


def _iso(day):
    return day.isoformat() if isinstance(day, dt.date) else str(day)


def _items(personal):
    return personal.setdefault("questions", [])


def _index(personal, qid):
    for i, item in enumerate(_items(personal)):
        if isinstance(item, dict) and item.get("id") == qid:
            return i
    return None


def _checked(personal, library, before):
    """Keep a change only if the set still validates; otherwise restore it and raise."""
    _, problems = journal.validate_personal(personal, library)
    if problems:
        personal.clear()
        personal.update(before)
        raise ChangeError("; ".join(problems))


def _retire(personal, item, reason, today):
    retired = personal.setdefault("retired", [])
    retired.append({"item": copy.deepcopy(item), "on": _iso(today), "reason": reason})
    del retired[:-KEEP_RETIRED]


def _unretire(personal, qid):
    personal["retired"] = [r for r in personal.get("retired") or [] if r["item"].get("id") != qid]


def _record(personal, today, kind, **fields):
    # The id tells two changes of one day apart, so a card announces exactly the ones it carried.
    change = {"id": f"{_iso(today)}-{secrets.token_hex(3)}", "on": _iso(today), "kind": kind, **fields,
              "announced": False}
    changes = personal.setdefault("changes", [])
    changes.append(change)
    del changes[:-KEEP_CHANGES]
    return change


def _forget_feedback(personal, qid):
    for key in ("misfits", "drop"):
        (personal.get(key) or {}).pop(qid, None)


# ---------- when to swap ----------

def counted_answers(q, by_date, before):
    """[(for_date, value)] answered with the question's current wording, from its `since` day on and
    before `before`, oldest first."""
    since = q.get("since") or ""
    out = []
    for day in sorted(by_date):
        if since <= day < _iso(before):
            value = journal.matching_answers(by_date[day], [q]).get(q["id"])
            if value is not None:
                out.append((day, value))
    return out


def swap_due(personal, questions, by_date, today, link_entries=None):
    """The questions to swap this morning, each with the first reason that applies.

    `questions` is the resolved set, `today` the morning's date. Without `link_entries` (journal.links
    over the last NO_LINK_DAYS) the no-link rule is not checked. The question on symptoms stays, and
    the one on feel leaves only when the user asks: the weekly review compares the recovery score with it."""
    today = dt.date.fromisoformat(_iso(today))
    links = {e["id"]: e for e in link_entries or []}
    drop = personal.get("drop") or {}
    due = []
    for q in questions:
        if q["required"]:
            continue
        answers = counted_answers(q, by_date, today)
        if q["id"] in drop and drop[q["id"]] < today.isoformat():
            reason = "user_said"
        elif q["id"] == weekly_review.FEEL_ID:
            continue
        elif len(answers) >= SAME_ANSWER_RUN and len({v for _, v in answers[-SAME_ANSWER_RUN:]}) == 1:
            reason = "same_answer"
        elif (q["id"] in links and answers and not links[q["id"]]["visible"]
              and dt.date.fromisoformat(answers[0][0]) <= today - dt.timedelta(days=NO_LINK_DAYS)):
            reason = "no_link"
        else:
            continue
        due.append({"id": q["id"], "reason": reason})
    return due


# ---------- candidates ----------

def candidate_queue(personal, library):
    """Library questions that can come in next: those the user mentioned first (most recent first),
    then the library's order. Questions in the set or retired do not come back unless mentioned, and
    one marked only_if_mentioned comes only after a mention."""
    in_set = {i.get("id") for i in _items(personal) if isinstance(i, dict)}
    retired = {r["item"].get("id") for r in personal.get("retired") or []}
    mentioned = [m for m in personal.get("mentioned") or [] if m in library]
    queue = []
    for qid in mentioned + list(library):
        if qid in in_set or qid in queue:
            continue
        if qid not in mentioned and (qid in retired or library[qid].get("only_if_mentioned")):
            continue
        queue.append(qid)
    return queue


def mention(personal, qid):
    """The user brought up something a library question covers: it goes to the front of the queue."""
    personal["mentioned"] = [qid] + [m for m in personal.get("mentioned") or [] if m != qid]


# ---------- changes ----------

def swap(personal, library, qid, reason, today, since=None):
    """Replace `qid` with the first candidate, in the same place. Returns the change, or None when no
    candidate is left (the question stays). `since` is the first day the new question is answered for:
    a morning run asks about the day before, so it passes that day; it defaults to `today`."""
    if reason not in SWAP_REASONS:
        raise ChangeError(f"unknown swap reason {reason}")
    index = _index(personal, qid)
    if index is None:
        raise ChangeError(f"{qid} is not in the set")
    queue = candidate_queue(personal, library)
    if not queue:
        return None
    before = copy.deepcopy(personal)
    new_id = queue[0]
    _retire(personal, _items(personal)[index], reason, today)
    _items(personal)[index] = {"id": new_id, "since": _iso(since or today)}
    _unretire(personal, new_id)
    personal["mentioned"] = [m for m in personal.get("mentioned") or [] if m != new_id]
    _forget_feedback(personal, qid)
    change = _record(personal, today, "swap", out=qid, **{"in": new_id}, reason=reason)
    _checked(personal, library, before)
    return change


def apply_due_swaps(personal, library, due, today, since=None):
    """Run swap() for each due entry; returns the changes made."""
    changes = []
    for entry in due:
        change = swap(personal, library, entry["id"], entry["reason"], today, since)
        if change is not None:
            changes.append(change)
    return changes


def drop_request(personal, qid, day):
    """The user said a question does not apply ("every day is like this", "I don't do that"): it is
    swapped on the next morning."""
    if _index(personal, qid) is None:
        raise ChangeError(f"{qid} is not in the set")
    personal.setdefault("drop", {})[qid] = _iso(day)


def report_misfit(personal, qid, day):
    """The user said the options of `qid` do not fit. Returns whether its options are now due for a
    rewrite: the second report, on another day, within MISFIT_WINDOW_DAYS."""
    if _index(personal, qid) is None:
        raise ChangeError(f"{qid} is not in the set")
    days = personal.setdefault("misfits", {}).setdefault(qid, [])
    if _iso(day) not in days:
        days.append(_iso(day))
    days.sort()
    return qid in rewrite_due(personal, day)


def rewrite_due(personal, today):
    """Questions whose options the user said do not fit on MISFITS_FOR_REWRITE days within
    MISFIT_WINDOW_DAYS up to `today`."""
    today = dt.date.fromisoformat(_iso(today))
    start = (today - dt.timedelta(days=MISFIT_WINDOW_DAYS - 1)).isoformat()
    return [qid for qid, days in (personal.get("misfits") or {}).items()
            if len({d for d in days if start <= d <= today.isoformat()}) >= MISFITS_FOR_REWRITE]


def rewrite_options(personal, library, qid, options, usual, today):
    """New options for `qid`. Its comparison starts over, because answers are matched by wording and
    options; the old answers stay in the log."""
    index = _index(personal, qid)
    if index is None:
        raise ChangeError(f"{qid} is not in the set")
    before = copy.deepcopy(personal)
    old = copy.deepcopy(_items(personal)[index])
    _items(personal)[index] = {**old, "options": copy.deepcopy(options), "usual": list(usual)}
    _forget_feedback(personal, qid)
    change = _record(personal, today, "rewrite", question=qid, before=old)
    _checked(personal, library, before)
    return change


def add_question(personal, library, item, today, link_entries=None):
    """Add a question the user brought up in chat: a library id or a custom question. A full set gives
    up its weakest question: the one with the smallest link, the one asked longest first on a tie;
    never the question on symptoms."""
    item = {"id": item} if isinstance(item, str) else copy.deepcopy(item)
    qid = item.get("id")
    if _index(personal, qid) is not None:
        return None
    before = copy.deepcopy(personal)
    item["since"] = _iso(today)
    limit = personal.get("max_questions", journal.MAX_QUESTIONS)
    out = None
    if len(_items(personal)) >= limit:
        out = weakest(personal, library, link_entries)
        if out is None:
            raise ChangeError("the set has no question that can make room")
        index = _index(personal, out)
        _retire(personal, _items(personal)[index], "replaced", today)
        _items(personal)[index] = item
        _forget_feedback(personal, out)
    else:
        _items(personal).append(item)
    _unretire(personal, qid)
    personal["mentioned"] = [m for m in personal.get("mentioned") or [] if m != qid]
    change = _record(personal, today, "add", **{"in": qid}, out=out, reason="mentioned")
    _checked(personal, library, before)
    return change


def weakest(personal, library, link_entries=None):
    """The question that shows the least link to the next mornings, the earliest asked on a tie; the one
    on feel only when no other can go."""
    questions, _ = journal.validate_personal(personal, library)
    links = {e["id"]: e for e in link_entries or []}
    ranked = []
    for q in questions:
        if q["required"]:
            continue
        strength = journal.link_strength(links[q["id"]]) if q["id"] in links else 0.0
        ranked.append((q["id"] == weekly_review.FEEL_ID, strength, q.get("since") or "", _index(personal, q["id"]),
                       q["id"]))
    return min(ranked)[-1] if ranked else None


def revert(personal, library, qid, today):
    """Undo the latest change that touched `qid`, because the user asked for it back. The question it
    brought in leaves the set and does not come back on its own. Returns the change, announced already
    since the assistant tells the user in that reply."""
    changes = personal.get("changes") or []
    for at in range(len(changes) - 1, -1, -1):
        change = changes[at]
        if change.get("reverted") or change["kind"] not in ("swap", "add", "rewrite"):
            continue
        if qid in (change.get("out"), change.get("in"), change.get("question")):
            break
    else:
        raise ChangeError(f"no change to {qid} to undo")
    before = copy.deepcopy(personal)
    if change["kind"] == "rewrite":
        index = _index(personal, change["question"])
        if index is None:
            raise ChangeError(f"{change['question']} is no longer in the set")
        _items(personal)[index] = copy.deepcopy(change["before"])
    else:
        back = next((r["item"] for r in reversed(personal.get("retired") or [])
                     if r["item"].get("id") == change.get("out")), None) if change.get("out") else None
        if change.get("out") and back is None:
            raise ChangeError(f"{change['out']} is no longer kept; nothing was changed")
        # The question now in the slot: the one brought in, or what later swaps and adds put in its place.
        holder = change.get("in")
        for later in changes[at + 1:]:
            if (later["kind"] in ("swap", "add") and not later.get("reverted") and holder
                    and later.get("out") == holder):
                holder = later.get("in")
        index = _index(personal, holder) if holder else None
        if index is None and back is not None and len(_items(personal)) >= journal.MAX_QUESTIONS:
            raise ChangeError(f"no question holds the place {change.get('out')} had; nothing was changed")
        if index is not None:
            _retire(personal, _items(personal)[index], "reverted", today)
            del _items(personal)[index]
        if back is not None:
            _unretire(personal, back["id"])
            restored = {**copy.deepcopy(back), "since": _iso(today)}
            _items(personal).insert(index if index is not None else len(_items(personal)), restored)
    change["reverted"] = True
    undo = _record(personal, today, "revert", of=change["kind"],
                   question=change.get("question") or change.get("out") or change.get("in"))
    undo["announced"] = True
    _checked(personal, library, before)
    return undo


# ---------- announcing ----------

def pending_changes(personal):
    """Changes the next question card has to announce, oldest first."""
    return [c for c in personal.get("changes") or [] if not c.get("announced")]


def mark_announced(personal, delivered):
    """Mark the changes a delivered card carried as announced; returns whether any was."""
    keys = ("on", "kind", "out", "in", "question", "reason")  # for changes kept before they had an id
    ids = {c["id"] for c in delivered or [] if c.get("id")}
    sent = [{k: c.get(k) for k in keys} for c in delivered or [] if not c.get("id")]
    marked = False
    for change in personal.get("changes") or []:
        if change.get("announced"):
            continue
        if change.get("id") in ids or (not change.get("id") and {k: change.get(k) for k in keys} in sent):
            change["announced"] = marked = True
    return marked
