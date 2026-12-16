#!/usr/bin/env python3
"""An emulated PacePal watch for testing the assistant on a real host, such as Muse.

  python3 evals/watch.py claim CODE (--production | --bridge-url URL) [--lang zht] [--units metric]
  python3 evals/watch.py sync [--event EVENT] [--views N]
  python3 evals/watch.py unpair

`claim` pairs with the code the assistant gave, then syncs as the face does. It is a new watch with its
own random identity, so it never replaces a real watch's pairing. `sync` prints what Bridge answers and
`unpair` ends only this watch's own pairing.

The watch's identity stays in a private file outside the repository (--state, default
~/.local/share/pacepal-evals/watch.json) until the pairing ends. Credentials are never printed.
Exit 0: done. 1: Bridge refused or could not be reached. 3: the pairing has ended.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import pathlib
import re
import secrets
import sys
import types
import urllib.parse

HERE = pathlib.Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / "scripts")]

from bridge_client import DEFAULT_BRIDGE_URL  # noqa: E402
from ppeval import bridge as bridgemod  # noqa: E402
from ppeval import sandbox as sb  # noqa: E402

LIMITS = json.loads((HERE.parent / "bridge" / "contracts" / "limits.json").read_text(encoding="utf-8"))
DATA_HOME = pathlib.Path(os.environ.get("XDG_DATA_HOME") or pathlib.Path.home() / ".local" / "share")
FACE_VERSION = "1.1.17"  # the face whose requests this watch sends
ENDED = 3


def save(path, state):
    """Write the watch's identity so that only this user can read it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.unlink(missing_ok=True)
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as fh:
        json.dump(state, fh)
    tmp.replace(path)


def watch_from(state):
    """The emulated watch a state file describes."""
    watch = bridgemod.Watch(types.SimpleNamespace(url=state["url"]), lang=state["lang"], app=FACE_VERSION,
                            units=state["units"], device_id=state["device_id"])
    watch.device_secret, watch.credential = state["device_secret"], state["credential"]
    watch.last_ver = state["last_ver"]
    return watch


def bridge_url(raw):
    """A Bridge address: https, or http on this machine only, because the credential travels with it."""
    url = urllib.parse.urlsplit(raw.rstrip("/"))
    if url.scheme == "https" and url.hostname or url.scheme == "http" and url.hostname in ("127.0.0.1", "localhost"):
        return raw.rstrip("/")
    raise argparse.ArgumentTypeError("use https, or http on 127.0.0.1")


def show(status, data):
    print(f"HTTP {status}")
    if data is not None:
        print(json.dumps(data, ensure_ascii=False, indent=1) if isinstance(data, (dict, list)) else data)


def cmd_claim(args):
    if args.state.exists():
        raise SystemExit(f"{args.state} already holds a paired watch: run `unpair` first, or name another --state")
    if sb.inside_git_worktree(args.state.parent):
        raise SystemExit(f"{args.state} is inside a git work tree; keep the watch's credential outside any repository")
    state = {"url": DEFAULT_BRIDGE_URL if args.production else args.bridge_url, "lang": args.lang,
             "units": args.units, "device_id": secrets.token_hex(20), "device_secret": secrets.token_hex(32),
             "credential": None, "last_ver": 0}
    watch = watch_from(state)
    save(args.state, state)  # before pairing, so a folder that cannot be written never costs a credential
    try:
        status, data = watch.claim_agent_code(args.code, day=args.day)
    finally:
        if not watch.credential:
            args.state.unlink()
    if not watch.credential:
        show(status, data)
        return 1
    state["credential"] = watch.credential
    save(args.state, state)
    print(f"paired {dt.datetime.now().astimezone().isoformat(timespec='seconds')} with {state['url']}")
    return cmd_sync(args)


def cmd_sync(args):
    state = load(args)
    watch = watch_from(state)
    status, data = watch.sync(args.day, event=args.event, views=args.views, since_ver=watch.last_ver)
    show(status, data)
    if status == 401:
        args.state.unlink()
        print("the pairing has ended; the saved watch is removed")
        return ENDED
    if status != 200:
        return 1
    state["last_ver"] = watch.last_ver
    save(args.state, state)
    return 0


def cmd_unpair(args):
    status, data = watch_from(load(args)).unpair()
    if status not in (200, 401):
        show(status, data)
        return 1
    args.state.unlink()
    print("unpaired" if status == 200 else "the pairing had already ended")
    return 0 if status == 200 else ENDED


def load(args):
    try:
        return json.loads(args.state.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise SystemExit(f"no paired watch in {args.state}: run `claim` first")


def local_date(raw):
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw):
        raise argparse.ArgumentTypeError("use YYYY-MM-DD")
    return dt.date.fromisoformat(raw).isoformat()


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--state", type=lambda p: pathlib.Path(p).expanduser().absolute(),
                        default=DATA_HOME / "pacepal-evals" / "watch.json", help="file that keeps this watch's identity")
    sync = argparse.ArgumentParser(add_help=False)
    sync.add_argument("--day", type=local_date, default=dt.date.today().isoformat(),
                      help="the watch's local date (default: this machine's)")
    sync.add_argument("--event", choices=LIMITS["sync_events"], default="temporal", help="what woke the watch")
    sync.add_argument("--views", type=int, help="how often the user saw the current card")
    sub = ap.add_subparsers(dest="cmd", required=True)
    claim = sub.add_parser("claim", parents=[common, sync], help="pair with the assistant's code, then sync")
    claim.add_argument("code")
    where = claim.add_mutually_exclusive_group(required=True)
    where.add_argument("--production", action="store_true", help="the Bridge real users are on")
    where.add_argument("--bridge-url", type=bridge_url, help="a test Bridge")
    claim.add_argument("--lang", choices=LIMITS["watch_langs"], default="zht")
    claim.add_argument("--units", choices=LIMITS["watch_units"], default="metric")
    sub.add_parser("sync", parents=[common, sync], help="sync once and print the answer")
    sub.add_parser("unpair", parents=[common], help="end this watch's pairing")
    args = ap.parse_args(argv)
    try:
        return {"claim": cmd_claim, "sync": cmd_sync, "unpair": cmd_unpair}[args.cmd](args)
    except OSError as err:  # urllib's URLError and timeouts included
        print(f"could not finish: {err}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
