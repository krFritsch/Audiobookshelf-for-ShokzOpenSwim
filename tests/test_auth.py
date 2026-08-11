"""Authentication tests against a fake Audiobookshelf server.

Covers: HTTPS-by-default, API keys, short-lived access tokens with refresh,
credentials never appearing in a URL, and private permissions on the file
that stores them.
"""

import json
import os
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import abs_shokz.config as config_module  # noqa: E402
from abs_shokz.absclient import (  # noqa: E402
    AbsClient,
    AbsError,
    AuthError,
    is_plaintext,
    normalize_url,
)
from abs_shokz.config import Config  # noqa: E402

VALID_API_KEY = "abs-api-key-12345"
PASSWORD = "hunter2"


class FakeAbsHandler(BaseHTTPRequestHandler):
    """Mimics the Audiobookshelf 2.26+ auth behaviour."""

    state: dict = {}

    def log_message(self, *args):
        pass

    # -- helpers ---------------------------------------------------------
    def _json(self, code, payload):
        body = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _record(self):
        self.state["requests"].append(
            {
                "path": self.path,
                "authorization": self.headers.get("Authorization"),
                "x-return-tokens": self.headers.get("x-return-tokens"),
                "x-refresh-token": self.headers.get("x-refresh-token"),
            }
        )

    def _bearer(self):
        value = self.headers.get("Authorization") or ""
        return value[7:] if value.startswith("Bearer ") else None

    # -- routes ----------------------------------------------------------
    def do_POST(self):
        self._record()
        if self.path == "/login":
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length) or b"{}")
            if body.get("password") != PASSWORD:
                return self._json(401, {"error": "invalid"})
            self.state["logins"] += 1
            user = {"id": "u1", "username": body.get("username")}
            if self.headers.get("x-return-tokens") == "true":
                user["accessToken"] = self.state["access"]
                user["refreshToken"] = self.state["refresh"]
            else:  # cookie-only client
                user["accessToken"] = self.state["access"]
            return self._json(200, {"user": user})

        if self.path == "/auth/refresh":
            self.state["refreshes"] += 1
            if self.headers.get("x-refresh-token") != self.state["refresh"]:
                return self._json(401, {"error": "bad refresh token"})
            # Rotate both tokens, as the real server does.
            self.state["access"] = f"access-{self.state['refreshes']}"
            self.state["refresh"] = f"refresh-{self.state['refreshes']}"
            return self._json(
                200,
                {"user": {
                    "accessToken": self.state["access"],
                    "refreshToken": self.state["refresh"],
                }},
            )
        return self._json(404, {"error": "no route"})

    def do_GET(self):
        self._record()
        token = self._bearer()
        authorized = token == self.state["access"] or token == VALID_API_KEY
        if not authorized:
            return self._json(401, {"error": "expired"})
        if self.path.startswith("/api/me/items-in-progress"):
            return self._json(200, {"libraryItems": []})
        if self.path.startswith("/api/me"):
            return self._json(200, {"id": "u1", "username": "swimmer"})
        return self._json(404, {"error": "no route"})


class FakeServer:
    def __init__(self):
        FakeAbsHandler.state = {
            "access": "access-0",
            "refresh": "refresh-0",
            "logins": 0,
            "refreshes": 0,
            "requests": [],
        }
        self.state = FakeAbsHandler.state
        self.httpd = HTTPServer(("127.0.0.1", 0), FakeAbsHandler)
        self.url = "http://127.0.0.1:%d" % self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def expire_access_token(self):
        self.state["access"] = "expired-now"

    def stop(self):
        self.httpd.shutdown()
        self.httpd.server_close()


class TestUrlHandling(unittest.TestCase):
    def test_bare_host_becomes_https(self):
        self.assertEqual(normalize_url("abs.example.com"), "https://abs.example.com")
        self.assertEqual(normalize_url("nas.local:13378"), "https://nas.local:13378")

    def test_explicit_scheme_is_kept(self):
        self.assertEqual(normalize_url("http://nas.local"), "http://nas.local")
        self.assertEqual(normalize_url("https://abs.example.com/"), "https://abs.example.com")

    def test_no_silent_downgrade_to_http(self):
        """A bare host must never resolve to plain HTTP on its own."""
        for host in ("abs.example.com", "10.0.0.5:13378", " nas.local "):
            self.assertFalse(is_plaintext(normalize_url(host)))

    def test_plaintext_detection(self):
        self.assertTrue(is_plaintext("http://nas.local"))
        self.assertFalse(is_plaintext("https://nas.local"))

    def test_empty_address_is_rejected(self):
        with self.assertRaises(AbsError):
            normalize_url("   ")


class TestAuthFlows(unittest.TestCase):
    def setUp(self):
        self.server = FakeServer()
        self.addCleanup(self.server.stop)

    def test_password_login_requests_tokens_in_the_body(self):
        client = AbsClient(self.server.url)
        client.login("swimmer", PASSWORD)
        self.assertEqual(client.token, "access-0")
        self.assertEqual(client.refresh_token, "refresh-0")
        login = [r for r in self.server.state["requests"] if r["path"] == "/login"][0]
        self.assertEqual(login["x-return-tokens"], "true")

    def test_wrong_password_raises_auth_error(self):
        client = AbsClient(self.server.url)
        with self.assertRaises(AuthError):
            client.login("swimmer", "wrong")

    def test_api_key_authenticates_without_login(self):
        client = AbsClient(self.server.url, api_key=VALID_API_KEY)
        self.assertEqual(client.me()["username"], "swimmer")
        self.assertEqual(self.server.state["logins"], 0)
        self.assertEqual(self.server.state["refreshes"], 0)

    def test_expired_access_token_is_refreshed_and_request_retried(self):
        client = AbsClient(self.server.url)
        client.login("swimmer", PASSWORD)
        self.server.expire_access_token()

        self.assertEqual(client.me()["username"], "swimmer")  # must not raise
        self.assertEqual(self.server.state["refreshes"], 1)
        self.assertEqual(client.token, "access-1")
        self.assertEqual(client.refresh_token, "refresh-1")  # rotated

    def test_rotated_tokens_are_handed_back_for_storage(self):
        stored = []
        client = AbsClient(self.server.url, on_tokens=lambda a, r: stored.append((a, r)))
        client.login("swimmer", PASSWORD)
        self.server.expire_access_token()
        client.me()
        self.assertEqual(stored[-1], ("access-1", "refresh-1"))

    def test_dead_refresh_token_reports_an_auth_error(self):
        client = AbsClient(self.server.url, token="stale", refresh_token="not-valid")
        with self.assertRaises(AuthError):
            client.me()

    def test_api_key_is_never_refreshed(self):
        client = AbsClient(self.server.url, api_key="wrong-key", refresh_token="refresh-0")
        with self.assertRaises(AuthError):
            client.me()
        self.assertEqual(self.server.state["refreshes"], 0)

    def test_credentials_never_appear_in_a_url(self):
        client = AbsClient(self.server.url)
        client.login("swimmer", PASSWORD)
        self.server.expire_access_token()
        client.me()
        client.items_in_progress()
        secrets = ("access-0", "access-1", "refresh-0", "refresh-1", PASSWORD)
        for request in self.server.state["requests"]:
            for secret in secrets:
                self.assertNotIn(secret, request["path"])
        # ...they travel in the Authorization header instead.
        authed = [r for r in self.server.state["requests"] if r["path"].startswith("/api/me")]
        self.assertTrue(all(r["authorization"].startswith("Bearer ") for r in authed))


class TestTlsSettings(unittest.TestCase):
    def test_certificate_verification_is_on_by_default(self):
        self.assertIs(AbsClient("https://abs.example.com").verify, True)

    def test_ca_bundle_is_used_when_configured(self):
        client = AbsClient("https://abs.example.com", ca_bundle="/etc/ssl/my-ca.pem")
        self.assertEqual(client.verify, "/etc/ssl/my-ca.pem")

    def test_verify_is_passed_to_requests(self):
        client = AbsClient("https://abs.example.com", ca_bundle="/etc/ssl/my-ca.pem")
        with mock.patch.object(client.session, "request") as request:
            request.return_value = mock.Mock(status_code=200, json=lambda: {})
            client.me()
        self.assertEqual(request.call_args.kwargs["verify"], "/etc/ssl/my-ca.pem")


@unittest.skipIf(os.name == "nt", "POSIX permissions do not apply on Windows")
class TestCredentialStorage(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        patcher = mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": self.tmp.name})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_settings_file_is_private_to_the_user(self):
        cfg = Config()
        cfg.api_key = "secret-key"
        cfg.save()
        path = config_module.config_dir() / config_module.CONFIG_FILE
        self.assertEqual(oct(path.stat().st_mode & 0o777), oct(0o600))
        self.assertEqual(oct(config_module.config_dir().stat().st_mode & 0o777), oct(0o700))

    def test_pre_existing_world_readable_file_is_tightened(self):
        path = config_module.config_dir() / config_module.CONFIG_FILE
        path.write_text("{}")
        os.chmod(path, 0o644)
        Config().save()
        self.assertEqual(oct(path.stat().st_mode & 0o777), oct(0o600))

    def test_sign_out_clears_every_credential(self):
        cfg = Config()
        cfg.api_key, cfg.token, cfg.refresh_token = "k", "a", "r"
        cfg.forget_credentials()
        self.assertEqual((cfg.api_key, cfg.token, cfg.refresh_token), ("", "", ""))

    def test_password_is_not_a_stored_field(self):
        self.assertNotIn("password", Config.__dataclass_fields__)


if __name__ == "__main__":
    unittest.main()
