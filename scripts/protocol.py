"""The protocol between brief.py and the agent: run results, tasks and what a task's submit accepts.

A command that needs the agent's words returns a run_result with status "needs_agent" and one or
more tasks. Each task names the guide to follow, carries the evidence, and says how to hand the
answer back: `python3 scripts/brief.py submit --task <task_id>` with one JSON object on stdin
(schemas/submit_input.schema.json). The task and its evidence stay on this machine
(state.save_task), so submit publishes from the same evidence without reading Garmin again.
"""
from __future__ import annotations

import dataclasses

import jsonschema_lite
import state
from limits import MAX_DETAIL, MAX_HEADLINE, MAX_PLAN, MAX_SUB

SCHEMA_VERSION = 1
# Tests turn this on to check every run_result and task against schemas/.
CHECK_SCHEMAS = False

CARDS_GUIDE = "references/cards.md"
CHAT_GUIDE = "references/chat.md"
JOURNAL_GUIDE = "references/journal.md"
SETUP_GUIDE = "references/setup.md"

TASK_KINDS = {
    # kind: (guide, decisions, default decision)
    "morning_card": (CARDS_GUIDE, ("publish", "skip"), "publish"),
    "morning_refresh": (CARDS_GUIDE, ("publish", "skip"), "publish"),
    "activity_card": (CARDS_GUIDE, ("publish", "record_only"), "publish"),
    "bedtime_card": (CARDS_GUIDE, ("publish", "skip"), "publish"),
    "morning_chat": (CHAT_GUIDE, ("delivered", "skip"), "delivered"),
    "activity_chat": (CHAT_GUIDE, ("delivered", "skip"), "delivered"),
    "bedtime_chat": (CHAT_GUIDE, ("delivered", "skip"), "delivered"),
    "journal_chat": (JOURNAL_GUIDE, ("delivered", "skip"), "delivered"),
    "setup_outdated": (SETUP_GUIDE, ("delivered",), "delivered"),
    "pairing_replaced": (CHAT_GUIDE, ("delivered",), "delivered"),
    "job_blocked": (CHAT_GUIDE, ("delivered",), "delivered"),
    "setup_verified": (SETUP_GUIDE, ("delivered",), "delivered"),
}
# Chat tasks. A conversation reaches the user only through its final reply, which goes out after the
# last submit, so there the message comes with the submit and returns in the result's reply.
CHAT_KINDS = ("morning_chat", "activity_chat", "bedtime_chat", "journal_chat")

_ONE_PAGE = "one watch page: at most 41 characters with Chinese or Japanese, 80 otherwise"
_FIELDS = {
    "detail": f"the recommendation, 1-{MAX_DETAIL} characters and {_ONE_PAGE}",
    "headline": f"face line 1, today's conclusion: at most {MAX_HEADLINE} characters, 9 with Chinese or Japanese",
    "sub": f"face line 2: at most {MAX_SUB} characters, 12 with Chinese or Japanese",
    "suggest": 'face line 2 as {"activity": "Easy run", "minutes": "40" or "30-45"}, the activity named in '
               'card_lang; the unit is added',
    "state": "pose: push, easy or rest; never above the pose of today's recovery score (67+ push, 34-66 easy, "
             "0-33 rest)",
    "plan": f"today's accepted plan, 1-{MAX_PLAN} characters and {_ONE_PAGE}; only with a planned session",
    "night_action": "true when the advice is useful only within 30 minutes of the workout's end",
    "bedtime": "tonight's bedtime card rewritten, as an object with detail and optionally headline and sub; "
               "only when the evidence has bedtime_context; leave it out to keep the card",
    "skip_intro": "true to omit the private chat invitation when already answered or inappropriate",
    "message": "the whole chat message, written from the evidence, as the user will read it",
}
_INPUT = {
    "morning_card": {
        "publish": {"required": ["detail", "sub or suggest"],
                    "optional": ["state", "plan", "headline"],
                    "rules": ["The program computed the recovery score (evidence recovery_score); its pose is the "
                              "highest the card can show. Without headline the face shows the score.",
                              "An easier state needs a headline that says why.",
                              "The headline matches the pose: an easy-day conclusion is not a push pose.",
                              "Without a recovery score in the evidence, headline is required and state is easy or rest."]},
        "skip": {"required": [], "optional": [], "rules": ["No morning card today."]},
    },
    "morning_refresh": {
        "publish": {"required": ["detail", "sub or suggest"],
                    "optional": ["headline", "state", "plan"],
                    "rules": ["The card replaces today's advice: on the face when the evidence says on_face, "
                              "otherwise quietly on the long-press.",
                              "Leave out headline so the face keeps the morning's call; send one only with a "
                              "changed state, which needs it. The morning's recovery score "
                              "(current_card recovery_score) stays and caps the state."]},
        "skip": {"required": [], "optional": [], "rules": ["Today's card stays as it is."]},
    },
    "activity_card": {
        "publish": {"required": ["detail"], "optional": ["plan", "night_action", "bedtime"],
                    "rules": ["detail reviews this workout only; after the last workout today's advice comes as its own "
                              "task.",
                              "plan confirms the remaining session with its reviewed title; omit it if "
                              "the session is cancelled or uncertain."]},
        "record_only": {"required": [], "optional": ["bedtime"],
                        "rules": ["Records the workout without a card: only when this workout adds nothing."]},
    },
    "bedtime_card": {
        "publish": {"required": ["detail"], "optional": ["headline", "sub"],
                    "rules": ["The in-bed time stays as computed; write it into the text.",
                              "Leave out headline and sub to keep the current face lines."]},
        "skip": {"required": [], "optional": [], "rules": ["Tonight's computed bedtime card stays as it is."]},
    },
}
# A morning card without overnight data: the program writes the face's second line and the opening of
# detail (cards.NO_OVERNIGHT_OPENING), so the agent writes neither.
_NO_OVERNIGHT_DATA_CARD = {
    "publish": {"required": ["detail", "headline"],
                "optional": ["state", "plan"],
                "rules": ["The program writes the face's second line and opens detail: last night's sleep has not "
                          "arrived. Keep detail to 34 characters with Chinese or Japanese, 61 otherwise."]},
    "skip": _INPUT["morning_card"]["skip"],
}
# Last night's sleep came after today's card went out without it.
_SLEEP_UPDATE_CARD = {
    "publish": dict(_INPUT["morning_card"]["publish"], rules=_INPUT["morning_card"]["publish"]["rules"] + [
        "This replaces sleep_update.current_card, written before last night's sleep arrived. Judge the rest of the "
        "day: today_activities are done.",
        "Keep what the user asked for since: a current_card that rests them because they feel unwell stays a rest, "
        "whatever the night shows."]),
    "skip": {"required": [], "optional": [], "rules": ["Today's card stays as it is, without the night."]},
}
for _chat in CHAT_KINDS:
    _INPUT[_chat] = {
        "delivered": {"required": [], "optional": [], "rules": ["Submit after the chat message was sent."]},
        "skip": {"required": [], "optional": [], "rules": ["Nothing was sent; it is not offered again today."]},
    }
_CONVERSATION_DELIVERED = {
    "required": ["message"], "optional": [],
    "rules": ["Nothing has reached the user yet: your final reply carries the message.",
              "When no task is left, the result's reply holds every message submitted in this conversation. "
              "Your final reply opens with it, in full; no line about what you ran goes before it."]}
_INPUT["setup_outdated"] = {
    "delivered": {"required": [], "optional": [],
                  "rules": ['Follow "Set up again after an update" in the guide using the relevant changes.',
                            "Submit after the chat message was sent; the old jobs do not hand the notice "
                            "out again."]},
}


_INPUT["setup_verified"] = {
    "delivered": {"required": [], "optional": [],
                  "rules": ["The last setup test: handle the tasks in card_tasks first, then send the user one short "
                            "message in their language.",
                            "Explain the result (outcome) and what comes next in plain words. "
                            "A scheduled check (retry_at) is not a delivery guarantee.",
                            "Use only the actual submit result for card delivery in this first-run notice. "
                            "When publication succeeds, say the automatic check published the card for watch "
                            "sync and receipt is unconfirmed. Stop there for delivery. Skip connection checks "
                            "and sync history. A pending task alone proves no publication.",
                            "token.kept true: it found the watch's pairing where scheduled runs keep it, so setup "
                            "is complete.",
                            "token.kept false: it read the Bridge token only from this machine's file, which a run "
                            "on a new machine would not find. Say the watch needs pairing again so its token is "
                            "kept in Secrets, which you do when they next chat (Bridge token in "
                            "references/host-grok.md or references/host-dot.md, whichever is your host), and that "
                            "the next scheduled run checks again.",
                            "private_context_kept false: this run did not find the notes file setup made, so what "
                            "the user tells you in chat does not reach scheduled cards on this host. Say so in one "
                            "sentence: those cards rest on Garmin data.",
                            "Submit after the chat message was sent."]},
}
_INPUT["pairing_replaced"] = {
    "delivered": {"required": [], "optional": [],
                  "rules": ['Follow "Another assistant took over the watch" in the guide.',
                            "Submit after the chat message was sent."]},
}


_INPUT["job_blocked"] = {
    "delivered": {"required": [], "optional": [],
                  "rules": ['Follow "A scheduled run is blocked" in the guide.',
                            "Submit after the chat message was sent; later runs stay quiet until one completes."]},
}


def in_conversation(kind, options):
    """A chat task a conversation command handed out: no host job (a `run` always carries --trigger)."""
    return kind in CHAT_KINDS and not (options or {}).get("trigger")


def input_shape(kind, conversation=False, evidence=None):
    """What `submit` accepts for a task kind, for the agent to read; conversation: see in_conversation."""
    guide, decisions, default = TASK_KINDS[kind]
    accepted = _INPUT[kind]
    if kind == "morning_card" and (evidence or {}).get("no_overnight_data"):
        accepted = _NO_OVERNIGHT_DATA_CARD
    elif kind == "morning_card" and "sleep_update" in (evidence or {}):
        accepted = _SLEEP_UPDATE_CARD
    intro = (evidence or {}).get("chat_intro")
    if intro and kind in ("morning_card", "activity_card"):
        publish = accepted["publish"]
        accepted = dict(accepted, publish=dict(publish, optional=[*publish["optional"], "skip_intro"],
            rules=[*publish["rules"], f"Chat will introduce {intro} privately. Set skip_intro for illness, "
                   "an already known goal on a goal invitation, an already introduced plan on a plan invitation, "
                   "or feedback already given for this workout. Keep the invitation off the watch."]))
    by_decision = dict(accepted, delivered=_CONVERSATION_DELIVERED) if conversation else accepted
    if intro and kind in CHAT_KINDS:
        line = {
            "goal": "Ask what they want to achieve, unless they already shared a goal.",
            "plan": "Mention once that they can ask for a week around their free days. Do not draft it or "
                    "ask for dates. Omit if already introduced.",
            "workout": "Ask how this session felt (easy, just right or hard), unless already reported.",
        }[intro]
        delivered = by_decision["delivered"]
        by_decision = dict(by_decision, delivered=dict(delivered, rules=[*delivered["rules"],
            "End the same private message with one optional line after any review and daily questions. "
            "With sequential buttons, include it in the first message. No extra journal item or reminder. "
            "Omit for illness or troubleshooting. " + line]))
    fields = sorted({f for d in by_decision.values() for f in d["optional"] + d["required"] if f in _FIELDS})
    return {"schema": "schemas/submit_input.schema.json", "default_decision": default,
            "decisions": {d: by_decision[d] for d in decisions},
            "fields": {f: _FIELDS[f] for f in fields}}


def submit_command(task_id):
    return f"python3 scripts/brief.py submit --task {task_id}"


@dataclasses.dataclass
class Step:
    """What one step did: actions for the result, tasks for the agent, and the Stop that ended it.

    mirror: the chat copy of a card the step put on the watch, for the result's chat_mirror."""

    actions: list
    tasks: list = dataclasses.field(default_factory=list)
    stop: object = None
    retry_at: str = None
    mirror: str = None

    @classmethod
    def stopped(cls, step, stop, **extra):
        """A step that ended with stop; extra goes in its action and, printed alone, in the stop."""
        for key, value in extra.items():
            if value is not None:
                stop.details.setdefault(key, value)
        return cls([action(step, stop.status, reason=stop.reason, **extra)], stop=stop)


def action(step, result, **extra):
    return {"step": step, "result": result, **{k: v for k, v in extra.items() if v is not None}}


def new_task(kind, *, for_date, evidence, options, snapshot=None):
    """Store a task on this machine and return what the agent sees."""
    guide, _, _ = TASK_KINDS[kind]
    if "card_lang" in (snapshot or {}):  # the agent writes the card in it; submit names activities in it
        evidence = dict(evidence, card_lang=snapshot["card_lang"])
    task_id = state.new_task_id(kind, for_date)
    state.save_task({"task_id": task_id, "kind": kind, "status": "open", "for_date": for_date,
                     "options": options, "evidence": evidence, "snapshot": snapshot or {}})
    task = {"task_id": task_id, "kind": kind, "for_date": for_date, "guide": guide,
            "submit": {"command": submit_command(task_id), "stdin": "one JSON object as described in input"},
            "input": input_shape(kind, in_conversation(kind, options), evidence), "evidence": evidence}
    check(task, "task")
    return task


def run_result(command, steps, *, reason=None, retry_at=None, **extra):
    """The result of a run, a submit or a prepare command, built from its steps."""
    actions = [a for s in steps for a in s.actions]
    tasks = [t for s in steps for t in s.tasks]
    retry = retry_at if retry_at is not None else next((s.retry_at for s in steps if s.retry_at), None)
    mirror = "\n\n".join(s.mirror for s in steps if s.mirror)
    # Put the exact copy before potentially long task evidence. Reference the field so reminders
    # appended by face_update are part of the same message, never a second stale copy.
    delivery = {}
    if mirror:
        order = ["Send chat_mirror verbatim as one message, including every version line."]
        for task in tasks:
            if task["kind"] == "journal_chat":
                parts = [key for key in ("weekly_review", "journal_ask", "chat_intro") if key in task["evidence"]]
                order.append(f"Then send a separate journal_chat message: {', '.join(parts)}.")
            else:
                order.append(f"Then handle task {task['task_id']}.")
        delivery = {"delivery_order": order, "chat_mirror": mirror}
    result = {"kind": "run_result", "schema_version": SCHEMA_VERSION, "command": command,
              "status": "needs_agent" if tasks else "done", **delivery,
              "actions_taken": actions, "tasks": tasks,
              "retry_at": retry, **({"reason": reason} if reason else {}), **extra}
    return check(result, "run_result")


def check(instance, name):
    """Validate against schemas/<name>.schema.json when CHECK_SCHEMAS is on (tests)."""
    if CHECK_SCHEMAS:
        jsonschema_lite.validate(instance, name)
    return instance
