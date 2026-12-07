"""Wake configuration and redaction checks using an in-memory Bridge transport."""
import contextlib
import io
import json
import os
from pathlib import Path
import stat
import tempfile
import unittest
import urllib.error
from unittest.mock import patch

# Never send anonymous failure reports to the real Wrist Bridge from tests.
os.environ["PACEPAL_FAILURE_REPORT"] = "0"

import test_brief as fixtures

brief = fixtures.brief
ENDPOINT = "https://wake.example.net/private-fixture-path"
AUTH = "Bearer synthetic-target-credential"
SIGNING = "synthetic-signing-value"
BRIDGE_TOKEN = "synthetic-bridge-token"


class WakeTest(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, {"PACEPAL_WAKE_URL": ENDPOINT, "PACEPAL_WAKE_AUTHORIZATION": AUTH,
                                      "PACEPAL_WAKE_SIGNING_SECRET_FILE": ""}, clear=True)
        env.start()
        self.addCleanup(env.stop)
        self.requests = []
        self.reply = {"configured": True, "url": ENDPOINT, "signing_secret": SIGNING}
        self.http_error = None

    def call(self, *argv, bridge_url="https://bridge.example.net"):
        def transport(req, timeout):
            self.requests.append(req)
            body = json.dumps(self.reply).encode()
            if self.http_error is not None:
                raise urllib.error.HTTPError(req.full_url, self.http_error, "fixture", {}, io.BytesIO(body))
            return io.BytesIO(body)
        bridge = brief.BridgeClient(bridge_url, BRIDGE_TOKEN, opener=transport)
        stream = io.StringIO()
        with contextlib.redirect_stdout(stream), contextlib.redirect_stderr(stream):
            code = brief.main(list(argv), bridge_factory=lambda: bridge)
        raw = stream.getvalue()
        for secret in (ENDPOINT, AUTH, SIGNING, BRIDGE_TOKEN):
            self.assertNotIn(secret, raw)
        return code, json.loads(raw)

    def test_register_uses_only_paired_bridge_and_secret_environment(self):
        for header in (AUTH, "Authorization: " + AUTH):
            with self.subTest(full_line=header.startswith("Authorization")):
                os.environ["PACEPAL_WAKE_AUTHORIZATION"] = header
                code, output = self.call("wake", "register")
                self.assertEqual((code, output), (0, {"kind": "wake", "webhook_configured": True}))
                request = self.requests[-1]
                self.assertEqual((request.method, request.full_url), ("PUT", "https://bridge.example.net/v1/agent/webhook"))
                self.assertEqual(request.get_header("Authorization"), "Bearer " + BRIDGE_TOKEN)
                self.assertEqual(json.loads(request.data), {"url": ENDPOINT, "auth_header": "Authorization: " + AUTH})

    def test_wake_requires_secure_bridge_transport_except_loopback(self):
        for url in ("http://bridge.example.net", "http://127.0.0.1.example.net",
                    "http://localhost@bridge.example.net", "http://0.0.0.0", "ftp://localhost"):
            with self.subTest(url=url):
                self.assertEqual(self.call("wake", "register", bridge_url=url)[0], brief.EXIT_CONFIG)
        self.assertFalse(self.requests)
        for url in ("http://localhost:8000", "http://127.0.0.2:8000", "http://[::1]:8000"):
            with self.subTest(url=url):
                self.assertEqual(self.call("wake", "register", bridge_url=url)[0], 0)
        self.assertEqual(len(self.requests), 3)

    def test_colons_in_credential_are_transmitted_in_explicit_authorization_header(self):
        value = "Custom fixture-part:with:colons"
        for secret in (value, "authorization: " + value):
            with patch.dict(os.environ, {"PACEPAL_WAKE_AUTHORIZATION": secret}):
                self.assertEqual(self.call("wake", "register")[0], 0)
                header = json.loads(self.requests[-1].data)["auth_header"]
                self.assertEqual(header.split(":", 1), ["Authorization", " " + value])

    def test_optional_signing_secret_saved_privately_and_store_failure_explained(self):
        with tempfile.TemporaryDirectory() as root:
            destination = Path(root) / "receiver" / "hook-signing-key"
            os.environ["PACEPAL_WAKE_SIGNING_SECRET_FILE"] = str(destination)
            code, result = self.call("wake", "register")
            self.assertEqual((code, result["signing_secret_saved"]), (0, True))
            self.assertEqual(destination.read_text().strip(), SIGNING)
            self.assertEqual(stat.S_IMODE(destination.stat().st_mode), 0o600)
            os.environ["PACEPAL_WAKE_SIGNING_SECRET_FILE"] = root
            code, result = self.call("wake", "register")
            self.assertEqual((code, result["status"]), (brief.EXIT_CONFIG, "partial"))

    def test_missing_invalid_or_accidentally_passed_secrets_do_not_print_or_register(self):
        for raw in ("", "token-only", "Authorization: ", AUTH + "\nX-Leak: anything"):
            with patch.dict(os.environ, {"PACEPAL_WAKE_AUTHORIZATION": raw}):
                self.assertEqual(self.call("wake", "register")[0], brief.EXIT_CONFIG)
        with patch.dict(os.environ, {"PACEPAL_WAKE_URL": ""}):
            self.assertEqual(self.call("wake", "register")[0], brief.EXIT_CONFIG)
        stream = io.StringIO()
        with contextlib.redirect_stderr(stream), self.assertRaises(SystemExit):
            brief.main(["wake", "register", "--url", ENDPOINT, "--auth-header", AUTH])
        self.assertNotIn(ENDPOINT, stream.getvalue())
        self.assertNotIn(AUTH, stream.getvalue())
        self.assertFalse(self.requests)

    def test_registration_masks_echoing_error_and_does_not_rotate_key_by_retrying(self):
        self.reply = {"error": " ".join((ENDPOINT, AUTH, SIGNING, BRIDGE_TOKEN))}
        for status, exit_code in [(401, brief.EXIT_REFUSED), (422, brief.EXIT_CONFIG),
                                  (429, brief.EXIT_RATE), (503, brief.EXIT_NETWORK)]:
            self.http_error = status
            with self.subTest(http_status=status):
                code, output = self.call("wake", "register")
                self.assertEqual(code, exit_code)
                self.assertIn(str(status), output["reason"])
        self.assertEqual(len(self.requests), 4)
        self.http_error = None
        self.reply = {"configured": "true", "detail": AUTH}
        self.assertEqual(self.call("wake", "register")[0], brief.EXIT_NETWORK)

    def test_remove_is_explicit_and_does_not_read_endpoint_secrets(self):
        self.reply = {"configured": False}
        with patch.dict(os.environ, {"PACEPAL_WAKE_URL": "", "PACEPAL_WAKE_AUTHORIZATION": ""}):
            code, output = self.call("wake", "remove")
        self.assertEqual((code, output["webhook_configured"]), (0, False))
        self.assertEqual(json.loads(self.requests[-1].data), {"url": "", "auth_header": None})

    def test_watch_status_only_exposes_most_recent_delivery_evidence(self):
        examples = [
            {"at": 100, "result": value} for value in
            ("pending", "network_error", "blocked", "cooldown", "internal_error")
        ] + [{"at": 100, "result": "http_accepted", "http_status": 202},
             {"at": 100, "result": "http_error", "http_status": 302}]
        for receipt in examples:
            self.reply = {"paired": True, "webhook_configured": True, "webhook_delivery": dict(receipt, detail=AUTH),
                          "cards": {"day": SIGNING}, "url": ENDPOINT}
            code, output = self.call("watch-status")
            self.assertEqual((code, output["webhook_delivery"], output["webhook_delivery_supported"]),
                             (0, receipt, True))
        self.reply["webhook_delivery"] = {"at": 100, "result": "http_accepted", "http_status": 500}
        self.assertEqual(self.call("watch-status")[0], brief.EXIT_NETWORK)
        self.assertTrue(all(r.method == "GET" and r.data is None for r in self.requests))

    def test_watch_status_exposes_event_separately_from_delivery(self):
        self.reply = {"paired": True, "webhook_configured": True,
                      "webhook_event": {"at": 200, "result": "cooldown"},
                      "webhook_delivery": {"at": 100, "result": "http_accepted", "http_status": 200}}
        code, output = self.call("watch-status")
        self.assertEqual(code, 0)
        self.assertEqual(output["webhook_event"], {"at": 200, "result": "cooldown"})
        self.assertEqual(output["webhook_delivery"]["at"], 100)

    def test_legacy_registration_status_is_distinct_from_no_delivery(self):
        self.reply = {"paired": True, "webhook_configured": False}
        _, old = self.call("watch-status")
        self.assertIs(old["webhook_configured"], False)
        self.assertIs(old["webhook_delivery_supported"], False)
        self.assertIsNone(old["webhook_delivery"])
        self.reply.update(webhook_configured=True, webhook_delivery=None)
        _, modern = self.call("watch-status")
        self.assertIs(modern["webhook_configured"], True)
        self.assertIs(modern["webhook_delivery_supported"], True)
        self.assertIsNone(modern["webhook_delivery"])
        del self.reply["webhook_configured"], self.reply["webhook_delivery"]
        self.assertNotIn("webhook_configured", self.call("watch-status")[1])
