"""Private local state: the state directory, private files and setup progress marks."""
from __future__ import annotations

import json
import os
import pathlib
import tempfile
import onboarding


DEFAULT_KEY_FILE = pathlib.Path.home() / ".config/garmin/connect-personal-api-key"

DEFAULT_BRIDGE_TOKEN_FILE = pathlib.Path.home() / ".config/garmin/wrist-bridge-token"

# Which assistant runs this copy. Sent to Wrist Bridge only as "(agent=<kind>)" so
# the maintainer can tell which hosts lose their token; Bridge keeps fixed kinds only.
DEFAULT_AGENT_HOST_FILE = pathlib.Path.home() / ".config/garmin/agent-host"

def state_dir():
    root = pathlib.Path(os.environ.get("GARMIN_BRIEF_STATE_DIR")
                        or pathlib.Path.home() / ".local/state/garmin-recovery-brief")
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    return root

def read_json(path):
    try:
        return json.loads(pathlib.Path(path).read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return None

def write_private(path, data):
    write_private_text(path, json.dumps(data))

def bridge_token_file(args):
    raw = (getattr(args, "token_file", None) or os.environ.get("WRIST_BRIDGE_TOKEN_FILE") or "").strip()
    return pathlib.Path(raw).expanduser() if raw else DEFAULT_BRIDGE_TOKEN_FILE

def write_private_text(path, text):
    p = pathlib.Path(path).expanduser()
    p.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, tmp_name = tempfile.mkstemp(dir=p.parent)
    tmp = pathlib.Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text.strip() + "\n")
        os.replace(tmp, p)
    finally:
        tmp.unlink(missing_ok=True)
    return p

def pending_token_file(args):
    """Token issued with a pairing code; it moves to the token file once a watch claims the code."""
    tf = bridge_token_file(args)
    return tf.with_name(tf.name + ".pending")

def setup_card_file(args):
    """Version of the SETUP OK card sent for the current pairing, to tell when the watch shows it."""
    tf = bridge_token_file(args)
    return tf.with_name(tf.name + ".setup-card")

def _read_private(path):
    try:
        return pathlib.Path(path).read_text(encoding="utf-8").strip()
    except OSError:
        return ""

def mark_onboarding(*, reset=(), **marks):
    """Record setup evidence for `onboarding`; a state directory that cannot be written is ignored."""
    try:
        directory = state_dir()
    except OSError:
        return None
    return onboarding.record(directory, write_private, reset=reset, **marks)
