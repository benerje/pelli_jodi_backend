"""Partner authentication, account settings and business branding."""

import hashlib
import hmac
import logging
import re
import secrets
import uuid
from datetime import UTC, datetime, timedelta
from uuid import UUID

from fastapi import UploadFile
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from app.core.config import get_settings
from app.core.exceptions import AuthenticationError, DomainError, RateLimitError
from app.core.security import (
    create_partner_access_token,
    create_partner_refresh_token,
    decode_token,
    hash_secret,
    verify_secret,
)
from app.domains.media.service import validate_image
from app.domains.partners.audit import add_activity, add_audit
from app.domains.partners.common import business_type_label, partner_logo_url
from app.domains.partners.subscriptions import current_plan
from app.infrastructure.cache.redis import cache
from app.infrastructure.database.models import (
    Partner,
    PartnerRevokedToken,
    PartnerSession,
    PasswordResetToken,
    utcnow,
)
from app.infrastructure.storage.service import delete_object, save_object
from app.shared.async_utils import maybe_await

logger = logging.getLogger(__name__)

_DIGITS = re.compile(r'\D')


def token_expiry(payload: dict) -> datetime:
    return datetime.fromtimestamp(payload['exp'], UTC)


def _clean_identifier(value: str) -> str:
    value = (value or '').strip().lower()
    if '@' in value:
        return value
    digits = _DIGITS.sub('', value)
    if len(digits) == 12 and digits.startswith('91'):
        digits = digits[2:]
    elif len(digits) == 11 and digits.startswith('0'):
        digits = digits[1:]
    return digits


def reset_storage_key(identifier: str) -> str:
    """Namespace partner reset codes away from member reset codes in the shared table."""
    return hashlib.sha256(f'partner-pwdreset:{identifier}'.encode()).hexdigest()


def reset_code_hash(storage_key: str, code: str) -> str:
    return hmac.new(
        get_settings().jwt_secret_key.encode(), f'{storage_key}:{code}'.encode(), hashlib.sha256
    ).hexdigest()


def serialize_partner(partner: Partner) -> dict:
    return {
        'id': str(partner.id),
        'business_name': partner.business_name,
        'owner_name': partner.owner_name,
        'email': partner.email,
        'mobile': partner.mobile,
        'business_type': partner.business_type,
        'business_type_label': business_type_label(partner.business_type),
        'business_location': partner.business_location,
        'business_address': partner.business_address,
        'business_description': partner.business_description,
        'business_logo_key': partner.business_logo_key,
        'logo_url': partner_logo_url(partner),
        'contact_email': partner.contact_email,
        'contact_phone': partner.contact_phone,
        'whatsapp_number': partner.whatsapp_number,
        'website': partner.website,
        'social_links': partner.social_links or [],
        'verification_status': partner.verification_status,
        'verified': partner.verification_status == 'verified',
        'is_active': partner.is_active,
        'created_at': partner.created_at.isoformat() if partner.created_at else None,
    }


class PartnerAuthService:
    # ------------------------------------------------------------------ helpers
    @staticmethod
    async def find_partner(db: AsyncSession, identifier: str) -> Partner | None:
        cleaned = _clean_identifier(identifier)
        if not cleaned:
            return None
        column = Partner.email if '@' in cleaned else Partner.mobile
        return (await db.execute(select(Partner).where(column == cleaned))).scalar_one_or_none()

    @staticmethod
    def _auth_payload(partner: Partner, session: PartnerSession, remember_me: bool = True) -> dict:
        settings = get_settings()
        return {
            'access': create_partner_access_token(str(partner.id), str(session.id)),
            'refresh': create_partner_refresh_token(str(partner.id), str(session.id)),
            'token_type': 'Bearer',
            'scope': 'partner',
            'expires_in': settings.access_token_minutes * 60,
            'remember_me': remember_me,
            'session_id': str(session.id),
            'partner': serialize_partner(partner),
        }

    @staticmethod
    async def _issue_session(
        db: AsyncSession, partner: Partner, remember_me: bool, ip_address: str | None, user_agent: str
    ) -> dict:
        settings = get_settings()
        # Keep partner sessions long-lived; refresh rolls expiry forward.
        lifetime_days = settings.refresh_token_days
        session = PartnerSession(
            partner_id=partner.id,
            ip_address=ip_address,
            user_agent=(user_agent or '')[:512],
            last_seen_at=utcnow(),
            expires_at=utcnow() + timedelta(days=lifetime_days),
        )
        db.add(session)
        await db.flush()
        payload = PartnerAuthService._auth_payload(partner, session, remember_me)
        await db.commit()
        return payload

    # ------------------------------------------------------------------ registration / login
    @staticmethod
    async def register(db: AsyncSession, payload: dict, ip_address: str | None, user_agent: str) -> dict:
        settings = get_settings()
        password = payload['password']
        if len(password) < settings.password_min_length:
            raise DomainError(
                'weak_password', f'Password must be at least {settings.password_min_length} characters.'
            )
        if await PartnerAuthService.find_partner(db, payload['email']):
            raise DomainError('partner_exists', 'A partner account with this email already exists. Sign in instead.', 409)
        if await PartnerAuthService.find_partner(db, payload['mobile']):
            raise DomainError('partner_exists', 'A partner account with this mobile number already exists. Sign in instead.', 409)

        password_hash = await run_in_threadpool(hash_secret, password)
        partner = Partner(
            business_name=payload['business_name'],
            owner_name=payload.get('owner_name', ''),
            email=payload['email'],
            mobile=payload['mobile'],
            password_hash=password_hash,
            business_type=payload.get('business_type', 'marriage_bureau'),
            business_location=payload.get('business_location', ''),
            contact_email=payload['email'],
            contact_phone=payload['mobile'],
            whatsapp_number=payload['mobile'],
            verification_status='unverified',
            is_active=True,
        )
        db.add(partner)
        try:
            await db.flush()
        except IntegrityError as exc:
            await db.rollback()
            raise DomainError('partner_exists', 'A partner account with this email or mobile already exists.', 409) from exc

        # Provisioning the Free subscription also commits the new partner row.
        await current_plan(db, partner)
        add_activity(
            db,
            partner_id=partner.id,
            action='registered',
            description='Partner business registered on PelliJodi',
            entity_type='partner',
            entity_id=str(partner.id),
        )
        add_audit(
            db,
            partner_id=partner.id,
            action='partner.registered',
            entity_type='partner',
            entity_id=str(partner.id),
            ip_address=ip_address,
        )
        await db.commit()
        return await PartnerAuthService._issue_session(db, partner, True, ip_address, user_agent)

    @staticmethod
    async def login(
        db: AsyncSession,
        identifier: str,
        password: str,
        remember_me: bool,
        ip_address: str | None,
        user_agent: str,
    ) -> dict:
        settings = get_settings()
        cleaned = _clean_identifier(identifier)
        failure_key = f'partner:login:fail:{cleaned}'
        failures = int(await cache.get_json(failure_key, 0) or 0)
        if failures >= settings.login_failure_limit:
            raise RateLimitError('Too many sign-in attempts. Please try again later.')

        partner = await PartnerAuthService.find_partner(db, cleaned)
        valid = bool(
            partner
            and partner.password_hash
            and await run_in_threadpool(verify_secret, partner.password_hash, password)
        )
        if not valid:
            window = settings.login_failure_window_seconds
            await cache.increment(failure_key, window)
            await cache.increment(f'partner:login:fail:ip:{ip_address or "unknown"}', window)
            if partner:
                add_audit(
                    db,
                    partner_id=partner.id,
                    action='partner.login_failed',
                    entity_type='partner_session',
                    ip_address=ip_address,
                    details={'reason': 'invalid_credentials'},
                )
                await db.commit()
            raise AuthenticationError('Invalid email/phone or password.')
        if not partner.is_active:
            raise DomainError('account_unavailable', 'This partner account is unavailable. Contact support.', 403)

        await cache.delete(failure_key)
        add_audit(
            db,
            partner_id=partner.id,
            action='partner.login',
            entity_type='partner_session',
            ip_address=ip_address,
            details={'remember_me': remember_me},
        )
        await db.commit()
        return await PartnerAuthService._issue_session(db, partner, remember_me, ip_address, user_agent)

    # ------------------------------------------------------------------ tokens / sessions
    @staticmethod
    async def refresh(db: AsyncSession, refresh: str) -> dict:
        payload = decode_token(refresh, expected_type='refresh', expected_scope='partner')
        jti = payload.get('jti')
        revoked = (
            await db.execute(select(PartnerRevokedToken).where(PartnerRevokedToken.jti == jti))
        ).scalar_one_or_none()
        if revoked:
            raise AuthenticationError('Refresh token has been revoked.')
        try:
            session = await db.get(PartnerSession, UUID(str(payload.get('sid'))))
            partner = await db.get(Partner, UUID(str(payload.get('sub'))))
        except ValueError as exc:
            raise AuthenticationError('This session has expired or been revoked.') from exc
        if (
            not session
            or not session.is_active
            or session.revoked_at is not None
            or not partner
            or str(session.partner_id) != str(partner.id)
            or not partner.is_active
        ):
            raise AuthenticationError('This session has expired or been revoked.')
        db.add(PartnerRevokedToken(jti=jti, partner_id=partner.id, expires_at=token_expiry(payload)))
        try:
            await db.flush()
        except IntegrityError as exc:
            await db.rollback()
            raise AuthenticationError('Refresh token has already been used.') from exc
        settings = get_settings()
        session.last_seen_at = utcnow()
        # Keep partner session alive on every refresh (rolling expiry).
        session.expires_at = utcnow() + timedelta(days=settings.refresh_token_days)
        await db.commit()
        return {
            'access': create_partner_access_token(str(partner.id), str(session.id)),
            'refresh': create_partner_refresh_token(str(partner.id), str(session.id)),
            'token_type': 'Bearer',
            'scope': 'partner',
            'expires_in': settings.access_token_minutes * 60,
        }

    @staticmethod
    async def logout(db: AsyncSession, partner: Partner, refresh: str) -> None:
        try:
            payload = decode_token(refresh, expected_type='refresh', expected_scope='partner')
        except DomainError:
            return
        if str(payload.get('sub')) != str(partner.id):
            return
        try:
            session = await db.get(PartnerSession, UUID(str(payload.get('sid'))))
        except ValueError:
            return
        if session and str(session.partner_id) == str(partner.id):
            db.add(PartnerRevokedToken(jti=payload['jti'], partner_id=partner.id, expires_at=token_expiry(payload)))
            session.is_active = False
            session.revoked_at = utcnow()
            await db.commit()

    @staticmethod
    async def logout_all(db: AsyncSession, partner: Partner) -> None:
        await db.execute(
            update(PartnerSession)
            .where(PartnerSession.partner_id == partner.id, PartnerSession.is_active.is_(True))
            .values(is_active=False, revoked_at=utcnow())
        )
        await db.commit()

    # ------------------------------------------------------------------ password reset
    @staticmethod
    async def _active_reset_token(db: AsyncSession, storage_key: str) -> PasswordResetToken | None:
        result = await db.execute(
            select(PasswordResetToken)
            .where(
                PasswordResetToken.identifier == storage_key,
                PasswordResetToken.consumed_at.is_(None),
                PasswordResetToken.expires_at > utcnow(),
            )
            .order_by(PasswordResetToken.created_at.desc())
            .limit(1)
        )
        return result.scalar_one_or_none()

    @staticmethod
    async def forgot_password(db: AsyncSession, identifier: str, ip_address: str | None) -> dict:
        settings = get_settings()
        cleaned = _clean_identifier(identifier)
        storage_key = reset_storage_key(cleaned)
        response = {
            'message': 'If a partner account exists for that email or phone, a reset code has been sent.',
            'expires_in': settings.password_reset_ttl_seconds,
            'resend_in': settings.password_reset_resend_seconds,
        }
        allowed, _ = await cache.rate_limit(
            f'partner:pwdreset:send:id:{storage_key[:24]}', settings.password_reset_send_limit_identifier, 3600
        )
        if not allowed:
            raise RateLimitError('Too many reset requests. Please try again later.')
        allowed, _ = await cache.rate_limit(
            f'partner:pwdreset:send:ip:{ip_address or "unknown"}', settings.password_reset_send_limit_ip, 3600
        )
        if not allowed:
            raise RateLimitError('Too many reset requests from this network. Please try again later.')

        now = utcnow()
        active = await PartnerAuthService._active_reset_token(db, storage_key)
        if active and active.created_at > now - timedelta(seconds=settings.password_reset_resend_seconds):
            raise RateLimitError(
                f'Please wait {settings.password_reset_resend_seconds} seconds before requesting another code.'
            )
        code = settings.password_reset_static_code or f'{secrets.randbelow(1_000_000):06d}'
        await db.execute(
            update(PasswordResetToken)
            .where(PasswordResetToken.identifier == storage_key, PasswordResetToken.consumed_at.is_(None))
            .values(consumed_at=now)
        )
        db.add(
            PasswordResetToken(
                identifier=storage_key,
                code_hash=reset_code_hash(storage_key, code),
                expires_at=now + timedelta(seconds=settings.password_reset_ttl_seconds),
                attempts=0,
            )
        )
        await db.commit()

        partner = await PartnerAuthService.find_partner(db, cleaned)
        if partner:
            add_audit(
                db,
                partner_id=partner.id,
                action='partner.password_reset_requested',
                entity_type='partner',
                entity_id=str(partner.id),
                ip_address=ip_address,
            )
            await db.commit()
            from app.workers.tasks.notifications import send_password_reset

            send_password_reset.delay(partner.email, 'email', code)
        return response

    @staticmethod
    async def reset_password(db: AsyncSession, identifier: str, code: str, new_password: str) -> dict:
        settings = get_settings()
        if len(new_password) < settings.password_min_length:
            raise DomainError(
                'weak_password', f'Password must be at least {settings.password_min_length} characters.'
            )
        cleaned = _clean_identifier(identifier)
        storage_key = reset_storage_key(cleaned)
        token = await PartnerAuthService._active_reset_token(db, storage_key)
        if not token or token.attempts >= settings.password_reset_max_attempts:
            raise DomainError('invalid_reset_code', 'The reset code is invalid or has expired.')
        if not hmac.compare_digest(token.code_hash, reset_code_hash(storage_key, code.strip())):
            token.attempts += 1
            if token.attempts >= settings.password_reset_max_attempts:
                token.consumed_at = utcnow()
            await db.commit()
            raise DomainError('invalid_reset_code', 'The reset code is invalid or has expired.')
        partner = await PartnerAuthService.find_partner(db, cleaned)
        if not partner:
            raise DomainError('invalid_reset_code', 'The reset code is invalid or has expired.')
        partner.password_hash = await run_in_threadpool(hash_secret, new_password)
        token.consumed_at = utcnow()
        await db.execute(
            update(PartnerSession)
            .where(PartnerSession.partner_id == partner.id, PartnerSession.is_active.is_(True))
            .values(is_active=False, revoked_at=utcnow())
        )
        add_audit(
            db,
            partner_id=partner.id,
            action='partner.password_reset',
            entity_type='partner',
            entity_id=str(partner.id),
        )
        await db.commit()
        return {'reset': True}

    @staticmethod
    async def change_password(
        db: AsyncSession,
        partner: Partner,
        current_password: str,
        new_password: str,
        current_session_id=None,
        ip_address: str | None = None,
    ) -> dict:
        settings = get_settings()
        if not partner.password_hash or not await run_in_threadpool(verify_secret, partner.password_hash, current_password):
            raise DomainError('invalid_current_password', 'Your current password is incorrect.')
        if len(new_password) < settings.password_min_length:
            raise DomainError(
                'weak_password', f'Password must be at least {settings.password_min_length} characters.'
            )
        partner.password_hash = await run_in_threadpool(hash_secret, new_password)
        query = update(PartnerSession).where(
            PartnerSession.partner_id == partner.id, PartnerSession.is_active.is_(True)
        )
        if current_session_id is not None:
            query = query.where(PartnerSession.id != current_session_id)
        await db.execute(query.values(is_active=False, revoked_at=utcnow()))
        add_audit(
            db,
            partner_id=partner.id,
            action='partner.password_changed',
            entity_type='partner',
            entity_id=str(partner.id),
            ip_address=ip_address,
        )
        await db.commit()
        return {'changed': True}

    # ------------------------------------------------------------------ account / business profile
    @staticmethod
    async def update_account(
        db: AsyncSession, partner: Partner, data: dict, ip_address: str | None = None
    ) -> Partner:
        for field in ('owner_name', 'email', 'mobile'):
            if field in data and data[field] is not None:
                value = data[field]
                if field in ('email', 'mobile') and value != getattr(partner, field):
                    existing = await PartnerAuthService.find_partner(db, value)
                    if existing and existing.id != partner.id:
                        raise DomainError(
                            'partner_exists',
                            'That email is already used by another partner account.'
                            if field == 'email'
                            else 'That mobile number is already used by another partner account.',
                            409,
                        )
                setattr(partner, field, value)
        add_audit(
            db,
            partner_id=partner.id,
            action='partner.account_updated',
            entity_type='partner',
            entity_id=str(partner.id),
            ip_address=ip_address,
            details={'fields': sorted(key for key in data if key in {'owner_name', 'email', 'mobile'})},
        )
        try:
            await db.commit()
        except IntegrityError as exc:
            await db.rollback()
            raise DomainError('partner_exists', 'That email or mobile number is already in use.', 409) from exc
        await db.refresh(partner)
        return partner

    @staticmethod
    async def update_business(
        db: AsyncSession, partner: Partner, data: dict, ip_address: str | None = None
    ) -> Partner:
        fields = {
            'business_name',
            'owner_name',
            'business_type',
            'business_location',
            'business_address',
            'business_description',
            'contact_email',
            'contact_phone',
            'whatsapp_number',
            'website',
            'social_links',
        }
        changed = []
        for field in fields & data.keys():
            value = data[field]
            if field == 'social_links' and value is not None:
                value = [link.model_dump() if hasattr(link, 'model_dump') else link for link in value]
            setattr(partner, field, value)
            changed.append(field)
        add_activity(
            db,
            partner_id=partner.id,
            action='business_updated',
            description='Business profile details updated',
            entity_type='partner',
            entity_id=str(partner.id),
        )
        add_audit(
            db,
            partner_id=partner.id,
            action='partner.business_updated',
            entity_type='partner',
            entity_id=str(partner.id),
            ip_address=ip_address,
            details={'fields': sorted(changed)},
        )
        await db.commit()
        return partner

    @staticmethod
    async def upload_logo(
        db: AsyncSession, partner: Partner, upload: UploadFile, ip_address: str | None = None
    ) -> Partner:
        data = await upload.read()
        extension, width, height = validate_image(data, upload.content_type or 'image/png')
        object_key = f'partners/{partner.id}/logo-{uuid.uuid4()}.{extension}'
        await maybe_await(save_object(object_key, data, upload.content_type or 'image/png'))
        previous_key = partner.business_logo_key
        partner.business_logo_key = object_key
        add_activity(
            db,
            partner_id=partner.id,
            action='business_logo_updated',
            description='Business logo updated',
            entity_type='partner',
            entity_id=str(partner.id),
        )
        add_audit(
            db,
            partner_id=partner.id,
            action='partner.business_logo_uploaded',
            entity_type='partner',
            entity_id=str(partner.id),
            ip_address=ip_address,
            details={'width': width, 'height': height},
        )
        await db.commit()
        if previous_key and previous_key != object_key:
            try:
                await maybe_await(delete_object(previous_key))
            except Exception:
                logger.warning('Could not delete previous partner logo object', exc_info=True)
        return partner

    @staticmethod
    async def remove_logo(db: AsyncSession, partner: Partner, ip_address: str | None = None) -> Partner:
        previous_key = partner.business_logo_key
        partner.business_logo_key = ''
        add_activity(
            db,
            partner_id=partner.id,
            action='business_logo_removed',
            description='Business logo removed',
            entity_type='partner',
            entity_id=str(partner.id),
        )
        add_audit(
            db,
            partner_id=partner.id,
            action='partner.business_logo_removed',
            entity_type='partner',
            entity_id=str(partner.id),
            ip_address=ip_address,
        )
        await db.commit()
        if previous_key:
            try:
                await maybe_await(delete_object(previous_key))
            except Exception:
                logger.warning('Could not delete partner logo object', exc_info=True)
        return partner
