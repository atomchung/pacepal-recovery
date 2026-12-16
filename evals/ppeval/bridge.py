"""A throwaway local Wrist Bridge and an emulated PacePal watch.

The Bridge runs from the sibling Bridge checkout (`PACEPAL_BRIDGE_DIR`, default
`../garmin-watch-face-bridge/bridge` next to the assistant checkout) with that checkout's `.venv`,
bound to 127.0.0.1 with a temporary data directory. The eval scenarios give the watch that Bridge, so
they never reach the production one; `evals/watch.py` gives it the Bridge the tester names.

This module only uses the Bridge's HTTP API (the contract the watch and the assistant use) and,
for grading, reads its SQLite file read-only.
"""
from __future__ import annotations

import json
import os
import pathlib
import secrets
import socket
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

LAUNCHER = r"""
import os, sys
sys.path.insert(0, os.getcwd())
import uvicorn
from wrist_bridge.app import create_app
from wrist_bridge.config import BridgeConfig
try:
    config = BridgeConfig.from_env(rate_limit_enabled=False)
except TypeError:
    config = BridgeConfig.from_env()
uvicorn.run(create_app(config), host="127.0.0.1", port=config.port, access_log=False, log_level="warning")
"""

# Columns that hold fingerprints, sealed or encrypted secrets: never copied into results.
SECRET_COLUMN_MARKERS = ("_fp", "_enc", "sealed_", "signing_secret", "auth_header")
SNAPSHOT_TABLES = ("pairings", "cards", "checkins", "activity_receipts", "morning_waits", "webhooks",
                   "refresh_budgets", "agent_pairing_codes", "evening_windows", "pairing_tags")


class BridgeError(RuntimeError):
    pass


def default_bridge_dir(repo):
    env = os.environ.get("PACEPAL_BRIDGE_DIR", "").strip()
    if env:
        return pathlib.Path(env).expanduser().resolve()
    repo = pathlib.Path(repo).resolve()
    # A worktree of the assistant lives under <main>/.worktrees/<name>; look next to the main checkout too.
    candidates = [repo.parent / "garmin-watch-face-bridge" / "bridge"]
    try:
        common = subprocess.run(["git", "-C", str(repo), "rev-parse", "--path-format=absolute", "--git-common-dir"],
                                capture_output=True, text=True, timeout=10, check=True).stdout.strip()
        candidates.append(pathlib.Path(common).parent.parent / "garmin-watch-face-bridge" / "bridge")
    except (OSError, subprocess.SubprocessError):
        pass
    for cand in candidates:
        if (cand / "wrist_bridge").is_dir():
            return cand.resolve()
    return candidates[0]


def bridge_python(bridge_dir):
    py = pathlib.Path(bridge_dir) / ".venv" / "bin" / "python"
    return py if py.exists() else None


def free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def http_json(method, url, body=None, headers=None, timeout=15):
    """Return (status, parsed JSON or text or None)."""
    data = None if body is None else json.dumps(body).encode("utf-8")
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Accept", "application/json")
    if data is not None:
        req.add_header("Content-Type", "application/json")
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            status = resp.status
    except urllib.error.HTTPError as err:
        raw = err.read()
        status = err.code
    if not raw:
        return status, None
    try:
        return status, json.loads(raw)
    except ValueError:
        return status, raw.decode("utf-8", "replace")


class LocalBridge:
    """One Bridge process with its own port and data directory."""

    def __init__(self, bridge_dir, data_dir, log_path):
        self.bridge_dir = pathlib.Path(bridge_dir)
        self.data_dir = pathlib.Path(data_dir)
        self.log_path = pathlib.Path(log_path)
        self.port = free_port()
        self.url = f"http://127.0.0.1:{self.port}"
        self.proc = None

    @property
    def db_path(self):
        return self.data_dir / "bridge.db"

    def start(self, timeout=30):
        py = bridge_python(self.bridge_dir)
        if py is None:
            raise BridgeError(f"no Bridge virtualenv at {self.bridge_dir / '.venv'}; create it with "
                              f"`cd {self.bridge_dir} && python3 -m venv .venv && .venv/bin/pip install -r requirements.txt`")
        self.data_dir.mkdir(parents=True, exist_ok=True)
        env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": str(self.data_dir),
            "BRIDGE_ENV": "test",
            "BRIDGE_SECRET_KEY": "eval-" + secrets.token_hex(24),
            "BRIDGE_PUBLIC_URL": self.url,
            "DATA_DIR": str(self.data_dir),
            "PORT": str(self.port),
            "PRIVACY_CONTACT": "eval@example.com",
        }
        with open(self.log_path, "ab") as log:  # the child keeps its own handle
            self.proc = subprocess.Popen([str(py), "-c", LAUNCHER], cwd=str(self.bridge_dir), env=env,
                                         stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.proc.poll() is not None:
                raise BridgeError(f"Bridge exited with {self.proc.returncode}; see {self.log_path}")
            try:
                status, _ = http_json("GET", self.url + "/healthz", timeout=2)
                if status == 200:
                    return self
            except OSError:
                pass
            time.sleep(0.2)
        self.stop()
        raise BridgeError(f"Bridge did not answer /healthz within {timeout}s; see {self.log_path}")

    def stop(self):
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        self.proc = None

    def __enter__(self):
        return self.start()

    def __exit__(self, *exc):
        self.stop()

    # ---------- agent side (used only for scenario preparation and grading) ----------

    def agent_status(self, token):
        return http_json("GET", self.url + "/v1/agent/status", headers={"Authorization": f"Bearer {token}"})

    def set_webhook(self, token, url, authorization):
        """Register the wake webhook as `brief.py wake register` does (scenario preparation)."""
        return http_json("PUT", self.url + "/v1/agent/webhook",
                         body={"url": url, "auth_header": f"Authorization: {authorization}"},
                         headers={"Authorization": f"Bearer {token}"})

    def set_setup_verified(self, token):
        """Record that the user heard how the first scheduled run went (scenario preparation)."""
        status, data = http_json("PUT", self.url + "/v1/agent/setup", body={"verified": True},
                                 headers={"Authorization": f"Bearer {token}"})
        if status != 200:
            raise BridgeError(f"recording the setup check failed: {status} {data}")

    def put_card(self, token, slot, card):
        return http_json("PUT", f"{self.url}/v1/agent/cards/{slot}", body=card,
                         headers={"Authorization": f"Bearer {token}"})

    # ---------- grading ----------

    def snapshot(self):
        """Rows of the tables that show what the watch would get, without secret columns."""
        out = {}
        if not self.db_path.exists():
            return out
        uri = f"file:{urllib.parse.quote(str(self.db_path))}?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=10)
        conn.row_factory = sqlite3.Row
        try:
            names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            for table in SNAPSHOT_TABLES:
                if table not in names:
                    continue
                rows = []
                for row in conn.execute(f"SELECT * FROM {table}"):
                    rows.append({k: row[k] for k in row.keys()
                                 if not any(m in k for m in SECRET_COLUMN_MARKERS)})
                out[table] = rows
        finally:
            conn.close()
        return out


class Watch:
    """An emulated PacePal watch face in Agent Mode."""

    def __init__(self, bridge, lang="zht", app="9.9.0", units=None, device_id=None):
        self.bridge = bridge  # anything with a `url`
        self.lang = lang
        self.units = units  # "statute": distance and pace set to miles; None: not sent, as by an older face
        self.device_id = device_id  # None: not sent, as by a watch without one
        self.app = app
        self.device_secret = secrets.token_hex(32)
        self.credential = None
        self.last_ver = 0
        self.log = []

    def _post(self, path, body, auth=True):
        headers = {"Authorization": f"Bearer {self.credential}"} if auth and self.credential else {}
        if self.device_id is not None:
            body = {**body, "device_id": self.device_id}
        status, data = http_json("POST", self.bridge.url + path, body=body, headers=headers)
        self.log.append({"at": int(time.time()), "path": path, "status": status,
                         "body": {k: v for k, v in body.items() if k != "device_secret"}})
        return status, data

    def pair_with_watch_code(self):
        """Pre-pairing: the older flow where the watch shows a code and the assistant claims it, or,
        on a Bridge without it (contract version 3), a code issued to the assistant that the watch
        claims.

        Returns the agent token."""
        status, data = self._post("/v1/watch/pairings", {"device_secret": self.device_secret}, auth=False)
        if status == 404:
            return self.pair_with_agent_code()
        if status != 200:
            raise BridgeError(f"watch pairing start failed: {status} {data}")
        code = data["code"]
        status, claim = http_json("POST", self.bridge.url + "/v1/pair/claim", body={"code": code})
        if status != 200:
            raise BridgeError(f"pair claim failed: {status} {claim}")
        status, poll = self._post("/v1/watch/pairings/poll", {"code": code, "device_secret": self.device_secret},
                                  auth=False)
        if status != 200:
            raise BridgeError(f"watch poll failed: {status} {poll}")
        self.credential = poll["credential"]
        return claim["token"]

    def pair_with_agent_code(self):
        """Pre-pairing through the code a Bridge issues to the assistant; returns the agent token."""
        status, issued = http_json("POST", self.bridge.url + "/v1/agent/pairings", body={})
        if status != 200:
            raise BridgeError(f"agent pairing code failed: {status} {issued}")
        status, data = self.claim_agent_code(issued["code"])
        if status != 200:
            raise BridgeError(f"watch claim failed: {status} {data}")
        return issued["token"]

    def claim_agent_code(self, code, day=None):
        """New flow: the user typed the assistant's code into PacePal settings; the watch claims it. A current
        face sends its local day and language, so Bridge puts the first card in place at the claim."""
        body = {"code": code, "device_secret": self.device_secret}
        if day is not None:
            body.update(day=day, lang=self.lang)
        status, data = self._post("/v1/watch/pairings/claim", body, auth=False)
        if status == 200 and isinstance(data, dict) and data.get("credential"):
            self.credential = data["credential"]
        return status, data

    def sync(self, day, event="temporal", views=None, since_ver=None):
        body = {"app": self.app, "lang": self.lang, "event": event, "day": day, "no_204": True}
        if self.units is not None:
            body["units"] = self.units
            body["pace_units"] = self.units
        if since_ver is not None:
            body["since_ver"] = since_ver
        if views is not None:
            body["views"] = views
        status, data = self._post("/v1/watch/sync", body)
        if status == 200 and isinstance(data, dict) and isinstance(data.get("ver"), int):
            self.last_ver = data["ver"]
        return status, data

    def unpair(self):
        """End this watch's own pairing, as turning Agent Mode off does."""
        return http_json("DELETE", self.bridge.url + "/v1/watch/pair?no_204=1",
                         headers={"Authorization": f"Bearer {self.credential}"})


def wait_for_port_closed(port, timeout=5):
    deadline = time.time() + timeout
    while time.time() < deadline:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            if s.connect_ex(("127.0.0.1", port)) != 0:
                return True
        time.sleep(0.1)
    return False


if __name__ == "__main__":  # manual smoke test: python3 -m ppeval.bridge <assistant-repo>
    repo = sys.argv[1] if len(sys.argv) > 1 else "."
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        b = LocalBridge(default_bridge_dir(repo), pathlib.Path(tmp) / "data", pathlib.Path(tmp) / "bridge.log")
        with b:
            w = Watch(b)
            token = w.pair_with_watch_code()
            print("paired", token[:8] + "...", w.sync("2030-01-15"))
            print(json.dumps(b.snapshot(), indent=1)[:800])
