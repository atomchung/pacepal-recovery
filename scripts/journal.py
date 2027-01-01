"""Daily journal: a question bank, the user's personal set, recorded answers, and counts.

The agent asks the questions in chat. This module owns the bookkeeping: which questions are in
today's set, how a reply maps to options, where answers are kept, how many usual and unusual days
each question has, and how the next mornings' readings differ between them. Wording and what the
answers mean stay with the agent; changes to the set are in journal_changes.py.

Standard library only.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import math
import os
import pathlib
import re
import statistics
import tempfile

import userdata

LIBRARY_PATH = pathlib.Path(__file__).resolve().parents[1] / "journal" / "library.json"

MAX_QUESTIONS = 5
# The first set: these two, the item the user named at onboarding, then the fill up to MAX_QUESTIONS.
FIRST_SET = ("symptoms", "feel_today")
FIRST_SET_FILL = ("alcohol", "caffeine_last", "late_meal")
# The common answers to the onboarding question "something you suspect affects your recovery".
ONBOARDING_CHOICES = ("alcohol", "caffeine_last", "late_meal", "screen_before_bed", "stress")
MIN_OPTIONS, MAX_OPTIONS = 2, 5
MAX_PROMPT_CHARS = 40
MAX_LABEL_CHARS = 16
MAX_NOTE_CHARS = 200
# WHOOP's public threshold for a behaviour insight: 5 "yes" and 5 "no" within 90 days.
INSIGHT_MIN_EACH = 5
INSIGHT_WINDOW_DAYS = 90
# A question whose last this-many answers all fell on one side cannot be compared.
NO_VARIANCE_RUN = 14
LANGS = ("zht", "zhs", "en", "fr", "ja")


class JournalError(ValueError):
    """The personal set, an answer, or a file does not fit the journal contract."""


# ---------- library ----------

def load_library(path=None):
    data = json.loads(pathlib.Path(path or LIBRARY_PATH).read_text(encoding="utf-8"))
    questions = {q["id"]: q for q in data["questions"]}
    if len(questions) != len(data["questions"]):
        raise JournalError("duplicate question id in library")
    return questions


def pick_lang(lang):
    lang = (lang or "zht").strip().lower().replace("_", "-")
    if lang in ("zhs", "zh-hans", "zh-cn"):
        return "zhs"
    if lang in ("zht", "zh", "zh-hant", "zh-tw", "zh-hk"):
        return "zht"
    if lang in ("jpn", "ja-jp"):
        return "ja"
    if lang in ("fre", "fra", "fr-fr"):
        return "fr"
    return lang if lang in LANGS else "en"


def _localized(value, lang):
    if isinstance(value, dict):
        return value.get(lang) or value.get("en") or next(iter(value.values()), "")
    return value


# ---------- personal set ----------

PERSONAL_VERSION = 1


def first_set(lang="zht", named=None):
    """The first-version set: FIRST_SET, the item the user named at onboarding (a library id, a
    custom question, or None when they skipped), then FIRST_SET_FILL up to MAX_QUESTIONS."""
    items = [{"id": qid} for qid in FIRST_SET]
    if named is not None:
        item = {"id": named} if isinstance(named, str) else dict(named)
        if item.get("id") not in FIRST_SET:
            items.append(item)
    for qid in FIRST_SET_FILL:
        if len(items) < MAX_QUESTIONS and qid not in {i.get("id") for i in items}:
            items.append({"id": qid})
    return {"version": PERSONAL_VERSION, "lang": pick_lang(lang), "questions": items}


def default_personal(library=None, lang="zht"):
    """The set used before the agent writes a personal file: the first set without a named item."""
    return first_set(lang)


def cap_questions(data, today=None):
    """Keep at most MAX_QUESTIONS, symptoms first; the rest leave the set as retired questions that the
    next question card announces. Returns whether anything changed."""
    items = data.get("questions")
    if not isinstance(items, list):
        return False
    changed = False
    limit = data.get("max_questions")
    if type(limit) is int and limit > MAX_QUESTIONS:
        data["max_questions"] = MAX_QUESTIONS
        changed = True
    if len(items) <= MAX_QUESTIONS:
        return changed
    ordered = sorted(items, key=lambda i: not (isinstance(i, dict) and i.get("id") == "symptoms"))
    data["questions"], dropped = ordered[:MAX_QUESTIONS], ordered[MAX_QUESTIONS:]
    on = (today or dt.date.today()).isoformat()
    data.setdefault("retired", []).extend({"item": item, "on": on, "reason": "cap"} for item in dropped)
    data.setdefault("changes", []).append({"on": on, "kind": "cap", "out": [i.get("id") for i in dropped
                                                                           if isinstance(i, dict)],
                                           "announced": False})
    return True


def load_personal(path):
    """The personal question set. A file written before versioning gets "version": 1, and one written
    when the cap was 10 keeps its first MAX_QUESTIONS; either rewrite happens once, with a .bak kept."""
    path = pathlib.Path(path)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise JournalError(f"journal file not found: {path}") from None
    except ValueError as err:
        raise JournalError(f"journal file is not valid JSON: {err}") from None
    if not isinstance(data, dict):
        raise JournalError("journal file must be a JSON object")
    changed = "version" not in data
    if changed:
        data = {"version": PERSONAL_VERSION, **data}
    if cap_questions(data) or changed:
        userdata.rewrite_once(path, data)
    return data


def save_personal(path, data):
    """Write the personal set atomically, private to the user."""
    path = pathlib.Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, tmp = tempfile.mkstemp(dir=path.parent)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def resolve_questions(personal, library):
    """Each personal question with library defaults filled in and the agent's overrides applied."""
    if personal.get("version") != PERSONAL_VERSION or type(personal.get("version")) is not int:
        raise JournalError(f"journal file needs \"version\": {PERSONAL_VERSION}")
    if not isinstance(personal.get("lang", "zht"), str):
        raise JournalError("lang must be a string")
    if not isinstance(personal.get("questions"), list):
        raise JournalError("questions must be a list")
    lang = pick_lang(personal.get("lang"))
    resolved = []
    for item in personal.get("questions") or []:
        if not isinstance(item, dict) or not isinstance(item.get("id"), str):
            raise JournalError("every question needs a string id")
        qid = item["id"]
        if not qid or qid != qid.strip() or "=" in qid:
            raise JournalError("question ids must be nonblank, trimmed and free of =")
        base = library.get(qid)
        if base is None and not qid.startswith("custom_"):
            raise JournalError(f"{qid}: not in the library; custom questions need an id starting with custom_")
        prompt = item.get("prompt", _localized(base["prompt"], lang) if base else None)
        raw_options = item.get("options", base["options"] if base else None)
        usual = item.get("usual", base.get("usual") if base else None)
        if not isinstance(prompt, str) or not prompt.strip():
            raise JournalError(f"{qid}: needs a prompt")
        if not isinstance(usual, list) or not all(isinstance(value, str) for value in usual):
            raise JournalError(f"{qid}: usual must be a list of option values")
        if not isinstance(raw_options, list):
            raise JournalError(f"{qid}: needs an options list")
        options = []
        for opt in raw_options:
            if not isinstance(opt, dict) or not isinstance(opt.get("value"), str):
                raise JournalError(f"{qid}: every option needs a string value")
            value = opt["value"]
            label = _localized(opt.get("label", value), lang)
            if not value.strip() or value != value.strip() or not isinstance(label, str):
                raise JournalError(f"{qid}: every option needs a nonblank value and a text label")
            options.append({"value": value, "label": label})
        since = item.get("since")
        if since is not None and _parse_date(since) is None:
            raise JournalError(f"{qid}: since must be a date YYYY-MM-DD")
        resolved.append({
            "id": qid,
            "category": (base or {}).get("category", item.get("category", "custom")),
            "measures": (base or {}).get("measures", item.get("measures", [])),
            "required": bool((base or {}).get("required")),
            "period": (base or item).get("period", "previous_day"),
            "prompt": prompt.strip(),
            "options": options,
            "usual": list(usual) if isinstance(usual, list) else [],
            "since": since,
        })
    # The question on symptoms always comes first.
    resolved.sort(key=lambda q: not q["required"])
    return resolved


def validate_personal(personal, library):
    """Return (questions, errors). An empty error list means the set can be asked."""
    errors = []
    max_q = personal.get("max_questions", MAX_QUESTIONS)
    if not isinstance(max_q, int) or isinstance(max_q, bool) or not 1 <= max_q <= MAX_QUESTIONS:
        errors.append(f"max_questions must be an integer from 1 to {MAX_QUESTIONS}")
        max_q = MAX_QUESTIONS
    errors.extend(_history_errors(personal))
    try:
        questions = resolve_questions(personal, library)
    except JournalError as err:
        return [], [str(err)]
    if not questions:
        errors.append("the personal set has no questions")
    if len(questions) > max_q:
        errors.append(f"{len(questions)} questions exceed max_questions {max_q}")
    ids = [q["id"] for q in questions]
    if len(ids) != len(set(ids)):
        errors.append("question ids must be unique")
    for qid, q in library.items():
        if q.get("required") and qid not in ids:
            errors.append(f"{qid} is required and must stay in the set")
    for q in questions:
        qid = q["id"]
        if len(q["prompt"]) > MAX_PROMPT_CHARS:
            errors.append(f"{qid}: prompt longer than {MAX_PROMPT_CHARS} characters")
        if q["period"] not in PERIODS:
            errors.append(f"{qid}: period must be previous_day or morning")
        values = [o["value"] for o in q["options"]]
        if qid == "symptoms" and "none" not in values:
            errors.append("symptoms needs the none option for no symptoms")
        if not MIN_OPTIONS <= len(values) <= MAX_OPTIONS:
            errors.append(f"{qid}: needs {MIN_OPTIONS}-{MAX_OPTIONS} options")
        if len(values) != len(set(values)):
            errors.append(f"{qid}: option values must be unique")
        for o in q["options"]:
            if not o["label"].strip() or len(o["label"]) > MAX_LABEL_CHARS:
                errors.append(f"{qid}: option label must be 1-{MAX_LABEL_CHARS} characters")
        unknown = [u for u in q["usual"] if u not in values]
        if unknown:
            errors.append(f"{qid}: usual names unknown values {unknown}")
        if not q["usual"] or len(set(q["usual"]) & set(values)) == len(set(values)):
            errors.append(f"{qid}: usual must name at least one option and leave at least one unusual")
    return questions, errors


def _history_errors(personal):
    """Shape checks for what journal_changes.py keeps next to the set."""
    errors = []
    retired = personal.get("retired", [])
    if not isinstance(retired, list) or not all(
            isinstance(r, dict) and isinstance(r.get("item"), dict) and isinstance(r["item"].get("id"), str)
            for r in retired):
        errors.append("retired must be a list of {item: {id: ...}}")
    changes = personal.get("changes", [])
    if not isinstance(changes, list) or not all(isinstance(c, dict) and isinstance(c.get("kind"), str)
                                                for c in changes):
        errors.append("changes must be a list of {kind: ...}")
    mentioned = personal.get("mentioned", [])
    if not isinstance(mentioned, list) or not all(isinstance(m, str) for m in mentioned):
        errors.append("mentioned must be a list of question ids")
    for key in ("misfits", "drop"):
        value = personal.get(key, {})
        days = value.values() if isinstance(value, dict) else None
        if days is None or not all(
                (isinstance(d, list) and all(_parse_date(x) for x in d)) if key == "misfits" else _parse_date(d)
                for d in days):
            errors.append(f"{key} must map question ids to " + ("lists of dates" if key == "misfits" else "dates"))
    return errors


def set_digest(questions, include_period=False):
    """Stable fingerprint of what was asked, recorded with each answer."""
    material = json.dumps(
        [{key: q[key] for key in (("id", "prompt", "options", "usual", "period") if include_period
                                  else ("id", "prompt", "options", "usual"))} for q in questions],
        ensure_ascii=False, sort_keys=True,
    )
    return hashlib.sha256(material.encode("utf-8")).hexdigest()[:12]


# ---------- answers ----------

def answers_path(journal_path):
    explicit = os.environ.get("GARMIN_BRIEF_JOURNAL_LOG", "").strip()
    if explicit:
        return pathlib.Path(explicit).expanduser()
    if journal_path is not None:
        return pathlib.Path(journal_path).expanduser().with_name("journal-answers.jsonl")
    return None


LOG_SCHEMA_VERSION = 1


def _read_lines(path):
    """(header, entries) of an answers log; header is None for a log written before versioning."""
    try:
        fh = pathlib.Path(path).open(encoding="utf-8")
    except FileNotFoundError:
        return {"schema_version": LOG_SCHEMA_VERSION}, []
    header, entries = None, []
    with fh:
        for line_no, line in enumerate(fh, 1):
            if not line.strip():
                continue
            try:
                entry = json.loads(line)
            except ValueError:
                raise JournalError(f"invalid journal log entry at line {line_no}") from None
            if line_no == 1 and isinstance(entry, dict) and set(entry) == {"schema_version"}:
                header = entry
                continue
            entries.append((line_no, entry))
    return header, entries


def _check_entry(line_no, entry, *, versioned):
    try:
        day = dt.date.fromisoformat(entry["for_date"]).isoformat()
        answers = entry["answers"]
        hashes = entry.get("question_digests", {}) if not versioned else entry["question_digests"]
        if (not isinstance(answers, dict) or not all(isinstance(v, str) for v in answers.values())
                or not isinstance(hashes, dict)):
            raise ValueError
    except (TypeError, KeyError, ValueError):
        raise JournalError(f"invalid journal log entry at line {line_no}") from None
    return day, answers, hashes


def _fold(day, previous, entry, answers, hashes):
    return {**previous, **entry, "for_date": day,
            "answers": {**previous.get("answers", {}), **answers},
            "question_digests": {**previous.get("question_digests", {}), **hashes}}


def migrate_log(path, questions):
    """Rewrite an answers log written before versioning, once, keeping a .bak copy.

    The old log mixed complete snapshot rows with per-field updates, and older rows named only the
    whole set's fingerprint. Each day is folded the way the old reader did, and an answer recorded
    under the current set's fingerprint gets its question's own digest, so it matches as before.
    """
    path = pathlib.Path(path)
    header, entries = _read_lines(path)
    if header is not None:
        return False
    legacy_digest = set_digest(questions)
    period_digest = set_digest(questions, include_period=True)
    own = {q["id"]: question_digest(q) for q in questions}
    by_date = {}
    for line_no, entry in entries:
        day, answers, hashes = _check_entry(line_no, entry, versioned=False)
        fallback = entry.get("set_digest")
        resolved = {}
        for qid in answers:
            digest = hashes.get(qid) or fallback
            if digest in (legacy_digest, period_digest) and qid in own:
                digest = own[qid]
            resolved[qid] = digest
        previous = by_date.get(day, {}) if entry.get("update") else {}
        by_date[day] = _fold(day, previous, entry, answers, resolved)
    userdata.backup_once(path)
    rows = [json.dumps({"schema_version": LOG_SCHEMA_VERSION})]
    for day in sorted(by_date):
        row = {key: by_date[day][key] for key in ("for_date", "recorded_at", "set_digest", "answers",
                                                   "question_digests", "note") if key in by_date[day]}
        rows.append(json.dumps(row, ensure_ascii=False))
    fd, tmp = tempfile.mkstemp(dir=path.parent)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write("\n".join(rows) + "\n")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)
    return True


def read_answers(path, questions):
    """Answers by date: every row updates the fields it names. Migrates an unversioned log first."""
    if pathlib.Path(path).exists():
        migrate_log(path, questions)
    header, entries = _read_lines(path)
    if header.get("schema_version") != LOG_SCHEMA_VERSION:
        raise JournalError(f"unsupported journal log version in {path}")
    by_date = {}
    for line_no, entry in entries:
        day, answers, hashes = _check_entry(line_no, entry, versioned=True)
        by_date[day] = _fold(day, by_date.get(day, {}), entry, answers, hashes)
    return by_date


def question_digest(q):
    """Keep the time reference in the identity of each recorded question."""
    return set_digest([q], include_period=True)


def matching_answers(entry, questions):
    """Answers recorded for a question with the same wording, options and period as now."""
    answers = entry.get("answers", {})
    hashes = entry.get("question_digests", {})
    return {q["id"]: answers[q["id"]] for q in questions
            if q["id"] in answers and hashes.get(q["id"]) == question_digest(q)}


def open_questions(questions, by_date, for_date, *, include_answered=False, today=None):
    """The questions to ask for `for_date`, each with the date it describes (a morning question
    describes the next morning) and, per option, the tap value a question card sends back."""
    anchor = dt.date.fromisoformat(for_date)
    answered = {} if include_answered else matching_answers(by_date.get(for_date, {}), questions)
    morning = anchor + dt.timedelta(days=1)

    # Keep the recording key and the taps stable. Name the observation period for the
    # assistant, including in the default symptom wording where the day is implicit.
    def wording(q):
        prompt = q["prompt"]
        if q["id"] == "symptoms" and q.get("period", "previous_day") == "morning" and morning == today:
            return {"身體有不舒服嗎？": "今早身體有不舒服嗎？",
                    "身体有不舒服吗？": "今早身体有不舒服吗？"}.get(prompt, prompt)
        if q["id"] == "late_meal" and q.get("period", "previous_day") == "previous_day" and morning == today:
            return {"晚餐／宵夜？": "昨晚的晚餐／宵夜？", "晚餐／夜宵？": "昨晚的晚餐／夜宵？"}.get(prompt, prompt)
        return prompt

    return [{"id": q["id"], "period": q.get("period", "previous_day"), "prompt": wording(q),
             "options": [{**o, "tap": tap_value(for_date, q["id"], o["value"])} for o in q["options"]],
             "observation_date": morning.isoformat() if q.get("period", "previous_day") == "morning" else for_date}
            for q in questions if q["id"] not in answered]


# ---------- replies ----------

SKIP_MARKS = ("-", "x", "X")
_NUMBER_LINE = re.compile(r"^[\s0-9,，、;；/|.xX-]+$")
_SEPARATORS = re.compile(r"[\s,，、;；/|.]+")
_TAP_DATE = re.compile(r"(\d{4}-\d{2}-\d{2}):")


def tap_value(for_date, qid, value):
    """What a tapped option sends back: the day it describes, the question and the option."""
    return f"{for_date}:{qid}={value}"


def _taps(text, questions):
    """(for_date, answers) from the tap values in `text`; (None, {}) when it has none."""
    dates, answers = set(), {}
    for match in _TAP_DATE.finditer(text):
        rest = text[match.end():]
        best = None
        for q in questions:
            for o in q["options"]:
                token = f"{q['id']}={o['value']}"
                if not rest.startswith(token) or (best is not None and len(token) <= len(best[2])):
                    continue
                following = rest[len(token):len(token) + 1]
                if not (following.isalnum() or following == "_"):
                    best = (q["id"], o["value"], token)
        if best is None:
            raise JournalError(f"{match.group(1)}: the tap names no option of the question set")
        if best[0] in answers and answers[best[0]] != best[1]:
            raise JournalError(f"{best[0]}: two different taps")
        dates.add(match.group(1))
        answers[best[0]] = best[1]
    if len(dates) > 1:
        raise JournalError("the taps describe different days")
    return (dates.pop() if dates else None), answers


def _option_by_text(q, text):
    """The option a one-question reply names: its number as listed, its value or its label."""
    text = text.strip().strip("。.!！").strip()
    if text.isdigit() and 1 <= int(text) <= len(q["options"]):
        return q["options"][int(text) - 1]["value"]
    folded = text.casefold()
    for o in q["options"]:
        if folded in (o["value"].casefold(), o["label"].strip().casefold()):
            return o["value"]
    return None


def _number_tokens(text):
    """The tokens of a line of option numbers, or None when the text is not one."""
    text = text.strip()
    if not text or not _NUMBER_LINE.match(text):
        return None
    return [t for t in _SEPARATORS.split(text) if t] if _SEPARATORS.search(text) else list(text)


def reply_questions(questions, by_date, for_date, text, shown=None):
    """The questions a reply answers, in order: those still open for `for_date` (the whole set when
    none is), or, for a line of numbers with one number per question the card showed (shown: ids in
    the card's order) or per question of the set, those."""
    answered = matching_answers(by_date.get(for_date, {}), questions)
    still_open = [q for q in questions if q["id"] not in answered] or list(questions)
    tokens = _number_tokens(text) if isinstance(text, str) else None
    if tokens is None or len(tokens) == len(still_open):
        return still_open
    by_id = {q["id"]: q for q in questions}
    if shown and len(tokens) == len(shown) and all(s in by_id for s in shown):
        return [by_id[s] for s in shown]
    return list(questions) if len(tokens) == len(questions) else still_open


def _number_line(text, asked):
    """Answers from one line of option numbers, one per asked question in order; - or x skips one."""
    tokens = _number_tokens(text)
    if tokens is None:
        return None
    if len(tokens) != len(asked):
        raise JournalError(f"{len(tokens)} numbers for {len(asked)} questions")
    answers = {}
    for q, token in zip(asked, tokens):
        if token in SKIP_MARKS:
            continue
        if not token.isdigit() or not 1 <= int(token) <= len(q["options"]):
            raise JournalError(f"{q['id']}: {token} is not one of its {len(q['options'])} options")
        answers[q["id"]] = q["options"][int(token) - 1]["value"]
    return answers


def parse_reply(text, asked, known=None):
    """Map a reply to option values: {"for_date": day or None, "answers": {id: value}}.

    `asked` are the questions in the order they were listed. A reply is tap values (they carry the
    day, which then wins over any other), one line of option numbers for `asked`, or, when a single
    question was asked, its number, value or label. `known` adds questions a tap may still name, such
    as ones swapped out after the day was asked. Anything else raises: the agent maps a sentence
    itself and records id=value pairs."""
    if not isinstance(text, str) or not text.strip():
        raise JournalError("the reply is empty")
    pool = list(asked) + [q for q in (known or []) if q["id"] not in {a["id"] for a in asked}]
    for_date, answers = _taps(text, pool)
    if answers:
        return {"for_date": for_date, "answers": answers}
    if len(asked) == 1:
        value = _option_by_text(asked[0], text)
        if value is not None:
            return {"for_date": None, "answers": {asked[0]["id"]: value}}
    numbers = _number_line(text, asked)
    if numbers is not None:
        return {"for_date": None, "answers": numbers}
    raise JournalError("the reply is not tap values, option numbers or an option label; "
                       "record what the user said as id=value pairs")


def parse_answer_pairs(pairs):
    out = {}
    for pair in pairs or []:
        if "=" not in pair:
            raise JournalError(f"answer must look like id=value: {pair}")
        qid, value = pair.split("=", 1)
        qid, value = qid.strip(), value.strip()
        if not qid or not value:
            raise JournalError(f"answer must look like id=value: {pair}")
        if qid in out:
            raise JournalError(f"duplicate answer for {qid}")
        out[qid] = value
    return out


def retired_questions(personal, library):
    """Questions that left the set, resolved as they were last asked, so a late answer still fits."""
    seen, items = set(), []
    current = {i.get("id") for i in personal.get("questions") or [] if isinstance(i, dict)}
    for entry in reversed(personal.get("retired") or []):
        item = entry.get("item") if isinstance(entry, dict) else None
        qid = item.get("id") if isinstance(item, dict) else None
        if isinstance(qid, str) and qid not in seen and qid not in current:
            seen.add(qid)
            items.append(item)
    try:
        return resolve_questions({"version": PERSONAL_VERSION, "lang": personal.get("lang", "zht"),
                                  "questions": items}, library)
    except JournalError:
        return []


def check_answers(answers, questions):
    """Reject answers outside today's set; report questions left unanswered."""
    by_id = {q["id"]: q for q in questions}
    for qid, value in answers.items():
        q = by_id.get(qid)
        if q is None:
            raise JournalError(f"{qid} is not in the current question set")
        if value not in [o["value"] for o in q["options"]]:
            raise JournalError(f"{qid}: {value} is not one of its options")
    return [qid for qid in by_id if qid not in answers]


# ---------- what each card asked ----------

PERIODS = ("previous_day", "morning")
ASKED_KEEP_DAYS = 30  # days a reply about a past card is read against that card's set
_ASKED_FIELDS = ("id", "prompt", "options", "usual", "period", "required")


def asked_path(answers_log):
    """Where the sets the question cards asked are kept: next to the answers log, named after it."""
    p = pathlib.Path(answers_log)
    return p.with_name(f"{p.stem}-asked.json")


def _asked_question(q):
    return (isinstance(q, dict) and isinstance(q.get("id"), str) and isinstance(q.get("prompt"), str)
            and isinstance(q.get("options"), list) and all(
                isinstance(o, dict) and isinstance(o.get("value"), str) and isinstance(o.get("label"), str)
                for o in q["options"])
            and isinstance(q.get("usual", []), list) and q.get("period", "previous_day") in PERIODS)


def _asked_day(value):
    """One day's kept sets, or None when its shape is wrong."""
    if not isinstance(value, dict) or not isinstance(value.get("sets"), dict):
        return None
    sets = {}
    for digest, kept in value["sets"].items():
        if not (isinstance(kept, dict) and isinstance(kept.get("questions"), list)
                and all(_asked_question(q) for q in kept["questions"])):
            return None
        ids = [q["id"] for q in kept["questions"]]
        shown = kept.get("shown", ids)
        if not isinstance(shown, list) or not all(s in ids for s in shown):
            return None
        # Match the defaults accepted by _asked_question without changing the saved set key.
        questions = [{"period": "previous_day", "usual": [], **q} for q in kept["questions"]]
        sets[digest] = {"questions": questions, "shown": shown}
    latest, delivered = value.get("latest"), value.get("delivered")
    if not isinstance(latest, str) or latest not in sets:
        return None
    if delivered is not None and (not isinstance(delivered, str) or delivered not in sets):
        return None
    return {"sets": sets, "latest": latest, "delivered": delivered}


def _read_asked(path, strict=False):
    """{date: day} from the file; a day of the wrong shape is left out, a broken file reads as empty.
    strict: a file that exists but cannot be read raises OSError, so a write does not erase it."""
    try:
        data = json.loads(pathlib.Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except OSError:
        if strict:
            raise
        return {}
    except ValueError:
        return {}
    days = data.get("days") if isinstance(data, dict) else None
    if not isinstance(days, dict):
        return {}
    out = {}
    for day, value in days.items():
        kept = _asked_day(value) if _parse_date(day) else None
        if kept is not None:
            out[day] = kept
    return out


def _write_asked(path, days):
    p = pathlib.Path(path)
    p.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, tmp = tempfile.mkstemp(dir=p.parent)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump({"days": days}, fh, ensure_ascii=False)
    os.chmod(tmp, 0o600)
    os.replace(tmp, p)


def record_asked(path, for_date, questions, shown=None, keep_days=ASKED_KEEP_DAYS):
    """Keep the set a question card prepared for `for_date` asks, in its order, with the ids the card
    shows (shown, the open ones). A day keeps every set a card was prepared with, by digest, so a reply
    is read against the card it answers. Days older than keep_days (today included) are dropped."""
    first = (dt.date.fromisoformat(for_date) - dt.timedelta(days=keep_days - 1)).isoformat()
    days = {d: v for d, v in _read_asked(path, strict=True).items() if d >= first}
    digest = set_digest(questions, include_period=True)
    day = days.get(for_date) or {"sets": {}, "latest": None, "delivered": None}
    if not (digest == day["delivered"] and digest in day["sets"]):  # the card that went out keeps its own
        day["sets"][digest] = {"questions": [{k: q[k] for k in _ASKED_FIELDS if k in q} for q in questions],
                               "shown": list(shown) if shown is not None else [q["id"] for q in questions]}
    day["latest"] = digest
    days[for_date] = day
    _write_asked(path, days)


def mark_asked_delivered(path, for_date, digest, shown=None):
    """The card with `digest` for `for_date` went out, showing `shown` (ids in order): replies without
    a digest are read against it, and a card prepared later with the same set leaves it as it was."""
    days = _read_asked(path, strict=True)
    day = days.get(for_date)
    if day is None or digest not in day["sets"]:
        return False
    kept = day["sets"][digest]
    shown = [s for s in shown or kept["shown"] if s in {q["id"] for q in kept["questions"]}] or kept["shown"]
    if day["delivered"] == digest and kept["shown"] == shown:
        return True
    day["delivered"], kept["shown"] = digest, shown
    _write_asked(path, days)
    return True


def asked_set(path, for_date, digest=None):
    """{"set_digest", "questions", "shown"} of a card for `for_date`: the one with `digest`, else the
    one that went out, else the latest prepared. None when no card was kept for that day."""
    day = _read_asked(path).get(for_date) if path else None
    if day is None:
        return None
    pick = digest if digest in day["sets"] else day["delivered"] or day["latest"]
    return {"set_digest": pick, **day["sets"][pick]}


def tap_date(text):
    """The day the first tap value in a reply names, or None."""
    match = _TAP_DATE.search(text) if isinstance(text, str) else None
    return match.group(1) if match else None


def append_answer(path, entry):
    """Append one update row; a new log starts with its schema version line."""
    p = pathlib.Path(path)
    p.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(fd, "a", encoding="utf-8") as fh:
        if fh.tell() == 0:
            fh.write(json.dumps({"schema_version": LOG_SCHEMA_VERSION}) + "\n")
        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")


# ---------- review ----------

def review(questions, by_date, today, days=INSIGHT_WINDOW_DAYS):
    """Per question: usual and unusual day counts in the window, and whether it can be compared yet."""
    start = today - dt.timedelta(days=days - 1)
    dated = sorted(
        (d, e) for d, e in by_date.items()
        if _parse_date(d) is not None and start <= _parse_date(d) <= today
    )
    out = []
    current_digest = set_digest(questions)
    for q in questions:
        signature = question_digest(q)
        values = {o["value"] for o in q["options"]}
        groups = {"usual": [], "unusual": []}
        sides = []
        unmapped = 0
        for day, entry in dated:
            value = (entry.get("answers") or {}).get(q["id"])
            if value is None:
                continue
            saved_digest = entry.get("question_digests", {}).get(q["id"], entry.get("set_digest"))
            if saved_digest not in (signature, current_digest) or value not in values:
                unmapped += 1
                continue
            side = "usual" if value in q["usual"] else "unusual"
            sides.append(side)
            groups[side].append((dt.date.fromisoformat(day) + dt.timedelta(days=1)).isoformat())
        usual_n, unusual_n = sides.count("usual"), sides.count("unusual")
        recent = sides[-NO_VARIANCE_RUN:]
        out.append({
            "id": q["id"],
            "answered_days": len(sides),
            "period": q["period"],
            "metric_mornings": groups,
            "required": q["required"],
            "usual_days": usual_n,
            "unusual_days": unusual_n,
            "unmapped_answers": unmapped,
            "comparable": usual_n >= INSIGHT_MIN_EACH and unusual_n >= INSIGHT_MIN_EACH,
            "no_variance": len(recent) == NO_VARIANCE_RUN and len(set(recent)) == 1,
        })
    return {
        "window_days": days,
        "from": start.isoformat(),
        "to": today.isoformat(),
        "days_with_answers": sum(bool(entry["answers"]) for _, entry in dated),
        "questions": out,
    }


# ---------- next-morning comparisons ----------

MEASURES = ("hrv", "resting_hr", "sleep_minutes")
# A difference of half a pooled standard deviation or more counts as a visible link.
LINK_EFFECT = 0.5


def finite_number(value):
    return value if type(value) in (int, float) and math.isfinite(value) else None


def compare(item, metrics):
    """Next-morning readings after usual and unusual days, for one review() entry.

    metrics: {morning date: {"hrv": ms, "resting_hr": bpm, "sleep_minutes": min}}. A measure is
    compared once each side has INSIGHT_MIN_EACH mornings with that reading; the link is visible when
    the difference reaches LINK_EFFECT pooled standard deviations. It shows association, not cause."""
    out = {}
    for measure in MEASURES:
        sides = {side: [v for v in (finite_number((metrics.get(day) or {}).get(measure))
                                    for day in item["metric_mornings"][side]) if v is not None]
                 for side in ("usual", "unusual")}
        usual, unusual = sides["usual"], sides["unusual"]
        entry = {"usual_mornings": len(usual), "unusual_mornings": len(unusual)}
        if len(usual) >= INSIGHT_MIN_EACH and len(unusual) >= INSIGHT_MIN_EACH:
            difference = statistics.fmean(unusual) - statistics.fmean(usual)
            pooled = math.sqrt(((len(usual) - 1) * statistics.variance(usual)
                                + (len(unusual) - 1) * statistics.variance(unusual))
                               / (len(usual) + len(unusual) - 2))
            effect = difference / pooled if pooled else (0.0 if difference == 0 else None)
            entry.update(usual_mean=round(statistics.fmean(usual), 1),
                         unusual_mean=round(statistics.fmean(unusual), 1),
                         difference=round(difference, 1),
                         effect=None if effect is None else round(effect, 2),
                         visible=effect is None or abs(effect) >= LINK_EFFECT)
        out[measure] = entry
    return out


def links(questions, by_date, metrics, today, days=INSIGHT_WINDOW_DAYS):
    """Per question: the review counts and compare() for each measure. `today` is the last day whose
    answers count; its next morning is the last reading used."""
    summary = review(questions, by_date, today, days)
    out = []
    for item in summary["questions"]:
        measures = compare(item, metrics)
        compared = [m for m in measures.values() if "difference" in m]
        out.append({"id": item["id"], "required": item["required"], "usual_days": item["usual_days"],
                    "unusual_days": item["unusual_days"], "measures": measures,
                    "comparable": bool(compared), "visible": any(m["visible"] for m in compared)})
    return out


def link_strength(entry):
    """The largest standardized difference of one links() entry; 0 when nothing was compared."""
    effects = [m["effect"] for m in entry["measures"].values() if "difference" in m]
    return max((math.inf if e is None else abs(e) for e in effects), default=0.0)


def daily_signals(questions, by_date, target_date):
    """Compact journal signals for today's brief: yesterday's unusual answers, comparable habits,
    and optional no-variance habits (#85). Returns None when no journal answers exist."""
    if not by_date:
        return None
    yesterday = (target_date - dt.timedelta(days=1)).isoformat()
    entry = by_date.get(yesterday)
    yesterday_unusual = []
    if entry:
        answered = matching_answers(entry, questions)
        for q in questions:
            val = answered.get(q["id"])
            if val is None or val in q["usual"]:
                continue
            label = next((o["label"] for o in q["options"] if o["value"] == val), val)
            yesterday_unusual.append({
                "id": q["id"],
                "value": val,
                "label": label,
                "period": q["period"],
                "measures": q.get("measures", []),
            })
    summary = review(questions, by_date, target_date)
    by_id = {q["id"]: q for q in questions}
    comparable_habits = [
        {
            "id": item["id"],
            "usual_days": item["usual_days"],
            "unusual_days": item["unusual_days"],
            "measures": by_id[item["id"]].get("measures", []),
        }
        for item in summary["questions"]
        if item["comparable"]
    ]
    no_variance_habits = [
        {"id": item["id"], "answered_days": item["answered_days"]}
        for item in summary["questions"]
        if item["no_variance"] and not item["required"]
    ]
    if not (yesterday_unusual or comparable_habits or no_variance_habits):
        return None
    return {
        "for_date": yesterday,
        "yesterday_unusual": yesterday_unusual,
        "comparable_habits": comparable_habits,
        "no_variance_habits": no_variance_habits,
    }


def _parse_date(text):
    try:
        return dt.date.fromisoformat(text)
    except (TypeError, ValueError):
        return None
