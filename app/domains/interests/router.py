from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dependencies import get_current_user
from app.core.exceptions import DomainError
from app.infrastructure.database.models import Interest, Profile, User
from app.infrastructure.database.session import get_db
from app.shared.pagination import Page, page_params
from app.shared.responses import ok

from .service import InterestService, interest_page

router = APIRouter(prefix='/interests', tags=['interests'])


class InterestCreate(BaseModel):
    profile_id: UUID
    message: str = Field(default='', max_length=500)


class InterestAction(BaseModel):
    action: str = Field(pattern='^(accept|decline|withdraw)$')


class InterestWithdraw(BaseModel):
    profile_id: UUID


@router.post('/', status_code=201)
async def send_interest(payload: InterestCreate, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    profile = await db.get(Profile, payload.profile_id)
    if not profile or profile.is_deleted:
        raise DomainError('profile_not_found', 'Profile not found.', 404)
    interest = await InterestService.send(db, user.id, profile, payload.message)
    return ok({'id': str(interest.id), 'status': interest.status})


@router.get('/received/')
async def received(
    status: str | None = None,
    page: Page = Depends(page_params),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    query = select(Interest).where(Interest.receiver_id == user.id)
    if status:
        query = query.where(Interest.status == status)
    query = query.order_by(Interest.created_at.desc())
    result = await interest_page(db, user.id, query, {'page': page.page, 'page_size': page.page_size})
    return ok(result['data'], result['meta'])


@router.post('/withdraw/')
async def withdraw_by_profile(payload: InterestWithdraw, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    profile = await db.get(Profile, payload.profile_id)
    if not profile or profile.is_deleted:
        raise DomainError('profile_not_found', 'Profile not found.', 404)
    interest = (
        await db.execute(
            select(Interest).where(
                Interest.sender_id == user.id,
                Interest.receiver_id == profile.user_id,
                Interest.status == 'pending',
            ).order_by(Interest.created_at.desc())
        )
    ).scalars().first()
    if not interest:
        raise DomainError('interest_not_found', 'No pending interest found for this profile.', 404)
    interest, _ = await InterestService.respond(db, user.id, interest.id, 'withdraw')
    return ok({'id': str(interest.id), 'status': interest.status})


@router.get('/sent/')
async def sent(
    status: str | None = None,
    page: Page = Depends(page_params),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    query = select(Interest).where(Interest.sender_id == user.id)
    if status:
        query = query.where(Interest.status == status)
    query = query.order_by(Interest.created_at.desc())
    result = await interest_page(db, user.id, query, {'page': page.page, 'page_size': page.page_size})
    return ok(result['data'], result['meta'])


@router.patch('/{interest_id}/')
async def update_interest(
    interest_id: UUID,
    payload: InterestAction,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    interest, conversation_id = await InterestService.respond(db, user.id, interest_id, payload.action)
    return ok({'id': str(interest.id), 'status': interest.status, 'conversation_id': conversation_id})
