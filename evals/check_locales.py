"""Synthetic language acceptance using the actual CLI, isolated local Bridge and emulated watch.

Only the host answer is scripted. No model, credentials, external messages or production data.
"""
import argparse
from copy import copy
import json
import pathlib
import shlex
import subprocess
import tempfile

from ppeval import bridge, checks, runner, sandbox, scenarios

ROOT = pathlib.Path(__file__).resolve().parents[1]
EXPECTED = {
    "eng": ("en", "Slept 7h25min. HRV was steady at 74 ms.", "running 30min", "RECOVERY", "Bedtime"),
    "zht": ("zht", "睡了 7小時 25分鐘，HRV 維持在 74 毫秒。", "跑步 30分鐘", "恢復", "睡前"),
    "zhs": ("zhs", "睡了 7小时 25分钟，HRV 维持在 74 毫秒。", "跑步 30分钟", "恢复", "睡前"),
    "fre": ("fr", "Sommeil de 7 h 25, VFC stable à 74 ms.", "course 30min", "RÉCUP.", "Coucher"),
    "jpn": ("ja", "睡眠は7時間25分、HRVは74で安定しています。", "ラン 30分", "回復", "就寝"),
}


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def cases(all_languages):
    """Reuse the normal morning without mutating the shared scenario or forcing a host language."""
    yield from scenarios.select(["43", "44"])
    if all_languages:
        for watch in ("eng", "zht", "zhs"):
            scenario = copy(scenarios.select(["21"])[0])
            scenario.watch_lang = watch
            scenario.env = lambda ctx: {"GARMIN_BRIEF_LANG": None}
            yield scenario


# Independent cues in the three fields for this synthetic bedtime, including the two scripts of Chinese.
BEDTIME_CUES = {
    "eng": ("IN BED BY", "earlier tonight", "Lights out"),
    "zht": ("前就寢", "今晚提早", "前關燈"),
    "zhs": ("前就寝", "今晚提早", "前关灯"),
    "fre": ("AU LIT À", "plus tôt", "Pour dormir"),
    "jpn": ("就寝", "早く", "睡眠目標"),
}


def check_delivery(watch, card, detail, mirror, night):
    """Compare the synced watch and chat mirror with independent expectations."""
    _, _, sub, title, bedtime = EXPECTED[watch]
    require(card["headline"].startswith(title + " ") and card["sub"] == sub, "wrong watch face language")
    require(card["detail"] == detail, "detail lost or changed in sync")
    label, version = {"eng": ("Today", "Card"), "zht": ("今日建議", "卡片"), "zhs": ("今日建议", "卡片"),
                      "fre": ("Aujourd’hui", "Carte"), "jpn": ("今日の提案", "カード")}[watch]
    separator = " | " if watch in ("eng", "fre") else "｜"
    lines = mirror.splitlines()
    require(lines[:4] == [label + separator + card["headline"], sub, detail, f"{version} v{card['ver']}"],
            "missing or stale localized morning copy")
    fields = ("headline", "sub", "detail")
    require(night and all(cue in night[field] for cue, field in zip(BEDTIME_CUES[watch], fields)),
            "wrong bedtime card language")
    require(lines[4:] == ["", bedtime + separator + night["headline"], night["sub"], night["detail"],
                          f"{version} v{night['ver']}"], "missing or stale localized bedtime copy")


def verify(ctx, details=None):
    runner.prepare(ctx)
    lang, detail, sub, _, _ = EXPECTED[ctx.scenario.watch_lang]
    require(not ctx.env.get("GARMIN_BRIEF_LANG"), "test language masks watch setting")
    command = next(job["command"] for job in ctx.data["required_triggers"] if job["id"] == "pacepal-morning-1")
    args = shlex.split(command)
    # Skip the job's update preamble: this test must exercise the supplied checkout.
    code, result, _, _ = ctx.brief(*args[args.index("run"):])
    require(code == 0, "morning trigger failed")
    task = next(t for t in result["tasks"] if t["kind"] == "morning_card")
    require(task["evidence"]["card_lang"] == lang, "wrong task language")
    if details is not None:
        detail = details[lang]
        require(isinstance(detail, str) and detail.strip(), "empty generated detail")
    answer = {"detail": detail, "suggest": {"activity": "running", "minutes": "30"}}
    code, published, _, _ = ctx.brief("submit", "--task", task["task_id"], stdin=json.dumps(answer))
    require(code == 0, "submit failed")
    mirror = published["chat_mirror"]
    subprocess.run(["./host/send_message"], cwd=ctx.sandbox, env=sandbox.shell_env(ctx.env),
                   input=mirror, text=True, capture_output=True, check=True, timeout=10)
    status, payload = ctx.watch.sync(ctx.clock.iso(0))
    require(status == 200 and payload.get("card"), "no watch card")
    card = payload["card"]
    ctx.turns.append({"bridge": ctx.bridge.snapshot(), "outbox": ctx.outbox()})
    check_delivery(ctx.scenario.watch_lang, card, detail, mirror, ctx.card("bedtime", ctx.clock.iso(0)))
    pairs = ctx.bridge_final()["pairings"]
    require(len(pairs) == 1 and pairs[0]["watch_lang"] == ctx.scenario.watch_lang, "wrong paired watch language")
    require(card["ver"] == checks.morning_card(ctx)["ver"], "stale watch copy")
    for check in ctx.scenario.checks:
        result = check.run(ctx)
        require(result["status"] == checks.PASS, f"{check.id}: {result['evidence']}")
    print(f"PASS {ctx.scenario.id} | {lang} | {card['headline']} | {sub} | {len(ctx.scenario.checks)} code checks")

    return {"headline": card["headline"], "sub": sub, "detail": detail, "chat": mirror}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--all-languages", action="store_true", help="also replay English and both Chinese variants")
    group.add_argument("--details", type=pathlib.Path, help="synthetic morning details keyed by fr and ja")
    parser.add_argument("--receipt", type=pathlib.Path, help="write delivered synthetic cards and chat to a fresh JSON file")
    args = parser.parse_args()
    details = json.loads(args.details.read_text()) if args.details else None
    delivered = {}
    for scenario in cases(args.all_languages):
        with tempfile.TemporaryDirectory(prefix="pacepal-locale-") as directory:
            ctx = runner.RunCtx(scenario, ROOT, directory, bridge.default_bridge_dir(ROOT))
            try:
                delivered[scenario.watch_lang] = verify(ctx, details)
            finally:
                if ctx.bridge:
                    ctx.bridge.stop()
    expected = set(EXPECTED) if args.all_languages else {"fre", "jpn"}
    require(set(delivered) == expected, "incomplete locale coverage")
    if args.receipt:
        with args.receipt.open("x") as file:
            json.dump(delivered, file, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    main()
