"""Partner dashboard aggregates, plan catalogue and usage snapshots."""

from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import DomainError
from app.domains.partners.audit import add_activity, add_audit
from app.domains.partners.common import partner_logo_url
from app.domains.partners.profile_service import _profile_stats, partner_profile_card
from app.domains.partners.subscriptions import (
    current_plan,
    ensure_plans,
    is_unlimited,
    partner_usage,
    serialize_plan,
    serialize_subscription,
)
from app.domains.profiles.service import profile_query
from app.infrastructure.database.models import (
    Interest,
    Partner,
    PartnerActivity,
    PartnerPlan,
    PartnerSubscription,
    Profile,
    ProfileView,
    utcnow,
)


def limit_snapshot(used: int, limit: int) -> dict:
    unlimited = is_unlimited(limit)
    remaining = None if unlimited else max(0, limit - used)
    percent = None if unlimited else (100 if limit <= 0 else min(100, round(used / limit * 100)))
    return {
        'used': used,
        'limit': limit,
        'unlimited': unlimited,
        'remaining': remaining,
        'percent': percent,
        'reached': False if unlimited else used >= limit,
    }


def usage_limits(usage: dict, plan: PartnerPlan) -> dict:
    return {
        'profiles': limit_snapshot(usage['total_profiles'], plan.max_profiles),
        'active_profiles': limit_snapshot(usage['active_profiles'], plan.max_active_profiles),
        'monthly_profile_views': limit_snapshot(usage['monthly_profile_views'], plan.monthly_profile_views),
        'monthly_contact_requests': limit_snapshot(usage['monthly_contact_requests'], plan.monthly_contact_requests),
    }


async def partner_dashboard(db: AsyncSession, partner: Partner) -> dict:
    subscription, plan = await current_plan(db, partner)
    usage = await partner_usage(db, partner.id)

    activities = (
        await db.execute(
            select(PartnerActivity)
            .where(PartnerActivity.partner_id == partner.id)
            .order_by(PartnerActivity.created_at.desc())
            .limit(10)
        )
    ).scalars().all()

    today = utcnow().date()
    day_keys = [(today - timedelta(days=offset)).isoformat() for offset in range(6, -1, -1)]
    buckets = {key: {'date': key, 'views': 0, 'interests': 0} for key in day_keys}
    window_start = utcnow() - timedelta(days=6)
    window_start = window_start.replace(hour=0, minute=0, second=0, microsecond=0)

    view_rows = (
        await db.execute(
            select(ProfileView.last_viewed_at, ProfileView.view_count)
            .join(Profile, Profile.id == ProfileView.profile_id)
            .where(Profile.partner_id == partner.id, ProfileView.last_viewed_at >= window_start)
        )
    ).all()
    for last_viewed_at, view_count in view_rows:
        key = last_viewed_at.date().isoformat() if last_viewed_at else None
        if key in buckets:
            buckets[key]['views'] += int(view_count or 0)

    interest_rows = (
        await db.execute(
            select(Interest.created_at)
            .join(Profile, Profile.user_id == Interest.receiver_id)
            .where(
                Profile.partner_id == partner.id,
                Profile.is_deleted.is_(False),
                Interest.created_at >= window_start,
            )
        )
    ).all()
    for (created_at,) in interest_rows:
        key = created_at.date().isoformat() if created_at else None
        if key in buckets:
            buckets[key]['interests'] += 1

    profiles = list(
        (
            await db.execute(
                profile_query()
                .where(
                    Profile.partner_id == partner.id,
                    Profile.owner_type == 'partner',
                    Profile.is_deleted.is_(False),
                )
                .order_by(Profile.updated_at.desc())
                .limit(100)
            )
        )
        .scalars()
        .unique()
    )
    stats = await _profile_stats(db, profiles)
    cards = [partner_profile_card(profile, stats.get(profile.id)) for profile in profiles]
    top_profiles = sorted(cards, key=lambda card: card['profile_views'], reverse=True)[:5]

    return {
        'business': {
            'id': str(partner.id),
            'business_name': partner.business_name,
            'owner_name': partner.owner_name,
            'logo_url': partner_logo_url(partner),
            'verification_status': partner.verification_status,
            'verified': partner.verification_status == 'verified',
        },
        'stats': {
            'total_profiles': usage['total_profiles'],
            'active_profiles': usage['active_profiles'],
            'locked_profiles': usage['locked_profiles'],
            'draft_profiles': usage['draft_profiles'],
            'profile_views': usage['profile_views'],
            'monthly_profile_views': usage['monthly_profile_views'],
            'interests_received': usage['interests_received'],
            'pending_interests': usage['pending_interests'],
            'contact_requests': usage['monthly_contact_requests'],
        },
        'charts': {
            'daily': list(buckets.values()),
            'profile_status': [
                {'label': 'Active', 'value': usage['active_profiles']},
                {'label': 'Locked', 'value': usage['locked_profiles']},
                {'label': 'Drafts', 'value': usage['draft_profiles']},
            ],
        },
        'top_profiles': top_profiles,
        'recent_activity': [
            {
                'id': str(activity.id),
                'action': activity.action,
                'description': activity.description,
                'entity_type': activity.entity_type,
                'entity_id': activity.entity_id,
                'created_at': activity.created_at.isoformat() if activity.created_at else None,
            }
            for activity in activities
        ],
        'subscription': serialize_subscription(subscription, plan),
        'usage': usage_limits(usage, plan),
        'usage_summary': usage,
    }


async def partner_plans_payload(db: AsyncSession, partner: Partner) -> dict:
    await ensure_plans(db)
    plans = list(
        (
            await db.execute(
                select(PartnerPlan).where(PartnerPlan.is_active.is_(True)).order_by(PartnerPlan.sort_order, PartnerPlan.created_at)
            )
        ).scalars()
    )
    subscription, plan = await current_plan(db, partner)
    usage = await partner_usage(db, partner.id)
    return {
        'plans': [serialize_plan(item) for item in plans],
        'current': serialize_subscription(subscription, plan),
        'usage': usage_limits(usage, plan),
        'usage_summary': usage,
    }


async def change_partner_plan(
    db: AsyncSession, partner: Partner, plan_code: str, ip_address: str | None = None
) -> dict:
    code = (plan_code or '').strip().lower()
    target = (
        await db.execute(select(PartnerPlan).where(PartnerPlan.code == code, PartnerPlan.is_active.is_(True)))
    ).scalar_one_or_none()
    if not target:
        raise DomainError('plan_not_found', 'Subscription plan not found.', 404)
    subscription, current = await current_plan(db, partner)
    if target.id == current.id:
        return await partner_plans_payload(db, partner)

    if target.price_paise > 0:
        # Paid upgrades are intentionally gated until a payment provider is configured; plan
        # limits are still sourced from the database catalogue above.
        raise DomainError(
            'payment_not_configured',
            f'Online payment is not configured yet. Contact PelliJodi support to activate the {target.name} plan.',
            503,
            details={'plan_code': target.code, 'price_inr': target.price_paise / 100},
        )

    usage = await partner_usage(db, partner.id)
    problems = []
    if not is_unlimited(target.max_profiles) and usage['total_profiles'] > target.max_profiles:
        problems.append(f'{usage["total_profiles"]} profiles exceed the {target.max_profiles} profile limit')
    if not is_unlimited(target.max_active_profiles) and usage['active_profiles'] > target.max_active_profiles:
        problems.append(
            f'{usage["active_profiles"]} active profiles exceed the {target.max_active_profiles} active profile limit'
        )
    if problems:
        raise DomainError(
            'plan_downgrade_blocked',
            'Your current usage exceeds the selected plan. ' + '; '.join(problems) + '.',
            409,
            details={'problems': problems, 'plan_code': target.code},
        )

    now = utcnow()
    subscription.status = 'canceled'
    expires_at = now + timedelta(days=target.duration_days) if target.duration_days else None
    replacement = PartnerSubscription(
        partner_id=partner.id,
        plan_id=target.id,
        status='active',
        started_at=now,
        expires_at=expires_at,
    )
    db.add(replacement)
    await db.flush()
    partner.subscription_id = replacement.id
    add_activity(
        db,
        partner_id=partner.id,
        action='subscription_changed',
        description=f'Switched subscription plan from {current.name} to {target.name}',
        entity_type='subscription',
        entity_id=str(replacement.id),
    )
    add_audit(
        db,
        partner_id=partner.id,
        action='partner.subscription_changed',
        entity_type='subscription',
        entity_id=str(replacement.id),
        ip_address=ip_address,
        details={'from': current.code, 'to': target.code},
    )
    await db.commit()
    return await partner_plans_payload(db, partner)
