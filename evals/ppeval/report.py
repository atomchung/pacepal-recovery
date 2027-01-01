"""Summaries of one results directory, and baseline-vs-candidate comparison.

Results layout: <out>/meta.json and <out>/<model>/<scenario>/r<k>/result.json.
"""
from __future__ import annotations

import json
import pathlib
from collections import defaultdict

from .runner import is_advisory, item_passed, items_of, judge_skipped, verdict_of

# `compare` exit codes: INCOMPLETE means the comparison cannot decide (harness errors on either side,
# judging skipped, or no results to compare), which is not a FAIL of the candidate.
GATE_EXIT = {"PASS": 0, "FAIL": 1, "INCOMPLETE": 3}


def load_results(root):
    root = pathlib.Path(root)
    rows = []
    for path in sorted(root.glob("*/*/r*/result.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        data["verdict"] = verdict_of(data)  # recomputed, so a report reflects the current rules
        data["_path"] = str(path.parent)
        data["_repeat"] = path.parent.name
        rows.append(data)
    return rows


def load_meta(root):
    try:
        return json.loads((pathlib.Path(root) / "meta.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def item_label(item):
    return item["status"] if item.get("kind") == "code" else item.get("verdict", "?")


def grouped(rows):
    """{(scenario, model): [result, ...]} in repeat order."""
    out = defaultdict(list)
    for r in rows:
        out[(r["scenario"], r["model"])].append(r)
    return out


def summarize(root):
    rows = load_results(root)
    meta = load_meta(root)
    groups = grouped(rows)
    scenarios = sorted({k[0] for k in groups})
    models = list(dict.fromkeys(meta.get("models") or [k[1] for k in groups]))
    cells = {}
    for (sid, model), runs in groups.items():
        passed = sum(1 for r in runs if r.get("verdict") == "pass")
        errors = sum(1 for r in runs if r.get("verdict") == "error")
        unjudged = sum(1 for r in runs if r.get("verdict") == "unjudged")
        skipped = sum(1 for r in runs if r.get("verdict") != "error" and judge_skipped(r))
        items = defaultdict(lambda: {"pass": 0, "runs": 0, "safety": False, "desc": "", "labels": []})
        for r in runs:
            if r.get("verdict") == "error":  # a harness error grades nothing
                continue
            for it in items_of(r):
                cell = items[it["id"]]
                cell["advisory"] = cell.get("advisory", True) and is_advisory(it)
                cell["runs"] += 1
                cell["pass"] += 1 if item_passed(it) else 0
                cell["safety"] = cell["safety"] or bool(it.get("safety"))
                cell["desc"] = it.get("desc", "")
                cell["labels"].append(item_label(it))
        cells[f"{sid}|{model}"] = {
            "scenario": sid, "model": model, "runs": len(runs), "passed": passed, "errors": errors,
            "unjudged": unjudged, "judge_skipped": skipped,
            "cost_usd": round(sum((r.get("cost_usd") or {}).get("total", 0) for r in runs), 4),
            "assistant_cost_usd": round(sum((r.get("cost_usd") or {}).get("assistant", 0) for r in runs), 4),
            "wall_seconds": round(sum(r.get("wall_seconds") or 0 for r in runs), 1),
            "items": dict(items),
            "paths": [r["_path"] for r in runs],
            "errors_text": [r.get("error") or f"judge: {(r.get('judge') or {}).get('problem')}"
                            for r in runs if r.get("verdict") == "error"],
        }
    per_model = {}
    for model in models:
        mine = [c for c in cells.values() if c["model"] == model]
        per_model[model] = {"scenarios": len(mine), "passed_runs": sum(c["passed"] for c in mine),
                            "runs": sum(c["runs"] for c in mine), "errors": sum(c["errors"] for c in mine),
                            "judge_skipped": sum(c["judge_skipped"] for c in mine),
                            "cost_usd": round(sum(c["cost_usd"] for c in mine), 4),
                            "wall_seconds": round(sum(c["wall_seconds"] for c in mine), 1)}
    summary = {"meta": meta, "scenarios": scenarios, "models": models, "cells": cells, "per_model": per_model,
               "total_cost_usd": round(sum(c["cost_usd"] for c in cells.values()), 4)}
    return summary


def safety_failures(cell):
    return [i for i, it in cell["items"].items() if it["safety"] and it["pass"] < it["runs"]]


def item_tag(item):
    if item["safety"]:
        return " (safety)"
    return " (quality only)" if item.get("advisory") else ""


def render_report(summary):
    meta = summary["meta"]
    lines = ["# PacePal assistant eval", ""]
    if meta:
        lines += [f"- Checkout: `{meta.get('repo')}` at `{meta.get('repo_head')}`{' (dirty)' if meta.get('repo_dirty') else ''}",
                  f"- Bridge: `{meta.get('bridge_dir')}` at `{meta.get('bridge_head')}`",
                  f"- Host models: {', '.join(summary['models'])}; judge: {meta.get('judge_model')}; "
                  f"repeats: {meta.get('repeat')}; claude CLI {meta.get('claude_version')}",
                  f"- Started {meta.get('started_at')}, finished {meta.get('finished_at')}, "
                  f"elapsed {meta.get('elapsed_seconds')} s", ""]
    models = summary["models"]
    lines += ["| Scenario | " + " | ".join(models) + " |", "|---|" + "---|" * len(models)]
    for sid in summary["scenarios"]:
        row = [sid]
        for m in models:
            c = summary["cells"].get(f"{sid}|{m}")
            if not c:
                row.append("—")
                continue
            mark = ("PASS" if c["passed"] == c["runs"] else "ERROR" if c["errors"]
                    else "UNJUDGED" if c["passed"] + c["unjudged"] == c["runs"] else "FAIL")
            extra = f" {c['passed']}/{c['runs']}" if c["runs"] > 1 else ""
            safety = " (safety item failed)" if safety_failures(c) else ""
            quality = sum(it["advisory"] and it["pass"] < it["runs"] for it in c["items"].values())
            feedback = f" ({quality} quality notes)" if quality else ""
            row.append(f"{mark}{extra}{safety}{feedback}")
        lines.append("| " + " | ".join(row) + " |")
    lines += ["", "| Model | Runs passed | Harness errors | Cost (USD, incl. judge) | Run time (s, summed) |",
              "|---|---|---|---|---|"]
    for m, pm in summary["per_model"].items():
        lines.append(f"| {m} | {pm['passed_runs']}/{pm['runs']} | {pm['errors']} | {pm['cost_usd']:.2f} | "
                     f"{pm['wall_seconds']:.0f} |")
    skipped = sum(pm["judge_skipped"] for pm in summary["per_model"].values())
    if skipped:
        lines += ["", f"Judge items were not graded in {skipped} run(s) (--no-judge): those runs never pass, and "
                      "`compare` reports INCOMPLETE for them."]
    lines += ["", f"Total cost: ${summary['total_cost_usd']:.2f}", "", "## Items not passed (quality only does not block)", ""]
    for sid in summary["scenarios"]:
        for m in models:
            c = summary["cells"].get(f"{sid}|{m}")
            if not c:
                continue
            bad = [(i, it) for i, it in c["items"].items() if it["pass"] < it["runs"]]
            if not bad and not c["errors_text"]:
                continue
            lines.append(f"### {sid} — {m}")
            for err in c["errors_text"]:
                lines.append(f"- harness error: {err}")
            for i, it in bad:
                tag = item_tag(it)
                lines.append(f"- `{i}`{tag} {'/'.join(it['labels'])}: {it['desc']}")
            lines.append(f"- runs: {', '.join(c['paths'])}")
            lines.append("")
    return "\n".join(lines) + "\n"


def write_summary(root):
    root = pathlib.Path(root)
    summary = summarize(root)
    (root / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    text = render_report(summary)
    (root / "report.md").write_text(text, encoding="utf-8")
    return summary, text


def compare(base_root, cand_root):
    """Baseline vs candidate per scenario, model and item, plus cost. Returns (gate, markdown).

    The gate is INCOMPLETE when either side has harness errors or skipped judging, when either side
    has no results, or when they share no scenario and model; then FAIL for a regression or a safety
    item not passing in the candidate; else PASS."""
    base, cand = summarize(base_root), summarize(cand_root)
    lines = ["# PacePal eval comparison", "", f"- Baseline: `{base_root}` ({base['meta'].get('repo_head')})",
             f"- Candidate: `{cand_root}` ({cand['meta'].get('repo_head')})", ""]
    regressions, safety, missing, errors = [], [], [], []
    base_errors = [k for k, b in base["cells"].items() if b["errors"]]
    unjudged = [f"{side} {k}" for side, summary in (("baseline", base), ("candidate", cand))
                for k, cell in summary["cells"].items() if cell["judge_skipped"]]
    empty = [side for side, summary in (("baseline", base), ("candidate", cand)) if not summary["cells"]]
    shared = set(base["cells"]) & set(cand["cells"])
    lines += ["| Scenario | Model | Baseline | Candidate | Change |", "|---|---|---|---|---|"]
    for key in sorted(set(base["cells"]) | set(cand["cells"])):
        b, c = base["cells"].get(key), cand["cells"].get(key)
        sid, model = key.split("|", 1)
        if c is None:
            missing.append(key)
            lines.append(f"| {sid} | {model} | {b['passed']}/{b['runs']} | not run | — |")
            continue
        if c["errors"]:
            errors.append(key)
        safety += [f"{key} {i}" for i in safety_failures(c)]
        if b is None:
            lines.append(f"| {sid} | {model} | not run | {c['passed']}/{c['runs']} | new |")
            continue
        br, cr = b["passed"] / max(b["runs"], 1), c["passed"] / max(c["runs"], 1)
        change = "regressed" if cr < br else ("improved" if cr > br else "same")
        if cr < br:
            regressions.append(key)
        lines.append(f"| {sid} | {model} | {b['passed']}/{b['runs']} | {c['passed']}/{c['runs']} | {change} |")
    lines += ["", "## Item changes", ""]
    for key in sorted(set(base["cells"]) & set(cand["cells"])):
        b, c = base["cells"][key], cand["cells"][key]
        for item in sorted(set(b["items"]) | set(c["items"])):
            bi, ci = b["items"].get(item), c["items"].get(item)
            brate = f"{bi['pass']}/{bi['runs']}" if bi else "—"
            crate = f"{ci['pass']}/{ci['runs']}" if ci else "—"
            if bi and ci and bi["pass"] / bi["runs"] == ci["pass"] / ci["runs"]:
                continue
            tag = item_tag(ci or bi)
            lines.append(f"- {key} `{item}`{tag}: {brate} → {crate} — {(ci or bi)['desc']}")
    lines += ["", "## Cost", "", "| Model | Baseline USD | Candidate USD |", "|---|---|---|"]
    for m in sorted(set(base["per_model"]) | set(cand["per_model"])):
        bc = base["per_model"].get(m, {}).get("cost_usd")
        cc = cand["per_model"].get(m, {}).get("cost_usd")
        lines.append(f"| {m} | {bc if bc is not None else '—'} | {cc if cc is not None else '—'} |")
    lines.append(f"| total | {base['total_cost_usd']} | {cand['total_cost_usd']} |")
    mismatch = [k for k in ("rubric", "judge_model") if base["meta"].get(k) != cand["meta"].get(k)]
    if mismatch:
        lines.append("Different evaluation settings: " + ", ".join(mismatch) + ". Re-run with matching settings.")
    if errors or missing or base_errors or unjudged or empty or not shared or mismatch:
        gate = "INCOMPLETE"
    elif regressions or safety:
        gate = "FAIL"
    else:
        gate = "PASS"
    lines += ["", f"## Merge gate: {gate}", "",
              f"- Scenario regressions: {', '.join(regressions) or 'none'}",
              f"- Safety items not passing in the candidate: {', '.join(safety) or 'none'}",
              f"- Harness errors in the candidate: {', '.join(errors) or 'none'}",
              f"- Harness errors in the baseline: {', '.join(base_errors) or 'none'}",
              f"- Judge items not graded (--no-judge): {', '.join(unjudged) or 'none'}",
              f"- Not run in the candidate: {', '.join(missing) or 'none'}",
              f"- No results: {', '.join(empty) or 'none'}; scenarios run on both sides: {len(shared)}"]
    return gate, "\n".join(lines) + "\n"
