"""Partner-owned matrimony profiles: CRUD, lifecycle actions, photos and enquiries."""

from uuid import UUID, uuid4

from fastapi import UploadFile
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.exceptions import DomainError, NotFoundError
from app.domains.matching.service import photo_urls, serialize_profiles, years_ago
from app.domains.media.service import PhotoService
from app.domains.partners.audit import add_activity, add_audit
from app.domains.partners.common import partner_logo_url
from app.domains.partners.subscriptions import (
    current_plan,
    limit_blocked,
    limit_error,
    partner_usage,
)
from app.domains.profiles.serializers import own_payload
from app.domains.profiles.service import (
    PROFILE_RELATIONS,
    ProfileService,
    invalidate_profile,
    profile_query,
)
from app.infrastructure.database.models import (
    CareerDetail,
    EducationDetail,
    Interest,
    Partner,
    PartnerPreference,
    Profile,
    ProfileLocation,
    ProfileReligion,
    ProfileView,
    User,
    utcnow,
)
from app.shared.responses import page_meta

PROFILE_STATUSES = {'draft', 'active', 'unpublished', 'suspended'}
PARTNER_SERVICE_EMAIL_DOMAIN = 'profiles.pellijodi.net'


# --------------------------------------------------------------------------- helpers
def _page_params(params: dict, default_size: int = 12) -> tuple[int, int]:
    try:
        page = max(1, int(params.get('page', 1) or 1))
    except (TypeError, ValueError):
        page = 1
    try:
        page_size = min(50, max(1, int(params.get('page_size', default_size) or default_size)))
    except (TypeError, ValueError):
        page_size = default_size
    return page, page_size


def primary_photo(profile: Profile):
    photos = list(profile.photos or [])
    if not photos:
        return None
    return next((photo for photo in photos if photo.is_primary), photos[0])


async def get_partner_profile(db: AsyncSession, partner: Partner, profile_id) -> Profile:
    """Fetch a profile only when it belongs to this partner (ownership is enforced on the ID)."""
    try:
        key = profile_id if isinstance(profile_id, UUID) else UUID(str(profile_id))
    except (TypeError, ValueError) as exc:
        raise NotFoundError('Profile not found') from exc
    profile = (
        await db.execute(
            profile_query().where(
                Profile.id == key,
                Profile.partner_id == partner.id,
                Profile.owner_type == 'partner',
                Profile.is_deleted.is_(False),
            )
        )
    ).scalar_one_or_none()
    if not profile:
        raise NotFoundError('Profile not found')
    return profile


def required_missing(profile: Profile) -> list[str]:
    """Human-readable list of details that must be present before a partner can publish."""
    missing: list[str] = []
    if not (profile.full_name or '').strip():
        missing.append('Full name')
    if profile.gender not in ('male', 'female'):
        missing.append('Gender')
    if not profile.date_of_birth or profile.age is None or profile.age < 18:
        missing.append('Date of birth (18+)')
    if not profile.height_cm:
        missing.append('Height')
    if not profile.marital_status:
        missing.append('Marital status')
    location = profile.location
    if not location or not (location.state or '').strip() or not (location.city or '').strip():
        missing.append('Location (state and city)')
    if not profile.religion or not (profile.religion.religion or '').strip():
        missing.append('Religion')
    if not profile.education or not (profile.education.highest_education or '').strip():
        missing.append('Education')
    return missing


async def _profile_stats(db: AsyncSession, profiles: list[Profile]) -> dict[str, dict]:
    ids = [profile.id for profile in profiles]
    if not ids:
        return {}
    stats = {profile_id: {'views': 0, 'interests': 0, 'pending': 0} for profile_id in ids}
    views = await db.execute(
        select(ProfileView.profile_id, func.coalesce(func.sum(ProfileView.view_count), 0))
        .where(ProfileView.profile_id.in_(ids))
        .group_by(ProfileView.profile_id)
    )
    for profile_id, count in views.all():
        if profile_id in stats:
            stats[profile_id]['views'] = int(count or 0)
    by_user = {profile.user_id: profile.id for profile in profiles}
    interests = await db.execute(
        select(Interest.receiver_id, Interest.status, func.count())
        .where(Interest.receiver_id.in_(list(by_user.keys())))
        .group_by(Interest.receiver_id, Interest.status)
    )
    for receiver_id, status, count in interests.all():
        profile_id = by_user.get(receiver_id)
        if profile_id is None:
            continue
        stats[profile_id]['interests'] += int(count or 0)
        if status == 'pending':
            stats[profile_id]['pending'] += int(count or 0)
    return stats


def partner_profile_card(profile: Profile, stats: dict | None = None) -> dict:
    stats = stats or {}
    photo = primary_photo(profile)
    return {
        'id': str(profile.id),
        'full_name': profile.full_name,
        'age': profile.age,
        'gender': profile.gender,
        'height_cm': profile.height_cm,
        'marital_status': profile.marital_status,
        'mother_tongue': profile.mother_tongue,
        'city': profile.location.city if profile.location else '',
        'state': profile.location.state if profile.location else '',
        'religion': profile.religion.religion if profile.religion else '',
        'community': profile.religion.community if profile.religion else '',
        'highest_education': profile.education.highest_education if profile.education else '',
        'occupation': profile.career.occupation if profile.career else '',
        'primary_photo': photo_urls(photo) if photo else None,
        'photo_count': len(profile.photos or []),
        'status': profile.status,
        'visibility': profile.visibility,
        'is_locked': profile.is_locked,
        'hide_contact': profile.hide_contact,
        'is_publicly_visible': profile.is_discoverable,
        'is_discoverable': profile.is_discoverable,
        'completion_percentage': profile.completion_percentage,
        'verified': profile.verification_status == 'verified',
        'verification_status': profile.verification_status,
        'profile_views': int(stats.get('views', 0)),
        'interests_received': int(stats.get('interests', 0)),
        'pending_interests': int(stats.get('pending', 0)),
        'created_at': profile.created_at.isoformat() if profile.created_at else None,
        'updated_at': profile.updated_at.isoformat() if profile.updated_at else None,
    }


async def partner_profile_payload(db: AsyncSession, partner: Partner, profile: Profile) -> dict:
    stats = (await _profile_stats(db, [profile])).get(profile.id, {})
    payload = own_payload(profile)
    payload.update(
        {
            'business_id': str(partner.id),
            'business_name': partner.business_name,
            'logo_url': partner_logo_url(partner),
            'is_publicly_visible': profile.is_discoverable,
            'profile_views': int(stats.get('views', 0)),
            'interests_received': int(stats.get('interests', 0)),
            'pending_interests': int(stats.get('pending', 0)),
            'missing_for_publish': required_missing(profile),
        }
    )
    return payload


# --------------------------------------------------------------------------- listing
async def list_partner_profiles(db: AsyncSession, partner: Partner, raw_params: dict) -> dict:
    page, page_size = _page_params(raw_params)
    query = profile_query().where(
        Profile.partner_id == partner.id,
        Profile.owner_type == 'partner',
        Profile.is_deleted.is_(False),
    )
    status = (raw_params.get('status') or '').strip().lower()
    if status in PROFILE_STATUSES:
        query = query.where(Profile.status == status)
    locked = (raw_params.get('locked') or '').strip().lower()
    if locked in ('true', '1'):
        query = query.where(Profile.is_locked.is_(True))
    elif locked in ('false', '0'):
        query = query.where(Profile.is_locked.is_(False))
    hide_contact = (raw_params.get('hide_contact') or '').strip().lower()
    if hide_contact in ('true', '1'):
        query = query.where(Profile.hide_contact.is_(True))
    elif hide_contact in ('false', '0'):
        query = query.where(Profile.hide_contact.is_(False))
    visibility = (raw_params.get('visibility') or '').strip().lower()
    if visibility in ('public', 'hidden'):
        query = query.where(Profile.visibility == visibility)
    has_photo = (raw_params.get('has_photo') or '').strip().lower()
    if has_photo in ('true', '1'):
        query = query.where(Profile.photos.any())
    elif has_photo in ('false', '0'):
        query = query.where(~Profile.photos.any())
    verified = (raw_params.get('verified') or '').strip().lower()
    if verified in ('true', '1'):
        query = query.where(Profile.verification_status == 'verified')
    elif verified in ('false', '0'):
        query = query.where(Profile.verification_status != 'verified')
    gender = (raw_params.get('gender') or '').strip().lower()
    if gender in ('male', 'female'):
        query = query.where(Profile.gender == gender)
    marital_status = (raw_params.get('marital_status') or '').strip().lower()
    if marital_status in ('never_married', 'divorced', 'widowed', 'awaiting_divorce'):
        query = query.where(Profile.marital_status == marital_status)

    def _int_param(name: str) -> int | None:
        raw = (raw_params.get(name) or '').strip()
        if not raw:
            return None
        try:
            return int(raw)
        except (TypeError, ValueError):
            return None

    min_age = _int_param('min_age')
    if min_age is not None and min_age > 0:
        query = query.where(Profile.date_of_birth <= years_ago(min_age))
    max_age = _int_param('max_age')
    if max_age is not None and max_age > 0:
        query = query.where(Profile.date_of_birth > years_ago(max_age + 1))
    min_height = _int_param('min_height_cm')
    if min_height is not None and min_height > 0:
        query = query.where(Profile.height_cm >= min_height)
    max_height = _int_param('max_height_cm')
    if max_height is not None and max_height > 0:
        query = query.where(Profile.height_cm <= max_height)

    religion = (raw_params.get('religion') or '').strip()
    if religion:
        query = query.where(Profile.religion.has(ProfileReligion.religion.ilike(religion)))
    community = (raw_params.get('community') or '').strip()
    if community:
        query = query.where(Profile.religion.has(ProfileReligion.community.ilike(f'%{community}%')))
    mother_tongue = (raw_params.get('mother_tongue') or '').strip()
    if mother_tongue:
        query = query.where(Profile.mother_tongue.ilike(mother_tongue))
    education = (raw_params.get('education') or '').strip()
    if education:
        query = query.where(Profile.education.has(EducationDetail.highest_education.ilike(f'%{education}%')))
    occupation = (raw_params.get('occupation') or '').strip()
    if occupation:
        query = query.where(Profile.career.has(CareerDetail.occupation.ilike(f'%{occupation}%')))
    state = (raw_params.get('state') or '').strip()
    if state:
        query = query.where(Profile.location.has(ProfileLocation.state.ilike(f'%{state}%')))
    city = (raw_params.get('city') or '').strip()
    if city:
        query = query.where(Profile.location.has(ProfileLocation.city.ilike(f'%{city}%')))

    text = (raw_params.get('query') or '').strip()
    if text:
        pattern = f'%{text}%'
        query = query.where(
            or_(
                Profile.full_name.ilike(pattern),
                Profile.location.has(ProfileLocation.city.ilike(pattern)),
                Profile.location.has(ProfileLocation.state.ilike(pattern)),
                Profile.religion.has(ProfileReligion.community.ilike(pattern)),
                Profile.career.has(CareerDetail.occupation.ilike(pattern)),
                Profile.education.has(EducationDetail.highest_education.ilike(pattern)),
            )
        )

    sort = (raw_params.get('sort') or 'recent').strip().lower()
    if sort == 'name':
        query = query.order_by(Profile.full_name.asc(), Profile.created_at.desc())
    elif sort == 'oldest':
        query = query.order_by(Profile.created_at.asc())
    elif sort == 'age_asc':
        query = query.order_by(Profile.date_of_birth.desc().nullslast(), Profile.created_at.desc())
    elif sort == 'age_desc':
        query = query.order_by(Profile.date_of_birth.asc().nullslast(), Profile.created_at.desc())
    else:
        query = query.order_by(Profile.updated_at.desc(), Profile.created_at.desc())

    total = await db.scalar(select(func.count()).select_from(query.subquery()))
    return_all = (raw_params.get('all') or '').strip().lower() in ('true', '1')
    if return_all:
        rows = await db.execute(query)
        profiles = list(rows.scalars().unique())
        meta = page_meta(1, max(1, len(profiles)), int(total or 0))
    else:
        rows = await db.execute(query.offset((page - 1) * page_size).limit(page_size))
        profiles = list(rows.scalars().unique())
        meta = page_meta(page, page_size, int(total or 0))
    stats = await _profile_stats(db, profiles)
    return {
        'data': [partner_profile_card(profile, stats.get(profile.id)) for profile in profiles],
        'meta': meta,
    }


# --------------------------------------------------------------------------- create / update
async def create_partner_profile(db: AsyncSession, partner: Partner, data: dict, ip_address: str | None = None) -> Profile:
    _, plan = await current_plan(db, partner)
    usage = await partner_usage(db, partner.id)
    if limit_blocked(plan.max_profiles, usage['total_profiles']):
        raise limit_error(
            plan,
            'max_profiles',
            plan.max_profiles,
            f'Your {plan.name} plan allows up to {plan.max_profiles} profiles. Upgrade your plan to add more.',
        )

    profile_id = uuid4()
    user = User(
        email=f'partner-profile-{profile_id}@{PARTNER_SERVICE_EMAIL_DOMAIN}',
        password_hash='',
        is_active=True,
    )
    db.add(user)
    await db.flush()

    profile = Profile(
        id=profile_id,
        user_id=user.id,
        partner_id=partner.id,
        owner_type='partner',
        status='draft',
        visibility='public',
        is_locked=False,
        hide_contact=True,
    )
    # Initialise relationships explicitly: async SQLAlchemy cannot lazy-load on a pending instance.
    profile.location = None
    profile.religion = None
    profile.education = None
    profile.career = None
    profile.family = None
    profile.lifestyle = None
    profile.preferences = None
    profile.photos = []
    ProfileService._apply(profile, data)
    db.add(profile)
    await db.flush()
    await ProfileService._apply_sections(db, profile, data)
    if profile.preferences is None:
        profile.preferences = PartnerPreference(profile_id=profile.id)
        db.add(profile.preferences)
    await db.flush()
    await ProfileService.recalculate(db, profile)

    add_activity(
        db,
        partner_id=partner.id,
        action='profile_created',
        description=f'Created draft profile for {profile.full_name.strip() or "Unnamed profile"}',
        entity_type='profile',
        entity_id=str(profile.id),
    )
    add_audit(
        db,
        partner_id=partner.id,
        action='partner.profile_created',
        entity_type='profile',
        entity_id=str(profile.id),
        ip_address=ip_address,
    )
    await db.commit()
    saved = await get_partner_profile(db, partner, profile.id)
    return saved


async def update_partner_profile(
    db: AsyncSession, partner: Partner, profile: Profile, data: dict, ip_address: str | None = None
) -> Profile:
    ProfileService._apply(profile, data)
    await ProfileService._apply_sections(db, profile, data)
    if profile.preferences is None:
        profile.preferences = PartnerPreference(profile_id=profile.id)
        db.add(profile.preferences)
    await db.flush()
    await ProfileService.recalculate(db, profile)
    if profile.status == 'active':
        missing = required_missing(profile)
        if missing:
            await db.rollback()
            raise DomainError(
                'profile_incomplete',
                'Published profiles must keep all required details. Unpublish the profile before clearing them.',
                400,
                details={'missing': missing},
            )
    add_activity(
        db,
        partner_id=partner.id,
        action='profile_updated',
        description=f'Updated profile {profile.full_name.strip() or "Unnamed profile"}',
        entity_type='profile',
        entity_id=str(profile.id),
    )
    add_audit(
        db,
        partner_id=partner.id,
        action='partner.profile_updated',
        entity_type='profile',
        entity_id=str(profile.id),
        ip_address=ip_address,
        details={'fields': sorted(key for key in data if key)},
    )
    await db.commit()
    await invalidate_profile(profile)
    return await get_partner_profile(db, partner, profile.id)


# --------------------------------------------------------------------------- lifecycle
async def publish_partner_profile(
    db: AsyncSession, partner: Partner, profile: Profile, ip_address: str | None = None
) -> Profile:
    if profile.status == 'active':
        return profile
    if profile.status == 'suspended':
        raise DomainError('profile_suspended', 'Suspended profiles cannot be published until moderation clears them.', 403)
    missing = required_missing(profile)
    if missing:
        raise DomainError(
            'profile_incomplete',
            'Complete the required details before publishing this profile.',
            400,
            details={'missing': missing},
        )
    _, plan = await current_plan(db, partner)
    usage = await partner_usage(db, partner.id)
    if limit_blocked(plan.max_active_profiles, usage['active_profiles']):
        raise limit_error(
            plan,
            'max_active_profiles',
            plan.max_active_profiles,
            f'Your {plan.name} plan allows {plan.max_active_profiles} active profiles. Unpublish one or upgrade your plan.',
        )
    profile.status = 'active'
    add_activity(
        db,
        partner_id=partner.id,
        action='profile_published',
        description=f'Published profile {profile.full_name or "Unnamed profile"}',
        entity_type='profile',
        entity_id=str(profile.id),
    )
    add_audit(
        db,
        partner_id=partner.id,
        action='partner.profile_published',
        entity_type='profile',
        entity_id=str(profile.id),
        ip_address=ip_address,
    )
    await db.commit()
    await invalidate_profile(profile)
    return await get_partner_profile(db, partner, profile.id)


async def unpublish_partner_profile(
    db: AsyncSession, partner: Partner, profile: Profile, ip_address: str | None = None
) -> Profile:
    if profile.status in ('draft', 'unpublished'):
        return profile
    if profile.status == 'suspended':
        raise DomainError('profile_suspended', 'Suspended profiles can only be changed by moderation.', 403)
    profile.status = 'unpublished'
    add_activity(
        db,
        partner_id=partner.id,
        action='profile_unpublished',
        description=f'Unpublished profile {profile.full_name or "Unnamed profile"}',
        entity_type='profile',
        entity_id=str(profile.id),
    )
    add_audit(
        db,
        partner_id=partner.id,
        action='partner.profile_unpublished',
        entity_type='profile',
        entity_id=str(profile.id),
        ip_address=ip_address,
    )
    await db.commit()
    await invalidate_profile(profile)
    return await get_partner_profile(db, partner, profile.id)


async def lock_partner_profile(
    db: AsyncSession, partner: Partner, profile: Profile, ip_address: str | None = None
) -> Profile:
    if profile.is_locked:
        return profile
    profile.is_locked = True
    add_activity(
        db,
        partner_id=partner.id,
        action='profile_locked',
        description=f'Locked profile {profile.full_name or "Unnamed profile"} — hidden from discovery',
        entity_type='profile',
        entity_id=str(profile.id),
    )
    add_audit(
        db,
        partner_id=partner.id,
        action='partner.profile_locked',
        entity_type='profile',
        entity_id=str(profile.id),
        ip_address=ip_address,
    )
    await db.commit()
    await invalidate_profile(profile)
    return await get_partner_profile(db, partner, profile.id)


async def unlock_partner_profile(
    db: AsyncSession, partner: Partner, profile: Profile, ip_address: str | None = None
) -> Profile:
    if not profile.is_locked:
        return profile
    profile.is_locked = False
    add_activity(
        db,
        partner_id=partner.id,
        action='profile_unlocked',
        description=f'Unlocked profile {profile.full_name or "Unnamed profile"}',
        entity_type='profile',
        entity_id=str(profile.id),
    )
    add_audit(
        db,
        partner_id=partner.id,
        action='partner.profile_unlocked',
        entity_type='profile',
        entity_id=str(profile.id),
        ip_address=ip_address,
    )
    await db.commit()
    await invalidate_profile(profile)
    return await get_partner_profile(db, partner, profile.id)


async def delete_partner_profile(
    db: AsyncSession, partner: Partner, profile: Profile, ip_address: str | None = None
) -> None:
    name = profile.full_name or 'Unnamed profile'
    profile.is_deleted = True
    profile.deleted_at = utcnow()
    profile.status = 'draft'
    user = await db.get(User, profile.user_id)
    if user:
        user.is_active = False
    add_activity(
        db,
        partner_id=partner.id,
        action='profile_deleted',
        description=f'Deleted profile {name}',
        entity_type='profile',
        entity_id=str(profile.id),
    )
    add_audit(
        db,
        partner_id=partner.id,
        action='partner.profile_deleted',
        entity_type='profile',
        entity_id=str(profile.id),
        ip_address=ip_address,
    )
    await db.commit()
    await invalidate_profile(profile)


# --------------------------------------------------------------------------- photos
def _owned_photo(profile: Profile, photo_id):
    for photo in profile.photos:
        if str(photo.id) == str(photo_id):
            return photo
    raise NotFoundError('Photo not found')


async def upload_partner_photo(
    db: AsyncSession, partner: Partner, profile: Profile, upload: UploadFile, ip_address: str | None = None
) -> dict:
    photo = await PhotoService.upload(db, profile.user_id, upload, False)
    if photo.moderation_status != 'approved':
        # Partner-managed profiles are curated directly by the business; validated uploads go live.
        photo.moderation_status = 'approved'
    add_audit(
        db,
        partner_id=partner.id,
        action='partner.profile_photo_uploaded',
        entity_type='profile',
        entity_id=str(profile.id),
        ip_address=ip_address,
        details={'photo_id': str(photo.id)},
    )
    add_activity(
        db,
        partner_id=partner.id,
        action='photo_uploaded',
        description=f'Added a photo to {profile.full_name or "Unnamed profile"}',
        entity_type='profile',
        entity_id=str(profile.id),
    )
    await db.commit()
    await invalidate_profile(profile)
    return photo_urls(photo)


async def update_partner_photo(
    db: AsyncSession,
    partner: Partner,
    profile: Profile,
    photo_id,
    *,
    is_primary: bool | None = None,
    is_private: bool | None = None,
    ip_address: str | None = None,
) -> dict:
    _owned_photo(profile, photo_id)
    photo = await PhotoService.update(db, profile.user_id, photo_id, is_primary=is_primary, is_private=is_private)
    add_audit(
        db,
        partner_id=partner.id,
        action='partner.profile_photo_updated',
        entity_type='profile',
        entity_id=str(profile.id),
        ip_address=ip_address,
        details={'photo_id': str(photo_id), 'is_primary': is_primary, 'is_private': is_private},
    )
    await db.commit()
    return photo_urls(photo)


async def delete_partner_photo(
    db: AsyncSession, partner: Partner, profile: Profile, photo_id, ip_address: str | None = None
) -> None:
    _owned_photo(profile, photo_id)
    await PhotoService.delete(db, profile.user_id, photo_id)
    add_audit(
        db,
        partner_id=partner.id,
        action='partner.profile_photo_deleted',
        entity_type='profile',
        entity_id=str(profile.id),
        ip_address=ip_address,
        details={'photo_id': str(photo_id)},
    )
    add_activity(
        db,
        partner_id=partner.id,
        action='photo_deleted',
        description=f'Removed a photo from {profile.full_name or "Unnamed profile"}',
        entity_type='profile',
        entity_id=str(profile.id),
    )
    await db.commit()


# --------------------------------------------------------------------------- interests / enquiries
async def list_partner_interests(db: AsyncSession, partner: Partner, raw_params: dict) -> dict:
    page, page_size = _page_params(raw_params, default_size=10)
    query = (
        select(Interest, Profile)
        .join(Profile, Profile.user_id == Interest.receiver_id)
        .options(*[selectinload(relation) for relation in PROFILE_RELATIONS])
        .where(Profile.partner_id == partner.id, Profile.owner_type == 'partner', Profile.is_deleted.is_(False))
    )
    status = (raw_params.get('status') or '').strip().lower()
    if status in ('pending', 'accepted', 'declined', 'withdrawn'):
        query = query.where(Interest.status == status)
    if raw_params.get('profile_id'):
        try:
            query = query.where(Profile.id == UUID(str(raw_params['profile_id'])))
        except ValueError:
            raise DomainError('invalid_profile', 'Invalid profile filter.', 422) from None
    total = await db.scalar(select(func.count()).select_from(query.subquery()))
    rows = (await db.execute(query.order_by(Interest.created_at.desc()).offset((page - 1) * page_size).limit(page_size))).all()

    sender_ids = list({interest.sender_id for interest, _ in rows})
    sender_profiles: dict = {}
    if sender_ids:
        sender_rows = await db.execute(profile_query().where(Profile.user_id.in_(sender_ids)))
        sender_profiles = {profile.user_id: profile for profile in sender_rows.scalars().unique()}

    serialized_by_viewer: dict[tuple, dict] = {}
    for interest, receiver_profile in rows:
        sender_profile = sender_profiles.get(interest.sender_id)
        if sender_profile is None:
            continue
        cache_key = (receiver_profile.user_id, sender_profile.user_id)
        if cache_key not in serialized_by_viewer:
            serialized = await serialize_profiles(db, receiver_profile.user_id, [sender_profile])
            serialized_by_viewer[cache_key] = serialized[0] if serialized else {}

    items = []
    for interest, receiver_profile in rows:
        sender_profile = sender_profiles.get(interest.sender_id)
        cache_key = (receiver_profile.user_id, interest.sender_id)
        receiver_photo = primary_photo(receiver_profile)
        items.append(
            {
                'id': str(interest.id),
                'status': interest.status,
                'message': interest.message,
                'created_at': interest.created_at.isoformat() if interest.created_at else None,
                'responded_at': interest.responded_at.isoformat() if interest.responded_at else None,
                'profile_id': str(receiver_profile.id),
                'profile': {
                    'id': str(receiver_profile.id),
                    'full_name': receiver_profile.full_name,
                    'primary_photo': photo_urls(receiver_photo) if receiver_photo else None,
                },
                'sender_profile_id': str(sender_profile.id) if sender_profile else None,
                'sender': serialized_by_viewer.get(cache_key),
            }
        )
    return {'data': items, 'meta': page_meta(page, page_size, int(total or 0))}


async def respond_partner_interest(
    db: AsyncSession, partner: Partner, interest_id, action: str, ip_address: str | None = None
) -> dict:
    from app.domains.interests.service import InterestService

    try:
        key = interest_id if isinstance(interest_id, UUID) else UUID(str(interest_id))
    except (TypeError, ValueError) as exc:
        raise NotFoundError('Enquiry not found') from exc
    row = (
        await db.execute(
            select(Interest, Profile)
            .join(Profile, Profile.user_id == Interest.receiver_id)
            .where(
                Interest.id == key,
                Profile.partner_id == partner.id,
                Profile.owner_type == 'partner',
                Profile.is_deleted.is_(False),
            )
        )
    ).first()
    if not row:
        raise NotFoundError('Enquiry not found')
    interest, receiver_profile = row
    updated, _conversation_id = await InterestService.respond(db, interest.receiver_id, interest.id, action)
    add_audit(
        db,
        partner_id=partner.id,
        action=f'partner.enquiry_{action}ed',
        entity_type='interest',
        entity_id=str(interest.id),
        ip_address=ip_address,
        details={'profile_id': str(receiver_profile.id)},
    )
    add_activity(
        db,
        partner_id=partner.id,
        action=f'enquiry_{action}ed',
        description=(
            f'{"Accepted" if action == "accept" else "Declined"} enquiry for {receiver_profile.full_name or "Unnamed profile"}'
        ),
        entity_type='interest',
        entity_id=str(interest.id),
    )
    await db.commit()
    return {'id': str(updated.id), 'status': updated.status}
