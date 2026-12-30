from uuid import UUID

from fastapi import APIRouter, Depends, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.config import get_settings
from app.core.dependencies import get_current_user
from app.infrastructure.database.models import User, UserSession
from app.infrastructure.database.session import get_db
from app.shared.responses import ok

from .schemas import (
    ForgotPasswordRequest,
    GoogleLoginRequest,
    LoginRequest,
    LogoutRequest,
    RefreshRequest,
    RegisterRequest,
    ResetPasswordRequest,
)
from .service import AuthService

router = APIRouter(prefix='/auth', tags=['auth'])


def client_ip(request: Request) -> str | None:
    # Only honour proxy headers when explicitly enabled behind a reverse proxy that
    # overwrites X-Forwarded-For (see deploy/nginx.conf). The last hop is the one
    # appended by our trusted proxy; untrusted clients cannot spoof it.
    if get_settings().trust_proxy_headers:
        forwarded = request.headers.get('X-Forwarded-For')
        if forwarded:
            candidate = forwarded.split(',')[-1].strip()
            if candidate:
                return candidate
    return request.client.host if request.client else None


@router.post('/register/', status_code=201)
async def register(payload: RegisterRequest, request: Request, db: AsyncSession = Depends(get_db)):
    result = await AuthService.register(
        db,
        payload.model_dump(),
        client_ip(request),
        request.headers.get('User-Agent', ''),
    )
    return ok(result)


@router.post('/login/')
async def login(payload: LoginRequest, request: Request, db: AsyncSession = Depends(get_db)):
    result = await AuthService.login(
        db,
        payload.model_dump(),
        client_ip(request),
        request.headers.get('User-Agent', ''),
    )
    return ok(result)


@router.post('/google/')
async def google_login(payload: GoogleLoginRequest, request: Request, db: AsyncSession = Depends(get_db)):
    result = await AuthService.google_login(
        db,
        payload.model_dump(),
        client_ip(request),
        request.headers.get('User-Agent', ''),
    )
    return ok(result)


@router.post('/forgot-password/')
async def forgot_password(payload: ForgotPasswordRequest, request: Request, db: AsyncSession = Depends(get_db)):
    return ok(await AuthService.forgot_password(db, payload.identifier, client_ip(request)))


@router.post('/reset-password/')
async def reset_password(payload: ResetPasswordRequest, db: AsyncSession = Depends(get_db)):
    return ok(await AuthService.reset_password(db, payload.identifier, payload.code, payload.new_password))


@router.post('/refresh/')
async def refresh(payload: RefreshRequest, db: AsyncSession = Depends(get_db)):
    return ok(await AuthService.refresh(db, payload.refresh))


@router.post('/logout/')
async def logout(payload: LogoutRequest, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    await AuthService.logout(db, user, payload.refresh)
    return ok({'signed_out': True})


@router.post('/logout-all/')
async def logout_all(payload: LogoutRequest | None = None, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    await AuthService.logout_all(db, user, payload.refresh if payload else None)
    return ok({'signed_out': True})


@router.get('/me/')
async def me(user: User = Depends(get_current_user)):
    profile = user.profile
    return ok(
        {
            'user': {'id': str(user.id), 'mobile_number': user.mobile_number, 'email': user.email, 'role': user.role, 'is_staff': user.is_staff},
            'profile': (
                {
                    'id': str(profile.id),
                    'status': profile.status,
                    'completion_percentage': profile.completion_percentage,
                    'full_name': profile.full_name,
                }
                if profile
                else None
            ),
        }
    )


@router.get('/sessions/')
async def sessions(user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    result = await db.execute(
        select(UserSession)
        .options(selectinload(UserSession.device))
        .where(UserSession.user_id == user.id, UserSession.is_active.is_(True))
        .order_by(UserSession.last_seen_at.desc())
        .limit(20)
    )
    return ok(
        [
            {
                'id': str(session.id),
                'device': session.device.name if session.device else None,
                'platform': session.device.platform if session.device else None,
                'last_seen_at': session.last_seen_at.isoformat(),
                'expires_at': session.expires_at.isoformat(),
            }
            for session in result.scalars()
        ]
    )


@router.delete('/sessions/{session_id}/')
async def revoke_session(session_id: UUID, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    from app.infrastructure.database.models import utcnow

    session = await db.get(UserSession, session_id)
    if session and session.user_id == user.id:
        session.is_active = False
        session.revoked_at = utcnow()
        await db.commit()
    return ok({'revoked': True})


@router.post('/delete-account/')
async def delete_account(user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    await AuthService.delete_account(db, user)
    return ok({'deleted': True})
