import re

from pydantic import BaseModel, Field, field_validator, model_validator

from app.domains.partners.common import normalize_business_type
from app.domains.profiles.schemas import ProfileWrite

EMAIL_RE = re.compile(r'^[^@\s]+@[^@\s]+\.[^@\s]{2,}$')
PHONE_DIGITS_RE = re.compile(r'\D')
URL_RE = re.compile(r'^https?://[^\s/$.?#][^\s]*\.[^\s]{2,}$', re.IGNORECASE)


def normalize_email(value: str) -> str:
    value = (value or '').strip().lower()
    if not EMAIL_RE.match(value):
        raise ValueError('Enter a valid email address.')
    return value


def normalize_mobile(value: str) -> str:
    digits = PHONE_DIGITS_RE.sub('', value or '')
    if len(digits) == 12 and digits.startswith('91'):
        digits = digits[2:]
    elif len(digits) == 11 and digits.startswith('0'):
        digits = digits[1:]
    if len(digits) == 10 and digits[0] in '6789':
        return digits
    raise ValueError('Enter a valid 10-digit Indian mobile number.')


def normalize_phone(value: str | None) -> str | None:
    if value is None:
        return None
    digits = PHONE_DIGITS_RE.sub('', value)
    if not digits:
        return ''
    if len(digits) == 12 and digits.startswith('91'):
        digits = digits[2:]
    if len(digits) == 11 and digits.startswith('0'):
        digits = digits[1:]
    if len(digits) < 10 or len(digits) > 15:
        raise ValueError('Enter a valid phone number.')
    return digits


def normalize_url(value: str | None) -> str | None:
    if value is None:
        return None
    value = value.strip()
    if not value:
        return ''
    if not value.startswith(('http://', 'https://')):
        value = f'https://{value}'
    if not URL_RE.match(value):
        raise ValueError('Enter a valid website URL.')
    return value


class PartnerRegister(BaseModel):
    business_name: str = Field(min_length=2, max_length=160)
    owner_name: str = Field(default='', max_length=120)
    email: str = Field(max_length=254)
    mobile: str = Field(max_length=20)
    password: str = Field(min_length=8, max_length=128)
    confirm_password: str | None = Field(default=None, max_length=128)
    business_location: str = Field(default='', max_length=160)
    business_type: str = Field(default='marriage_bureau', max_length=40)
    terms_accepted: bool = False

    @field_validator('business_name')
    @classmethod
    def strip_business_name(cls, value: str) -> str:
        value = ' '.join(value.split())
        if len(value) < 2:
            raise ValueError('Business name must be at least 2 characters.')
        return value

    @field_validator('owner_name', 'business_location')
    @classmethod
    def strip_optional(cls, value: str) -> str:
        return ' '.join((value or '').split())[:160]

    @field_validator('email')
    @classmethod
    def valid_email(cls, value: str) -> str:
        return normalize_email(value)

    @field_validator('mobile')
    @classmethod
    def valid_mobile(cls, value: str) -> str:
        return normalize_mobile(value)

    @field_validator('business_type')
    @classmethod
    def valid_business_type(cls, value: str) -> str:
        return normalize_business_type(value)

    @field_validator('terms_accepted')
    @classmethod
    def accept_terms(cls, value: bool) -> bool:
        if not value:
            raise ValueError('You must accept the Terms of Service and Privacy Policy.')
        return value

    @model_validator(mode='after')
    def matching_passwords(self):
        if self.confirm_password is not None and self.confirm_password != self.password:
            raise ValueError('Passwords do not match.')
        return self


class PartnerLogin(BaseModel):
    identifier: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=1, max_length=128)
    remember_me: bool = False

    @field_validator('identifier')
    @classmethod
    def clean_identifier(cls, value: str) -> str:
        return value.strip().lower() if '@' in value else PHONE_DIGITS_RE.sub('', value)


class RefreshRequest(BaseModel):
    refresh: str = Field(min_length=10)


class ForgotPasswordRequest(BaseModel):
    identifier: str = Field(min_length=3, max_length=254)

    @field_validator('identifier')
    @classmethod
    def clean_identifier(cls, value: str) -> str:
        return value.strip().lower() if '@' in value else PHONE_DIGITS_RE.sub('', value)


class ResetPasswordRequest(BaseModel):
    identifier: str = Field(min_length=3, max_length=254)
    code: str = Field(min_length=4, max_length=12)
    new_password: str = Field(min_length=8, max_length=128)
    confirm_password: str | None = Field(default=None, max_length=128)

    @field_validator('identifier')
    @classmethod
    def clean_identifier(cls, value: str) -> str:
        return value.strip().lower() if '@' in value else PHONE_DIGITS_RE.sub('', value)

    @model_validator(mode='after')
    def matching_passwords(self):
        if self.confirm_password is not None and self.confirm_password != self.new_password:
            raise ValueError('Passwords do not match.')
        return self


class ChangePasswordRequest(BaseModel):
    current_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=8, max_length=128)
    confirm_password: str | None = Field(default=None, max_length=128)

    @model_validator(mode='after')
    def matching_passwords(self):
        if self.confirm_password is not None and self.confirm_password != self.new_password:
            raise ValueError('Passwords do not match.')
        return self


class SocialLink(BaseModel):
    label: str = Field(default='', max_length=40)
    url: str = Field(default='', max_length=300)

    @field_validator('label')
    @classmethod
    def clean_label(cls, value: str) -> str:
        return value.strip()

    @field_validator('url')
    @classmethod
    def clean_url(cls, value: str) -> str:
        normalized = normalize_url(value)
        return normalized or ''


class BusinessUpdate(BaseModel):
    business_name: str | None = Field(default=None, min_length=2, max_length=160)
    owner_name: str | None = Field(default=None, max_length=120)
    business_type: str | None = Field(default=None, max_length=40)
    business_location: str | None = Field(default=None, max_length=160)
    business_address: str | None = Field(default=None, max_length=300)
    business_description: str | None = Field(default=None, max_length=2000)
    contact_email: str | None = Field(default=None, max_length=254)
    contact_phone: str | None = Field(default=None, max_length=20)
    whatsapp_number: str | None = Field(default=None, max_length=20)
    website: str | None = Field(default=None, max_length=300)
    social_links: list[SocialLink] | None = Field(default=None, max_length=8)

    @field_validator('business_name')
    @classmethod
    def clean_business_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = ' '.join(value.split())
        if len(value) < 2:
            raise ValueError('Business name must be at least 2 characters.')
        return value

    @field_validator('owner_name', 'business_location', 'business_address')
    @classmethod
    def clean_text(cls, value: str | None) -> str | None:
        return None if value is None else ' '.join(value.split())

    @field_validator('business_description')
    @classmethod
    def clean_description(cls, value: str | None) -> str | None:
        return None if value is None else value.strip()

    @field_validator('business_type')
    @classmethod
    def clean_business_type(cls, value: str | None) -> str | None:
        return None if value is None else normalize_business_type(value)

    @field_validator('contact_email')
    @classmethod
    def clean_contact_email(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip().lower()
        if not value:
            return ''
        if not EMAIL_RE.match(value):
            raise ValueError('Enter a valid contact email address.')
        return value

    @field_validator('contact_phone', 'whatsapp_number')
    @classmethod
    def clean_contact_phone(cls, value: str | None) -> str | None:
        return normalize_phone(value)

    @field_validator('website')
    @classmethod
    def clean_website(cls, value: str | None) -> str | None:
        return normalize_url(value)


class PartnerSettingsUpdate(BaseModel):
    owner_name: str | None = Field(default=None, max_length=120)
    email: str | None = Field(default=None, max_length=254)
    mobile: str | None = Field(default=None, max_length=20)

    @field_validator('owner_name')
    @classmethod
    def clean_owner_name(cls, value: str | None) -> str | None:
        return None if value is None else ' '.join(value.split())

    @field_validator('email')
    @classmethod
    def clean_email(cls, value: str | None) -> str | None:
        return None if value is None else normalize_email(value)

    @field_validator('mobile')
    @classmethod
    def clean_mobile(cls, value: str | None) -> str | None:
        return None if value is None else normalize_mobile(value)


class PartnerProfileWrite(ProfileWrite):
    contact_number: str | None = Field(default=None, max_length=20)
    whatsapp_number: str | None = Field(default=None, max_length=20)
    hide_contact: bool | None = None
    family_location: str | None = Field(default=None, max_length=160)
    horoscope_notes: str | None = Field(default=None, max_length=1000)

    @field_validator('contact_number', 'whatsapp_number', mode='before')
    @classmethod
    def clean_contact_number(cls, value):
        if value is None:
            return None
        if not isinstance(value, str):
            return value
        normalized = normalize_phone(value)
        return normalized if normalized is not None else ''

    @field_validator('family_location')
    @classmethod
    def clean_family_location(cls, value: str | None) -> str | None:
        return None if value is None else ' '.join(value.split())

    @field_validator('horoscope_notes')
    @classmethod
    def clean_horoscope_notes(cls, value: str | None) -> str | None:
        return None if value is None else value.strip()


class PartnerInterestAction(BaseModel):
    action: str = Field(pattern='^(accept|decline)$')


class SubscriptionChangeRequest(BaseModel):
    plan_code: str = Field(min_length=2, max_length=32)
