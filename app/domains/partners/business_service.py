"""Public business directory and business-scoped profile discovery."""

from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.exceptions import NotFoundError
from app.domains.matching.service import apply_filters, normalize_params, photo_urls
from app.domains.partners.common import business_type_label, partner_logo_url
from app.domains.profiles.service import PROFILE_RELATIONS
from app.infrastructure.database.models import Partner, Profile, User
from app.shared.responses import page_meta


def _active_profile_conditions(partner_id_column=Partner.id):
    return (
        Profile.partner_id == partner_id_column,
        Profile.owner_type == 'partner',
        Profile.status == 'active',
        Profile.visibility == 'public',
        Profile.is_deleted.is_(False),
        Profile.is_locked.is_(False),
    )


def _active_profile_count_subquery():
    return (
        select(func.count(Profile.id))
        .where(*_active_profile_conditions(Partner.id))
        .correlate(Partner)
        .scalar_subquery()
    )


def serialize_business(partner: Partner, active_profiles: int, *, detail: bool = False) -> dict:
    payload = {
        'id': str(partner.id),
        'business_name': partner.business_name,
        'business_type': partner.business_type,
        'business_type_label': business_type_label(partner.business_type),
        'business_description': partner.business_description,
        'business_location': partner.business_location,
        'logo_url': partner_logo_url(partner),
        'verification_status': partner.verification_status,
        'verified': partner.verification_status == 'verified',
        'total_active_profiles': int(active_profiles or 0),
        'created_at': partner.created_at.isoformat() if partner.created_at else None,
    }
    if detail:
        payload.update(
            {
                'business_address': partner.business_address,
                'contact_email': partner.contact_email or partner.email,
                'contact_phone': partner.contact_phone,
                'whatsapp_number': partner.whatsapp_number or partner.contact_phone,
                'website': partner.website,
                'social_links': partner.social_links or [],
            }
        )
    return payload


async def list_businesses(db: AsyncSession, raw_params: dict) -> list[dict]:
    try:
        limit = min(100, max(1, int(raw_params.get('limit', 50) or 50)))
    except (TypeError, ValueError):
        limit = 50
    count_subquery = _active_profile_count_subquery()
    query = (
        select(Partner, count_subquery.label('active_profiles'))
        .where(Partner.is_active.is_(True), count_subquery > 0)
        .order_by(
            (Partner.verification_status == 'verified').desc(),
            count_subquery.desc(),
            Partner.business_name.asc(),
        )
        .limit(limit)
    )
    text = (raw_params.get('query') or '').strip()
    if text:
        query = query.where(Partner.business_name.ilike(f'%{text}%'))
    rows = (await db.execute(query)).all()
    return [serialize_business(partner, active_profiles) for partner, active_profiles in rows]


async def _get_business(db: AsyncSession, business_id) -> tuple[Partner, int]:
    try:
        key = business_id if isinstance(business_id, UUID) else UUID(str(business_id))
    except (TypeError, ValueError) as exc:
        raise NotFoundError('Business not found') from exc
    partner = (
        await db.execute(select(Partner).where(Partner.id == key, Partner.is_active.is_(True)))
    ).scalar_one_or_none()
    if not partner:
        raise NotFoundError('Business not found')
    count = await db.scalar(
        select(func.count()).select_from(Profile).where(*_active_profile_conditions(partner.id))
    )
    return partner, int(count or 0)


async def business_detail(db: AsyncSession, business_id) -> dict:
    partner, count = await _get_business(db, business_id)
    return serialize_business(partner, count, detail=True)


def _sanitize_params(raw_params: dict) -> dict:
    params = normalize_params(raw_params)
    for key in ('min_age', 'max_age', 'min_height_cm', 'max_height_cm', 'min_income'):
        if key in params:
            try:
                params[key] = int(params[key])
            except (TypeError, ValueError):
                params.pop(key, None)
    # Public business discovery is always sorted by newest first unless a supported sort is given.
    if params.get('sort') not in ('recent', 'age_asc', 'age_desc', 'income_desc'):
        params['sort'] = 'recent'
    if params.get('gender') not in ('male', 'female'):
        params.pop('gender', None)
    return params


def _public_primary_photo(profile: Profile):
    photos = [
        photo for photo in profile.photos if photo.moderation_status == 'approved' and not photo.is_private
    ]
    if not photos:
        return None
    return next((photo for photo in photos if photo.is_primary), photos[0])


def serialize_business_profile(profile: Profile, partner: Partner) -> dict:
    photo = _public_primary_photo(profile)
    contact_visible = not profile.hide_contact and not profile.is_locked
    return {
        'id': str(profile.id),
        'full_name': profile.full_name,
        'age': profile.age,
        'gender': profile.gender,
        'height_cm': profile.height_cm,
        'marital_status': profile.marital_status,
        'mother_tongue': profile.mother_tongue,
        'about': profile.about,
        'city': profile.location.city if profile.location else '',
        'state': profile.location.state if profile.location else '',
        'religion': profile.religion.religion if profile.religion else '',
        'community': profile.religion.community if profile.religion else '',
        'raasi': profile.religion.raasi if profile.religion else '',
        'star': profile.religion.star if profile.religion else '',
        'highest_education': profile.education.highest_education if profile.education else '',
        'field_of_study': profile.education.field_of_study if profile.education else '',
        'occupation': profile.career.occupation if profile.career else '',
        'primary_photo': photo_urls(photo) if photo else None,
        'verified': profile.verification_status == 'verified',
        'contact_hidden': not contact_visible,
        'contact': (
            {
                'contact_number': profile.contact_number,
                'whatsapp_number': profile.whatsapp_number or profile.contact_number,
            }
            if contact_visible and (profile.contact_number or profile.whatsapp_number)
            else None
        ),
        'business': {
            'id': str(partner.id),
            'business_name': partner.business_name,
            'logo_url': partner_logo_url(partner),
            'verified': partner.verification_status == 'verified',
        },
        'created_at': profile.created_at.isoformat() if profile.created_at else None,
    }


async def business_profiles(db: AsyncSession, business_id, raw_params: dict) -> dict:
    partner, _count = await _get_business(db, business_id)
    params = _sanitize_params(raw_params)

    base = (
        select(Profile)
        .join(User, Profile.user_id == User.id)
        .options(*[selectinload(relation) for relation in PROFILE_RELATIONS])
        .where(
            Profile.partner_id == partner.id,
            Profile.owner_type == 'partner',
            Profile.status == 'active',
            Profile.visibility == 'public',
            Profile.is_deleted.is_(False),
            Profile.is_locked.is_(False),
            User.is_active.is_(True),
        )
    )
    # Reuse the platform-wide filter semantics, but never allow leaving this business's catalogue.
    filtered = apply_filters(base, None, params)
    total = await db.scalar(select(func.count()).select_from(filtered.subquery()))
    rows = await db.execute(
        filtered.offset((params['page'] - 1) * params['page_size']).limit(params['page_size'])
    )
    profiles = list(rows.scalars().unique())
    return {
        'data': [serialize_business_profile(profile, partner) for profile in profiles],
        'meta': {
            **page_meta(params['page'], params['page_size'], int(total or 0)),
            'business_id': str(partner.id),
        },
    }
