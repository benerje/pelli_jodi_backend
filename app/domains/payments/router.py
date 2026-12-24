from uuid import UUID

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.dependencies import get_current_user
from app.core.exceptions import DomainError
from app.domains.subscriptions.service import SubscriptionService, serialize_plan
from app.infrastructure.database.models import Payment, SubscriptionPlan, User
from app.infrastructure.database.session import get_db
from app.shared.pagination import Page, page_params
from app.shared.responses import ok, page_meta

from .service import PaymentService

router = APIRouter(tags=['subscriptions', 'payments'])


class OrderCreate(BaseModel):
    plan_code: str
    idempotency_key: str = Field(min_length=8, max_length=128)


class PaymentVerify(BaseModel):
    order_id: str
    payment_id: str
    signature: str


@router.get('/subscriptions/plans/')
async def plans(db: AsyncSession = Depends(get_db)):
    result = await SubscriptionService.plans(db)
    return ok([serialize_plan(plan) for plan in result])


@router.get('/subscriptions/me/')
async def my_subscription(user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    subscription = await SubscriptionService.current(db, user.id)
    if not subscription:
        return ok(None)
    plan = await db.get(SubscriptionPlan, subscription.plan_id)
    if not plan:
        raise DomainError('plan_not_found', 'Subscription plan not found.', 404)
    return ok(
        {
            'status': subscription.status,
            'started_at': subscription.started_at.isoformat(),
            'expires_at': subscription.expires_at.isoformat(),
            'plan': serialize_plan(plan),
        }
    )


@router.post('/payments/orders/', status_code=201)
async def create_order(payload: OrderCreate, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    payment = await PaymentService.create_order(db, user.id, payload.plan_code, payload.idempotency_key)
    return ok(
        {
            'payment_id': str(payment.id),
            'provider_order_id': payment.provider_order_id,
            'amount_paise': payment.amount_paise,
            'currency': payment.currency,
            'key_id': get_settings().payment_key_id,
        }
    )


@router.post('/payments/verify/')
async def verify(payload: PaymentVerify, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    payment = await PaymentService.verify_payment(
        db,
        user.id,
        order_id=payload.order_id,
        payment_id=payload.payment_id,
        signature=payload.signature,
    )
    return ok({'payment_id': str(payment.id), 'status': payment.status})


@router.post('/payments/{payment_id}/refund/')
async def refund(payment_id: UUID, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    payment = await PaymentService.refund(db, user.id, payment_id)
    return ok({'payment_id': str(payment.id), 'status': payment.status})


@router.get('/payments/history/')
async def history(
    page: Page = Depends(page_params),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    query = select(Payment).where(Payment.user_id == user.id).order_by(Payment.created_at.desc())
    total = await db.scalar(select(func.count()).select_from(query.subquery()))
    payments = (await db.execute(query.offset(page.offset).limit(page.page_size))).scalars()
    return ok(
        [
            {
                'id': str(payment.id),
                'amount_paise': payment.amount_paise,
                'currency': payment.currency,
                'status': payment.status,
                'provider': payment.provider,
                'provider_order_id': payment.provider_order_id,
                'created_at': payment.created_at.isoformat(),
            }
            for payment in payments
        ],
        page_meta(page.page, page.page_size, total or 0),
    )


@router.post('/payments/webhook/')
async def webhook(request: Request, db: AsyncSession = Depends(get_db)):
    signature = request.headers.get('X-Razorpay-Signature', '')
    body = await request.body()
    result = await PaymentService.handle_webhook(db, body, signature)
    return ok(result)
