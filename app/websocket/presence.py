from app.infrastructure.cache.redis import cache


class PresenceService:
    """Best-effort presence stored in Redis with the shared local fallback."""

    @staticmethod
    async def set_online(user_id: str) -> None:
        await cache.set_json(f'presence:{user_id}', True, 90)

    @staticmethod
    async def set_offline(user_id: str) -> None:
        await cache.delete(f'presence:{user_id}')

    @staticmethod
    async def is_online(user_id: str) -> bool:
        return bool(await cache.get_json(f'presence:{user_id}', False))
