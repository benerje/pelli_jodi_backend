from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dependencies import get_current_user
from app.domains.profiles.service import get_own_profile
from app.infrastructure.database.models import User
from app.infrastructure.database.session import get_db
from app.shared.responses import ok

from .service import AIService

router = APIRouter(prefix='/ai', tags=['ai'])


class DescriptionRequest(BaseModel):
    save: bool = False


class TranslateRequest(BaseModel):
    text: str = Field(min_length=10, max_length=4000)
    target_language: str = Field(default='Telugu', max_length=40)


class ModerateRequest(BaseModel):
    text: str = Field(min_length=1, max_length=4000)


class SemanticSearchRequest(BaseModel):
    query: str = Field(min_length=3, max_length=500)
    limit: int = Field(default=10, ge=1, le=20)


@router.post('/profile-description/')
async def generate_description(payload: DescriptionRequest, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    profile = await get_own_profile(db, user.id)
    if not profile:
        from app.core.exceptions import NotFoundError

        raise NotFoundError('Create your profile before using AI profile tools.')
    return ok(await AIService.generate_description(db, user.id, profile, payload.save))


@router.post('/translate/')
async def translate(payload: TranslateRequest, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    return ok(await AIService.translate(db, user.id, payload.text, payload.target_language))


@router.post('/profile-quality/')
async def profile_quality(user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    profile = await get_own_profile(db, user.id)
    if not profile:
        from app.core.exceptions import NotFoundError

        raise NotFoundError('Create your profile before using AI profile tools.')
    return ok(await AIService.profile_quality(db, user.id, profile))


@router.post('/moderate/')
async def moderate(payload: ModerateRequest, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    return ok(await AIService.moderate_content(db, user.id, payload.text))


@router.post('/semantic-search/')
async def semantic_search(payload: SemanticSearchRequest, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    result = await AIService.semantic_search(db, user, payload.query, payload.limit)
    return ok(result, {'total': len(result)})


@router.post('/embed-profile/')
async def embed_profile(user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    profile = await get_own_profile(db, user.id)
    if not profile:
        from app.core.exceptions import NotFoundError

        raise NotFoundError('Create your profile before generating embeddings.')
    embedding = await AIService.create_embedding(db, profile)
    return ok({'profile_id': str(embedding.profile_id), 'model': embedding.model, 'dimensions': len(embedding.embedding)})
