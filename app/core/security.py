import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import Argon2Error, VerifyMismatchError

from app.core.config import get_settings
from app.core.exceptions import AuthenticationError

_password_hasher = PasswordHasher()


def hash_secret(value: str) -> str:
    return _password_hasher.hash(value)


def verify_secret(hashed: str, value: str) -> bool:
    if not hashed:
        return False
    try:
        return _password_hasher.verify(hashed, value)
    except (VerifyMismatchError, Argon2Error):
        return False


def _encode(payload: dict[str, Any], lifetime: timedelta) -> str:
    settings = get_settings()
    now = datetime.now(UTC)
    return jwt.encode(
        {**payload, 'iat': now, 'nbf': now, 'exp': now + lifetime, 'jti': uuid.uuid4().hex},
        settings.jwt_secret_key,
        algorithm=settings.jwt_algorithm,
    )


def create_access_token(user_id: str, session_id: str) -> str:
    settings = get_settings()
    return _encode(
        {'sub': user_id, 'sid': session_id, 'type': 'access'},
        timedelta(minutes=settings.access_token_minutes),
    )


def create_refresh_token(user_id: str, session_id: str) -> str:
    settings = get_settings()
    return _encode(
        {'sub': user_id, 'sid': session_id, 'type': 'refresh'},
        timedelta(days=settings.refresh_token_days),
    )


def create_partner_access_token(partner_id: str, session_id: str) -> str:
    settings = get_settings()
    return _encode(
        {'sub': partner_id, 'sid': session_id, 'type': 'access', 'scope': 'partner'},
        timedelta(minutes=settings.access_token_minutes),
    )


def create_partner_refresh_token(partner_id: str, session_id: str) -> str:
    settings = get_settings()
    return _encode(
        {'sub': partner_id, 'sid': session_id, 'type': 'refresh', 'scope': 'partner'},
        timedelta(days=settings.refresh_token_days),
    )


def decode_token(token: str, expected_type: str | None = None, expected_scope: str | None = None) -> dict[str, Any]:
    settings = get_settings()
    try:
        payload = jwt.decode(token, settings.jwt_secret_key, algorithms=[settings.jwt_algorithm])
    except jwt.PyJWTError as exc:
        raise AuthenticationError('Token is invalid or expired.') from exc
    if expected_type and payload.get('type') != expected_type:
        raise AuthenticationError('Token type is not valid for this operation.')
    scope = payload.get('scope')
    if expected_scope is not None:
        if scope != expected_scope:
            raise AuthenticationError('Token is not valid for this operation.')
    elif scope == 'partner':
        # Partner tokens are signed with the same key but must never authenticate a member account.
        raise AuthenticationError('Token is not valid for this operation.')
    return payload
