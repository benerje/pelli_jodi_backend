from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import DomainError
from app.domains.matching.service import normalize_params, serialize_profiles
from app.domains.profiles.service import can_view_profile, profile_query
from app.infrastructure.cache.redis import cache
from app.infrastructure.database.models import Favorite, Profile


class FavoriteService:
    @staticmethod
    async def add(db: AsyncSession, user_id, profile: Profile) -> Favorite:
        if profile.user_id == user_id or not await can_view_profile(db, user_id, profile):
            raise DomainError('profile_not_found', 'Profile not found.', 404)
        favorite = (
            await db.execute(select(Favorite).where(Favorite.user_id == user_id, Favorite.profile_id == profile.id))
        ).scalar_one_or_none()
        if not favorite:
            favorite = Favorite(user_id=user_id, profile_id=profile.id)
            db.add(favorite)
            await db.flush()
        await cache.bump_namespace(f'dashboard:{user_id}')
        await cache.bump_namespace(f'discovery:{user_id}')
        await cache.bump_namespace(f'matches:{user_id}')
        await db.commit()
        return favorite

    @staticmethod
    async def remove(db: AsyncSession, user_id, favorite_id: UUID | str) -> None:
        favorite = await db.get(Favorite, favorite_id)
        if favorite and favorite.user_id == user_id:
            await db.delete(favorite)
            await cache.bump_namespace(f'dashboard:{user_id}')
            await cache.bump_namespace(f'discovery:{user_id}')
            await cache.bump_namespace(f'matches:{user_id}')
            await db.commit()

    @staticmethod
    async def toggle(db: AsyncSession, user_id, profile_id) -> dict:
        profile = await db.get(Profile, profile_id)
        if (
            not profile
            or profile.is_deleted
            or profile.user_id == user_id
            or not await can_view_profile(db, user_id, profile)
        ):
            raise DomainError('profile_not_found', 'Profile not found.', 404)
        favorite = (
            await db.execute(select(Favorite).where(Favorite.user_id == user_id, Favorite.profile_id == profile.id))
        ).scalar_one_or_none()
        if favorite:
            await db.delete(favorite)
            shortlist_id = None
        else:
            favorite = Favorite(user_id=user_id, profile_id=profile.id)
            db.add(favorite)
            await db.flush()
            shortlist_id = str(favorite.id)
        await cache.bump_namespace(f'dashboard:{user_id}')
        await cache.bump_namespace(f'discovery:{user_id}')
        await cache.bump_namespace(f'matches:{user_id}')
        await db.commit()
        return {'profile_id': str(profile.id), 'shortlisted': shortlist_id is not None, 'shortlist_id': shortlist_id}

    @staticmethod
    async def list(db: AsyncSession, user_id, raw_params: dict) -> dict:
        params = normalize_params(raw_params)
        query = select(Favorite).where(Favorite.user_id == user_id).order_by(Favorite.created_at.desc())
        total = await db.scalar(select(func.count()).select_from(query.subquery()))
        favorites = list((await db.execute(query.offset((params['page'] - 1) * params['page_size']).limit(params['page_size']))).scalars())
        profile_ids = [favorite.profile_id for favorite in favorites]
        profiles = []
        if profile_ids:
            result = await db.execute(profile_query().where(Profile.id.in_(profile_ids)))
            by_id = {profile.id: profile for profile in result.scalars()}
            profiles = [by_id[profile_id] for profile_id in profile_ids if profile_id in by_id]
        serialized = await serialize_profiles(db, user_id, profiles)
        by_id = {profile.id: data for profile, data in zip(profiles, serialized, strict=True)}
        data = []
        for favorite in favorites:
            item = by_id.get(favorite.profile_id)
            if item:
                item['shortlist_id'] = str(favorite.id)
                item['shortlisted_at'] = favorite.created_at.isoformat()
                item['is_shortlisted'] = True
                data.append(item)
        from app.shared.responses import page_meta

        return {'data': data, 'meta': page_meta(params['page'], params['page_size'], total or 0)}
