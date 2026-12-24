import json
import logging
from uuid import UUID

from fastapi import WebSocket, WebSocketDisconnect
from sqlalchemy import select

from app.core.exceptions import AuthenticationError, DomainError
from app.core.security import decode_token
from app.domains.messaging.service import ConversationService
from app.infrastructure.database.models import Conversation, User, UserSession
from app.infrastructure.database.session import AsyncSessionLocal
from app.websocket.connection_manager import manager
from app.websocket.presence import PresenceService

logger = logging.getLogger(__name__)


async def authenticated_user_id(websocket: WebSocket) -> str | None:
    token = websocket.query_params.get('token')
    if not token:
        return None
    try:
        payload = decode_token(token, expected_type='access')
        async with AsyncSessionLocal() as db:
            session = await db.get(UserSession, UUID(str(payload.get('sid'))))
            if not session or not session.is_valid or str(session.user_id) != str(payload.get('sub')):
                return None
            user = await db.get(User, session.user_id)
            if not user or not user.is_active:
                return None
            return str(session.user_id)
    except (AuthenticationError, ValueError, TypeError):
        return None


async def chat_websocket(websocket: WebSocket, conversation_id: str) -> None:
    user_id = await authenticated_user_id(websocket)
    if not user_id:
        # Accept first so real clients receive the application close code (4401) rather than HTTP 403.
        await websocket.accept()
        await websocket.close(code=4401)
        return
    try:
        conversation_uuid = UUID(conversation_id)
    except ValueError:
        await websocket.accept()
        await websocket.close(code=4404)
        return
    async with AsyncSessionLocal() as db:
        conversation = (
            await db.execute(
                select(Conversation).where(
                    Conversation.id == conversation_uuid,
                    (Conversation.user_one_id == UUID(user_id)) | (Conversation.user_two_id == UUID(user_id)),
                )
            )
        ).scalar_one_or_none()
    if not conversation:
        await websocket.accept()
        await websocket.close(code=4404)
        return

    channel = f'chat:{conversation_id}'
    await manager.connect(channel, websocket)
    await PresenceService.set_online(user_id)
    await manager.publish(channel, {'type': 'presence', 'user_id': user_id, 'status': 'online'})
    await websocket.send_json({'type': 'ready', 'conversation_id': conversation_id, 'user_id': user_id})
    try:
        while True:
            raw = await websocket.receive_text()
            try:
                event = json.loads(raw)
            except (ValueError, TypeError):
                await websocket.send_json({'type': 'error', 'code': 'invalid_json', 'message': 'Message must be valid JSON.'})
                continue
            if not isinstance(event, dict):
                await websocket.send_json({'type': 'error', 'code': 'invalid_event', 'message': 'Event must be a JSON object.'})
                continue
            event_type = event.get('type')
            try:
                if event_type == 'message':
                    async with AsyncSessionLocal() as db:
                        conversation = await ConversationService.get_for_user(db, user_id, conversation_id)
                        message = await ConversationService.send_message(db, user_id, conversation, event.get('body', ''))
                    await websocket.send_json({'type': 'ack', 'message_id': str(message.id)})
                elif event_type == 'typing':
                    await manager.publish(
                        channel,
                        {'type': 'typing', 'user_id': user_id, 'is_typing': bool(event.get('is_typing', True))},
                    )
                elif event_type == 'read':
                    async with AsyncSessionLocal() as db:
                        conversation = await ConversationService.get_for_user(db, user_id, conversation_id)
                        marked = await ConversationService.mark_read(db, user_id, conversation)
                    await manager.publish(channel, {'type': 'read', 'user_id': user_id, 'marked_read': marked})
                elif event_type == 'ping':
                    await PresenceService.set_online(user_id)
                    await websocket.send_json({'type': 'pong'})
                else:
                    await websocket.send_json(
                        {'type': 'error', 'code': 'unknown_event', 'message': 'Unsupported event type.'}
                    )
            except DomainError as exc:
                await websocket.send_json({'type': 'error', 'code': exc.code, 'message': exc.message})
    except WebSocketDisconnect:
        pass
    except (RuntimeError, ValueError) as exc:
        logger.info('WebSocket closed: %s', type(exc).__name__)
    finally:
        try:
            await manager.disconnect(channel, websocket)
        finally:
            try:
                await PresenceService.set_offline(user_id)
            except Exception:
                logger.exception('Failed to update offline presence')
            try:
                await manager.publish(channel, {'type': 'presence', 'user_id': user_id, 'status': 'offline'})
            except Exception:
                logger.exception('Failed to broadcast offline presence')


async def notifications_websocket(websocket: WebSocket) -> None:
    user_id = await authenticated_user_id(websocket)
    if not user_id:
        await websocket.accept()
        await websocket.close(code=4401)
        return
    channel = f'notifications:{user_id}'
    await manager.connect(channel, websocket)
    await websocket.send_json({'type': 'ready', 'user_id': user_id})
    try:
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        pass
    finally:
        await manager.disconnect(channel, websocket)
