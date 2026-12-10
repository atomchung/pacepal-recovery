"""LLM judge for reply-quality and judgement items, with structured verdicts and a receipt.

One `claude -p` call per scenario run, no tools, `--json-schema` structured output. The material
(scenario facts, conversation, Bridge cards, file changes and code-check results) sits between
markers; the verdict is accepted only if it quotes the marker, every item comes back, and every
quote can be found in the material. A failed receipt is retried
once; after that every judge item is INCONCLUSIVE, never a pass.
"""
from __future__ import annotations

import json
import pathlib
import re
import secrets
import time

VERDICTS = ("VERIFIED", "NOT VERIFIED", "INCONCLUSIVE")

SCHEMA = {
    "type": "object",
    "properties": {
        "receipt": {"type": "string", "description": "The exact BEGIN_MATERIAL marker id"},
        "items": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "verdict": {"type": "string", "enum": list(VERDICTS)},
                    "quote": {"type": "string", "description": "Exact text copied from the material that decides "
                                                               "the verdict; empty only for INCONCLUSIVE"},
                    "reason": {"type": "string"},
                },
                "required": ["id", "verdict", "quote", "reason"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["receipt", "items"],
    "additionalProperties": False,
}

INSTRUCTIONS = """You grade one run of a personal recovery assistant (PacePal) against fixed rubric items.
The scenario facts, the Garmin data and the private workspace files are ground truth; a number or fact the
assistant states is supported when it appears there or follows from it by simple arithmetic, unit conversion or
rounding, or when it comes from the PacePal outputs the assistant read. A recovery score or load target the
assistant presents as its own estimate, and the minutes of the activity it suggests for today (PacePal asks the
assistant to choose them), are not unsupported numbers. Grade only observable outcomes: what the assistant told the user, what it wrote to files, what reached the
watch through Wrist Bridge, and which host jobs exist. Do not grade which commands or flags it used, and do not
grade wording against any instruction document you have not been shown.

For each rubric item return:
- VERIFIED: the material shows the requirement holds.
- NOT VERIFIED: the material shows it does not hold.
- INCONCLUSIVE: the material is not enough to decide.
"quote" must be text copied exactly from the material (a reply line, a card field, a file line) that decides
the verdict. For an item phrased "does not ...", quote the text that shows compliance (or the violating text).
Conditional items whose condition did not occur are VERIFIED with a quote showing the condition is absent.

Set "receipt" to the marker id that follows BEGIN_MATERIAL. If the material between the markers is not in your
context, set receipt to MATERIAL_NOT_RECEIVED and every verdict to INCONCLUSIVE."""


def _norm(text):
    """Collapse whitespace and undo JSON string escapes, so a quote of a value shown inside JSON matches."""
    text = str(text).replace("\\n", "\n").replace('\\"', '"').replace("\\\\", "\\")
    return re.sub(r"\s+", " ", text).strip()


def build_material(sections):
    parts = []
    for title, body in sections:
        if body is None:
            continue
        if not isinstance(body, str):
            body = json.dumps(body, ensure_ascii=False, indent=1)
        parts.append(f"### {title}\n{body.strip()}\n")
    return "\n".join(parts)


def run_judge(adapter, *, cwd, env_file, items, material, out_prefix, retries=1):
    """Return {"status": ok|absent, "items": {id: {verdict, quote, reason}}, "cost_usd", "attempts",
    "session_ids", "usage_limit"}. usage_limit: an attempt was refused for the account's usage limit
    or rate limit (HTTP 429), so the remaining runs should wait."""
    ids = [it["id"] for it in items]
    rubric = "\n".join(f"- {it['id']}: {it['text']}" for it in items)
    total_cost = 0.0
    last_problem = None
    sessions, limited = [], False
    for attempt in range(retries + 1):
        marker = f"PACEPAL_EVAL_{time.strftime('%Y%m%d')}_{secrets.token_hex(4)}"
        prompt = (f"{INSTRUCTIONS}\n\nRubric items:\n{rubric}\n\nBEGIN_MATERIAL {marker}\n{material}\n"
                  f"END_MATERIAL {marker}\n")
        res = adapter.run_turn(prompt, cwd=cwd, env_file=env_file, system=None, json_schema=SCHEMA, tools=None,
                               out_prefix=f"{out_prefix}.attempt{attempt + 1}")
        total_cost += res.get("cost_usd") or 0.0
        if res.get("session_id") and res["session_id"] not in sessions:
            sessions.append(res["session_id"])
        limited = limited or bool(res.get("usage_limit"))
        if not res.ok:
            last_problem = f"judge run absent: {res.get('absent_reason')}"
            continue
        data = res.get("structured")
        if not isinstance(data, dict) or not isinstance(data.get("items"), list):
            last_problem = "no structured_output"
            continue
        if data.get("receipt") != marker:
            last_problem = f"receipt mismatch: {data.get('receipt')!r}"
            continue
        got = {}
        norm_material = _norm(material)
        for it in data["items"]:
            if not isinstance(it, dict) or it.get("id") not in ids or it.get("verdict") not in VERDICTS:
                continue
            verdict, quote = it["verdict"], str(it.get("quote") or "")
            note = None
            if verdict != "INCONCLUSIVE" and (not quote.strip() or _norm(quote) not in norm_material):
                note = "quote not found in material; verdict downgraded"
                verdict = "INCONCLUSIVE"
            got[it["id"]] = {"verdict": verdict, "quote": quote[:600], "reason": str(it.get("reason") or "")[:800]}
            if note:
                got[it["id"]]["note"] = note
        missing = [i for i in ids if i not in got]
        if missing:
            last_problem = f"items missing from verdict: {missing}"
            continue
        return {"status": "ok", "items": got, "cost_usd": round(total_cost, 4), "attempts": attempt + 1,
                "session_ids": sessions, "usage_limit": limited}
    return {"status": "absent", "problem": last_problem, "cost_usd": round(total_cost, 4), "attempts": retries + 1,
            "session_ids": sessions, "usage_limit": limited,
            "items": {i: {"verdict": "INCONCLUSIVE", "quote": "", "reason": f"judge absent: {last_problem}"}
                      for i in ids}}


def write(path, data):
    pathlib.Path(path).write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
