"""Wake configuration and redaction checks using an in-memory Bridge transport."""
import io
import json
import os
from pathlib import Path
import re
import shlex
import stat
import subprocess
import sys
import tempfile
import unittest
import urllib.error
from unittest.mock import patch

import support
import errors
from bridge_client import BridgeClient

ENDPOINT = "https://wake.example.net/private-fixture-path"
AUTH = "Bearer synthetic-target-credential"
SIGNING = "synthetic-signing-value"
BRIDGE_TOKEN = "synthetic-bridge-token"
SECRETS = (ENDPOINT, AUTH, SIGNING, BRIDGE_TOKEN)


def watch_status_reply(**fields):
    """A paired Bridge status as /v1/agent/status returns it."""
    return {"paired": True, "contract_version": 3, "cards": {"day": None}, "checkins": {},
            "slot_revisions": {"morning": 0, "day": 0, "bedtime": 0}, "activity_receipts": [], **fields}


class WakeTest(support.CliCase):
    def setUp(self):
        super().setUp()
        env = patch.dict(os.environ, {"PACEPAL_WAKE_URL": ENDPOINT, "PACEPAL_WAKE_AUTHORIZATION": AUTH,
                                      "PACEPAL_WAKE_SIGNING_SECRET_FILE": ""})
        env.start()
        self.addCleanup(env.stop)
        self.requests = []
        self.reply = {"configured": True, "delivery": "push", "url": ENDPOINT, "signing_secret": SIGNING,
                      "test": {"result": "http_accepted", "http_status": 204}}
        self.http_error = None

    def wake(self, *argv, bridge_url="https://bridge.example.net"):
        """Run a command against a BridgeClient whose transport records requests; no output may leak secrets."""
        def transport(req, timeout):
            self.requests.append(req)
            body = json.dumps(self.reply).encode()
            if self.http_error is not None:
                raise urllib.error.HTTPError(req.full_url, self.http_error, "fixture", {}, io.BytesIO(body))
            return io.BytesIO(body)
        client = BridgeClient(bridge_url, BRIDGE_TOKEN, opener=transport, sleep=lambda seconds: None)
        code, out = self.call(*argv, bridge=lambda: client)
        raw = json.dumps(out)
        for secret in SECRETS:
            self.assertNotIn(secret, raw)
        return code, out

    def test_register_uses_only_paired_bridge_and_secret_environment(self):
        for header in (AUTH, "Authorization: " + AUTH):
            with self.subTest(full_line=header.startswith("Authorization")):
                os.environ["PACEPAL_WAKE_AUTHORIZATION"] = header
                code, output = self.wake("wake", "register")
                self.assertEqual((code, output), (0, {"kind": "wake", "webhook_configured": True, "delivery": "push",
                                                      "test": {"result": "http_accepted", "http_status": 204},
                                                      "webhook_working": True}))
                request = self.requests[-1]
                self.assertEqual((request.method, request.full_url), ("PUT", "https://bridge.example.net/v1/agent/webhook"))
                self.assertEqual(request.get_header("Authorization"), "Bearer " + BRIDGE_TOKEN)
                self.assertEqual(json.loads(request.data), {"url": ENDPOINT, "auth_header": "Authorization: " + AUTH})

    def test_wake_requires_secure_bridge_transport_except_loopback(self):
        for url in ("http://bridge.example.net", "http://127.0.0.1.example.net",
                    "http://localhost@bridge.example.net", "http://0.0.0.0", "ftp://localhost"):
            with self.subTest(url=url):
                self.assertEqual(self.wake("wake", "register", bridge_url=url)[0], errors.exit_code(errors.CONFIG))
        self.assertFalse(self.requests)
        for url in ("http://localhost:8000", "http://127.0.0.2:8000", "http://[::1]:8000"):
            with self.subTest(url=url):
                self.assertEqual(self.wake("wake", "register", bridge_url=url)[0], 0)
        self.assertEqual(len(self.requests), 3)

    def test_colons_in_credential_are_transmitted_in_explicit_authorization_header(self):
        value = "Custom fixture-part:with:colons"
        for secret in (value, "authorization: " + value):
            with patch.dict(os.environ, {"PACEPAL_WAKE_AUTHORIZATION": secret}):
                self.assertEqual(self.wake("wake", "register")[0], 0)
                header = json.loads(self.requests[-1].data)["auth_header"]
                self.assertEqual(header.split(":", 1), ["Authorization", " " + value])

    def test_optional_signing_secret_saved_privately_and_store_failure_explained(self):
        with tempfile.TemporaryDirectory() as root:
            destination = Path(root) / "receiver" / "hook-signing-key"
            os.environ["PACEPAL_WAKE_SIGNING_SECRET_FILE"] = str(destination)
            code, result = self.wake("wake", "register")
            self.assertEqual((code, result["signing_secret_saved"]), (0, True))
            self.assertEqual(destination.read_text().strip(), SIGNING)
            self.assertEqual(stat.S_IMODE(destination.stat().st_mode), 0o600)
            # The registration went through, the secret could not be kept: the error says both.
            os.environ["PACEPAL_WAKE_SIGNING_SECRET_FILE"] = root
            code, result = self.wake("wake", "register")
            self.assertEqual((code, result["status"], result["error"]["kind"], result["webhook_configured"]),
                             (errors.exit_code(errors.CONFIG), "error", errors.CONFIG, True))
            # Bridge registered the wake but sent no signing secret to keep.
            self.reply = {"configured": True, "delivery": "push", "test": {"result": "http_accepted",
                                                                           "http_status": 204}}
            os.environ["PACEPAL_WAKE_SIGNING_SECRET_FILE"] = str(destination)
            code, result = self.wake("wake", "register")
            self.assertEqual((code, result["webhook_configured"], result["error"]["retryable"]),
                             (errors.exit_code(errors.TRANSIENT), True, True))

    def test_missing_invalid_or_accidentally_passed_secrets_do_not_print_or_register(self):
        for raw in ("", "token-only", "Authorization: ", AUTH + "\nX-Leak: anything"):
            with patch.dict(os.environ, {"PACEPAL_WAKE_AUTHORIZATION": raw}):
                self.assertEqual(self.wake("wake", "register")[0], errors.exit_code(errors.CONFIG))
        with patch.dict(os.environ, {"PACEPAL_WAKE_URL": ""}):
            self.assertEqual(self.wake("wake", "register")[0], errors.exit_code(errors.CONFIG))
        # Secrets on the command line are refused without repeating them.
        for argv in (("wake", "register", "--url", ENDPOINT, "--auth-header", AUTH),
                     ("wake", f"--url={ENDPOINT}", "register"), ("wake", ENDPOINT)):
            with self.subTest(argv=argv[1]):
                code, out = self.wake(*argv)
                self.assertEqual((code, out["error"]["kind"]), (errors.exit_code(errors.CONFIG), errors.CONFIG))
        self.assertFalse(self.requests)

    def test_a_webhook_that_does_not_work_yet_is_retried_before_the_user_is_asked(self):
        def steps_in_order(text):
            retry, ask = text.find("register again, up to three times"), text.find("ask the user")
            self.assertTrue(0 <= retry < ask, text)
            self.assertIn("never in chat", text)
        for status in (401, 403, 404, 410):
            with self.subTest(http_status=status):
                self.reply["test"] = {"result": "http_error", "http_status": status}
                code, output = self.wake("wake", "register")
                self.assertEqual((code, output["webhook_working"]), (0, False))
                steps_in_order(json.dumps(output["next"]))
        # The URL and key are not the cause, so the user is asked for nothing.
        for test in ({"result": "network_error"}, {"result": "blocked"}, {"result": "internal_error"},
                     {"result": "http_error"}, *({"result": "http_error", "http_status": s} for s in (405, 408, 422, 429, 503))):
            with self.subTest(test=test):
                self.reply["test"] = test
                code, output = self.wake("wake", "register")
                self.assertEqual((code, output["webhook_working"]), (0, False))
                text = json.dumps(output["next"])
                self.assertIn("ask the user for nothing", text)
                self.assertNotIn("Secrets", text)
        # `Bearer $KEY` with a variable the host has not filled in yet.
        for raw in ("", "Bearer "):
            with self.subTest(raw=raw), patch.dict(os.environ, {"PACEPAL_WAKE_AUTHORIZATION": raw}):
                code, output = self.wake("wake", "register")
                self.assertEqual(code, errors.exit_code(errors.CONFIG))
                steps_in_order(output["error"]["message"])

    def test_the_documented_grok_command_passes_the_new_jobs_values_over_saved_ones(self):
        guide = (Path(__file__).resolve().parent.parent / "references" / "host-grok.md").read_text(encoding="utf-8")
        command = re.search(r"## Workout webhook.*?```sh\n(.*?)\n```", guide, re.S).group(1)
        self.assertTrue(command.endswith(" python3 scripts/brief.py wake register"))
        new_url, new_key = "https://wake.example.net/new-job", "synthetic-new-key"
        command = command.replace("'URL'", f"'{new_url}'").replace("$ROUTINE_WEBHOOK_SECRET_AB12CD34EF56", "$NEW_JOB_KEY")
        self.assertNotIn(new_key, command)
        read_env = "import json,os; print(json.dumps([os.environ['PACEPAL_WAKE_URL'], os.environ['PACEPAL_WAKE_AUTHORIZATION']]))"
        command = command.replace("python3 scripts/brief.py wake register",
                                  shlex.join([sys.executable, "-c", read_env]))
        for key in (new_key, None):
            # setUp leaves an older job's values in the environment, as saved Secrets would.
            env = {**os.environ, **({"NEW_JOB_KEY": key} if key else {})}
            out = subprocess.run(["sh", "-c", command], env=env, capture_output=True, text=True, timeout=30, check=True)
            url, auth = json.loads(out.stdout)
            self.assertEqual((url, auth), (new_url, f"Bearer {key or ''}"))
            with self.subTest(key=bool(key)), patch.dict(os.environ, {"PACEPAL_WAKE_URL": url,
                                                                      "PACEPAL_WAKE_AUTHORIZATION": auth}):
                before = len(self.requests)
                code, output = self.wake("wake", "register")
                self.assertNotIn(new_key, json.dumps(output))
                if key:
                    self.assertEqual(json.loads(self.requests[-1].data),
                                     {"url": new_url, "auth_header": f"Authorization: Bearer {new_key}"})
                else:
                    self.assertEqual((code, len(self.requests)), (errors.exit_code(errors.CONFIG), before))

    def test_wake_secrets_longer_than_the_contract_allows_are_refused_before_bridge(self):
        lengths = support.load_limits()["max_lengths"]
        prefix = len("Authorization: Bearer ")
        fits = {"PACEPAL_WAKE_URL": ENDPOINT + "x" * (lengths["webhook_url"] - len(ENDPOINT)),
                "PACEPAL_WAKE_AUTHORIZATION": "Bearer " + "x" * (lengths["webhook_auth_header"] - prefix)}
        for name, value in fits.items():
            with self.subTest(name=name), patch.dict(os.environ, {name: value + "x"}):
                self.assertEqual(self.wake("wake", "register")[0], errors.exit_code(errors.CONFIG))
        self.assertFalse(self.requests)
        with patch.dict(os.environ, fits):
            self.assertEqual(self.wake("wake", "register")[0], 0)

    def test_registration_masks_echoing_error_and_does_not_rotate_key_by_retrying(self):
        self.reply = {"error": " ".join(SECRETS)}
        for status, kind in [(401, errors.AUTH), (422, errors.CONFIG), (429, errors.RATE_LIMIT),
                             (503, errors.TRANSIENT)]:
            self.http_error = status
            with self.subTest(http_status=status):
                code, output = self.wake("wake", "register")
                self.assertEqual((code, output["error"]["kind"]), (errors.exit_code(kind), kind))
                self.assertIn(str(status), output["error"]["message"])
        # Each registration rotates the signing secret: never repeated, even when retryable.
        self.assertEqual(len(self.requests), 4)
        self.http_error = None
        self.reply = {"configured": "true", "detail": AUTH}
        self.assertEqual(self.wake("wake", "register")[0], errors.exit_code(errors.TRANSIENT))

    def test_remove_is_explicit_and_does_not_read_endpoint_secrets(self):
        self.reply = {"configured": False}
        with patch.dict(os.environ, {"PACEPAL_WAKE_URL": "", "PACEPAL_WAKE_AUTHORIZATION": ""}):
            code, output = self.wake("wake", "remove")
        self.assertEqual((code, output["webhook_configured"]), (0, False))
        self.assertEqual(json.loads(self.requests[-1].data), {"url": "", "auth_header": None})

    def test_watch_status_only_exposes_most_recent_delivery_evidence(self):
        examples = [
            {"at": 100, "result": value} for value in
            ("pending", "network_error", "blocked", "cooldown", "internal_error")
        ] + [{"at": 100, "result": "http_accepted", "http_status": 202},
             {"at": 100, "result": "http_error", "http_status": 302}]
        for receipt in examples:
            self.reply = watch_status_reply(webhook_configured=True, webhook_delivery=dict(receipt, detail=AUTH),
                                            cards={"day": {"ver": 2, "detail": SIGNING}}, url=ENDPOINT)
            code, output = self.wake("watch-status")
            self.assertEqual((code, output["webhook_delivery"], output["webhook_delivery_supported"]),
                             (0, receipt, True))
        self.reply["webhook_delivery"] = {"at": 100, "result": "http_accepted", "http_status": 500}
        self.assertEqual(self.wake("watch-status")[0], errors.exit_code(errors.TRANSIENT))
        self.assertTrue(all(r.method == "GET" and r.data is None for r in self.requests))

    def test_watch_status_exposes_event_separately_from_delivery(self):
        self.reply = watch_status_reply(webhook_configured=True, webhook_event={"at": 200, "result": "cooldown"},
                                        webhook_delivery={"at": 100, "result": "http_accepted", "http_status": 200})
        code, output = self.wake("watch-status")
        self.assertEqual(code, 0)
        self.assertEqual(output["webhook_event"], {"at": 200, "result": "cooldown"})
        self.assertEqual(output["webhook_delivery"]["at"], 100)

    def test_registration_without_delivery_evidence_is_distinct_from_no_delivery(self):
        self.reply = watch_status_reply(webhook_configured=False)
        _, without = self.wake("watch-status")
        self.assertIs(without["webhook_configured"], False)
        self.assertIs(without["webhook_delivery_supported"], False)
        self.assertIsNone(without["webhook_delivery"])
        self.reply.update(webhook_configured=True, webhook_delivery=None)
        _, none_yet = self.wake("watch-status")
        self.assertIs(none_yet["webhook_configured"], True)
        self.assertIs(none_yet["webhook_delivery_supported"], True)
        self.assertIsNone(none_yet["webhook_delivery"])

    def test_watch_status_refuses_an_unpaired_or_malformed_status(self):
        for reply in (dict(watch_status_reply(), paired=False), dict(watch_status_reply(), cards=[]),
                      dict(watch_status_reply(), activity_receipts=[{"for_date": 1}])):
            self.reply = reply
            with self.subTest(reply=sorted(reply)):
                self.assertEqual(self.wake("watch-status")[0], errors.exit_code(errors.TRANSIENT))


if __name__ == "__main__":
    unittest.main()
