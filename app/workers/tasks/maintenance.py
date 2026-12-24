from datetime import timedelta
from typing import Any, cast

from sqlalchemy import delete, update
from sqlalchemy.engine import CursorResult

from app.infrastructure.database.models import LoginHistory, RevokedToken, Subscription, utcnow
from app.infrastructure.database.session import SyncSessionLocal
from app.workers.celery_app import celery_app


@celery_app.task
def expire_subscriptions() -> int:
    with SyncSessionLocal() as db:
        result = db.execute(
            update(Subscription)
            .where(Subscription.status == 'active', Subscription.expires_at <= utcnow())
            .values(status='expired')
        )
        db.commit()
        return cast(CursorResult[Any], result).rowcount


@celery_app.task
def cleanup_login_history() -> int:
    with SyncSessionLocal() as db:
        result = db.execute(delete(LoginHistory).where(LoginHistory.created_at < utcnow() - timedelta(days=90)))
        db.commit()
        return cast(CursorResult[Any], result).rowcount


@celery_app.task
def cleanup_revoked_tokens() -> int:
    with SyncSessionLocal() as db:
        result = db.execute(delete(RevokedToken).where(RevokedToken.expires_at < utcnow()))
        db.commit()
        return cast(CursorResult[Any], result).rowcount
