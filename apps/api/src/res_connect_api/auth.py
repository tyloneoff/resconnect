from __future__ import annotations

import base64
from functools import lru_cache
import hashlib
import hmac
import json
import re
import secrets
import time
from uuid import UUID
from urllib.parse import parse_qsl

import jwt
from jwt import PyJWKClient

from .config import Settings


class AuthenticationError(ValueError):
    pass


TELEGRAM_OIDC_ISSUER = "https://oauth.telegram.org"
TELEGRAM_OIDC_JWKS_URL = f"{TELEGRAM_OIDC_ISSUER}/.well-known/jwks.json"


def token_hash(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def create_pkce_code_challenge(code_verifier: str) -> str:
    digest = hashlib.sha256(code_verifier.encode()).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


@lru_cache
def telegram_oidc_jwks_client() -> PyJWKClient:
    return PyJWKClient(TELEGRAM_OIDC_JWKS_URL, cache_keys=True)


def validate_telegram_oidc_id_token(
    id_token: str,
    settings: Settings,
    *,
    expected_nonce: str,
) -> dict:
    client_id = (settings.telegram_oidc_client_id or "").strip()
    if not client_id:
        raise AuthenticationError("Telegram Login is not configured")
    try:
        signing_key = telegram_oidc_jwks_client().get_signing_key_from_jwt(id_token)
        claims = jwt.decode(
            id_token,
            signing_key.key,
            algorithms=["RS256"],
            audience=client_id,
            issuer=TELEGRAM_OIDC_ISSUER,
            options={"require": ["exp", "iat", "iss", "aud", "sub"]},
            leeway=60,
        )
    except jwt.PyJWTError as error:
        raise AuthenticationError("Telegram Login token validation failed") from error
    nonce = claims.get("nonce")
    if not isinstance(nonce, str) or not secrets.compare_digest(nonce, expected_nonce):
        raise AuthenticationError("Telegram Login nonce validation failed")
    return claims


def validate_telegram_init_data(init_data: str, settings: Settings) -> dict:
    if not settings.bot_token:
        raise AuthenticationError("Telegram authentication is not configured")
    values = dict(parse_qsl(init_data, keep_blank_values=True))
    received_hash = values.pop("hash", "")
    if not received_hash:
        raise AuthenticationError("Telegram hash is missing")
    data_check = "\n".join(f"{key}={values[key]}" for key in sorted(values))
    secret_key = hmac.new(b"WebAppData", settings.bot_token.encode(), hashlib.sha256).digest()
    calculated = hmac.new(secret_key, data_check.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(calculated, received_hash):
        raise AuthenticationError("Invalid Telegram signature")
    auth_date = int(values.get("auth_date", "0"))
    if auth_date <= 0 or time.time() - auth_date > settings.telegram_auth_max_age_seconds:
        raise AuthenticationError("Telegram authorization has expired")
    try:
        user = json.loads(values["user"])
    except (KeyError, json.JSONDecodeError) as error:
        raise AuthenticationError("Telegram user data is invalid") from error
    if not isinstance(user.get("id"), int):
        raise AuthenticationError("Telegram user id is invalid")
    return user


def create_session_token(
    user_id: str,
    settings: Settings,
    ttl_seconds: int = 86400,
    *,
    session_version: int = 0,
) -> str:
    now = int(time.time())
    payload = json.dumps(
        {
            "sub": user_id,
            "ver": session_version,
            "iat": now,
            "exp": now + ttl_seconds,
        },
        separators=(",", ":"),
    ).encode()
    encoded = base64.urlsafe_b64encode(payload).rstrip(b"=")
    signature = hmac.new(settings.session_secret.encode(), encoded, hashlib.sha256).digest()
    return f"{encoded.decode()}.{base64.urlsafe_b64encode(signature).rstrip(b'=').decode()}"


def create_checkout_token(
    telegram_id: int,
    settings: Settings,
    ttl_seconds: int = 900,
    *,
    user_id: str,
    session_version: int,
) -> str:
    """Create a narrowly-scoped token for the separate checkout service."""

    payload = json.dumps(
        {
            "aud": "res-connect-checkout",
            "sub": user_id,
            "tg": telegram_id,
            "ver": session_version,
            "jti": secrets.token_urlsafe(18),
            "exp": int(time.time()) + ttl_seconds,
        },
        separators=(",", ":"),
    ).encode()
    encoded = base64.urlsafe_b64encode(payload).rstrip(b"=")
    signature = hmac.new(settings.checkout_auth_secret.encode(), encoded, hashlib.sha256).digest()
    return f"{encoded.decode()}.{base64.urlsafe_b64encode(signature).rstrip(b'=').decode()}"


def decode_checkout_token(token: str, settings: Settings) -> dict[str, int | str]:
    """Verify checkout claims that must remain bound to a live API session."""

    try:
        encoded_text, signature_text = token.split(".", 1)
        encoded = encoded_text.encode()
        signature = base64.urlsafe_b64decode(
            signature_text + "=" * (-len(signature_text) % 4)
        )
        expected = hmac.new(
            settings.checkout_auth_secret.encode(),
            encoded,
            hashlib.sha256,
        ).digest()
        if not hmac.compare_digest(signature, expected):
            raise AuthenticationError("Invalid checkout signature")
        payload = json.loads(
            base64.urlsafe_b64decode(encoded_text + "=" * (-len(encoded_text) % 4))
        )
        if not isinstance(payload, dict) or payload.get("aud") != "res-connect-checkout":
            raise AuthenticationError("Invalid checkout audience")
        user_id = payload.get("sub")
        telegram_id = payload.get("tg")
        session_version = payload.get("ver")
        token_id = payload.get("jti")
        expires_at = payload.get("exp")
        if not isinstance(user_id, str) or str(UUID(user_id)) != user_id:
            raise AuthenticationError("Invalid checkout subject")
        if (
            not isinstance(telegram_id, int)
            or isinstance(telegram_id, bool)
            or telegram_id <= 0
        ):
            raise AuthenticationError("Invalid checkout Telegram identity")
        if (
            not isinstance(session_version, int)
            or isinstance(session_version, bool)
            or session_version < 0
        ):
            raise AuthenticationError("Invalid checkout session version")
        if not isinstance(token_id, str) or re.fullmatch(r"[A-Za-z0-9_-]{16,64}", token_id) is None:
            raise AuthenticationError("Invalid checkout token ID")
        if (
            not isinstance(expires_at, int)
            or isinstance(expires_at, bool)
            or expires_at < time.time()
        ):
            raise AuthenticationError("Checkout token has expired")
        return {
            "sub": user_id,
            "tg": telegram_id,
            "ver": session_version,
            "jti": token_id,
            "exp": expires_at,
        }
    except (TypeError, ValueError, KeyError, json.JSONDecodeError) as error:
        if isinstance(error, AuthenticationError):
            raise
        raise AuthenticationError("Invalid checkout token") from error


def decode_session_token(token: str, settings: Settings) -> dict[str, int | str]:
    try:
        encoded_text, signature_text = token.split(".", 1)
        encoded = encoded_text.encode()
        signature = base64.urlsafe_b64decode(signature_text + "=" * (-len(signature_text) % 4))
        expected = hmac.new(settings.session_secret.encode(), encoded, hashlib.sha256).digest()
        if not hmac.compare_digest(signature, expected):
            raise AuthenticationError("Invalid session signature")
        payload = json.loads(base64.urlsafe_b64decode(encoded_text + "=" * (-len(encoded_text) % 4)))
        if int(payload["exp"]) < time.time():
            raise AuthenticationError("Session has expired")
        session_version = payload.get("ver", 0)
        if not isinstance(session_version, int) or isinstance(session_version, bool):
            raise AuthenticationError("Invalid session version")
        return {
            "sub": str(payload["sub"]),
            "ver": session_version,
            "exp": int(payload["exp"]),
        }
    except (ValueError, KeyError, json.JSONDecodeError) as error:
        if isinstance(error, AuthenticationError):
            raise
        raise AuthenticationError("Invalid session token") from error


def verify_session_token(token: str, settings: Settings) -> str:
    return str(decode_session_token(token, settings)["sub"])
