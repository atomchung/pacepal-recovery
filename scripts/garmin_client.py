"""Garmin Personal API client: the user's key, the bearer token and the read-only endpoints."""
from __future__ import annotations

import state

import base64
import hashlib
import json
import os
import pathlib
import time
import urllib.error
import urllib.parse
import urllib.request
from errors import EXIT_CONFIG, EXIT_NETWORK, EXIT_RATE, EXIT_REFUSED, Outcome
from state import read_json, state_dir, write_private


ORIGIN = "https://personal.connectapi.garmin.com"

TOKEN_PATH = "/personalapitoken-service/personal-api/personal-api-key/token"

CLIENT_VERSION = "0.3"

USER_AGENT = f"garmin-recovery-brief/{CLIENT_VERSION}"

ACTIVITY_PAGE_LIMIT = 20

def api_key(key_file=None):
    value = os.environ.get("GARMIN_PERSONAL_API_KEY", "").strip()
    if value:
        return value
    path = pathlib.Path(key_file).expanduser() if key_file else state.DEFAULT_KEY_FILE
    try:
        value = path.read_text(encoding="utf-8").strip()
    except (FileNotFoundError, PermissionError):
        value = ""
    if not value:
        raise Outcome(EXIT_CONFIG, "error",
                      f"no Personal API key: set GARMIN_PERSONAL_API_KEY or put the key in {path}. "
                      "If this host does not keep files between runs, restore the key from where you "
                      "saved it before running, or ask the user for it again",
                      report="garmin_key_missing")
    return value

def http(method, path, *, authorization, params=None, opener=urllib.request.urlopen, accept="application/json", data=None):
    url = ORIGIN + path + ("?" + urllib.parse.urlencode(params) if params else "")
    request = urllib.request.Request(url, data=data, method=method, headers={
        "Authorization": authorization, "Accept": accept, "User-Agent": USER_AGENT})
    try:
        with opener(request, timeout=30) as response:
            return response.read()
    except urllib.error.HTTPError as err:
        if err.fp is not None:
            err.close()
        if err.code in (401, 403):
            raise Outcome(EXIT_REFUSED, "error", f"Garmin refused the request (HTTP {err.code}); check or recreate the Personal API key",
                          report="garmin_key_rejected") from None
        if err.code == 429:
            raise Outcome(EXIT_RATE, "error", "Garmin rate limit (HTTP 429); stop until tomorrow") from None
        raise Outcome(EXIT_NETWORK, "error", f"Garmin returned HTTP {err.code} for {path}") from None
    except (urllib.error.URLError, TimeoutError, OSError):
        raise Outcome(EXIT_NETWORK, "error", "network error reaching Garmin") from None

def jwt_expiry(token):
    try:
        payload = token.split(".")[1]
        return float(json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))["exp"])
    except (IndexError, ValueError, KeyError, TypeError):
        raise Outcome(EXIT_NETWORK, "error", "Garmin returned a token this script cannot read") from None

def bearer_token(key, opener=urllib.request.urlopen, force=False):
    """Reuse this key's cached token while it has over an hour left; otherwise (or with force) get a new one."""
    fingerprint = hashlib.sha256(key.encode("utf-8")).hexdigest()
    cache = None
    cached = {}
    try:
        cache = state_dir() / "token.json"
        cached = read_json(cache) or {}
    except OSError:
        cache = None
        cached = {}
    if not force and cached.get("key_fingerprint") == fingerprint and cached.get("expires_at", 0) - time.time() > 3600:
        return cached["access_token"]
    body = (http("POST", TOKEN_PATH, authorization="ApiKey " + key, opener=opener, accept="*/*", data=b"") or b"").decode("utf-8").strip()
    if body.startswith("{"):
        body = (json.loads(body).get("access_token") or "").strip()
    expires_at = jwt_expiry(body)
    if cache is not None:
        try:
            write_private(cache, {"key_fingerprint": fingerprint, "access_token": body, "expires_at": expires_at})
        except OSError:
            pass
    return body

class Garmin:
    """The six read-only Personal API endpoints this skill uses."""

    def __init__(self, token, opener=urllib.request.urlopen):
        self.token, self.opener, self.requests = token, opener, 0

    def get(self, path, params=None):
        self.requests += 1
        body = http("GET", path, authorization="Bearer " + self.token, params=params, opener=self.opener)
        if not body:
            return None
        try:
            return json.loads(body)
        except ValueError:
            raise Outcome(EXIT_NETWORK, "error", f"Garmin returned non-JSON for {path}") from None

    def hrv(self, day):
        return self.get(f"/hrv-service/hrv/{day}")

    def sleep_nights(self, start, end):
        return self.get("/sleep-service/sleep/dailySleepSummariesByDate", {"startDate": start, "endDate": end})

    def heart_rate(self, day):
        return self.get("/wellness-service/wellness/dailyHeartRate", {"date": day})

    def spo2(self, day):
        return self.get(f"/wellness-service/wellness/daily/spo2acclimation/{day}")

    def summary(self, day):
        return self.get("/usersummary-service/v2/dailysummaries", {"startDate": day, "endDate": day})

    def activities(self, start_date, end_date, start=0, limit=ACTIVITY_PAGE_LIMIT):
        return self.get(
            "/activitylist-service/activities/search/activities",
            {"startDate": start_date, "endDate": end_date, "start": start, "limit": limit},
        )

class FixtureGarmin:
    """Offline synthetic Garmin reader loaded from GARMIN_BRIEF_FIXTURE JSON."""

    def __init__(self, data):
        if not isinstance(data, dict):
            raise Outcome(EXIT_CONFIG, "error", "GARMIN_BRIEF_FIXTURE must contain a JSON object")
        self._data = data
        self.requests = 0

    @classmethod
    def from_path(cls, path):
        try:
            raw = pathlib.Path(path).read_text(encoding="utf-8")
            data = json.loads(raw)
        except (OSError, ValueError) as err:
            raise Outcome(EXIT_CONFIG, "error", f"cannot read GARMIN_BRIEF_FIXTURE {path!r}: {err}") from None
        return cls(data)

    def _count(self, value):
        self.requests += 1
        return value

    def _by_day(self, key, day, direct_marker=None):
        val = self._data.get(key)
        if isinstance(val, dict) and day in val and (direct_marker is None or direct_marker not in val):
            return val[day]
        return val

    def hrv(self, day):
        return self._count(self._by_day("hrv", day, direct_marker="hrvSummary"))

    def sleep_nights(self, start, end):
        raw = self._data.get("sleep_nights")
        if raw is None:
            raw = self._data.get("nights")
        nights = nights_list(raw)
        return self._count([n for n in nights if start <= n["calendarDate"] <= end])

    def heart_rate(self, day):
        return self._count(self._by_day("heart_rate", day, direct_marker="restingHeartRate"))

    def spo2(self, day):
        return self._count(self._by_day("spo2", day, direct_marker="avgSleepSpO2"))

    def summary(self, day):
        return self._count(self._by_day("summary", day, direct_marker="data"))

    def activities(self, start_date, end_date, start=0, limit=ACTIVITY_PAGE_LIMIT):
        items = activity_rows(self._data.get("activities")) or []
        matched = []
        for item in items:
            local_day = activity_local_date(item)
            if local_day is None or (start_date <= local_day <= end_date):
                matched.append(item)
        return self._count(matched[start:start + limit])

def nights_list(payload):
    items = payload if isinstance(payload, list) else (payload or {}).get("data") or []
    return [n for n in items if isinstance(n, dict) and n.get("calendarDate")]

def activity_rows(payload):
    if isinstance(payload, dict):
        payload = payload.get("data", payload.get("activityList"))
    if isinstance(payload, list) and all(isinstance(row, dict) for row in payload):
        return payload
    return None

def activity_local_date(item):
    raw = item.get("startTimeLocal")
    if not raw:
        return None
    text = str(raw).strip()
    if len(text) >= 10 and text[4:5] == "-" and text[7:8] == "-":
        return text[:10]
    return None

def activity_type_key(item):
    raw = item.get("activityType")
    if isinstance(raw, dict):
        return raw.get("typeKey") or "other"
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    return "other"

def normalize_activity(item, include_meta=False):
    dur = item.get("duration")
    minutes = round(float(dur) / 60) if dur is not None else None
    entry = {
        "type": activity_type_key(item),
        "minutes": minutes,
        "avg_hr": item.get("averageHR"),
        "training_load": item.get("activityTrainingLoad"),
    }
    if include_meta:
        return {
            "id": item.get("activityId"),
            "name": item.get("activityName"),
            "start_local": item.get("startTimeLocal"),
            **entry,
        }
    return entry

def fetch_activities_range(garmin, start_date, end_date, max_pages=10):
    """Paginate Garmin Personal API activities over [start_date, end_date]."""
    fn = getattr(garmin, "activities", None)
    if not callable(fn):
        return [], False
    collected = []
    seen_ids = set()
    complete = True
    for page in range(max_pages):
        offset = page * ACTIVITY_PAGE_LIMIT
        raw_items = activity_rows(fn(start_date, end_date, start=offset, limit=ACTIVITY_PAGE_LIMIT))
        if raw_items is None:
            return collected, False
        for item in raw_items:
            local_day = activity_local_date(item)
            if local_day is not None and not (start_date <= local_day <= end_date):
                continue
            aid = item.get("activityId")
            if aid is not None:
                if aid in seen_ids:
                    continue
                seen_ids.add(aid)
            collected.append(item)
        if len(raw_items) < ACTIVITY_PAGE_LIMIT:
            break
    else:
        complete = False
    return collected, complete

def make_garmin(args, garmin_factory=None):
    if garmin_factory is not None:
        return garmin_factory()
    fixture = os.environ.get("GARMIN_BRIEF_FIXTURE", "").strip()
    if fixture:
        return FixtureGarmin.from_path(fixture)
    return Garmin(bearer_token(api_key(args.key_file)))
