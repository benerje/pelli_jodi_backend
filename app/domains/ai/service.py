from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.exceptions import RateLimitError
from app.infrastructure.ai_providers.litellm_service import complete_json, embed_texts
from app.infrastructure.database.models import AICostRecord, Profile, ProfileEmbedding

SYSTEM = 'You are a concise matrimony profile assistant. Return only valid JSON.'


def profile_text(profile: Profile) -> str:
    location = f'{profile.location.city}, {profile.location.state}' if profile.location else ''
    religion = f'{profile.religion.religion} {profile.religion.community}' if profile.religion else ''
    education = profile.education.highest_education if profile.education else ''
    career = profile.career.occupation if profile.career else ''
    return (
        f'Name: {profile.full_name}\nAge: {profile.age}\nGender: {profile.gender}\n'
        f'Location: {location}\nCommunity: {religion}\nMother tongue: {profile.mother_tongue}\n'
        f'Education: {education}\nOccupation: {career}\nAbout: {profile.about}'
    )


class AIService:
    @staticmethod
    async def _record(db: AsyncSession, user_id, operation: str, metadata: dict, status: str = 'success') -> None:
        response = metadata['response']
        usage = getattr(response, 'usage', None)
        hidden = getattr(response, '_hidden_params', {}) or {}
        cost = hidden.get('response_cost') or 0
        db.add(
            AICostRecord(
                user_id=user_id,
                operation=operation,
                provider=get_settings().llm_provider,
                model=metadata['model'],
                input_tokens=getattr(usage, 'prompt_tokens', 0) if usage else 0,
                output_tokens=getattr(usage, 'completion_tokens', 0) if usage else 0,
                estimated_cost_usd=cost,
                status=status,
            )
        )
        await db.commit()

    @staticmethod
    async def _check_budget(db: AsyncSession, user_id) -> None:
        from sqlalchemy import func

        from app.infrastructure.database.models import utcnow

        today = utcnow().date()
        total = await db.scalar(
            select(func.coalesce(func.sum(AICostRecord.estimated_cost_usd), 0)).where(
                AICostRecord.created_at >= today
            )
        )
        if total and float(total) >= get_settings().llm_daily_budget_usd:
            raise RateLimitError('Daily AI usage budget has been reached.')

    @staticmethod
    async def generate_description(db: AsyncSession, user_id, profile: Profile, save: bool = False) -> dict:
        await AIService._check_budget(db, user_id)
        prompt = (
            'Write a warm, credible 70-100 word matrimony introduction in first person. '
            'Do not invent family details, income, caste, horoscope or contact information.\n'
            f'{profile_text(profile)}\nReturn {{"description": "..."}}'
        )
        result, metadata = await complete_json(system=SYSTEM, prompt=prompt, operation='profile_description')
        await AIService._record(db, user_id, 'profile_description', metadata)
        description = result['description'].strip()
        if save:
            profile.about = description
            await db.commit()
        return {'description': description, 'saved': save}

    @staticmethod
    async def translate(db: AsyncSession, user_id, text: str, target_language: str) -> dict:
        await AIService._check_budget(db, user_id)
        prompt = f'Translate this matrimony introduction to {target_language}, preserving meaning and names. Return {{"translation": "..."}}:\n{text}'
        result, metadata = await complete_json(system=SYSTEM, prompt=prompt, operation='translation')
        await AIService._record(db, user_id, 'translation', metadata)
        return {'translation': result['translation'], 'target_language': target_language}

    @staticmethod
    async def profile_quality(db: AsyncSession, user_id, profile: Profile) -> dict:
        await AIService._check_budget(db, user_id)
        prompt = (
            'Evaluate this matrimony profile for credibility and completeness. Give 3 specific, respectful suggestions. '
            'Do not judge caste, religion, income or appearance.\n'
            f'{profile_text(profile)}\nReturn {{"score": 0-100, "suggestions": ["...", "...", "..."], "summary": "..."}}'
        )
        result, metadata = await complete_json(system=SYSTEM, prompt=prompt, operation='profile_quality')
        await AIService._record(db, user_id, 'profile_quality', metadata)
        return result

    @staticmethod
    async def moderate_content(db: AsyncSession, user_id, text: str) -> dict:
        await AIService._check_budget(db, user_id)
        prompt = (
            'Moderate this matrimony profile text for scams, sexual content, hate speech, contact sharing and harassment. '
            'Return {"is_safe": true/false, "categories": [], "reason": "..."}.\n'
            f'{text}'
        )
        result, metadata = await complete_json(system=SYSTEM, prompt=prompt, operation='content_moderation')
        await AIService._record(db, user_id, 'content_moderation', metadata)
        return result

    @staticmethod
    async def create_embedding(db: AsyncSession, profile: Profile) -> ProfileEmbedding:
        embeddings, metadata = await embed_texts([profile_text(profile)], 'profile_embedding')
        await AIService._record(db, profile.user_id, 'profile_embedding', metadata)
        embedding = (
            await db.execute(select(ProfileEmbedding).where(ProfileEmbedding.profile_id == profile.id))
        ).scalar_one_or_none()
        if not embedding:
            embedding = ProfileEmbedding(profile_id=profile.id, model=metadata['model'], embedding=embeddings[0])
            db.add(embedding)
        else:
            embedding.model = metadata['model']
            embedding.embedding = embeddings[0]
        await db.commit()
        return embedding

    @staticmethod
    async def semantic_search(db: AsyncSession, user, query_text: str, limit: int = 10) -> list[dict]:
        from app.domains.matching.service import base_candidates, serialize_profiles

        embeddings, metadata = await embed_texts([query_text], 'semantic_query')
        await AIService._record(db, user.id, 'semantic_query', metadata)
        query_embedding = embeddings[0]
        candidates = base_candidates(user.id).join(
            ProfileEmbedding, ProfileEmbedding.profile_id == Profile.id
        ).order_by(ProfileEmbedding.embedding.cosine_distance(query_embedding)).limit(limit)
        profiles = list((await db.execute(candidates)).scalars().unique())
        serialized = await serialize_profiles(db, user.id, profiles)
        for item in serialized:
            item['match_reasons'] = ['Semantic compatibility']
        return serialized
