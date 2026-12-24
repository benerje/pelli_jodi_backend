import asyncio

from app.domains.ai.service import AIService
from app.domains.profiles.service import profile_query
from app.infrastructure.database.models import Profile
from app.infrastructure.database.session import AsyncSessionLocal
from app.workers.celery_app import celery_app


@celery_app.task(bind=True, max_retries=2, retry_backoff=30)
def generate_profile_embedding(self, profile_id: str) -> str:
    async def run() -> str:
        async with AsyncSessionLocal() as db:
            profile = (await db.execute(profile_query().where(Profile.id == profile_id))).scalar_one_or_none()
            if not profile:
                return 'missing'
            await AIService.create_embedding(db, profile)
            return 'embedded'

    # Worker code uses the same provider implementation; no event loop is shared with API workers.
    return asyncio.run(run())
