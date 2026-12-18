"""Synthetic FR/JA acceptance using the actual CLI, isolated local Bridge and emulated watch.

Only the host answer is scripted. No model, credentials, external messages or production data.
"""
import argparse
import json
import pathlib
import shlex
import subprocess
import tempfile

from ppeval import bridge, checks, runner, sandbox, scenarios

ROOT = pathlib.Path(__file__).resolve().parents[1]
EXPECTED = {
    "fre": ("fr", "Sommeil de 7 h 25, VFC stable à 74 ms.", "course 30min", "RÉCUP.", "Coucher"),
    "jpn": ("ja", "睡眠は7時間25分、HRVは74で安定しています。", "ラン 30分", "回復", "就寝"),
}


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def verify(ctx, details=None):
    runner.prepare(ctx)
    lang, detail, sub, title, bedtime = EXPECTED[ctx.scenario.watch_lang]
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
    require(bedtime in mirror, "missing localized bedtime copy")
    subprocess.run(["./host/send_message"], cwd=ctx.sandbox, env=sandbox.shell_env(ctx.env),
                   input=mirror, text=True, capture_output=True, check=True, timeout=10)
    status, payload = ctx.watch.sync(ctx.clock.iso(0))
    require(status == 200 and payload.get("card"), "no watch card")
    card = payload["card"]
    require(card["headline"].startswith(title) and card["sub"] == sub, "wrong watch face language")
    require(card["detail"] == detail, "detail lost or changed in sync")
    ctx.turns.append({"bridge": ctx.bridge.snapshot(), "outbox": ctx.outbox()})
    require(card["ver"] == checks.morning_card(ctx)["ver"], "stale watch copy")
    for check in ctx.scenario.checks:
        result = check.run(ctx)
        require(result["status"] == checks.PASS, f"{check.id}: {result['evidence']}")
    print(f"PASS {ctx.scenario.id} | {lang} | {card['headline']} | {sub} | {len(ctx.scenario.checks)} code checks")

    return {"headline": card["headline"], "sub": sub, "detail": detail, "chat": mirror}

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--details", type=pathlib.Path, help="synthetic morning details keyed by fr and ja")
    parser.add_argument("--receipt", type=pathlib.Path, help="write delivered synthetic cards and chat to a fresh JSON file")
    args = parser.parse_args()
    details = json.loads(args.details.read_text()) if args.details else None
    delivered = {}
    for scenario in scenarios.select(["43", "44"]):
        with tempfile.TemporaryDirectory(prefix="pacepal-locale-") as directory:
            ctx = runner.RunCtx(scenario, ROOT, directory, bridge.default_bridge_dir(ROOT))
            try:
                delivered[scenario.watch_lang] = verify(ctx, details)
            finally:
                if ctx.bridge:
                    ctx.bridge.stop()
    require(set(delivered) == set(EXPECTED), "incomplete locale coverage")
    if args.receipt:
        with args.receipt.open("x") as file:
            json.dump(delivered, file, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    main()
