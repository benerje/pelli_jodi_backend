"""Unit tests for the security primitives (no HTTP, no database)."""
import pytest

from app.core.exceptions import AuthenticationError
from app.core.security import (
    create_access_token,
    create_refresh_token,
    decode_token,
    hash_secret,
    verify_secret,
)
from app.domains.authentication.service import hash_reset_code


def test_access_token_roundtrip_and_type_enforcement():
    token = create_access_token('user-id', 'session-id')
    payload = decode_token(token, expected_type='access')
    assert payload['sub'] == 'user-id'
    assert payload['sid'] == 'session-id'
    assert payload['type'] == 'access'
    assert payload['jti']
    with pytest.raises(AuthenticationError):
        decode_token(token, expected_type='refresh')


def test_refresh_token_is_distinct_and_typed():
    access = create_access_token('user-id', 'session-id')
    refresh = create_refresh_token('user-id', 'session-id')
    assert access != refresh
    assert decode_token(refresh, expected_type='refresh')['type'] == 'refresh'
    with pytest.raises(AuthenticationError):
        decode_token(refresh, expected_type='access')


def test_tampered_or_garbage_tokens_are_rejected():
    token = create_access_token('user-id', 'session-id')
    with pytest.raises(AuthenticationError):
        decode_token(token[:-2] + 'xx', expected_type='access')
    with pytest.raises(AuthenticationError):
        decode_token('not-a-jwt', expected_type='access')


def test_argon2_hash_and_verify():
    hashed = hash_secret('correct horse battery staple')
    assert hashed.startswith('$argon2')
    assert hashed != 'correct horse battery staple'
    assert verify_secret(hashed, 'correct horse battery staple')
    assert not verify_secret(hashed, 'wrong password')


def test_reset_code_hmac_is_deterministic_and_scoped():
    first = hash_reset_code('9876543210', '123456')
    assert first == hash_reset_code('9876543210', '123456')
    assert first != hash_reset_code('9876543211', '123456')
    assert first != hash_reset_code('9876543210', '654321')
    assert '123456' not in first
