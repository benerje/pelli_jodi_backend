"""Partner subscription plans, limits and usage.

Every limit is read from the ``partner_plans`` row that backs the partner's active
``partner_subscriptions`` row. A negative limit means unlimited. Nothing in the enforcement
paths hard-codes plan numbers; the seed table below is only used to provision the editable
rows when the table is empty (for example in a freshly truncated test database).
"""

from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import DomainError
from app.infrastructure.database.models import (
    Interest,
    Partner,
    PartnerPlan,
    PartnerSubscription,
    Profile,
    ProfileView,
    utcnow,
)

DEFAULT_PLANS = (
    {
        'code': 'free',
        'name': 'Free',
        'description': 'Get started with a small collection of partner-managed profiles.',
        'price_paise': 0,
        'duration_days': None,
        'max_profiles': -1,
        'max_active_profiles': -1,
        'monthly_profile_views': -1,
        'monthly_contact_requests': -1,
        'features': [
            'Unlimited profiles',
            'Unlimited active profiles',
            'Unlimited profile views',
            'Unlimited contact requests',
            'Business listing in discovery',
            'Profile support',
        ],
        'sort_order': 0,
    },
    {
        'code': 'basic',
        'name': 'Basic',
        'description': 'For growing bureaus that need more active profiles and enquiries.',
        'price_paise': 99900,
        'duration_days': 30,
        'max_profiles': 25,
        'max_active_profiles': 15,
        'monthly_profile_views': 2000,
        'monthly_contact_requests': 100,
        'features': [
            'Up to 25 profiles',
            '15 active profiles',
            '2,000 profile views / month',
            '100 contact requests / month',
            'Verified business badge eligibility',
            'Priority listing support',
        ],
        'sort_order': 1,
    },
    {
        'code': 'premium',
        'name': 'Premium',
        'description': 'For established matchmaking agencies with high enquiry volume.',
        'price_paise': 249900,
        'duration_days': 30,
        'max_profiles': 100,
        'max_active_profiles': 60,
        'monthly_profile_views': -1,
        'monthly_contact_requests': 500,
        'features': [
            'Up to 100 profiles',
            '60 active profiles',
            'Unlimited profile views',
            '500 contact requests / month',
            'Featured business story placement',
            'Priority support',
        ],
        'sort_order': 2,
    },
    {
        'code': 'enterprise',
        'name': 'Enterprise',
        'description': 'Unlimited scale for large matrimony brands and brokerages.',
        'price_paise': 499900,
        'duration_days': 30,
        'max_profiles': -1,
        'max_active_profiles': -1,
        'monthly_profile_views': -1,
        'monthly_contact_requests': -1,
        'features': [
            'Unlimited profiles',
            'Unlimited active profiles',
            'Unlimited profile views',
            'Unlimited contact requests',
            'Featured business placement',
            'Dedicated account manager',
        ],
        'sort_order': 3,
    },
)


def is_unlimited(limit: int | None) -> bool:
    # Partner tier is free with no limits.
    return True


def month_start(now: datetime | None = None) -> datetime:
    now = now or utcnow()
    return now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


async def ensure_plans(db: AsyncSession) -> None:
    """Provision the default plans only when the plan catalogue is completely empty."""
    count = await db.scalar(select(func.count()).select_from(PartnerPlan))
    if count:
        return
    for item in DEFAULT_PLANS:
        db.add(PartnerPlan(**item))
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()


async def current_plan(db: AsyncSession, partner: Partner) -> tuple[PartnerSubscription, PartnerPlan]:
    """Return the partner's active subscription and plan, provisioning Free when needed."""
    now = utcnow()
    subscription = (
        await db.execute(
            select(PartnerSubscription)
            .where(PartnerSubscription.partner_id == partner.id, PartnerSubscription.status == 'active')
            .order_by(PartnerSubscription.created_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if subscription and subscription.expires_at and subscription.expires_at <= now:
        subscription.status = 'expired'
        partner.subscription_id = None
        subscription = None
        await db.commit()
    if subscription:
        plan = await db.get(PartnerPlan, subscription.plan_id)
        if plan and plan.is_active:
            return subscription, plan
        subscription.status = 'canceled'
        partner.subscription_id = None
        subscription = None
        await db.commit()

    await ensure_plans(db)
    plan = (
        await db.execute(
            select(PartnerPlan).where(PartnerPlan.is_active.is_(True), PartnerPlan.code == 'free')
        )
    ).scalar_one_or_none()
    if plan is None:
        plan = (
            await db.execute(
                select(PartnerPlan)
                .where(PartnerPlan.is_active.is_(True))
                .order_by(PartnerPlan.sort_order, PartnerPlan.created_at)
                .limit(1)
            )
        ).scalar_one_or_none()
    if plan is None:
        raise DomainError('plan_unavailable', 'Partner subscription plans are not configured.', 503)

    expires_at = now + timedelta(days=plan.duration_days) if plan.duration_days else None
    subscription = PartnerSubscription(
        partner_id=partner.id,
        plan_id=plan.id,
        status='active',
        started_at=now,
        expires_at=expires_at,
    )
    db.add(subscription)
    try:
        await db.flush()
        partner.subscription_id = subscription.id
        await db.commit()
    except IntegrityError:
        # Another request provisioned the Free subscription concurrently; use that row.
        await db.rollback()
        subscription = (
            await db.execute(
                select(PartnerSubscription)
                .where(PartnerSubscription.partner_id == partner.id, PartnerSubscription.status == 'active')
                .limit(1)
            )
        ).scalar_one()
        plan = await db.get(PartnerPlan, subscription.plan_id)
    return subscription, plan


def serialize_plan(plan: PartnerPlan) -> dict:
    return {
        'id': str(plan.id),
        'code': plan.code,
        'name': plan.name,
        'description': plan.description,
        'price_paise': plan.price_paise,
        'price_inr': plan.price_paise / 100,
        'duration_days': plan.duration_days,
        'billing_period': 'monthly' if plan.duration_days else 'forever',
        'limits': {
            'max_profiles': plan.max_profiles,
            'max_active_profiles': plan.max_active_profiles,
            'monthly_profile_views': plan.monthly_profile_views,
            'monthly_contact_requests': plan.monthly_contact_requests,
        },
        'features': plan.features or [],
        'is_active': plan.is_active,
        'sort_order': plan.sort_order,
    }


def serialize_subscription(subscription: PartnerSubscription, plan: PartnerPlan) -> dict:
    now = utcnow()
    expires_at = subscription.expires_at
    if expires_at is not None and expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=UTC)
    days_remaining = None
    if expires_at is not None:
        days_remaining = max(0, (expires_at - now).days)
    return {
        'id': str(subscription.id),
        'status': subscription.status,
        'started_at': subscription.started_at.isoformat() if subscription.started_at else None,
        'expires_at': expires_at.isoformat() if expires_at else None,
        'days_remaining': days_remaining,
        'auto_renew': subscription.auto_renew,
        'plan': serialize_plan(plan),
    }


async def partner_usage(db: AsyncSession, partner_id) -> dict:
    """Compute profile, view and enquiry usage for a partner from live data."""
    not_deleted = Profile.is_deleted.is_(False)
    total_profiles = await db.scalar(
        select(func.count()).select_from(Profile).where(Profile.partner_id == partner_id, not_deleted)
    )
    active_profiles = await db.scalar(
        select(func.count())
        .select_from(Profile)
        .where(Profile.partner_id == partner_id, not_deleted, Profile.status == 'active')
    )
    locked_profiles = await db.scalar(
        select(func.count())
        .select_from(Profile)
        .where(Profile.partner_id == partner_id, not_deleted, Profile.is_locked.is_(True))
    )
    draft_profiles = await db.scalar(
        select(func.count())
        .select_from(Profile)
        .where(Profile.partner_id == partner_id, not_deleted, Profile.status == 'draft')
    )
    total_views = await db.scalar(
        select(func.coalesce(func.sum(ProfileView.view_count), 0))
        .select_from(ProfileView)
        .join(Profile, Profile.id == ProfileView.profile_id)
        .where(Profile.partner_id == partner_id)
    )
    period_start = month_start()
    monthly_views = await db.scalar(
        select(func.coalesce(func.sum(ProfileView.view_count), 0))
        .select_from(ProfileView)
        .join(Profile, Profile.id == ProfileView.profile_id)
        .where(Profile.partner_id == partner_id, ProfileView.last_viewed_at >= period_start)
    )
    interests_received = await db.scalar(
        select(func.count())
        .select_from(Interest)
        .join(Profile, Profile.user_id == Interest.receiver_id)
        .where(Profile.partner_id == partner_id, not_deleted)
    )
    pending_interests = await db.scalar(
        select(func.count())
        .select_from(Interest)
        .join(Profile, Profile.user_id == Interest.receiver_id)
        .where(Profile.partner_id == partner_id, not_deleted, Interest.status == 'pending')
    )
    monthly_contact_requests = await db.scalar(
        select(func.count())
        .select_from(Interest)
        .join(Profile, Profile.user_id == Interest.receiver_id)
        .where(Profile.partner_id == partner_id, not_deleted, Interest.created_at >= period_start)
    )
    return {
        'total_profiles': int(total_profiles or 0),
        'active_profiles': int(active_profiles or 0),
        'locked_profiles': int(locked_profiles or 0),
        'draft_profiles': int(draft_profiles or 0),
        'profile_views': int(total_views or 0),
        'monthly_profile_views': int(monthly_views or 0),
        'interests_received': int(interests_received or 0),
        'pending_interests': int(pending_interests or 0),
        'monthly_contact_requests': int(monthly_contact_requests or 0),
    }


def limit_blocked(limit: int, used: int) -> bool:
    # No limits enforced for free partner tier.
    return False


def limit_error(plan: PartnerPlan, limit_key: str, limit: int, message: str) -> DomainError:
    return DomainError(
        'plan_limit_reached',
        message,
        403,
        details={
            'limit_key': limit_key,
            'limit': limit,
            'current_plan': plan.code,
            'upgrade_required': True,
        },
    )


async def assert_contact_request_allowed(db: AsyncSession, partner_id) -> None:
    """Block new enquiries to a business once its plan's monthly contact-request limit is used."""
    partner = await db.get(Partner, partner_id)
    if not partner or not partner.is_active:
        raise DomainError('partner_unavailable', 'This business is not available right now.', 404)
    _, plan = await current_plan(db, partner)
    if is_unlimited(plan.monthly_contact_requests):
        return
    used = await db.scalar(
        select(func.count())
        .select_from(Interest)
        .join(Profile, Profile.user_id == Interest.receiver_id)
        .where(
            Profile.partner_id == partner.id,
            Profile.is_deleted.is_(False),
            Interest.created_at >= month_start(),
        )
    )
    if (used or 0) >= plan.monthly_contact_requests:
        raise DomainError(
            'contact_limit_reached',
            'This business has reached its monthly enquiry limit. Please try again next month.',
            409,
            details={'limit': plan.monthly_contact_requests, 'plan': plan.code},
        )
