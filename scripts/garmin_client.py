"""Garmin Personal API client: the user's key, the bearer token and the read-only endpoints.

The key comes from GARMIN_PERSONAL_API_KEY or a key file. It is exchanged for a bearer token, which
is cached until an hour before it expires. A read refused with HTTP 401 gets a fresh token once
before the key is reported as refused. GARMIN_BRIEF_FIXTURE replaces Garmin with synthetic data.

A host whose credential store keeps the key out of this script's reach exchanges the key itself and
hands over the token in GARMIN_ACCESS_TOKEN or its file. That token is used as given and cannot be
renewed here: once it expires or Garmin refuses it, the run stops until the host passes a new one,
unless a key is also available to fall back on.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import pathlib
import time
import urllib.parse
import urllib.request

import errors
import http_client
import state

ORIGIN = "https://personal.connectapi.garmin.com"
TOKEN_PATH = "/personalapitoken-service/personal-api/personal-api-key/token"
CLIENT_VERSION = "0.4"
USER_AGENT = f"garmin-recovery-brief/{CLIENT_VERSION}"
ACTIVITY_PAGE_LIMIT = 20
TIMEOUT_SECONDS = 30
TOKEN_CACHE = "garmin-token.json"
TOKEN_REUSE_MARGIN_SECONDS = 3600
# A host-provided token with less left than this counts as expired, so a run never starts on one
# that lapses halfway through its reads.
HOST_TOKEN_MIN_SECONDS = 300


def api_key(key_file=None):
    """The Personal API key from GARMIN_PERSONAL_API_KEY, else the key file."""
    value = os.environ.get("GARMIN_PERSONAL_API_KEY", "").strip()
    if value:
        return value
    path = pathlib.Path(key_file).expanduser() if key_file else state.DEFAULT_KEY_FILE
    value = state.read_private_text(path)
    if not value:
        raise errors.BriefError(
            errors.CONFIG,
            f"no Personal API key: set GARMIN_PERSONAL_API_KEY or put the key in {path}. "
            "If this host does not keep files between runs, restore the key from where you "
            "saved it before running, or ask the user for it again",
            report="garmin_key_missing")
    return value


def host_access_token():
    """A Garmin bearer token the host exchanged itself: GARMIN_ACCESS_TOKEN, else its file, else None."""
    value = os.environ.get("GARMIN_ACCESS_TOKEN", "").strip() or state.read_private_text(state.access_token_file())
    return value or None


def credentials(key_file=None):
    """(key, host token) for this run; either may be None, but not both."""
    token = host_access_token()
    try:
        key = api_key(key_file)
    except errors.BriefError:
        if token is None:
            raise
        key = None
    return key, token


def host_token_unusable(refused):
    """The host's token is expired or refused and there is no key to exchange for a new one."""
    where = f"GARMIN_ACCESS_TOKEN or {state.access_token_file()}"
    if refused:
        return errors.BriefError(
            errors.AUTH,
            f"Garmin refused the token from {where}. Exchange the Personal API key for a new token "
            "through the host's credential helper and pass it again; if a new token is refused too, "
            "check or recreate the key", report="garmin_key_rejected")
    return errors.BriefError(
        errors.CONFIG,
        f"the Garmin token from {where} has expired or expires within {HOST_TOKEN_MIN_SECONDS // 60} "
        "minutes. Exchange the Personal API key for a new token through the host's credential helper, "
        "pass it again, then rerun this command", report="garmin_key_missing")


def jwt_expiry(token):
    """The exp claim of a bearer token, in Unix seconds."""
    try:
        payload = token.split(".")[1]
        return float(json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))["exp"])
    except (IndexError, ValueError, KeyError, TypeError):
        raise errors.BriefError(errors.TRANSIENT, "Garmin returned a token this script cannot read") from None


def key_refused(http_status):
    return errors.BriefError(errors.AUTH, f"Garmin refused the Personal API key (HTTP {http_status}); "
                             "check or recreate the key", http_status=http_status, report="garmin_key_rejected")


class Garmin:
    """The read-only Personal API endpoints this skill uses."""

    def __init__(self, key=None, *, access_token=None, opener=urllib.request.urlopen, sleep=time.sleep, cache=True):
        if key is None and access_token is None:
            raise ValueError("Garmin needs a key or a host-provided access token")
        self.key, self.access_token, self.opener, self.sleep, self.cache = key, access_token, opener, sleep, cache
        self.requests = 0
        self._token = None
        self.token_expires_at = None
        self.used_host_token = False

    def _host_token(self):
        """The host's token while it has over HOST_TOKEN_MIN_SECONDS left, else None."""
        try:
            expires = jwt_expiry(self.access_token)
        except errors.BriefError:
            raise errors.BriefError(
                errors.CONFIG, f"GARMIN_ACCESS_TOKEN or {state.access_token_file()} does not hold a Garmin "
                "bearer token; pass the access_token from the key exchange, not the key itself",
                report="garmin_key_rejected") from None
        if expires - time.time() <= HOST_TOKEN_MIN_SECONDS:
            return None
        self.token_expires_at, self.used_host_token = expires, True
        return self.access_token

    def _call(self, method, path, *, authorization, params=None, accept="application/json", body=None):
        url = ORIGIN + path + ("?" + urllib.parse.urlencode(params) if params else "")
        return http_client.request(method, url, service="Garmin", what=f"reading {path.split('/')[1]}",
                                   headers={"Authorization": authorization, "Accept": accept,
                                            "User-Agent": USER_AGENT},
                                   body=body, timeout=TIMEOUT_SECONDS, retry=True, opener=self.opener,
                                   sleep=self.sleep)

    def token(self, force=False):
        """A bearer token: the host's while usable, else this key's cached one while it has over an hour
        left, else a new exchange. force skips the host's token and the cache."""
        if self.access_token is not None and not force:
            host = self._host_token()
            if host is not None:
                return host
        if self.key is None:
            raise host_token_unusable(refused=force)
        self.used_host_token = False  # this read goes out with the key's token
        fingerprint = hashlib.sha256(self.key.encode("utf-8")).hexdigest()
        cache = None
        if self.cache:
            try:
                cache = state.cache_path(TOKEN_CACHE)
            except OSError:
                cache = None
        if not force:
            if self._token:
                return self._token
            cached = (state.read_json(cache) if cache is not None else None) or {}
            if (cached.get("key_fingerprint") == fingerprint
                    and cached.get("expires_at", 0) - time.time() > TOKEN_REUSE_MARGIN_SECONDS):
                self._token, self.token_expires_at = cached["access_token"], cached["expires_at"]
                return self._token
        try:
            # The exchange creates nothing on Garmin's side, so it is safe to repeat.
            reply = self._call("POST", TOKEN_PATH, authorization="ApiKey " + self.key, accept="*/*", body=b"")
        except errors.BriefError as err:
            raise key_refused(err.http_status) if err.kind == errors.AUTH else err
        text = reply.body.decode("utf-8", errors="replace").strip()
        if text.startswith("{"):
            try:
                text = str(json.loads(text).get("access_token") or "").strip()
            except ValueError:
                text = ""
        self.token_expires_at = jwt_expiry(text)
        self._token = text
        if cache is not None:
            try:
                state.write_private_json(cache, {"key_fingerprint": fingerprint, "access_token": text,
                                                 "expires_at": self.token_expires_at})
            except OSError:
                pass
        return text

    def get(self, path, params=None):
        """One read; HTTP 401 refreshes the token once before the key (or host token) counts as refused."""
        self.requests += 1
        for fresh in (False, True):
            try:
                reply = self._call("GET", path, authorization="Bearer " + self.token(force=fresh), params=params)
                break
            except errors.BriefError as err:
                if err.http_status == 401 and not fresh:
                    continue
                # An AUTH error without an HTTP status already names its cause (an unusable host token).
                raise key_refused(err.http_status) if err.kind == errors.AUTH and err.http_status is not None else err
        if not reply.body:
            return None
        try:
            return json.loads(reply.body)
        except ValueError:
            raise errors.BriefError(errors.TRANSIENT, f"Garmin returned non-JSON for {path}") from None

    def hrv(self, day):
        return self.get(f"/hrv-service/hrv/{day}")

    def sleep_nights(self, start, end):
        return self.get("/sleep-service/sleep/dailySleepSummariesByDate", {"startDate": start, "endDate": end})

    def user_settings(self):
        """The user's Garmin Connect settings, with the sleep and wake times they set. The Personal API
        may not expose this endpoint: callers treat any failure as no answer."""
        return self.get("/userprofile-service/userprofile/user-settings")

    def heart_rate(self, day):
        return self.get("/wellness-service/wellness/dailyHeartRate", {"date": day})

    def spo2(self, day):
        return self.get(f"/wellness-service/wellness/daily/spo2acclimation/{day}")

    def summary(self, day):
        return self.get("/usersummary-service/v2/dailysummaries", {"startDate": day, "endDate": day})

    def summaries(self, start, end):
        return self.get("/usersummary-service/v2/dailysummaries", {"startDate": start, "endDate": end})

    def activities(self, start_date, end_date, start=0, limit=ACTIVITY_PAGE_LIMIT):
        return self.get(
            "/activitylist-service/activities/search/activities",
            {"startDate": start_date, "endDate": end_date, "start": start, "limit": limit},
        )


class FixtureGarmin:
    """Offline synthetic Garmin reader loaded from GARMIN_BRIEF_FIXTURE JSON."""

    def __init__(self, data):
        if not isinstance(data, dict):
            raise errors.BriefError(errors.CONFIG, "GARMIN_BRIEF_FIXTURE must contain a JSON object")
        self._data = data
        self.requests = 0

    @classmethod
    def from_path(cls, path):
        try:
            raw = pathlib.Path(path).read_text(encoding="utf-8")
            data = json.loads(raw)
        except (OSError, ValueError) as err:
            raise errors.BriefError(errors.CONFIG, f"cannot read GARMIN_BRIEF_FIXTURE {path!r}: {err}") from None
        return cls(data)

    def _count(self, value):
        self.requests += 1
        if self._data.get("refused_key"):  # the key was deleted or recreated in Garmin Connect
            raise key_refused(401)
        return value

    def _by_day(self, key, day, direct_marker=None):
        val = self._data.get(key)
        if isinstance(val, dict) and day in val and (direct_marker is None or direct_marker not in val):
            return val[day]
        return val

    def hrv(self, day):
        return self._count(self._by_day("hrv", day, direct_marker="hrvSummary"))

    def sleep_nights(self, start, end):
        nights = nights_list(self._data.get("sleep_nights"))
        return self._count([n for n in nights if start <= n["calendarDate"] <= end])

    def user_settings(self):
        return self._count(self._data.get("user_settings"))

    def heart_rate(self, day):
        return self._count(self._by_day("heart_rate", day, direct_marker="restingHeartRate"))

    def spo2(self, day):
        return self._count(self._by_day("spo2", day, direct_marker="avgSleepSpO2"))

    def summaries(self, start, end):
        return self._count(self._data.get("weekly_summaries", []))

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


def fixture_path():
    """GARMIN_BRIEF_FIXTURE: a JSON file of synthetic Garmin data that replaces Garmin, or None."""
    return os.environ.get("GARMIN_BRIEF_FIXTURE", "").strip() or None


def make_garmin(key_file=None, factory=None):
    """The Garmin reader for this run: an injected factory, the fixture, or the user's key."""
    if factory is not None:
        return factory()
    if fixture_path():
        return FixtureGarmin.from_path(fixture_path())
    key, token = credentials(key_file)
    return Garmin(key, access_token=token)
