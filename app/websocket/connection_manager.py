import asyncio
import json
import logging
import uuid

from fastapi import WebSocket

from app.infrastructure.cache.redis import cache

logger = logging.getLogger(__name__)


class ConnectionManager:
    """In-process socket fan-out plus Redis Pub/Sub fan-out across API workers.

    Local sockets are always served directly so delivery never depends on the Redis subscriber
    having completed its subscribe handshake. Messages received back from Redis for this process
    are ignored via the origin id to avoid duplicate sends.
    """

    def __init__(self) -> None:
        self.active: dict[str, set[WebSocket]] = {}
        self.listeners: dict[str, asyncio.Task] = {}
        # Created lazily: Cloudflare Workers forbids os.urandom during module startup.
        self._origin_id: str | None = None

    @property
    def origin_id(self) -> str:
        if self._origin_id is None:
            self._origin_id = uuid.uuid4().hex
        return self._origin_id

    async def connect(self, channel: str, websocket: WebSocket) -> None:
        await websocket.accept()
        self.active.setdefault(channel, set()).add(websocket)
        if channel not in self.listeners or self.listeners[channel].done():
            self.listeners[channel] = asyncio.create_task(self._listen(channel))

    async def disconnect(self, channel: str, websocket: WebSocket) -> None:
        sockets = self.active.get(channel, set())
        sockets.discard(websocket)
        if not sockets:
            self.active.pop(channel, None)
            task = self.listeners.pop(channel, None)
            if task:
                task.cancel()

    async def send_local(self, channel: str, payload: dict) -> None:
        for websocket in list(self.active.get(channel, set())):
            try:
                await websocket.send_json(payload)
            except Exception as exc:  # noqa: BLE001 - any socket failure means the client is gone
                logger.debug('Dropping disconnected WebSocket: %s', type(exc).__name__)
                await self.disconnect(channel, websocket)

    async def publish(self, channel: str, payload: dict) -> None:
        await self.send_local(channel, payload)
        try:
            envelope = {**payload, '_origin': self.origin_id}
            await cache.client.publish(channel, json.dumps(envelope, default=str))
        except Exception as exc:  # noqa: BLE001 - Redis outage must not break local delivery
            logger.warning('Redis publish unavailable; delivered locally only: %s', type(exc).__name__)

    async def _listen(self, channel: str) -> None:
        pubsub = cache.pubsub()
        try:
            await pubsub.subscribe(channel)
            async for message in pubsub.listen():
                if message.get('type') == 'message':
                    payload = json.loads(message['data'])
                    if payload.pop('_origin', None) == self.origin_id:
                        continue
                    await self.send_local(channel, payload)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - listener thread must fail open and report
            logger.warning('Redis Pub/Sub listener stopped: %s', type(exc).__name__)
        finally:
            try:
                await pubsub.unsubscribe(channel)
                await pubsub.close()
            except Exception as exc:  # noqa: BLE001 - best-effort cleanup during shutdown
                logger.debug('Pub/Sub cleanup failed: %s', type(exc).__name__)


manager = ConnectionManager()
