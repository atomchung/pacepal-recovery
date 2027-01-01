"""A one-line chat reminder when the watch runs an older PacePal face than the latest store release.

Garmin installs a new face version only after a later watch sync, or when the user switches to another
face and back; the face cannot tell that a newer version exists. Each Wrist Bridge status read carries
the watch's ``app_version`` and Bridge's cached ``latest_face_version`` from the public Connect IQ
store API. We remember both, and the first chat message that goes out anyway ends with the reminder:
a host job's chat_mirror as it is, or the `face_update` of a conversation's result, which the agent ends
its reply with. Each release is mentioned once, so the reminder needs this machine's saved watch setup:
a run on a fresh machine, or a user who left the watch path, is not reminded.
"""
from __future__ import annotations

import json
import re
import time

import cards
import coach
import distance_units
import errors
import services
import state

FILE = "face_version.json"
# A version older than this is not trusted: the watch may have updated since.
FRESH_SECONDS = 36 * 3600
TEXT = {
    "en": "Your PacePal watch face is still {current}; the latest is {latest}. Switch the watch to another "
          "face, then back to PacePal, and it updates.",
    "ja": "PacePal は現在 {current} です。別の文字盤に切り替えてから PacePal に戻すと、{latest} に更新できます。",
    "fr": "PacePal est en version {current}. Pour installer la version {latest}, changez de cadran puis revenez à PacePal.",
    "zht": "你的 PacePal 錶面還是 {current}，最新是 {latest}。在手錶上換到別的錶面再換回 PacePal，就會更新。",
    "zhs": "你的 PacePal 表盘还是 {current}，最新是 {latest}。在手表上换到别的表盘再换回 PacePal，就会更新。",
}
# Commands only a conversation runs (host jobs use `run`): their result carries the reminder for the reply.
# A conversation's `submit` returns a `reply`; a job's returns its `chat_mirror`.
CONVERSATION_COMMANDS = ("morning", "bedtime", "activity", "watch-status")


MAX_VERSION_LENGTH = 32


def _version(text):
    if not isinstance(text, str):
        return None
    trimmed = text.strip()
    if len(trimmed) > MAX_VERSION_LENGTH:
        return None
    match = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)", trimmed)
    return tuple(int(part) for part in match.groups()) if match else None


def _load():
    try:
        data = json.loads(state.read_private_text(state.state_dir() / FILE) or "{}")
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _save(data):
    """Whether the file was written: a reminder never fails the command it rides on."""
    try:
        state.write_private_json(state.state_dir() / FILE, data)
    except OSError:
        return False
    return True


def remember(status):
    """Keep the face version, latest store version, language, units and when they were seen."""
    if not isinstance(status, dict):
        return
    version = status.get("app_version")
    latest = status.get("latest_face_version")
    valid_version = version.strip() if _version(version) is not None else None
    valid_latest = latest.strip() if _version(latest) is not None else None
    if valid_version is None and valid_latest is None:
        return
    data = _load()
    now = int(time.time())
    next_version = valid_version if valid_version is not None else data.get("app_version")
    next_latest = valid_latest if valid_latest is not None else data.get("latest_face_version")
    next_lang = status.get("watch_lang") if valid_version is not None else data.get("watch_lang")
    next_units = status.get("watch_units") if valid_version is not None else data.get("watch_units")
    next_pace = status.get("watch_pace_units") if valid_version is not None else data.get("watch_pace_units")
    next_seen = now if valid_version is not None else data.get("seen_at")
    if (data.get("app_version") != next_version
            or data.get("latest_face_version") != next_latest
            or data.get("watch_lang") != next_lang
            or data.get("watch_units") != next_units
            or data.get("watch_pace_units") != next_pace
            or (valid_version is not None
                and (not isinstance(data.get("seen_at"), int) or now - data["seen_at"] > 3600))):
        _save(dict(data, app_version=next_version, latest_face_version=next_latest,
                   watch_lang=next_lang, watch_units=next_units, watch_pace_units=next_pace, seen_at=next_seen))


def watch_units():
    """The units the watch last reported; metric when it never did."""
    data = _load()
    return distance_units.from_watch(data.get("watch_units"), data.get("watch_pace_units"))


def notice(lang=None):
    """The reminder in the card language, once per release; None when the watch is current or unknown.

    Calling it counts as telling the user: put its sentence in a message that goes out."""
    data = _load()
    current, latest, seen_at = data.get("app_version"), data.get("latest_face_version"), data.get("seen_at")
    if (_version(current) is None or _version(latest) is None
            or _version(current) >= _version(latest) or data.get("reminded") == latest
            or not isinstance(seen_at, int) or time.time() - seen_at > FRESH_SECONDS
            or (services.saved_setup() or {}).get("channel") != "watch"):
        return None
    try:
        lang = cards.card_lang(lang, {"watch_lang": data.get("watch_lang")})
    except errors.BriefError:  # an unsupported language: the watch's
        lang = coach.normalize_lang(data.get("watch_lang"))
    if not _save(dict(data, reminded=latest)):
        return None  # it could not be marked as told, so it would come back on every run
    return TEXT[lang].format(current=current, latest=latest)


MORNING_WAKES = ("morning_awaiting_sleep",)


def _morning_chat(command, result):
    """Whether a job's result is the morning chat: the morning job or its sleep wake at run time, the
    submitted morning card afterwards. A step-goal or workout wake never carries the reminder."""
    if command == "run":
        return result.get("command") == "run morning" or result.get("reason") in MORNING_WAKES
    return any(a.get("step") == "morning" for a in result.get("actions_taken") or [])


def attach(command, result, lang=None):
    """Add the reminder to the first morning chat message this result sends, when one is due.

    A host job's chat_mirror ends with it, but only the morning one; a conversation's result carries it
    as face_update for the agent's reply. Anything else waits for a later message."""
    if not isinstance(result, dict):
        return result
    if command in ("run", "submit") and result.get("chat_mirror"):
        if not _morning_chat(command, result):
            return result
        key = "chat_mirror"
    elif command in CONVERSATION_COMMANDS or (command == "submit" and result.get("reply")):
        key = "face_update"
    else:
        return result
    sentence = notice(lang)
    if sentence is None:
        return result
    result[key] = f"{result[key]}\n\n{sentence}" if key == "chat_mirror" else sentence
    return result
