from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dependencies import get_current_user
from app.core.exceptions import DomainError
from app.infrastructure.database.models import Profile, User
from app.infrastructure.database.session import get_db
from app.shared.pagination import Page, page_params
from app.shared.responses import ok

from .service import FavoriteService

router = APIRouter(prefix='/shortlists', tags=['shortlists'])


class FavoriteCreate(BaseModel):
    profile_id: UUID


@router.get('/')
async def list_shortlists(
    page: Page = Depends(page_params),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    result = await FavoriteService.list(db, user.id, {'page': page.page, 'page_size': page.page_size})
    return ok(result['data'], result['meta'])


@router.post('/', status_code=201)
async def add_shortlist(payload: FavoriteCreate, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    profile = await db.get(Profile, payload.profile_id)
    if not profile or profile.is_deleted:
        raise DomainError('profile_not_found', 'Profile not found.', 404)
    favorite = await FavoriteService.add(db, user.id, profile)
    return ok({'id': str(favorite.id), 'profile_id': str(favorite.profile_id)})


@router.post('/toggle/')
async def toggle_shortlist(payload: FavoriteCreate, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    return ok(await FavoriteService.toggle(db, user.id, payload.profile_id))


@router.delete('/{shortlist_id}/')
async def delete_shortlist(shortlist_id: UUID, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    await FavoriteService.remove(db, user.id, shortlist_id)
    return ok({'deleted': True})
