#!/usr/bin/env python3
"""PacePal assistant entry point: Garmin recovery readings, watch cards and scheduled runs.

The code lives in the modules next to this file; see cli.py for the commands.
"""
import pathlib
import sys

_SCRIPT_DIR = str(pathlib.Path(__file__).resolve().parent)
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

import cli  # noqa: E402

# Phase 1 of the module split: the names tests used on this module stay reachable here.
for _module in ("errors", "state", "garmin_client", "evidence", "cards", "bridge_client", "pairing",
                "orchestrator", "commands", "cli"):
    _mod = sys.modules[_module]
    globals().update({k: v for k, v in vars(_mod).items() if not k.startswith("__")})
main = cli.main

if __name__ == "__main__":
    sys.exit(main())
