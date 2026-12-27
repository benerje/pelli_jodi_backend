"""Partner portal HTTP API: auth, dashboard, profiles, business branding, plans, enquiries."""

from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dependencies import get_current_partner
from app.domains.partners import business_service, dashboard_service, ocr_service, profile_service
from app.domains.partners.audit import client_ip
from app.domains.partners.auth_service import PartnerAuthService, serialize_partner
from app.domains.partners.schemas import (
    BusinessUpdate,
    ChangePasswordRequest,
    ForgotPasswordRequest,
    PartnerInterestAction,
    PartnerLogin,
    PartnerProfileWrite,
    PartnerRegister,
    PartnerSettingsUpdate,
    RefreshRequest,
    ResetPasswordRequest,
    SubscriptionChangeRequest,
)
from app.domains.partners.subscriptions import current_plan, serialize_subscription
from app.infrastructure.database.models import Partner, PartnerActivity
from app.infrastructure.database.session import get_db
from app.shared.responses import ok

auth_router = APIRouter(prefix='/partner/auth', tags=['partner-auth'])
portal_router = APIRouter(prefix='/partner', tags=['partner-portal'])
business_router = APIRouter(prefix='/businesses', tags=['businesses'])


class PhotoUpdate(BaseModel):
    is_primary: bool | None = None
    is_private: bool | None = None


# --------------------------------------------------------------------------- partner auth
@auth_router.post('/register/', status_code=201)
async def register(payload: PartnerRegister, request: Request, db: AsyncSession = Depends(get_db)):
    data = payload.model_dump()
    data.pop('confirm_password', None)
    result = await PartnerAuthService.register(db, data, client_ip(request), request.headers.get('User-Agent', ''))
    return ok(result)


@auth_router.post('/login/')
async def login(payload: PartnerLogin, request: Request, db: AsyncSession = Depends(get_db)):
    result = await PartnerAuthService.login(
        db,
        payload.identifier,
        payload.password,
        payload.remember_me,
        client_ip(request),
        request.headers.get('User-Agent', ''),
    )
    return ok(result)


@auth_router.post('/refresh/')
async def refresh(payload: RefreshRequest, db: AsyncSession = Depends(get_db)):
    return ok(await PartnerAuthService.refresh(db, payload.refresh))


@auth_router.post('/logout/')
async def logout(
    payload: RefreshRequest,
    partner: Partner = Depends(get_current_partner),
    db: AsyncSession = Depends(get_db),
):
    await PartnerAuthService.logout(db, partner, payload.refresh)
    return ok({'signed_out': True})


@auth_router.post('/logout-all/')
async def logout_all(partner: Partner = Depends(get_current_partner), db: AsyncSession = Depends(get_db)):
    await PartnerAuthService.logout_all(db, partner)
    return ok({'signed_out': True})


@auth_router.get('/me/')
async def me(partner: Partner = Depends(get_current_partner), db: AsyncSession = Depends(get_db)):
    subscription, plan = await current_plan(db, partner)
    await db.refresh(partner)
    return ok({**serialize_partner(partner), 'subscription': serialize_subscription(subscription, plan)})


@auth_router.post('/forgot-password/')
async def forgot_password(payload: ForgotPasswordRequest, request: Request, db: AsyncSession = Depends(get_db)):
    return ok(await PartnerAuthService.forgot_password(db, payload.identifier, client_ip(request)))


@auth_router.post('/reset-password/')
async def reset_password(payload: ResetPasswordRequest, db: AsyncSession = Depends(get_db)):
    return ok(await PartnerAuthService.reset_password(db, payload.identifier, payload.code, payload.new_password))


@auth_router.post('/change-password/')
async def change_password(
    payload: ChangePasswordRequest,
    request: Request,
    partner: Partner = Depends(get_current_partner),
    db: AsyncSession = Depends(get_db),
):
    session = getattr(request.state, 'partner_session', None)
    return ok(
        await PartnerAuthService.change_password(
            db,
            partner,
            payload.current_password,
            payload.new_password,
            current_session_id=session.id if session else None,
            ip_address=client_ip(request),
        )
    )


# --------------------------------------------------------------------------- dashboard
@portal_router.get('/dashboard/')
async def dashboard(partner: Partner = Depends(get_current_partner), db: AsyncSession = Depends(get_db)):
    return ok(await dashboard_service.partner_dashboard(db, partner))


@portal_router.get('/activity/')
async def activity(partner: Partner = Depends(get_current_partner), db: AsyncSession = Depends(get_db)):
    rows = (
        await db.execute(
            select(PartnerActivity)
            .where(PartnerActivity.partner_id == partner.id)
            .order_by(PartnerActivity.created_at.desc())
            .limit(50)
        )
    ).scalars().all()
    return ok(
        [
            {
                'id': str(item.id),
                'action': item.action,
                'description': item.description,
                'entity_type': item.entity_type,
                'entity_id': item.entity_id,
                'created_at': item.created_at.isoformat() if item.created_at else None,
            }
            for item in rows
        ]
    )


# --------------------------------------------------------------------------- profiles
@portal_router.get('/profiles/')
async def list_profiles(
    request: Request,
    partner: Partner = Depends(get_current_partner),
    db: AsyncSession = Depends(get_db),
):
    result = await profile_service.list_partner_profiles(db, partner, dict(request.query_params))
    return ok(result['data'], result['meta'])


@portal_router.post('/profiles/', status_code=201)
async def create_profile(
    payload: PartnerProfileWrite,
    request: Request,
    partner: Partner = Depends(get_current_partner),
    db: AsyncSession = Depends(get_db),
):
    data = payload.model_dump(exclude_unset=True, exclude_none=True)
    profile = await profile_service.create_partner_profile(db, partner, data, client_ip(request))
    return ok(await profile_service.partner_profile_payload(db, partner, profile))


@portal_router.post('/profiles/import-biodata/')
async def import_biodata(
    partner: Partner = Depends(get_current_partner),
    image: UploadFile | None = File(default=None),
    text: str = Form(default=''),
):
    extracted_text = (text or '').strip()
    image_name = (image.filename or '') if image is not None else ''
    if image is not None:
        content = await image.read()
        if content:
            ocr_text = ocr_service.extract_text_from_image(content, image.content_type)
            extracted_text = '\n'.join(part for part in [extracted_text, ocr_text] if part).strip()
        elif not extracted_text:
            return ok({'extracted_text': '', 'fields': {}, 'message': f'The selected image could not be read{f" ({image_name})" if image_name else ""}. Please try another photo or paste the text.'})
    if not extracted_text:
        return ok({'extracted_text': '', 'fields': {}, 'message': 'No text was detected. Try a clearer photo, or paste the biodata text and click Extract.'})

    fields = ocr_service.parse_biodata_text(extracted_text)
    return ok({
        'extracted_text': extracted_text,
        'fields': fields,
        'message': 'Details extracted. Review and edit before saving.' if fields else 'Text extracted, but no known fields were detected. You can still copy details manually.',
    })


@portal_router.get('/profiles/{profile_id}/')
async def get_profile(
    profile_id: UUID,
    partner: Partner = Depends(get_current_partner),
    db: AsyncSession = Depends(get_db),
):
    profile = await profile_service.get_partner_profile(db, partner, profile_id)
    return ok(await profile_service.partner_profile_payload(db, partner, profile))


@portal_router.patch('/profiles/{profile_id}/')
async def update_profile(
    profile_id: UUID,
    payload: PartnerProfileWrite,
    request: Request,
    partner: Partner = Depends(get_current_partner),
    db: AsyncSession = Depends(get_db),
):
    profile = await profile_service.get_partner_profile(db, partner, profile_id)
    data = payload.model_dump(exclude_unset=True, exclude_none=True)
    updated = await profile_service.update_partner_profile(db, partner, profile, data, client_ip(request))
    return ok(await profile_service.partner_profile_payload(db, partner, updated))


@portal_router.delete('/profiles/{profile_id}/')
async def delete_profile(
    profile_id: UUID,
    request: Request,
    partner: Partner = Depends(get_current_partner),
    db: AsyncSession = Depends(get_db),
):
    profile = await profile_service.get_partner_profile(db, partner, profile_id)
    await profile_service.delete_partner_profile(db, partner, profile, client_ip(request))
    return ok({'deleted': True, 'id': str(profile_id)})


@portal_router.post('/profiles/{profile_id}/publish/')
async def publish_profile(
    profile_id: UUID,
    request: Request,
    partner: Partner = Depends(get_current_partner),
    db: AsyncSession = Depends(get_db),
):
    profile = await profile_service.get_partner_profile(db, partner, profile_id)
    updated = await profile_service.publish_partner_profile(db, partner, profile, client_ip(request))
    return ok(await profile_service.partner_profile_payload(db, partner, updated))


@portal_router.post('/profiles/{profile_id}/unpublish/')
async def unpublish_profile(
    profile_id: UUID,
    request: Request,
    partner: Partner = Depends(get_current_partner),
    db: AsyncSession = Depends(get_db),
):
    profile = await profile_service.get_partner_profile(db, partner, profile_id)
    updated = await profile_service.unpublish_partner_profile(db, partner, profile, client_ip(request))
    return ok(await profile_service.partner_profile_payload(db, partner, updated))


@portal_router.post('/profiles/{profile_id}/lock/')
async def lock_profile(
    profile_id: UUID,
    request: Request,
    partner: Partner = Depends(get_current_partner),
    db: AsyncSession = Depends(get_db),
):
    profile = await profile_service.get_partner_profile(db, partner, profile_id)
    updated = await profile_service.lock_partner_profile(db, partner, profile, client_ip(request))
    return ok(await profile_service.partner_profile_payload(db, partner, updated))


@portal_router.post('/profiles/{profile_id}/unlock/')
async def unlock_profile(
    profile_id: UUID,
    request: Request,
    partner: Partner = Depends(get_current_partner),
    db: AsyncSession = Depends(get_db),
):
    profile = await profile_service.get_partner_profile(db, partner, profile_id)
    updated = await profile_service.unlock_partner_profile(db, partner, profile, client_ip(request))
    return ok(await profile_service.partner_profile_payload(db, partner, updated))


@portal_router.post('/profiles/{profile_id}/photos/', status_code=201)
async def upload_profile_photo(
    profile_id: UUID,
    request: Request,
    photo: UploadFile = File(...),
    partner: Partner = Depends(get_current_partner),
    db: AsyncSession = Depends(get_db),
):
    profile = await profile_service.get_partner_profile(db, partner, profile_id)
    uploaded = await profile_service.upload_partner_photo(db, partner, profile, photo, client_ip(request))
    return ok(uploaded)


@portal_router.patch('/profiles/{profile_id}/photos/{photo_id}/')
async def update_profile_photo(
    profile_id: UUID,
    photo_id: UUID,
    payload: PhotoUpdate,
    request: Request,
    partner: Partner = Depends(get_current_partner),
    db: AsyncSession = Depends(get_db),
):
    profile = await profile_service.get_partner_profile(db, partner, profile_id)
    updates = payload.model_dump(exclude_unset=True, exclude_none=True)
    if updates.get('is_primary') is False:
        updates.pop('is_primary')
    photo = await profile_service.update_partner_photo(
        db, partner, profile, photo_id, ip_address=client_ip(request), **updates
    )
    return ok(photo)


@portal_router.delete('/profiles/{profile_id}/photos/{photo_id}/')
async def delete_profile_photo(
    profile_id: UUID,
    photo_id: UUID,
    request: Request,
    partner: Partner = Depends(get_current_partner),
    db: AsyncSession = Depends(get_db),
):
    profile = await profile_service.get_partner_profile(db, partner, profile_id)
    await profile_service.delete_partner_photo(db, partner, profile, photo_id, client_ip(request))
    return ok({'deleted': True})


# --------------------------------------------------------------------------- enquiries
@portal_router.get('/interests/')
async def list_interests(
    request: Request,
    partner: Partner = Depends(get_current_partner),
    db: AsyncSession = Depends(get_db),
):
    result = await profile_service.list_partner_interests(db, partner, dict(request.query_params))
    return ok(result['data'], result['meta'])


@portal_router.patch('/interests/{interest_id}/')
async def respond_interest(
    interest_id: UUID,
    payload: PartnerInterestAction,
    request: Request,
    partner: Partner = Depends(get_current_partner),
    db: AsyncSession = Depends(get_db),
):
    return ok(
        await profile_service.respond_partner_interest(
            db, partner, interest_id, payload.action, client_ip(request)
        )
    )


# --------------------------------------------------------------------------- business profile
@portal_router.get('/business/')
async def get_business(partner: Partner = Depends(get_current_partner), db: AsyncSession = Depends(get_db)):
    subscription, plan = await current_plan(db, partner)
    await db.refresh(partner)
    return ok({**serialize_partner(partner), 'subscription': serialize_subscription(subscription, plan)})


@portal_router.patch('/business/')
async def update_business(
    payload: BusinessUpdate,
    request: Request,
    partner: Partner = Depends(get_current_partner),
    db: AsyncSession = Depends(get_db),
):
    data = payload.model_dump(exclude_unset=True, exclude_none=True)
    if 'social_links' in data and data['social_links'] is not None:
        data['social_links'] = [link for link in data['social_links'] if link.get('url')]
    updated = await PartnerAuthService.update_business(db, partner, data, client_ip(request))
    return ok(serialize_partner(updated))


@portal_router.post('/business/logo/')
async def upload_logo(
    request: Request,
    logo: UploadFile = File(...),
    partner: Partner = Depends(get_current_partner),
    db: AsyncSession = Depends(get_db),
):
    updated = await PartnerAuthService.upload_logo(db, partner, logo, client_ip(request))
    return ok(serialize_partner(updated))


@portal_router.delete('/business/logo/')
async def remove_logo(
    request: Request,
    partner: Partner = Depends(get_current_partner),
    db: AsyncSession = Depends(get_db),
):
    updated = await PartnerAuthService.remove_logo(db, partner, client_ip(request))
    return ok(serialize_partner(updated))


# --------------------------------------------------------------------------- plans + settings
@portal_router.get('/plans/')
async def plans(partner: Partner = Depends(get_current_partner), db: AsyncSession = Depends(get_db)):
    return ok(await dashboard_service.partner_plans_payload(db, partner))


@portal_router.post('/subscription/change/')
async def change_subscription(
    payload: SubscriptionChangeRequest,
    request: Request,
    partner: Partner = Depends(get_current_partner),
    db: AsyncSession = Depends(get_db),
):
    return ok(
        await dashboard_service.change_partner_plan(db, partner, payload.plan_code, client_ip(request))
    )


@portal_router.get('/settings/')
async def get_settings(partner: Partner = Depends(get_current_partner), db: AsyncSession = Depends(get_db)):
    subscription, plan = await current_plan(db, partner)
    await db.refresh(partner)
    return ok({**serialize_partner(partner), 'subscription': serialize_subscription(subscription, plan)})


@portal_router.patch('/settings/')
async def update_settings(
    payload: PartnerSettingsUpdate,
    request: Request,
    partner: Partner = Depends(get_current_partner),
    db: AsyncSession = Depends(get_db),
):
    data = payload.model_dump(exclude_unset=True, exclude_none=True)
    updated = await PartnerAuthService.update_account(db, partner, data, client_ip(request))
    return ok(serialize_partner(updated))


# --------------------------------------------------------------------------- public business discovery
@business_router.get('/')
async def businesses(request: Request, db: AsyncSession = Depends(get_db)):
    items = await business_service.list_businesses(db, dict(request.query_params))
    return ok(items, {'total': len(items)})


@business_router.get('/{business_id}/')
async def business_detail(business_id: UUID, db: AsyncSession = Depends(get_db)):
    return ok(await business_service.business_detail(db, business_id))


@business_router.get('/{business_id}/profiles/')
async def business_profiles(business_id: UUID, request: Request, db: AsyncSession = Depends(get_db)):
    result = await business_service.business_profiles(db, business_id, dict(request.query_params))
    return ok(result['data'], result['meta'])
