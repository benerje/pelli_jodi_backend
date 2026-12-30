import hashlib
import hmac
import secrets
from datetime import UTC, datetime, timedelta

import httpx

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from app.core.config import get_settings
from app.core.exceptions import AuthenticationError, DomainError, RateLimitError
from app.core.security import create_access_token, create_refresh_token, decode_token, hash_secret, verify_secret
from app.domains.authentication.schemas import identifier_kind
from app.infrastructure.cache.redis import cache
from app.infrastructure.database.models import (
    Device,
    LoginHistory,
    PasswordResetToken,
    RevokedToken,
    User,
    UserSession,
    utcnow,
)


def token_expiry(payload: dict) -> datetime:
    return datetime.fromtimestamp(payload['exp'], UTC)


def hash_reset_code(identifier: str, code: str) -> str:
    return hmac.new(
        get_settings().jwt_secret_key.encode(), f'pwdreset:{identifier}:{code}'.encode(), hashlib.sha256
    ).hexdigest()


class AuthService:
    # ------------------------------------------------------------------ helpers
    @staticmethod
    async def _find_user(db: AsyncSession, identifier: str) -> User | None:
        column = User.email if identifier_kind(identifier) == 'email' else User.mobile_number
        return (await db.execute(select(User).where(column == identifier))).scalar_one_or_none()

    @staticmethod
    def _record_history(
        db: AsyncSession,
        user_id,
        identifier: str,
        ip_address: str | None,
        user_agent: str,
        success: bool,
        failure_reason: str = '',
    ) -> None:
        db.add(
            LoginHistory(
                user_id=user_id,
                identifier=identifier[:254],
                ip_address=ip_address,
                user_agent=user_agent[:512],
                success=success,
                failure_reason=failure_reason,
            )
        )

    @staticmethod
    async def _register_device(db: AsyncSession, user: User, data: dict) -> Device | None:
        installation_id = data.get('installation_id') or ''
        if not installation_id:
            return None
        device = (
            await db.execute(
                select(Device).where(Device.user_id == user.id, Device.installation_id == installation_id[:128])
            )
        ).scalar_one_or_none()
        if not device:
            device = Device(user_id=user.id, installation_id=installation_id[:128])
            db.add(device)
        device.platform = data.get('platform', 'android')
        device.name = data.get('device_name', '')[:128]
        device.push_token = data.get('push_token', '')[:512]
        device.last_seen_at = utcnow()
        await db.flush()
        return device

    @staticmethod
    async def _issue_session(
        db: AsyncSession,
        user: User,
        device_data: dict,
        ip_address: str | None,
        user_agent: str,
        is_new_user: bool,
        profile=None,
    ) -> dict:
        settings = get_settings()
        device = await AuthService._register_device(db, user, device_data)
        session = UserSession(
            user_id=user.id,
            device_id=device.id if device else None,
            ip_address=ip_address,
            user_agent=user_agent[:512],
            expires_at=utcnow() + timedelta(days=settings.refresh_token_days),
        )
        db.add(session)
        await db.flush()
        user.last_seen_at = utcnow()
        await db.commit()
        return AuthService._auth_payload(user, session, is_new_user, profile)

    @staticmethod
    def _auth_payload(user: User, session: UserSession, is_new_user: bool, profile) -> dict:
        settings = get_settings()
        return {
            'access': create_access_token(str(user.id), str(session.id)),
            'refresh': create_refresh_token(str(user.id), str(session.id)),
            'token_type': 'Bearer',
            'expires_in': settings.access_token_minutes * 60,
            'is_new_user': is_new_user,
            'user': {'id': str(user.id), 'mobile_number': user.mobile_number, 'email': user.email, 'role': user.role, 'is_staff': user.is_staff},
            'session_id': str(session.id),
            'profile': (
                {
                    'id': str(profile.id),
                    'status': profile.status,
                    'completion_percentage': profile.completion_percentage,
                }
                if profile
                else None
            ),
        }

    # ------------------------------------------------------------------ account
    @staticmethod
    async def register(db: AsyncSession, payload: dict, ip_address: str | None, user_agent: str) -> dict:
        settings = get_settings()
        email = payload['email']
        mobile_number = payload.get('mobile_number')
        password = payload['password']
        if len(password) < settings.password_min_length:
            raise DomainError(
                'weak_password', f'Password must be at least {settings.password_min_length} characters.'
            )
        for value in (email, mobile_number):
            if value and await AuthService._find_user(db, value):
                raise DomainError(
                    'account_exists', 'An account with this email or phone already exists. Sign in instead.', 409
                )
        identity = {'email': email}
        if mobile_number:
            identity['mobile_number'] = mobile_number
        # Argon2 is deliberately CPU-expensive: keep it off the event loop.
        password_hash = await run_in_threadpool(hash_secret, password)
        user = User(**identity, password_hash=password_hash)
        db.add(user)
        try:
            await db.flush()
        except IntegrityError as exc:
            await db.rollback()
            raise DomainError(
                'account_exists', 'An account with this email or phone already exists. Sign in instead.', 409
            ) from exc
        AuthService._record_history(db, user.id, email, ip_address, user_agent, True)
        return await AuthService._issue_session(db, user, payload, ip_address, user_agent, True, profile=None)

    @staticmethod
    async def login(db: AsyncSession, payload: dict, ip_address: str | None, user_agent: str) -> dict:
        settings = get_settings()
        identifier = payload['identifier']
        failures = int(await cache.get_json(f'login:fail:{identifier}', 0) or 0)
        if failures >= settings.login_failure_limit:
            raise RateLimitError('Too many sign-in attempts. Please try again later.')

        user = await AuthService._find_user(db, identifier)
        valid = bool(
            user
            and user.password_hash
            and await run_in_threadpool(verify_secret, user.password_hash, payload['password'])
        )
        if not valid:
            window = settings.login_failure_window_seconds
            await cache.increment(f'login:fail:{identifier}', window)
            await cache.increment(f'login:fail:ip:{ip_address or "unknown"}', window)
            AuthService._record_history(
                db, user.id if user else None, identifier, ip_address, user_agent, False, 'invalid_credentials'
            )
            await db.commit()
            raise AuthenticationError('Invalid email/phone or password.')
        if not user or not user.is_active:
            raise DomainError('account_unavailable', 'This account is unavailable. Contact support.', 403)

        await cache.delete(f'login:fail:{identifier}')
        AuthService._record_history(db, user.id, identifier, ip_address, user_agent, True)
        return await AuthService._issue_session(
            db, user, payload, ip_address, user_agent, False, profile=user.profile
        )

    @staticmethod
    async def _verify_google_token(id_token: str | None, access_token: str | None) -> dict:
        settings = get_settings()
        allowed_audiences = {
            cid.strip() for cid in (settings.google_client_ids or '').split(',') if cid.strip()
        }
        async with httpx.AsyncClient(timeout=10.0) as client:
            if id_token:
                resp = await client.get(
                    'https://oauth2.googleapis.com/tokeninfo',
                    params={'id_token': id_token},
                )
                if resp.status_code != 200:
                    raise AuthenticationError('Could not verify Google sign-in token.')
                claims = resp.json()
                if str(claims.get('email_verified', '')).lower() != 'true':
                    raise AuthenticationError('Google account email is not verified.')
                if allowed_audiences and claims.get('aud') not in allowed_audiences:
                    raise AuthenticationError('Google sign-in token audience is invalid.')
                return claims

            resp = await client.get(
                'https://www.googleapis.com/oauth2/v3/userinfo',
                headers={'Authorization': f'Bearer {access_token}'},
            )
            if resp.status_code != 200:
                raise AuthenticationError('Could not verify Google sign-in token.')
            claims = resp.json()
            if not claims.get('email_verified'):
                raise AuthenticationError('Google account email is not verified.')
            if allowed_audiences:
                info_resp = await client.get(
                    'https://oauth2.googleapis.com/tokeninfo',
                    params={'access_token': access_token},
                )
                if info_resp.status_code != 200:
                    raise AuthenticationError('Could not verify Google sign-in token.')
                info = info_resp.json()
                if info.get('aud') not in allowed_audiences and info.get('azp') not in allowed_audiences:
                    raise AuthenticationError('Google sign-in token audience is invalid.')
            return claims

    @staticmethod
    async def google_login(db: AsyncSession, payload: dict, ip_address: str | None, user_agent: str) -> dict:
        claims = await AuthService._verify_google_token(
            payload.get('id_token'), payload.get('access_token')
        )
        email = (claims.get('email') or '').strip().lower()
        if not email:
            raise AuthenticationError('Google account did not provide an email address.')

        user = await AuthService._find_user(db, email)
        is_new_user = False
        if not user:
            user = User(email=email, password_hash='')
            db.add(user)
            try:
                await db.flush()
            except IntegrityError as exc:
                await db.rollback()
                raise DomainError('account_conflict', 'An account with this email already exists.', 409) from exc
            is_new_user = True
        elif not user.is_active:
            raise DomainError('account_unavailable', 'This account is unavailable. Contact support.', 403)

        AuthService._record_history(db, user.id, email, ip_address, user_agent, True)
        return await AuthService._issue_session(
            db, user, payload, ip_address, user_agent, is_new_user, profile=None if is_new_user else user.profile
        )

    @staticmethod
    async def _active_reset_token(db: AsyncSession, identifier: str) -> PasswordResetToken | None:
        result = await db.execute(
            select(PasswordResetToken)
            .where(
                PasswordResetToken.identifier == identifier,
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
        response = {
            'message': 'If an account exists for that email or phone, a reset code has been sent.',
            'expires_in': settings.password_reset_ttl_seconds,
            'resend_in': settings.password_reset_resend_seconds,
        }
        allowed, _ = await cache.rate_limit(
            f'pwdreset:send:id:{identifier}', settings.password_reset_send_limit_identifier, 3600
        )
        if not allowed:
            raise RateLimitError('Too many reset requests. Please try again later.')
        allowed, _ = await cache.rate_limit(
            f'pwdreset:send:ip:{ip_address or "unknown"}', settings.password_reset_send_limit_ip, 3600
        )
        if not allowed:
            raise RateLimitError('Too many reset requests from this network. Please try again later.')

        now = utcnow()
        active = await AuthService._active_reset_token(db, identifier)
        if active and active.created_at > now - timedelta(seconds=settings.password_reset_resend_seconds):
            raise RateLimitError(
                f'Please wait {settings.password_reset_resend_seconds} seconds before requesting another code.'
            )

        code = settings.password_reset_static_code or f'{secrets.randbelow(1_000_000):06d}'
        # Invalidate previous active tokens for this identifier, then store the new one in DB.
        # DB storage is the source of truth so reset works across Worker isolates.
        await db.execute(
            update(PasswordResetToken)
            .where(PasswordResetToken.identifier == identifier, PasswordResetToken.consumed_at.is_(None))
            .values(consumed_at=now)
        )
        db.add(
            PasswordResetToken(
                identifier=identifier,
                code_hash=hash_reset_code(identifier, code),
                expires_at=now + timedelta(seconds=settings.password_reset_ttl_seconds),
                attempts=0,
            )
        )
        await db.commit()

        user = await AuthService._find_user(db, identifier)
        if user:
            from app.workers.tasks.notifications import send_password_reset

            # Prefer the account email (the user asked for email resets); fall back to SMS.
            if user.email:
                send_password_reset.delay(user.email, 'email', code)
            elif user.mobile_number:
                send_password_reset.delay(user.mobile_number, 'mobile', code)
        return response

    @staticmethod
    async def reset_password(db: AsyncSession, identifier: str, code: str, new_password: str) -> dict:
        settings = get_settings()
        if len(new_password) < settings.password_min_length:
            raise DomainError(
                'weak_password', f'Password must be at least {settings.password_min_length} characters.'
            )

        token = await AuthService._active_reset_token(db, identifier)
        if not token or token.attempts >= settings.password_reset_max_attempts:
            raise DomainError('invalid_reset_code', 'The reset code is invalid or has expired.')

        if not hmac.compare_digest(token.code_hash, hash_reset_code(identifier, code)):
            token.attempts += 1
            if token.attempts >= settings.password_reset_max_attempts:
                token.consumed_at = utcnow()
            await db.commit()
            raise DomainError('invalid_reset_code', 'The reset code is invalid or has expired.')

        user = await AuthService._find_user(db, identifier)
        if not user:
            raise DomainError('invalid_reset_code', 'The reset code is invalid or has expired.')
        user.password_hash = await run_in_threadpool(hash_secret, new_password)
        token.consumed_at = utcnow()
        await db.execute(
            update(UserSession)
            .where(UserSession.user_id == user.id, UserSession.is_active.is_(True))
            .values(is_active=False, revoked_at=utcnow())
        )
        AuthService._record_history(db, user.id, identifier, None, '', True, 'password_reset')
        await db.commit()
        await cache.delete(
            f'pwdreset:code:{identifier}',
            f'pwdreset:attempts:{identifier}',
            f'pwdreset:cooldown:{identifier}',
            f'pwdreset:lock:{identifier}',
        )
        return {'reset': True}

    # ------------------------------------------------------------------ sessions
    @staticmethod
    async def assert_refresh_valid(db: AsyncSession, refresh: str) -> tuple[dict, UserSession]:
        payload = decode_token(refresh, expected_type='refresh')
        jti = payload.get('jti')
        revoked = (await db.execute(select(RevokedToken).where(RevokedToken.jti == jti))).scalar_one_or_none()
        if revoked:
            raise AuthenticationError('Refresh token has been revoked.')
        session = await db.get(UserSession, payload.get('sid'))
        if not session or not session.is_active or session.revoked_at is not None or str(payload.get('sub')) != str(session.user_id):
            raise AuthenticationError('This session has expired or been revoked.')
        return payload, session

    @staticmethod
    async def refresh(db: AsyncSession, refresh: str) -> dict:
        payload, session = await AuthService.assert_refresh_valid(db, refresh)
        user = await db.get(User, session.user_id)
        if not user or not user.is_active:
            raise AuthenticationError('This account is unavailable.')
        db.add(RevokedToken(jti=payload['jti'], user_id=user.id, expires_at=token_expiry(payload)))
        try:
            await db.flush()
        except Exception as exc:
            await db.rollback()
            raise AuthenticationError('Refresh token has already been used.') from exc
        settings = get_settings()
        result = {
            'access': create_access_token(str(user.id), str(session.id)),
            'refresh': create_refresh_token(str(user.id), str(session.id)),
            'token_type': 'Bearer',
            'expires_in': settings.access_token_minutes * 60,
        }
        session.last_seen_at = utcnow()
        # Keep the session alive on every refresh (rolling expiry).
        session.expires_at = utcnow() + timedelta(days=settings.refresh_token_days)
        await db.commit()
        return result

    @staticmethod
    async def logout(db: AsyncSession, user: User, refresh: str) -> None:
        try:
            payload = decode_token(refresh, expected_type='refresh')
            session = await db.get(UserSession, payload.get('sid'))
        except DomainError:
            return
        if session and session.user_id == user.id:
            db.add(RevokedToken(jti=payload['jti'], user_id=user.id, expires_at=token_expiry(payload)))
            session.is_active = False
            session.revoked_at = utcnow()
            await db.commit()

    @staticmethod
    async def logout_all(db: AsyncSession, user: User, refresh: str | None = None) -> None:
        if refresh:
            payload = decode_token(refresh, expected_type='refresh')
            db.add(RevokedToken(jti=payload['jti'], user_id=user.id, expires_at=token_expiry(payload)))
        await db.execute(
            update(UserSession)
            .where(UserSession.user_id == user.id, UserSession.is_active.is_(True))
            .values(is_active=False, revoked_at=utcnow())
        )
        await db.commit()

    @staticmethod
    async def delete_account(db: AsyncSession, user: User) -> None:
        profile = user.profile
        if profile:
            profile.is_deleted = True
            profile.deleted_at = utcnow()
            profile.status = 'draft'
        user.is_active = False
        await db.execute(
            update(UserSession)
            .where(UserSession.user_id == user.id, UserSession.is_active.is_(True))
            .values(is_active=False, revoked_at=utcnow())
        )
        identifier = user.email or user.mobile_number or ''
        AuthService._record_history(db, user.id, identifier, None, '', True, 'account_deleted')
        await db.commit()
