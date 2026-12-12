"""A one-line chat reminder when the watch runs an older PacePal face than the latest store release.

Garmin installs a new face version only after a later watch sync, or when the user switches to another
face and back; the face cannot tell that a newer version exists. Each Wrist Bridge status read remembers
the version the watch reported, and the first chat message that goes out anyway ends with the reminder:
a host job's chat_mirror, the reply a conversation submit returns, or the `face_update` of a conversation
command, which the agent ends its reply with. Each release is mentioned once.
"""
from __future__ import annotations

import json
import re

import cards
import coach
import errors
import state

# The newest PacePal version in the Garmin store. The watch reports the same X.Y.Z for the store app and
# the Beta, so a Beta ahead of the store is never reminded. Raised when the store approves a new version
# (journey-watch-face AGENTS.md).
LATEST_FACE_VERSION = "1.1.13"
FILE = "face_version.json"
TEXT = {
    "en": "Your PacePal watch face is still {current}; the latest is {latest}. Switch the watch to another "
          "face, then back to PacePal, and it updates.",
    "zht": "你的 PacePal 錶面還是 {current}，最新是 {latest}。在手錶上換到別的錶面再換回 PacePal，就會更新。",
    "zhs": "你的 PacePal 表盘还是 {current}，最新是 {latest}。在手表上换到别的表盘再换回 PacePal，就会更新。",
}
# Commands only a conversation runs (host jobs use `run`): their result carries the reminder for the reply.
CONVERSATION_COMMANDS = ("morning", "bedtime", "activity", "watch-status")


def _version(text):
    match = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)", text.strip()) if isinstance(text, str) else None
    return tuple(int(part) for part in match.groups()) if match else None


def _load():
    try:
        data = json.loads(state.read_private_text(state.state_dir() / FILE) or "{}")
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _save(data):
    try:
        state.write_private_json(state.state_dir() / FILE, data)
    except OSError:
        pass  # a reminder never fails the command it rides on


def remember(status):
    """Keep the face version and language from a Wrist Bridge status; a status without them changes nothing."""
    version = (status or {}).get("app_version")
    if _version(version) is None:
        return
    data = _load()
    if data.get("app_version") != version or data.get("watch_lang") != status.get("watch_lang"):
        _save(dict(data, app_version=version, watch_lang=status.get("watch_lang")))


def notice():
    """The reminder in the card language, once per release; None when the watch is current or unknown.

    Calling it counts as telling the user: put its sentence in a message that goes out."""
    latest = LATEST_FACE_VERSION
    data = _load()
    current = data.get("app_version")
    if _version(current) is None or _version(current) >= _version(latest) or data.get("reminded") == latest:
        return None
    try:
        lang = cards.card_lang(None, {"watch_lang": data.get("watch_lang")})
    except errors.BriefError:  # an unsupported saved language: the watch's
        lang = coach.normalize_lang(data.get("watch_lang"))
    _save(dict(data, reminded=latest))
    return TEXT[lang].format(current=current, latest=latest)


def attach(command, result):
    """Add the reminder to the first chat message this result sends, when one is due.

    A host job's chat_mirror and a conversation's reply end with it; a conversation command's result
    carries it as face_update for the agent's reply. Anything else waits for a later message."""
    if not isinstance(result, dict):
        return result
    if command in ("run", "submit") and result.get("chat_mirror"):
        key = "chat_mirror"
    elif command == "submit" and result.get("reply"):
        key = "reply"
    elif command in CONVERSATION_COMMANDS:
        key = "face_update"
    else:
        return result
    sentence = notice()
    if sentence is None:
        return result
    result[key] = f"{result[key]}\n\n{sentence}" if key != "face_update" else sentence
    return result
