from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import DomainError
from app.infrastructure.database.models import Subscription, SubscriptionPlan, utcnow


class SubscriptionService:
    @staticmethod
    async def plans(db: AsyncSession):
        result = await db.execute(
            select(SubscriptionPlan).where(SubscriptionPlan.is_active.is_(True)).order_by(SubscriptionPlan.sort_order)
        )
        return result.scalars().all()

    @staticmethod
    async def current(db: AsyncSession, user_id) -> Subscription | None:
        subscription = (
            await db.execute(
                select(Subscription).where(Subscription.user_id == user_id, Subscription.status == 'active')
            )
        ).scalar_one_or_none()
        if subscription and subscription.expires_at <= utcnow():
            subscription.status = 'expired'
            await db.commit()
            return None
        return subscription

    @staticmethod
    async def activate(db: AsyncSession, user_id, plan: SubscriptionPlan) -> Subscription:
        if plan is None:
            raise DomainError('plan_not_found', 'Subscription plan not found.', 404)
        now = utcnow()
        subscription = (
            await db.execute(
                select(Subscription).where(Subscription.user_id == user_id, Subscription.status == 'active').with_for_update()
            )
        ).scalar_one_or_none()
        if subscription:
            subscription.plan_id = plan.id
            subscription.started_at = now
            subscription.expires_at = now + timedelta(days=plan.duration_days)
        else:
            subscription = Subscription(
                user_id=user_id,
                plan_id=plan.id,
                started_at=now,
                expires_at=now + timedelta(days=plan.duration_days),
            )
            db.add(subscription)
        await db.flush()
        return subscription


def serialize_plan(plan: SubscriptionPlan) -> dict:
    return {
        'code': plan.code,
        'name': plan.name,
        'description': plan.description,
        'price_paise': plan.price_paise,
        'price_inr': plan.price_paise / 100,
        'duration_days': plan.duration_days,
        'features': plan.features,
        'contact_unlocks': plan.contact_unlocks,
    }
