"""The Wrist Bridge contract limits shipped with this release (bridge/contracts/limits.json).

Every card, check-in, wake and pairing limit the assistant enforces comes from that file, and only
this module reads it. Face-line limits for Chinese text (9 and 12 characters) and the one-page
reader limits are assistant rules; they live in coach.py.
"""
from __future__ import annotations

import json
import pathlib

import errors

PATH = pathlib.Path(__file__).resolve().parent.parent / "bridge" / "contracts" / "limits.json"


def load(path=None):
    try:
        data = json.loads(pathlib.Path(path or PATH).read_text(encoding="utf-8"))
    except (OSError, ValueError) as err:
        raise errors.BriefError(errors.CONFIG, f"cannot read bridge/contracts/limits.json ({err}); "
                                "reinstall the release") from None
    if not isinstance(data, dict):
        raise errors.BriefError(errors.CONFIG, "bridge/contracts/limits.json must hold a JSON object")
    return data


def get(*keys, data=None):
    """A positive integer limit, e.g. get("max_lengths", "headline")."""
    value = load() if data is None else data
    try:
        for key in keys:
            value = value[key]
    except (KeyError, TypeError):
        value = None
    if type(value) is not int or value <= 0:
        raise errors.BriefError(errors.CONFIG, f"bridge/contracts/limits.json lacks {'.'.join(keys)}; "
                                "reinstall the release")
    return value


def recovery_ranges():
    ranges = load().get("recovery_data")
    if not isinstance(ranges, dict) or not all(
            isinstance(v, list) and len(v) == 2 and all(type(x) is int for x in v) for v in ranges.values()):
        raise errors.BriefError(errors.CONFIG, "bridge/contracts/limits.json lacks recovery_data ranges")
    return ranges


_DATA = load()
MAX_HEADLINE = get("max_lengths", "headline", data=_DATA)
MAX_SUB = get("max_lengths", "sub", data=_DATA)
MAX_DETAIL = get("max_lengths", "detail", data=_DATA)
MAX_PLAN = get("max_lengths", "plan", data=_DATA)
MAX_WEBHOOK_URL = get("max_lengths", "webhook_url", data=_DATA)
MAX_WEBHOOK_AUTH_HEADER = get("max_lengths", "webhook_auth_header", data=_DATA)
PAIRING_CODE_LENGTH = get("pairing", "code_length", data=_DATA)
PAIRING_CODE_ALPHABET = (_DATA.get("pairing") or {}).get("code_alphabet")
LEGACY_CODE_ALPHABET = _DATA["pairing"]["legacy_code_alphabet"]
LEGACY_CODE_LENGTH = get("pairing", "legacy_code_length", data=_DATA)
LEGACY_CODE_TTL = get("pairing", "legacy_code_ttl_seconds", data=_DATA)
if PAIRING_CODE_ALPHABET != "0123456789":
    raise errors.BriefError(errors.CONFIG, "bridge/contracts/limits.json lacks pairing.code_alphabet; "
                            "reinstall the release")
PAIRING_CODE_TTL_SECONDS = get("pairing", "code_ttl_seconds", data=_DATA)
MAX_CARD_TTL_SECONDS = get("max_card_ttl_seconds", data=_DATA)
CHECKIN_RESULTS = tuple(_DATA.get("checkin_results") or ())
CHECKIN_REASONS = tuple(_DATA.get("checkin_reasons") or ())
CONTRACT_VERSION = get("contract_version", data=_DATA)
WEBHOOK_REASONS = tuple(_DATA.get("webhook_reasons") or ())
