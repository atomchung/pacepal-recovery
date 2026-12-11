#!/usr/bin/env bash
# PacePal's Muse hook: ask Wrist Bridge for a new wake, and wake the assistant only when there is one.
#
# Muse runs this script every 5 minutes after sourcing its hook runtime from $HATCH_HOOK_RUNTIME:
# `silent <reason> <payload>` ends the run without waking anyone, `wake <reason> <payload>` starts
# the hook's prompt with the payload. That contract comes from third-party descriptions of Muse
# hooks, not from Meta's documentation: check it with `hooks.dry_run` before relying on it.
#
# The work is `brief.py wake poll`, which prints one line, `wake <event JSON>` or `silent <code>`,
# and reads only the Bridge token file and its own state. This script never reads the token.
set -u
# shellcheck source=/dev/null
. "${HATCH_HOOK_RUNTIME:?the Muse hook runtime is not set}"

checkout="${PACEPAL_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." 2>/dev/null && pwd)}"
line="$(cd "$checkout" 2>/dev/null && python3 scripts/brief.py wake poll 2>/dev/null | head -n 1)"
case "$line" in
  "wake {"*) wake bridge_wake "${line#wake }" ;;
  "silent "*) silent "${line#silent }" '{}' ;;
  *) silent poll_failed '{}' ;;
esac
