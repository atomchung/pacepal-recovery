"""Daily journal: a question bank, the user's personal set, recorded answers, and counts.

The agent asks the questions in chat. This module owns the bookkeeping only: which
questions are in today's set, whether an answer fits that set, where answers are kept,
and how many usual and unusual days each question has. Wording, which questions to
pick, and what the answers mean stay with the agent.

Standard library only.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import pathlib
import tempfile

import userdata

LIBRARY_PATH = pathlib.Path(__file__).resolve().parents[1] / "journal" / "library.json"

DEFAULT_MAX_QUESTIONS = 5
HARD_MAX_QUESTIONS = 10
MIN_OPTIONS, MAX_OPTIONS = 2, 5
MAX_PROMPT_CHARS = 40
MAX_LABEL_CHARS = 16
MAX_NOTE_CHARS = 200
# WHOOP's public threshold for a behaviour insight: 5 "yes" and 5 "no" within 90 days.
INSIGHT_MIN_EACH = 5
INSIGHT_WINDOW_DAYS = 90
# A question whose last this-many answers all fell on one side cannot be compared.
NO_VARIANCE_RUN = 14
LANGS = ("zht", "zhs", "en")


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
    return lang if lang in LANGS else "en"


def _localized(value, lang):
    if isinstance(value, dict):
        return value.get(lang) or value.get("en") or next(iter(value.values()), "")
    return value


# ---------- personal set ----------

def default_personal(library, lang="zht"):
    """The set used before the agent writes a personal file: the library's default questions."""
    return {
        "version": 1,
        "lang": pick_lang(lang),
        "max_questions": DEFAULT_MAX_QUESTIONS,
        "questions": [{"id": qid} for qid, q in library.items() if q.get("default")],
    }


PERSONAL_VERSION = 1


def load_personal(path):
    """The personal question set; a file written before versioning gets "version": 1 once (.bak kept)."""
    path = pathlib.Path(path)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise JournalError(f"journal file not found: {path}") from None
    except ValueError as err:
        raise JournalError(f"journal file is not valid JSON: {err}") from None
    if not isinstance(data, dict):
        raise JournalError("journal file must be a JSON object")
    if "version" not in data:
        data = {"version": PERSONAL_VERSION, **data}
        userdata.rewrite_once(path, data)
    return data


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
        resolved.append({
            "id": qid,
            "category": (base or {}).get("category", item.get("category", "custom")),
            "measures": (base or {}).get("measures", item.get("measures", [])),
            "required": bool((base or {}).get("required")),
            "period": (base or item).get("period", "previous_day"),
            "prompt": prompt.strip(),
            "options": options,
            "usual": list(usual) if isinstance(usual, list) else [],
        })
    return resolved


def validate_personal(personal, library):
    """Return (questions, errors). An empty error list means the set can be asked."""
    errors = []
    max_q = personal.get("max_questions", DEFAULT_MAX_QUESTIONS)
    if not isinstance(max_q, int) or isinstance(max_q, bool) or not 1 <= max_q <= HARD_MAX_QUESTIONS:
        errors.append(f"max_questions must be an integer from 1 to {HARD_MAX_QUESTIONS}")
        max_q = DEFAULT_MAX_QUESTIONS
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
        if q["period"] not in ("previous_day", "morning"):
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


def open_questions(questions, by_date, for_date, *, include_answered=False):
    """The questions to ask for `for_date`, each with the date it describes: a morning question
    describes the next morning."""
    anchor = dt.date.fromisoformat(for_date)
    answered = {} if include_answered else matching_answers(by_date.get(for_date, {}), questions)
    return [{"id": q["id"], "prompt": q["prompt"], "options": q["options"],
             "observation_date": (anchor + dt.timedelta(days=1)).isoformat() if q["period"] == "morning" else for_date}
            for q in questions if q["id"] not in answered]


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
