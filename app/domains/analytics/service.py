from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.infrastructure.cache.redis import cache
from app.infrastructure.database.models import Favorite, Interest, Notification


async def dashboard_payload(db: AsyncSession, user) -> dict:
    namespace = f'dashboard:{user.id}'
    key = f'dashboard:{user.id}:v{await cache.namespace_version(namespace)}'

    async def build() -> dict:
        received = await db.scalar(
            select(func.count()).select_from(Interest).where(Interest.receiver_id == user.id, Interest.status == 'pending')
        )
        sent = await db.scalar(
            select(func.count()).select_from(Interest).where(Interest.sender_id == user.id, Interest.status == 'pending')
        )
        shortlisted = await db.scalar(select(func.count()).select_from(Favorite).where(Favorite.user_id == user.id))
        unread = await db.scalar(
            select(func.count()).select_from(Notification).where(Notification.user_id == user.id, Notification.is_read.is_(False))
        )
        profile = user.profile
        return {
            'received_interests': received or 0,
            'sent_interests': sent or 0,
            'shortlisted_profiles': shortlisted or 0,
            'unread_notifications': unread or 0,
            'profile_completion': profile.completion_percentage if profile else 0,
        }

    return await cache.get_or_set_json(key, build, 30)
