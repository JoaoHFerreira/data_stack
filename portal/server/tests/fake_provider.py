"""A sign-in provider of the test. It keeps to the standard, and can be told to lie."""

from __future__ import annotations

import base64
import hashlib
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from joserfc import jwt
from joserfc.jwk import OctKey, RSAKey

CLIENT, SECRET = "portal", "a-secret-word"
KEY = RSAKey.generate_key(2048, {"kid": "one", "use": "sig"})


class Provider:
    def __init__(self) -> None:
        self.key = KEY
        self.description, self.claims, self.header = {}, {}, {}
        """What replaces the right answer. None leaves the key out."""
        self.signed_with = self.key
        self.more_keys = []
        self.token = {}
        self.codes = {}
        self.asked = []

        class Handler(BaseHTTPRequestHandler):
            def do_GET(handler):  # noqa: N802, N805
                self.asked.append(handler.path)
                pages = {"/.well-known/openid-configuration": self._describe, "/keys": self._keys}
                self._send(handler, pages[handler.path]())

            def do_POST(handler):  # noqa: N802, N805
                self.asked.append(handler.path)
                body = handler.rfile.read(int(handler.headers["Content-Length"])).decode()
                form = {name: values[0] for name, values in parse_qs(body).items()}
                self._send(handler, self._exchange(form, handler.headers.get("Authorization", "")))

            def log_message(self, *_):
                pass

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self._server.serve_forever, args=(0.02,), daemon=True).start()
        self.issuer = f"http://127.0.0.1:{self._server.server_port}"

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()

    def approve(self, address: str) -> str:
        """Somebody signs in at this address. The answer is where the browser goes next."""
        asked = {name: values[0] for name, values in parse_qs(urlsplit(address).query).items()}
        assert (asked["client_id"], asked["response_type"]) == (CLIENT, "code")
        assert asked["code_challenge_method"] == "S256"
        code = f"code-{len(self.codes)}"
        self.codes[code] = asked
        return f"{asked['redirect_uri']}?code={code}&state={asked['state']}"

    @staticmethod
    def _send(handler, content) -> None:
        body = json.dumps(content).encode()
        handler.send_response(400 if "error" in content else 200)
        handler.send_header("Content-Type", "application/json")
        handler.send_header("Content-Length", str(len(body)))
        handler.end_headers()
        handler.wfile.write(body)

    def _describe(self):
        right = {
            "issuer": self.issuer,
            "authorization_endpoint": f"{self.issuer}/login",
            "token_endpoint": f"{self.issuer}/token",
            "jwks_uri": f"{self.issuer}/keys",
            "id_token_signing_alg_values_supported": ["RS256", "HS256", "none"],
        }
        return _changed(right, self.description)

    def _keys(self):
        return {"keys": [self.key.as_dict(private=False), *self.more_keys]}

    def _exchange(self, form, authorization):
        password = base64.b64encode(f"{CLIENT}:{SECRET}".encode()).decode()
        assert authorization == f"Basic {password}"
        # A code works once.
        asked = self.codes.pop(form["code"], None)
        proof = base64.urlsafe_b64encode(hashlib.sha256(form["code_verifier"].encode()).digest())
        if not asked or proof.rstrip(b"=") != asked["code_challenge"].encode():
            return {"error": "invalid_grant"}
        assert form["redirect_uri"] == asked["redirect_uri"]
        now = int(time.time())
        claims = {
            "iss": self.issuer,
            "sub": "person-7",
            "aud": CLIENT,
            "iat": now,
            "exp": now + 300,
            "nonce": asked["nonce"],
            "name": "Ana Example",
            "email": "ana@example.com",
        }
        answer = {"access_token": "an-access-token", "token_type": "Bearer", "expires_in": 300}
        answer["id_token"] = self._sign(_changed(claims, self.claims))
        return _changed(answer, self.token)

    def _sign(self, claims) -> str:
        header = {"alg": "RS256", "kid": "one", **self.header}
        if header["alg"] == "none":
            parts = [json.dumps(part).encode() for part in (header, claims)]
            return ".".join(base64.urlsafe_b64encode(part).rstrip(b"=").decode() for part in parts) + "."
        return jwt.encode(header, claims, self.signed_with, algorithms=[header["alg"]])


def _changed(right, changes):
    return {name: value for name, value in {**right, **changes}.items() if value is not None}


def secret_key() -> OctKey:
    """The password of the portal, used as a key: with HS256 whoever knows it can sign."""
    return OctKey.import_key(SECRET.ljust(32, "-"))
