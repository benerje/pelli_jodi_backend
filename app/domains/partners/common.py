"""Small helpers shared by partner services and public serializers."""

from app.infrastructure.storage.service import object_url

BUSINESS_TYPES = {
    'marriage_bureau': 'Marriage Bureau',
    'matrimony_broker': 'Matrimony Broker',
    'matchmaking_agency': 'Matchmaking Agency',
    'independent_matchmaker': 'Independent Matchmaker',
}

_BUSINESS_TYPE_ALIASES = {
    'marriage bureau': 'marriage_bureau',
    'marriage_bureau': 'marriage_bureau',
    'matrimony broker': 'matrimony_broker',
    'matrimony_broker': 'matrimony_broker',
    'matchmaking agency': 'matchmaking_agency',
    'matchmaking_agency': 'matchmaking_agency',
    'independent matchmaker': 'independent_matchmaker',
    'independent_matchmaker': 'independent_matchmaker',
}

VERIFICATION_LABELS = {
    'unverified': 'Unverified',
    'pending': 'Verification in review',
    'verified': 'Verified',
    'rejected': 'Verification declined',
}


def normalize_business_type(value: str | None) -> str:
    key = (value or '').strip().lower().replace('-', '_')
    slug = _BUSINESS_TYPE_ALIASES.get(key) or _BUSINESS_TYPE_ALIASES.get(key.replace('_', ' '))
    if not slug:
        raise ValueError('Choose a valid business type.')
    return slug


def business_type_label(value: str | None) -> str:
    return BUSINESS_TYPES.get(value or '', 'Marriage Bureau')


def partner_logo_url(partner) -> str:
    """Public URL for the partner's uploaded logo, or '' when none has been uploaded."""
    if partner is None:
        return ''
    key = getattr(partner, 'business_logo_key', '') or ''
    return object_url(key) if key else ''
