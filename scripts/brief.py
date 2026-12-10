#!/usr/bin/env python3
"""PacePal assistant: Garmin recovery readings, watch cards and the host jobs that send them.

Run `python3 scripts/brief.py --help`. Every command prints one JSON object; exit codes and the
error shape are documented in errors.py. The code lives in the modules next to this file.
"""
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

try:
    import cli
except Exception as exc:  # an incomplete install still answers in the documented shape
    kind, code = "internal", 1
    if type(exc).__name__ == "BriefError":
        kind, code = exc.kind, exc.code
    print(json.dumps({"status": "error", "error": {"kind": kind, "message": f"cannot load brief.py: {exc}",
                                                   "retryable": False}}))
    sys.exit(code)

main = cli.main

if __name__ == "__main__":
    sys.exit(main())
