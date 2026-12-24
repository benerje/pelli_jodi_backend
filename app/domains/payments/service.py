import hashlib
import hmac
import json
from uuid import UUID

import httpx
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.exceptions import DomainError, PermissionDeniedError
from app.domains.subscriptions.service import SubscriptionService
from app.infrastructure.database.models import (
    Payment,
    PaymentWebhookEvent,
    Subscription,
    SubscriptionPlan,
    utcnow,
)

RAZORPAY_API = 'https://api.razorpay.com/v1'


def require_payment_config() -> tuple[str, str]:
    settings = get_settings()
    if not settings.payment_key_id or not settings.payment_key_secret:
        raise DomainError('payment_not_configured', 'Payment provider credentials are not configured.', 503)
    return settings.payment_key_id, settings.payment_key_secret


class PaymentService:
    @staticmethod
    async def create_order(db: AsyncSession, user_id, plan_code: str, idempotency_key: str) -> Payment:
        key_id, key_secret = require_payment_config()
        plan = (await db.execute(select(SubscriptionPlan).where(SubscriptionPlan.code == plan_code, SubscriptionPlan.is_active.is_(True)))).scalar_one_or_none()
        if not plan:
            raise DomainError('plan_not_found', 'Subscription plan not found.', 404)
        existing = (
            await db.execute(select(Payment).where(Payment.user_id == user_id, Payment.idempotency_key == idempotency_key))
        ).scalar_one_or_none()
        if existing:
            return existing
        receipt = f'pj-{idempotency_key}'[:40]
        async with httpx.AsyncClient(timeout=10) as client:
            response = await client.post(
                f'{RAZORPAY_API}/orders',
                auth=(key_id, key_secret),
                json={'amount': plan.price_paise, 'currency': 'INR', 'receipt': receipt},
            )
        if response.status_code >= 400:
            raise DomainError('payment_order_failed', 'Could not create a payment order. Please try again.', 502)
        order = response.json()
        if not order.get('id'):
            raise DomainError('payment_order_failed', 'Payment provider returned an invalid order.', 502)
        payment = Payment(
            user_id=user_id,
            plan_id=plan.id,
            amount_paise=plan.price_paise,
            provider='razorpay',
            provider_order_id=order['id'],
            idempotency_key=idempotency_key,
            provider_response=order,
        )
        db.add(payment)
        try:
            await db.commit()
        except IntegrityError:
            # Concurrent retry with the same idempotency key: return the winner's order.
            await db.rollback()
            existing = (
                await db.execute(
                    select(Payment).where(Payment.user_id == user_id, Payment.idempotency_key == idempotency_key)
                )
            ).scalar_one()
            return existing
        return payment

    @staticmethod
    async def verify_payment(
        db: AsyncSession,
        user_id,
        *,
        order_id: str,
        payment_id: str,
        signature: str,
    ) -> Payment:
        key_id, key_secret = require_payment_config()
        payment = (
            await db.execute(
                select(Payment).where(Payment.user_id == user_id, Payment.provider_order_id == order_id).with_for_update()
            )
        ).scalar_one_or_none()
        if not payment:
            raise DomainError('payment_not_found', 'Payment order not found.', 404)
        if payment.status == 'success':
            return payment
        if payment.status == 'refunded':
            raise DomainError('payment_refunded', 'This payment has already been refunded.')
        expected = hmac.new(key_secret.encode(), f'{order_id}|{payment_id}'.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, signature):
            raise PermissionDeniedError('Payment signature verification failed.')
        async with httpx.AsyncClient(timeout=10) as client:
            response = await client.get(f'{RAZORPAY_API}/payments/{payment_id}', auth=(key_id, key_secret))
        if response.status_code >= 400:
            raise DomainError('payment_verification_failed', 'Could not verify payment with the provider.', 502)
        provider_payment = response.json()
        payment_status = provider_payment.get('status')
        if payment_status not in {'captured', 'authorized'}:
            raise DomainError('payment_not_successful', 'Payment has not been captured by the provider.')
        if (
            provider_payment.get('order_id') != order_id
            or provider_payment.get('amount') != payment.amount_paise
            or provider_payment.get('currency') != payment.currency
        ):
            raise DomainError('payment_mismatch', 'Payment details do not match the order.', 400)
        payment.status = 'success'
        payment.provider_payment_id = payment_id
        payment.provider_signature = signature
        payment.provider_response = provider_payment
        plan = await db.get(SubscriptionPlan, payment.plan_id)
        if not plan:
            raise DomainError('plan_not_found', 'Subscription plan not found.', 404)
        await SubscriptionService.activate(db, user_id, plan)
        await db.commit()
        return payment

    @staticmethod
    async def refund(db: AsyncSession, user_id, payment_id: UUID | str) -> Payment:
        key_id, key_secret = require_payment_config()
        payment = (
            await db.execute(select(Payment).where(Payment.id == payment_id, Payment.user_id == user_id).with_for_update())
        ).scalar_one_or_none()
        if not payment:
            raise DomainError('payment_not_found', 'Payment not found.', 404)
        if payment.status != 'success':
            raise DomainError('refund_not_allowed', 'Only successful payments can be refunded.')
        async with httpx.AsyncClient(timeout=10) as client:
            response = await client.post(
                f'{RAZORPAY_API}/payments/{payment.provider_payment_id}/refund',
                auth=(key_id, key_secret),
                json={'amount': payment.amount_paise},
            )
        if response.status_code >= 400:
            raise DomainError('refund_failed', 'Refund request failed with the payment provider.', 502)
        refund_result = response.json()
        if not isinstance(refund_result, dict) or refund_result.get('status') == 'failed':
            raise DomainError('refund_failed', 'Refund request was rejected by the payment provider.', 502)
        payment.status = 'refunded'
        payment.provider_response = refund_result
        subscription = (
            await db.execute(
                select(Subscription)
                .where(
                    Subscription.user_id == user_id,
                    Subscription.plan_id == payment.plan_id,
                    Subscription.status == 'active',
                )
                .with_for_update()
            )
        ).scalar_one_or_none()
        if subscription:
            subscription.status = 'cancelled'
        await db.commit()
        return payment

    @staticmethod
    async def handle_webhook(db: AsyncSession, raw_body: bytes, signature: str) -> dict:
        settings = get_settings()
        if not settings.payment_webhook_secret:
            raise DomainError('payment_not_configured', 'Payment webhook secret is not configured.', 503)
        expected = hmac.new(settings.payment_webhook_secret.encode(), raw_body, hashlib.sha256).hexdigest()
        if not signature or not hmac.compare_digest(expected, signature):
            raise PermissionDeniedError('Webhook signature verification failed.')
        try:
            payload = json.loads(raw_body)
        except (ValueError, UnicodeDecodeError) as exc:
            raise DomainError('invalid_webhook_payload', 'Webhook payload is not valid JSON.', 400) from exc
        if not isinstance(payload, dict):
            raise DomainError('invalid_webhook_payload', 'Webhook payload must be a JSON object.', 400)
        event_type = payload.get('event')
        raw_payload = payload.get('payload')
        body = raw_payload if isinstance(raw_payload, dict) else {}
        payment_section = body.get('payment')
        refund_section = body.get('refund')
        payment_entity = payment_section.get('entity') if isinstance(payment_section, dict) else {}
        refund_entity = refund_section.get('entity') if isinstance(refund_section, dict) else {}
        payment_entity = payment_entity if isinstance(payment_entity, dict) else {}
        refund_entity = refund_entity if isinstance(refund_entity, dict) else {}
        is_refund_event = isinstance(event_type, str) and event_type.startswith('refund.')
        entity = refund_entity if is_refund_event else payment_entity
        if not isinstance(entity, dict):
            entity = {}
        provider_payment_id = (
            entity.get('payment_id') if is_refund_event else entity.get('id')
        ) or ''
        event_id = f"{event_type or 'unknown'}:{entity.get('id') or provider_payment_id}"[:128]
        existing = (
            await db.execute(select(PaymentWebhookEvent).where(PaymentWebhookEvent.event_id == event_id))
        ).scalar_one_or_none()
        if existing and existing.processed_at:
            return {'received': True, 'duplicate': True}
        event = existing or PaymentWebhookEvent(
            provider='razorpay', event_id=event_id, payload=payload, signature_valid=True
        )
        if not existing:
            db.add(event)
        payment = None
        if provider_payment_id:
            payment = (
                await db.execute(select(Payment).where(Payment.provider_payment_id == provider_payment_id).with_for_update())
            ).scalar_one_or_none()
        order_id = entity.get('order_id') if not is_refund_event else None
        if not payment and order_id:
            payment = (
                await db.execute(select(Payment).where(Payment.provider_order_id == order_id).with_for_update())
            ).scalar_one_or_none()
        if payment:
            if event_type == 'payment.captured' and payment.status != 'success':
                matches = (
                    entity.get('amount') == payment.amount_paise
                    and entity.get('currency', payment.currency) == payment.currency
                    and entity.get('order_id') == payment.provider_order_id
                )
                if not matches:
                    event.error = 'payment amount, currency or order mismatch'
                else:
                    payment.status = 'success'
                    payment.provider_payment_id = provider_payment_id
                    payment.provider_response = entity
                    plan = await db.get(SubscriptionPlan, payment.plan_id)
                    if plan is None:
                        event.error = 'subscription plan missing'
                    else:
                        await SubscriptionService.activate(db, payment.user_id, plan)
            elif event_type == 'payment.failed':
                payment.status = 'failed'
            elif event_type in {'refund.processed', 'payment.refunded'}:
                refund_amount = entity.get('amount')
                if refund_amount is not None and refund_amount != payment.amount_paise:
                    event.error = 'refund amount mismatch'
                else:
                    payment.status = 'refunded'
                    subscription = (
                        await db.execute(
                            select(Subscription)
                            .where(
                                Subscription.user_id == payment.user_id,
                                Subscription.plan_id == payment.plan_id,
                                Subscription.status == 'active',
                            )
                            .with_for_update()
                        )
                    ).scalar_one_or_none()
                    if subscription:
                        subscription.status = 'cancelled'
        event.processed_at = utcnow()
        await db.commit()
        return {'received': True, 'duplicate': False}
