from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel, StringConstraints
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dependencies import get_current_user
from app.domains.matching.service import serialize_profiles
from app.domains.profiles.service import profile_query
from app.infrastructure.database.models import Message, Profile, User
from app.infrastructure.database.session import get_db
from app.shared.pagination import Page, page_params
from app.shared.responses import ok, page_meta

from .service import ConversationService, serialize_message

router = APIRouter(prefix='/conversations', tags=['messaging'])


class MessageCreate(BaseModel):
    body: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]


@router.get('/')
async def conversations(
    page: Page = Depends(page_params),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    query = ConversationService.conversations_for(db, user.id)
    total = await db.scalar(select(func.count()).select_from(query.subquery()))
    conversations = list((await db.execute(query.offset(page.offset).limit(page.page_size))).scalars())
    other_user_ids = [conversation.other_user_id(user.id) for conversation in conversations]
    profiles_result = await db.execute(profile_query().where(Profile.user_id.in_(other_user_ids)))
    profiles_by_user = {profile.user_id: profile for profile in profiles_result.scalars()}
    profiles = [profiles_by_user[user_id] for user_id in other_user_ids if user_id in profiles_by_user]
    serialized = await serialize_profiles(db, user.id, profiles)
    by_user_id = {profile.user_id: data for profile, data in zip(profiles, serialized, strict=True)}
    data = []
    for conversation in conversations:
        latest = (
            await db.execute(
                select(Message)
                .where(Message.conversation_id == conversation.id)
                .order_by(Message.created_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        unread = await db.scalar(
            select(func.count())
            .select_from(Message)
            .where(
                Message.conversation_id == conversation.id,
                Message.is_read.is_(False),
                Message.sender_id != user.id,
            )
        )
        data.append(
            {
                'id': str(conversation.id),
                'profile': by_user_id.get(conversation.other_user_id(user.id)),
                'is_active': conversation.is_active,
                'unread_count': unread or 0,
                'last_message': (
                    {
                        'body': latest.body,
                        'sender_id': str(latest.sender_id),
                        'created_at': latest.created_at.isoformat(),
                    }
                    if latest
                    else None
                ),
            }
        )
    return ok(data, page_meta(page.page, page.page_size, total or 0))


@router.get('/{conversation_id}/messages/')
async def messages(
    conversation_id: UUID,
    page: Page = Depends(page_params),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    conversation = await ConversationService.get_for_user(db, user.id, conversation_id)
    query = select(Message).where(Message.conversation_id == conversation.id).order_by(Message.created_at.desc())
    total = await db.scalar(select(func.count()).select_from(query.subquery()))
    result = await db.execute(query.offset(page.offset).limit(page.page_size))
    return ok(
        [serialize_message(message) for message in result.scalars()],
        page_meta(page.page, page.page_size, total or 0),
    )


@router.post('/{conversation_id}/messages/', status_code=201)
async def send_message(
    conversation_id: UUID,
    payload: MessageCreate,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    conversation = await ConversationService.get_for_user(db, user.id, conversation_id)
    message = await ConversationService.send_message(db, user.id, conversation, payload.body)
    return ok(serialize_message(message))


@router.patch('/{conversation_id}/read/')
async def mark_read(conversation_id: UUID, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    conversation = await ConversationService.get_for_user(db, user.id, conversation_id)
    marked = await ConversationService.mark_read(db, user.id, conversation)
    return ok({'marked_read': marked})
