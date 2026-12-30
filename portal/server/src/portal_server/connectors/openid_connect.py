"""OpenID Connect: the standard for signing in that Google, Microsoft, Keycloak and most others speak.

    PORTAL_SIGN_IN_ISSUER          address of the provider, exactly as it names itself
    PORTAL_SIGN_IN_CLIENT_ID       how the provider knows this portal
    PORTAL_SIGN_IN_CLIENT_SECRET   the password of the portal there

Without these it is not connected.

Authlib does the authorization code flow with PKCE, `state` and `nonce`, and checks the signature, issuer,
audience and times of the token. It leaves open, so that it is done here:

- each address of the provider that is used must be safe, not only the one in the settings;
- only signatures that need a private key count, whatever the provider offers;
- an answer without a token about the person is refused, and an ended token gets one minute, not two.

Nothing of the provider is kept between two sign-ins: its addresses and keys are read again each time.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any
from urllib.parse import urlsplit

import httpx2
from authlib.integrations.base_client.errors import MismatchingStateError
from authlib.integrations.starlette_client import OAuth, OAuthError
from joserfc.errors import JoseError
from starlette.requests import Request

from portal_server.connectors import AwayError, Person, SignInError

log = logging.getLogger("portal_server")

SETTINGS = ("PORTAL_SIGN_IN_ISSUER", "PORTAL_SIGN_IN_CLIENT_ID", "PORTAL_SIGN_IN_CLIENT_SECRET")
DESCRIPTION = "/.well-known/openid-configuration"
USED = ("authorization_endpoint", "token_endpoint", "jwks_uri")
SCOPE = "openid profile"
"""No e-mail address."""
SIGNATURES = [f"{kind}{size}" for kind in ("RS", "PS", "ES") for size in (256, 384, 512)] + ["EdDSA"]
TIMEOUT = 3.0
"""Seconds per request, and there are at most three for one answer."""
STARTED_SECONDS = 600
LATE_SECONDS = 60
"""How far the clocks of the two computers may differ."""
LONGEST_NAME = 200
THIS_COMPUTER = ("localhost", "127.0.0.1", "::1")
SILENT = "The place where you sign in does not answer. Try again later."
UNREADABLE = "The place where you sign in gives an answer that cannot be read."
STOPPED = "The sign-in was stopped or refused there, so nobody was signed in."
TOO_OLD = "This sign-in is too old, or it was started in another browser. Try again."
NOT_RIGHT = "The answer of the sign-in is not right, so nobody was signed in."


def connect(settings: Mapping[str, str]) -> OpenIdConnect | None:
    given = [settings.get(name, "") for name in SETTINGS]
    if not any(given):
        return None
    if missing := [name for name, value in zip(SETTINGS, given, strict=True) if not value]:
        raise ValueError(f"signing in needs {' and '.join(missing)} too")
    if not is_safe(given[0]):
        raise ValueError(f"{SETTINGS[0]} must start with https://, or be on this computer")
    return OpenIdConnect(*given)


def is_safe(address: Any) -> bool:
    """Nobody between the two computers can read or change what goes there."""
    if not isinstance(address, str):
        return False
    try:
        parts = urlsplit(address)
        host = parts.hostname
    except ValueError:
        return False
    return bool(host) and (parts.scheme == "https" or (parts.scheme == "http" and host in THIS_COMPUTER))


class OpenIdConnect:
    title = "OpenID Connect"

    def __init__(self, issuer: str, client_id: str, client_secret: str) -> None:
        self._issuer, self._client_id, self._client_secret = issuer, client_id, client_secret

    async def start(self, request: Request, back: str) -> str:
        client = await self._client()
        started = await client.create_authorization_url(back)
        await client.save_authorize_data(request, redirect_uri=back, **started)
        return str(started["url"])

    async def finish(self, request: Request) -> Person:
        if "error" in request.query_params:
            raise SignInError(STOPPED)
        client = await self._client()
        try:
            token = await client.authorize_access_token(request, leeway=LATE_SECONDS)
        except httpx2.HTTPError as error:
            raise _away(SILENT, error) from None
        except MismatchingStateError as error:
            raise _refused(TOO_OLD, error) from None
        except (OAuthError, JoseError, LookupError, TypeError, ValueError, AttributeError) as error:
            raise _refused(NOT_RIGHT, error.__cause__ or error) from None
        # Without an ID token Authlib has checked nothing.
        if not (claims := token.get("userinfo")):
            raise SignInError(NOT_RIGHT)
        name = claims.get("name")
        return Person(id=str(claims["sub"]), name=name[:LONGEST_NAME] if isinstance(name, str) else "")

    async def _client(self) -> Any:
        client: Any = OAuth().register(
            "provider",
            client_id=self._client_id,
            client_secret=self._client_secret,
            server_metadata_url=self._issuer.rstrip("/") + DESCRIPTION,
            client_kwargs={"scope": SCOPE, "code_challenge_method": "S256", "timeout": TIMEOUT},
        )
        client.framework.expires_in = STARTED_SECONDS
        try:
            description = await client.load_server_metadata()
        except httpx2.HTTPError as error:
            raise _away(SILENT, error) from None
        except (OAuthError, TypeError, ValueError, AttributeError) as error:
            raise _away(UNREADABLE, error) from None
        # Authlib compares the issuer too, but only with the place of the description.
        if description.get("issuer") != self._issuer or not all(
            is_safe(description.get(key)) for key in USED
        ):
            log.error("sign-in: the provider names another issuer, or an address that is not safe")
            raise AwayError(UNREADABLE)
        description["id_token_signing_alg_values_supported"] = SIGNATURES
        # The keys come from their address, never from the description itself.
        description.pop("jwks", None)
        return client


# The log gets the kind of error. Its text can come from the provider or the browser.
def _away(message: str, error: BaseException) -> AwayError:
    log.warning("sign-in: the provider cannot be read: %s", type(error).__name__)
    return AwayError(message)


def _refused(message: str, error: BaseException) -> SignInError:
    log.warning("sign-in refused: %s", type(error).__name__)
    return SignInError(message)
