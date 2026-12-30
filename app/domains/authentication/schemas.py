import re
from uuid import UUID

from pydantic import BaseModel, Field, field_validator, model_validator

MOBILE_PATTERN = re.compile(r'^[6-9]\d{9}$')
EMAIL_PATTERN = re.compile(r'^[^@\s]+@[^@\s]+\.[^@\s]+$')


def normalize_mobile(value: str) -> str:
    normalized = re.sub(r'[\s-]', '', value or '')
    if normalized.startswith('+91'):
        normalized = normalized[3:]
    elif normalized.startswith('91') and len(normalized) == 12:
        normalized = normalized[2:]
    if not MOBILE_PATTERN.fullmatch(normalized):
        raise ValueError('Enter a valid 10-digit Indian mobile number.')
    return normalized


def normalize_identifier(value: str) -> str:
    """Accept an email address or an Indian mobile number and return its canonical form."""
    raw = (value or '').strip()
    if '@' in raw:
        email = raw.lower()
        if len(email) > 254 or not EMAIL_PATTERN.fullmatch(email):
            raise ValueError('Enter a valid email address or 10-digit mobile number.')
        return email
    return normalize_mobile(raw)


def identifier_kind(value: str) -> str:
    return 'email' if '@' in value else 'mobile'


class DeviceFields(BaseModel):
    installation_id: str = Field(default='', max_length=128)
    platform: str = Field(default='android', pattern='^(android|ios|other)$')
    device_name: str = Field(default='', max_length=128)
    push_token: str = Field(default='', max_length=512)


class RegisterRequest(DeviceFields):
    full_name: str = Field(min_length=3, max_length=60)
    password: str = Field(min_length=8, max_length=128)
    email: str = Field(max_length=254)
    mobile_number: str | None = Field(default=None, max_length=20)

    @field_validator('email')
    @classmethod
    def valid_email(cls, value: str) -> str:
        email = (value or '').strip().lower()
        if not email:
            raise ValueError('Enter your email address.')
        if len(email) > 254 or not EMAIL_PATTERN.fullmatch(email):
            raise ValueError('Enter a valid email address.')
        return email

    @field_validator('mobile_number')
    @classmethod
    def valid_mobile(cls, value: str | None) -> str | None:
        return normalize_mobile(value) if value else None


class LoginRequest(DeviceFields):
    identifier: str = Field(max_length=254)
    password: str = Field(min_length=1, max_length=128)

    @field_validator('identifier')
    @classmethod
    def valid_identifier(cls, value: str) -> str:
        return normalize_identifier(value)


class GoogleLoginRequest(DeviceFields):
    id_token: str | None = Field(default=None, min_length=10, max_length=4096)
    access_token: str | None = Field(default=None, min_length=10, max_length=4096)

    @model_validator(mode='after')
    def require_token(self) -> 'GoogleLoginRequest':
        if not self.id_token and not self.access_token:
            raise ValueError('Provide a Google id_token or access_token.')
        return self


class ForgotPasswordRequest(BaseModel):
    identifier: str = Field(max_length=254)

    @field_validator('identifier')
    @classmethod
    def valid_identifier(cls, value: str) -> str:
        return normalize_identifier(value)


class ResetPasswordRequest(BaseModel):
    identifier: str = Field(max_length=254)
    code: str = Field(pattern=r'^\d{6}$')
    new_password: str = Field(min_length=8, max_length=128)

    @field_validator('identifier')
    @classmethod
    def valid_identifier(cls, value: str) -> str:
        return normalize_identifier(value)


class RefreshRequest(BaseModel):
    refresh: str


class LogoutRequest(BaseModel):
    refresh: str


class UserOut(BaseModel):
    id: UUID
    mobile_number: str | None
    email: str | None


class SessionOut(BaseModel):
    id: UUID
    device: str | None
    platform: str | None
    last_seen_at: str
    expires_at: str
