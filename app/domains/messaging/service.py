from typing import Any, cast
from uuid import UUID

from sqlalchemy import or_, select
from sqlalchemy.engine import CursorResult
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import DomainError, NotFoundError
from app.domains.notifications.service import NotificationService
from app.infrastructure.database.models import Conversation, Message, utcnow


class ConversationService:
    @staticmethod
    async def get_for_user(db: AsyncSession, user_id, conversation_id: UUID | str) -> Conversation:
        conversation = (
            await db.execute(
                select(Conversation).where(
                    Conversation.id == conversation_id,
                    or_(Conversation.user_one_id == user_id, Conversation.user_two_id == user_id),
                )
            )
        ).scalar_one_or_none()
        if not conversation:
            raise NotFoundError('Conversation not found')
        return conversation

    @staticmethod
    async def send_message(db: AsyncSession, sender_id, conversation: Conversation, body: str) -> Message:
        if not conversation.is_active:
            raise DomainError('conversation_inactive', 'This conversation is no longer active.')
        body = body.strip()
        if not body:
            raise DomainError('empty_message', 'Message body cannot be empty.')
        message = Message(conversation_id=conversation.id, sender_id=sender_id, body=body[:4000])
        db.add(message)
        await db.flush()
        conversation.last_message_at = message.created_at
        recipient_id = conversation.other_user_id(sender_id)
        await NotificationService.notify(
            db,
            user_id=recipient_id,
            category='message_received',
            title='New message',
            body='You have a new message from an accepted match.',
            data={'conversation_id': str(conversation.id)},
        )
        await db.commit()
        from app.websocket.connection_manager import manager

        await manager.publish(f'chat:{conversation.id}', {'type': 'message', 'message': serialize_message(message)})
        return message

    @staticmethod
    async def mark_read(db: AsyncSession, user_id, conversation: Conversation) -> int:
        from sqlalchemy import update

        result = await db.execute(
            update(Message)
            .where(Message.conversation_id == conversation.id, Message.is_read.is_(False), Message.sender_id != user_id)
            .values(is_read=True, read_at=utcnow())
        )
        await db.commit()
        return cast(CursorResult[Any], result).rowcount

    @staticmethod
    def conversations_for(db: AsyncSession, user_id):
        return (
            select(Conversation)
            .where(or_(Conversation.user_one_id == user_id, Conversation.user_two_id == user_id))
            .order_by(Conversation.last_message_at.desc().nulls_last(), Conversation.created_at.desc())
        )


def serialize_message(message: Message) -> dict:
    return {
        'id': str(message.id),
        'conversation_id': str(message.conversation_id),
        'sender_id': str(message.sender_id),
        'body': message.body,
        'kind': message.kind,
        'is_read': message.is_read,
        'delivery_status': message.delivery_status,
        'created_at': message.created_at.isoformat(),
    }
