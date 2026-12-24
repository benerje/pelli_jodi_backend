import asyncio

from sqlalchemy.ext.asyncio import AsyncSession

from app.infrastructure.cache.redis import cache
from app.infrastructure.database.models import Notification
from app.infrastructure.database.transactions import after_commit
from app.websocket.connection_manager import manager

_background_tasks: set[asyncio.Task] = set()


def _publish_notification(channel: str, payload: dict) -> None:
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    task = loop.create_task(manager.publish(channel, payload))
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)


class NotificationService:
    @staticmethod
    async def notify(
        db: AsyncSession,
        *,
        user_id,
        category: str,
        title: str,
        body: str = '',
        data: dict | None = None,
    ) -> Notification:
        notification = Notification(
            user_id=user_id,
            category=category,
            title=title[:160],
            body=body[:500],
            data=data or {},
        )
        db.add(notification)
        await db.flush()
        from app.workers.tasks.notifications import deliver_notification

        def publish_after_commit() -> None:
            deliver_notification.delay(str(notification.id))
            payload = {
                'type': 'notification',
                'notification': {
                    'id': str(notification.id),
                    'category': notification.category,
                    'title': notification.title,
                    'body': notification.body,
                    'data': notification.data,
                    'is_read': notification.is_read,
                    'created_at': notification.created_at.isoformat() if notification.created_at else None,
                },
            }
            _publish_notification(f'notifications:{user_id}', payload)

        after_commit(db, publish_after_commit)
        await cache.bump_namespace(f'dashboard:{user_id}')
        return notification
