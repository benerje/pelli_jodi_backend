from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.exceptions import DomainError, NotFoundError
from app.infrastructure.cache.redis import cache
from app.infrastructure.database.models import (
    Block,
    CareerDetail,
    EducationDetail,
    FamilyDetail,
    Interest,
    LifestyleDetail,
    PartnerPreference,
    Profile,
    ProfileLocation,
    ProfileReligion,
)

PROFILE_RELATIONS = (
    Profile.location,
    Profile.religion,
    Profile.education,
    Profile.career,
    Profile.family,
    Profile.lifestyle,
    Profile.preferences,
    Profile.photos,
)

PROFILE_FIELDS = {
    'full_name',
    'profile_for',
    'gender',
    'date_of_birth',
    'height_cm',
    'marital_status',
    'mother_tongue',
    'about',
    'visibility',
    'photos_private',
    'show_income',
    # Partner-managed profile fields (ignored by the member-facing ProfileWrite schema).
    'contact_number',
    'whatsapp_number',
    'hide_contact',
    'family_location',
    'horoscope_notes',
}
SECTIONS = {
    'location': (ProfileLocation, {'country', 'state', 'city'}),
    'religion': (
        ProfileReligion,
        {'religion', 'community', 'sub_community', 'gothram', 'raasi', 'star', 'manglik_status'},
    ),
    'education': (EducationDetail, {'highest_education', 'field_of_study', 'institution'}),
    'occupation': (CareerDetail, {'occupation', 'employer', 'employment_type', 'annual_income_min', 'annual_income_max', 'currency'}),
    'family': (FamilyDetail, {'family_type', 'family_status', 'father_occupation', 'mother_occupation', 'brothers', 'sisters'}),
    'lifestyle': (LifestyleDetail, {'diet', 'smoking', 'drinking', 'exercise'}),
    'preferences': (
        PartnerPreference,
        {
            'min_age',
            'max_age',
            'min_height_cm',
            'max_height_cm',
            'min_income',
            'max_income',
            'religions',
            'communities',
            'mother_tongues',
            'educations',
            'occupations',
            'marital_statuses',
            'states',
            'cities',
        },
    ),
}


def profile_query():
    return select(Profile).options(*[selectinload(relation) for relation in PROFILE_RELATIONS])


async def get_own_profile(db: AsyncSession, user_id) -> Profile | None:
    result = await db.execute(profile_query().where(Profile.user_id == user_id, Profile.is_deleted.is_(False)))
    return result.scalar_one_or_none()


async def invalidate_profile(profile: Profile) -> None:
    await cache.delete(f'profile:{profile.id}')
    await cache.bump_namespace(f'discovery:{profile.user_id}')
    await cache.bump_namespace(f'matches:{profile.user_id}')
    if profile.owner_type == 'partner':
        # Partner-managed profiles surface in every member's discovery/recommendations feed.
        await cache.bump_namespace('discovery:global')
        await cache.bump_namespace('matches:global')


class ProfileService:
    @staticmethod
    def _apply(profile: Profile, data: dict) -> None:
        for field in PROFILE_FIELDS & data.keys():
            setattr(profile, field, data[field])

    @staticmethod
    async def _apply_sections(db: AsyncSession, profile: Profile, data: dict) -> None:
        for section, values in data.items():
            if section not in SECTIONS or not isinstance(values, dict):
                continue
            model, allowed = SECTIONS[section]
            attribute = 'career' if section == 'occupation' else section
            instance = getattr(profile, attribute)
            if instance is None:
                instance = model(profile_id=profile.id)
                db.add(instance)
                setattr(profile, attribute, instance)
            for field in allowed & values.keys():
                setattr(instance, field, values[field])

    @staticmethod
    async def create(db: AsyncSession, user_id, data: dict) -> Profile:
        existing = await get_own_profile(db, user_id)
        if existing:
            raise DomainError('profile_exists', 'A profile already exists for this account.')
        profile = Profile(user_id=user_id)
        # Keep every relationship loaded for the new instance: async SQLAlchemy cannot lazy-load.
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
        profile.preferences = PartnerPreference(profile_id=profile.id)
        db.add(profile.preferences)
        await ProfileService._apply_sections(db, profile, data)
        await ProfileService.recalculate(db, profile)
        await db.commit()
        await invalidate_profile(profile)
        saved = await get_own_profile(db, user_id)
        if not saved:
            raise DomainError('profile_not_found', 'Profile not found.', 404)
        return saved

    @staticmethod
    async def update(db: AsyncSession, profile: Profile, data: dict) -> Profile:
        ProfileService._apply(profile, data)
        await ProfileService._apply_sections(db, profile, data)
        await ProfileService.recalculate(db, profile)
        await db.commit()
        await invalidate_profile(profile)
        saved = await get_own_profile(db, profile.user_id)
        if not saved:
            raise DomainError('profile_not_found', 'Profile not found.', 404)
        return saved

    @staticmethod
    def completion(profile: Profile) -> tuple[int, list[str]]:
        score = 0
        missing: list[str] = []
        basics = ['full_name', 'profile_for', 'gender', 'date_of_birth', 'height_cm', 'marital_status', 'mother_tongue']
        basic_score = sum(4 for field in basics if getattr(profile, field))
        score += min(28, basic_score)
        if basic_score < len(basics) * 4:
            missing.append('basic_details')
        if profile.about:
            score += 4
        else:
            missing.append('about')
        section_requirements = {
            'location': (['state', 'city'], 12),
            'religion': (['religion', 'community'], 12),
            'education': (['highest_education'], 10),
            'career': (['occupation'], 10),
            'family': (['family_type'], 6),
            'preferences': (['min_age', 'max_age'], 10),
        }
        for section, (fields, points) in section_requirements.items():
            instance = getattr(profile, section)
            if instance and all(getattr(instance, field) for field in fields):
                score += points
            else:
                missing.append(section)
        if any(photo.moderation_status == 'approved' for photo in profile.photos):
            score += 8
        else:
            missing.append('photo')
        return min(100, score), missing

    @staticmethod
    async def recalculate(db: AsyncSession, profile: Profile) -> None:
        percentage, _ = ProfileService.completion(profile)
        profile.completion_percentage = percentage
        required_complete = all(
            [
                profile.full_name,
                profile.gender,
                profile.date_of_birth,
                profile.marital_status,
                profile.age is not None and profile.age >= 18,
                profile.location and profile.location.state and profile.location.city,
                profile.religion and profile.religion.community,
                profile.education and profile.education.highest_education,
            ]
        )
        # Partner-managed profiles only go live through the explicit publish action; saving a
        # draft must never flip their status behind the partner's back.
        if profile.status != 'suspended' and profile.owner_type != 'partner':
            profile.status = 'active' if required_complete else 'draft'
        await db.flush()

    @staticmethod
    def onboarding_status(profile: Profile) -> dict:
        percentage, missing = ProfileService.completion(profile)
        return {
            'status': profile.status,
            'completion_percentage': percentage,
            'missing_sections': missing,
            'next_step': missing[0] if missing else None,
            'can_resume': profile.status == 'draft',
        }


async def can_view_profile(db: AsyncSession, viewer_id, profile: Profile) -> bool:
    if profile.user_id == viewer_id:
        return True
    # Locked partner profiles are hidden from public discovery, block new interests and hide
    # contact details until the partner unlocks them again.
    if not profile.is_discoverable:
        return False
    if profile.owner_type == 'partner':
        from app.infrastructure.database.models import Partner

        partner = await db.get(Partner, profile.partner_id) if profile.partner_id else None
        if not partner or not partner.is_active:
            return False
    result = await db.execute(
        select(Block).where(
            Block.blocker_id.in_([viewer_id, profile.user_id]),
            Block.blocked_id.in_([viewer_id, profile.user_id]),
        )
    )
    return result.first() is None


async def get_visible_profile(db: AsyncSession, viewer_id, profile_id) -> Profile:
    result = await db.execute(profile_query().where(Profile.id == profile_id, Profile.is_deleted.is_(False)))
    profile = result.scalar_one_or_none()
    if not profile or not await can_view_profile(db, viewer_id, profile):
        raise NotFoundError('Profile not found')
    return profile


async def can_view_private_photos(db: AsyncSession, viewer_id, profile: Profile) -> bool:
    if profile.user_id == viewer_id or not profile.photos_private:
        return True
    result = await db.execute(
        select(Interest).where(
            Interest.status == 'accepted',
            Interest.sender_id.in_([viewer_id, profile.user_id]),
            Interest.receiver_id.in_([viewer_id, profile.user_id]),
        )
    )
    return result.first() is not None


def visible_photos(viewer_id, profile: Profile, allowed_private: bool) -> list:
    if profile.user_id == viewer_id:
        return list(profile.photos)
    return [
        photo
        for photo in profile.photos
        if photo.moderation_status == 'approved' and (allowed_private or not photo.is_private)
    ]
