from datetime import date

from sqlalchemy import delete, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.domains.partners.common import partner_logo_url
from app.domains.profiles.service import PROFILE_RELATIONS
from app.infrastructure.cache.redis import cache, filter_hash
from app.infrastructure.database.models import (
    Block,
    CareerDetail,
    EducationDetail,
    Favorite,
    Interest,
    MatchRecommendation,
    Partner,
    Profile,
    ProfileLocation,
    ProfileReligion,
    ProfileView,
    User,
    utcnow,
)
from app.infrastructure.storage.service import object_url

FILTER_KEYS = {
    'gender',
    'min_age',
    'max_age',
    'min_height_cm',
    'max_height_cm',
    'religion',
    'community',
    'mother_tongue',
    'education',
    'occupation',
    'marital_status',
    'state',
    'city',
    'min_income',
    'query',
    'verified',
    'sort',
}


def photo_urls(photo) -> dict:
    return {
        'id': str(photo.id),
        'url': object_url(photo.medium_key or photo.object_key),
        'thumbnail_url': object_url(photo.thumbnail_key or photo.object_key),
        'is_primary': photo.is_primary,
        'is_private': photo.is_private,
        'moderation_status': photo.moderation_status,
    }


def years_ago(years: int) -> date:
    today = date.today()
    try:
        return today.replace(year=today.year - years)
    except ValueError:
        return today.replace(year=today.year - years, day=28)


def normalize_params(params: dict) -> dict:
    normalized = {key: params.get(key) for key in FILTER_KEYS if params.get(key) not in (None, '')}
    try:
        page = max(1, int(params.get('page', 1)))
    except (TypeError, ValueError):
        page = 1
    try:
        page_size = min(50, max(1, int(params.get('page_size', 20))))
    except (TypeError, ValueError):
        page_size = 20
    return {**normalized, 'page': page, 'page_size': page_size}


def base_candidates(viewer_id):
    blocked = select(Block.blocked_id).where(Block.blocker_id == viewer_id)
    blocked_by = select(Block.blocker_id).where(Block.blocked_id == viewer_id)
    declined_senders = select(Interest.sender_id).where(
        Interest.receiver_id == viewer_id, Interest.status == 'declined'
    )
    declined_receivers = select(Interest.receiver_id).where(
        Interest.sender_id == viewer_id, Interest.status == 'declined'
    )
    return (
        select(Profile)
        .join(User, Profile.user_id == User.id)
        .options(*[selectinload(relation) for relation in PROFILE_RELATIONS])
        .where(
            Profile.status == 'active',
            Profile.visibility == 'public',
            Profile.is_deleted.is_(False),
            # Locked profiles stay out of discovery until unlocked by their owner.
            Profile.is_locked.is_(False),
            # Partner-managed profiles belong to an active partner business.
            or_(
                Profile.owner_type != 'partner',
                Profile.partner_id.in_(select(Partner.id).where(Partner.is_active.is_(True))),
            ),
            User.is_active.is_(True),
            Profile.user_id != viewer_id,
            Profile.user_id.not_in(blocked),
            Profile.user_id.not_in(blocked_by),
            Profile.user_id.not_in(declined_senders),
            Profile.user_id.not_in(declined_receivers),
        )
    )


def apply_filters(query, viewer_profile: Profile | None, params: dict):
    gender = params.get('gender')
    if not gender and viewer_profile and viewer_profile.gender:
        gender = 'female' if viewer_profile.gender == 'male' else 'male'
    if gender:
        query = query.where(Profile.gender == gender)
    if params.get('min_age'):
        query = query.where(Profile.date_of_birth <= years_ago(int(params['min_age'])))
    if params.get('max_age'):
        query = query.where(Profile.date_of_birth > years_ago(int(params['max_age']) + 1))
    if params.get('min_height_cm'):
        query = query.where(Profile.height_cm >= int(params['min_height_cm']))
    if params.get('max_height_cm'):
        query = query.where(Profile.height_cm <= int(params['max_height_cm']))
    if params.get('religion'):
        query = query.where(Profile.religion.has(religion=params['religion']))
    if params.get('community'):
        query = query.where(Profile.religion.has(community=params['community']))
    if params.get('mother_tongue'):
        query = query.where(Profile.mother_tongue.ilike(params['mother_tongue']))
    if params.get('education'):
        query = query.where(Profile.education.has(highest_education=params['education']))
    if params.get('occupation'):
        query = query.where(Profile.career.has(occupation=params['occupation']))
    if params.get('marital_status'):
        query = query.where(Profile.marital_status == params['marital_status'])
    if params.get('state'):
        query = query.where(Profile.location.has(state=params['state']))
    if params.get('city'):
        query = query.where(Profile.location.has(city=params['city']))
    if params.get('min_income'):
        query = query.where(Profile.career.has(CareerDetail.annual_income_max >= int(params['min_income'])))
    if params.get('verified') in ('true', '1'):
        query = query.where(Profile.verification_status == 'verified')
    if params.get('query'):
        text = f'%{params["query"].strip()}%'
        query = query.where(
            or_(
                Profile.full_name.ilike(text),
                Profile.location.has(ProfileLocation.city.ilike(text)),
                Profile.location.has(ProfileLocation.state.ilike(text)),
                Profile.religion.has(ProfileReligion.community.ilike(text)),
                Profile.career.has(CareerDetail.occupation.ilike(text)),
                Profile.education.has(EducationDetail.highest_education.ilike(text)),
            )
        )
    sort = params.get('sort', 'recent')
    if sort == 'age_asc':
        return query.order_by(Profile.date_of_birth.desc(), Profile.created_at.desc())
    if sort == 'age_desc':
        return query.order_by(Profile.date_of_birth, Profile.created_at.desc())
    if sort == 'income_desc':
        income = (
            select(CareerDetail.annual_income_max)
            .where(CareerDetail.profile_id == Profile.id)
            .scalar_subquery()
        )
        return query.order_by(income.desc().nulls_last(), Profile.created_at.desc())
    return query.order_by(Profile.created_at.desc())


async def interest_map(db: AsyncSession, viewer_id, profiles: list[Profile]) -> dict:
    user_ids = [profile.user_id for profile in profiles]
    if not user_ids:
        return {}
    result = await db.execute(
        select(Interest).where(
            or_(
                (Interest.sender_id == viewer_id) & Interest.receiver_id.in_(user_ids),
                (Interest.receiver_id == viewer_id) & Interest.sender_id.in_(user_ids),
            )
        )
    )
    mapped = {}
    for interest in result.scalars():
        sent = interest.sender_id == viewer_id
        mapped[interest.receiver_id if sent else interest.sender_id] = {
            'id': str(interest.id),
            'status': interest.status,
            'direction': 'sent' if sent else 'received',
        }
    return mapped


async def serialize_profiles(db: AsyncSession, viewer_id, profiles: list[Profile]) -> list[dict]:
    shortlist_ids = set(
        (
            await db.execute(
                select(Favorite.profile_id).where(
                    Favorite.user_id == viewer_id,
                    Favorite.profile_id.in_([p.id for p in profiles]),
                )
            )
        ).scalars()
    )
    interests = await interest_map(db, viewer_id, profiles)
    partner_ids = {profile.partner_id for profile in profiles if profile.partner_id}
    partners_by_id = {}
    if partner_ids:
        partner_rows = await db.execute(select(Partner).where(Partner.id.in_(partner_ids)))
        partners_by_id = {partner.id: partner for partner in partner_rows.scalars()}
    output = []
    for profile in profiles:
        photos = [photo for photo in profile.photos if photo.moderation_status == 'approved' and not photo.is_private]
        primary = next((photo for photo in photos if photo.is_primary), photos[0] if photos else None)
        business = (
            partners_by_id.get(profile.partner_id) if profile.owner_type == 'partner' and profile.partner_id else None
        )
        output.append(
            {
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
                'primary_photo': photo_urls(primary) if primary else None,
                'photos_private': profile.photos_private,
                'is_shortlisted': profile.id in shortlist_ids,
                'interest_status': interests.get(profile.user_id),
                'verified': profile.verification_status == 'verified',
                'is_partner_profile': profile.owner_type == 'partner',
                'business': (
                    {
                        'id': str(business.id),
                        'business_name': business.business_name,
                        'logo_url': partner_logo_url(business),
                        'verified': business.verification_status == 'verified',
                    }
                    if business
                    else None
                ),
            }
        )
    return output


async def paginated_payload(db: AsyncSession, viewer_id, query, params: dict) -> dict:
    total = await db.scalar(select(func.count()).select_from(query.subquery()))
    result = await db.execute(query.offset((params['page'] - 1) * params['page_size']).limit(params['page_size']))
    profiles = list(result.scalars().unique())
    from app.shared.responses import page_meta

    return {
        'data': await serialize_profiles(db, viewer_id, profiles),
        'meta': page_meta(params['page'], params['page_size'], total or 0),
    }


class DiscoveryService:
    @staticmethod
    async def discover(db: AsyncSession, viewer: User, raw_params: dict) -> dict:
        params = normalize_params(raw_params)
        namespace = f'discovery:{viewer.id}'
        # The global namespace version lets partner profile changes flush every member's feed cache.
        key = (
            f'discovery:{viewer.id}:{filter_hash(params)}:v{await cache.namespace_version(namespace)}:'
            f'g{await cache.namespace_version("discovery:global")}:p{params["page"]}:s{params["page_size"]}'
        )
        return await cache.get_or_set_json(
            key,
            lambda: paginated_payload(
                db, viewer.id, apply_filters(base_candidates(viewer.id), viewer.profile, params), params
            ),
            180,
        )

    @staticmethod
    async def recently_viewed(db: AsyncSession, viewer: User, raw_params: dict) -> dict:
        params = normalize_params(raw_params)
        query = (
            select(ProfileView)
            .where(ProfileView.viewer_id == viewer.id, ProfileView.profile_id.in_(base_candidates(viewer.id).with_only_columns(Profile.id)))
            .order_by(ProfileView.last_viewed_at.desc())
        )
        total = await db.scalar(select(func.count()).select_from(query.subquery()))
        views = (await db.execute(query.offset((params['page'] - 1) * params['page_size']).limit(params['page_size']))).scalars().all()
        profile_ids = [view.profile_id for view in views]
        profiles = []
        if profile_ids:
            from app.domains.profiles.service import profile_query

            result = await db.execute(profile_query().where(Profile.id.in_(profile_ids)))
            by_id = {profile.id: profile for profile in result.scalars()}
            profiles = [by_id[profile_id] for profile_id in profile_ids if profile_id in by_id]
        from app.shared.responses import page_meta

        return {
            'data': await serialize_profiles(db, viewer.id, profiles),
            'meta': page_meta(params['page'], params['page_size'], total or 0),
        }


def preference_params(viewer_profile: Profile | None) -> dict:
    preferences = viewer_profile.preferences if viewer_profile else None
    if not preferences:
        return {}
    return {
        'min_age': preferences.min_age,
        'max_age': preferences.max_age,
        'min_height_cm': preferences.min_height_cm,
        'max_height_cm': preferences.max_height_cm,
    }


def apply_multiselect_preferences(query, viewer_profile: Profile | None):
    preferences = viewer_profile.preferences if viewer_profile else None
    if not preferences:
        return query
    mapping = [
        (preferences.religions, Profile.religion, ProfileReligion.religion),
        (preferences.communities, Profile.religion, ProfileReligion.community),
        (preferences.mother_tongues, None, Profile.mother_tongue),
        (preferences.educations, Profile.education, EducationDetail.highest_education),
        (preferences.occupations, Profile.career, CareerDetail.occupation),
        (preferences.marital_statuses, None, Profile.marital_status),
        (preferences.states, Profile.location, ProfileLocation.state),
        (preferences.cities, Profile.location, ProfileLocation.city),
    ]
    for values, relation, column in mapping:
        if values:
            query = query.where(column.in_(values) if relation is None else relation.has(column.in_(values)))
    if preferences.min_income:
        query = query.where(Profile.career.has(CareerDetail.annual_income_max >= preferences.min_income))
    if preferences.max_income:
        query = query.where(Profile.career.has(CareerDetail.annual_income_min <= preferences.max_income))
    return query


def score_candidate(viewer_profile: Profile | None, candidate: Profile) -> tuple[float, list[str]]:
    preferences = viewer_profile.preferences if viewer_profile else None
    score = 50.0
    reasons: list[str] = []
    age = candidate.age
    if preferences and age is not None and preferences.min_age <= age <= preferences.max_age:
        score += 10
        reasons.append('Within your preferred age range')
    if preferences:
        comparisons = [
            (preferences.religions, candidate.religion.religion if candidate.religion else '', 'Same religion', 8),
            (preferences.communities, candidate.religion.community if candidate.religion else '', 'Same community', 10),
            (preferences.mother_tongues, candidate.mother_tongue, 'Same mother tongue', 8),
            (preferences.educations, candidate.education.highest_education if candidate.education else '', 'Preferred education', 5),
            (preferences.states, candidate.location.state if candidate.location else '', 'Preferred state', 5),
            (preferences.cities, candidate.location.city if candidate.location else '', 'Same city', 4),
        ]
        for choices, value, reason, points in comparisons:
            if choices and value and value in choices:
                score += points
                reasons.append(reason)
    if candidate.completion_percentage >= 80:
        score += 5
        reasons.append('Detailed profile')
    if any(photo.moderation_status == 'approved' for photo in candidate.photos):
        score += 5
    return min(100.0, round(score, 2)), reasons


class MatchService:
    @staticmethod
    async def recommended(db: AsyncSession, viewer: User) -> dict:
        namespace = f'matches:{viewer.id}'
        key = (
            f'matches:{viewer.id}:v{await cache.namespace_version(namespace)}:'
            f'g{await cache.namespace_version("matches:global")}'
        )
        return await cache.get_or_set_json(key, lambda: MatchService._compute(db, viewer.id), 600)

    @staticmethod
    async def _compute(db: AsyncSession, viewer_id) -> dict:
        from app.domains.profiles.service import profile_query

        viewer_profile = (
            await db.execute(profile_query().where(Profile.user_id == viewer_id))
        ).scalar_one_or_none()
        query = apply_filters(base_candidates(viewer_id), viewer_profile, preference_params(viewer_profile))
        query = apply_multiselect_preferences(query, viewer_profile)
        candidates = list((await db.execute(query.limit(150))).scalars().unique())
        scored = [(score_candidate(viewer_profile, candidate), candidate) for candidate in candidates]
        scored.sort(key=lambda item: (-item[0][0], -item[1].created_at.timestamp()))
        top = scored[:20]
        await db.execute(delete(MatchRecommendation).where(MatchRecommendation.user_id == viewer_id))
        for (score, reasons), profile in top:
            db.add(MatchRecommendation(user_id=viewer_id, profile_id=profile.id, score=score, reasons=reasons))
        await db.commit()
        serialized = await serialize_profiles(db, viewer_id, [profile for _, profile in top])
        for item, ((score, reasons), _) in zip(serialized, top, strict=True):
            item['match_score'] = score
            item['match_reasons'] = reasons
        return {'data': serialized, 'meta': {'total': len(serialized), 'generated_at': date.today().isoformat()}}


class ProfileViewService:
    @staticmethod
    async def record(db: AsyncSession, viewer_id, profile: Profile) -> None:
        if viewer_id == profile.user_id:
            return
        view = (
            await db.execute(select(ProfileView).where(ProfileView.viewer_id == viewer_id, ProfileView.profile_id == profile.id))
        ).scalar_one_or_none()
        if not view:
            view = ProfileView(viewer_id=viewer_id, profile_id=profile.id)
            db.add(view)
        else:
            view.view_count += 1
            view.last_viewed_at = utcnow()
        await db.commit()
