from typing import Any, cast
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import func, select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dependencies import get_current_user
from app.infrastructure.cache.redis import cache
from app.infrastructure.database.models import Notification, NotificationPreference, User, utcnow
from app.infrastructure.database.session import get_db
from app.shared.pagination import Page, page_params
from app.shared.responses import ok, page_meta

router = APIRouter(prefix='/notifications', tags=['notifications'])


def serialize(notification: Notification) -> dict:
    return {
        'id': str(notification.id),
        'category': notification.category,
        'title': notification.title,
        'body': notification.body,
        'data': notification.data,
        'is_read': notification.is_read,
        'created_at': notification.created_at.isoformat(),
    }


@router.get('/')
async def list_notifications(
    unread: bool = False,
    page: Page = Depends(page_params),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    query = select(Notification).where(Notification.user_id == user.id)
    if unread:
        query = query.where(Notification.is_read.is_(False))
    query = query.order_by(Notification.created_at.desc())
    result = await db.execute(query.offset(page.offset).limit(page.page_size))
    count_query = select(func.count()).select_from(Notification).where(Notification.user_id == user.id)
    if unread:
        count_query = count_query.where(Notification.is_read.is_(False))
    total = await db.scalar(count_query)
    return ok(
        [serialize(notification) for notification in result.scalars()],
        page_meta(page.page, page.page_size, total or 0),
    )


@router.patch('/{notification_id}/read/')
async def mark_read(notification_id: UUID, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    result = await db.execute(
        update(Notification)
        .where(Notification.id == notification_id, Notification.user_id == user.id, Notification.is_read.is_(False))
        .values(is_read=True, read_at=utcnow())
    )
    if cast(CursorResult[Any], result).rowcount:
        await cache.bump_namespace(f'dashboard:{user.id}')
    await db.commit()
    return ok({'read': True})


def serialize_preference(preference: NotificationPreference) -> dict:
    return {
        'push_enabled': preference.push_enabled,
        'email_enabled': preference.email_enabled,
        'sms_enabled': preference.sms_enabled,
        'interest_notifications': preference.interest_notifications,
        'message_notifications': preference.message_notifications,
        'recommendation_notifications': preference.recommendation_notifications,
    }


class PreferenceUpdate(BaseModel):
    push_enabled: bool | None = None
    email_enabled: bool | None = None
    sms_enabled: bool | None = None
    interest_notifications: bool | None = None
    message_notifications: bool | None = None
    recommendation_notifications: bool | None = None


@router.get('/preferences/')
async def get_preferences(user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    preference = (await db.execute(select(NotificationPreference).where(NotificationPreference.user_id == user.id))).scalar_one_or_none()
    if not preference:
        preference = NotificationPreference(user_id=user.id)
        db.add(preference)
        await db.commit()
    return ok(serialize_preference(preference))


@router.patch('/preferences/')
async def update_preferences(
    payload: PreferenceUpdate,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    preference = (await db.execute(select(NotificationPreference).where(NotificationPreference.user_id == user.id))).scalar_one_or_none()
    if not preference:
        preference = NotificationPreference(user_id=user.id)
        db.add(preference)
    for key, value in payload.model_dump(exclude_unset=True, exclude_none=True).items():
        setattr(preference, key, value)
    await db.commit()
    return ok(serialize_preference(preference))
