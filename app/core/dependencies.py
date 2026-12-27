from uuid import UUID

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.exceptions import AuthenticationError, PermissionDeniedError
from app.core.security import decode_token
from app.infrastructure.database.models import Partner, PartnerSession, User, UserSession
from app.infrastructure.database.session import get_db

bearer = HTTPBearer(auto_error=False)


async def user_with_profile(db: AsyncSession, user_id) -> User | None:
    result = await db.execute(select(User).options(selectinload(User.profile)).where(User.id == user_id))
    return result.scalar_one_or_none()


async def get_current_user(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
    db: AsyncSession = Depends(get_db),
) -> User:
    if not credentials:
        raise AuthenticationError()
    payload = decode_token(credentials.credentials, expected_type='access')
    user_id = payload.get('sub')
    session_id = payload.get('sid')
    if not user_id or not session_id:
        raise AuthenticationError('Token does not contain a valid session.')
    user = await user_with_profile(db, user_id)
    session = await db.get(UserSession, session_id)
    if not user or not user.is_active or not session or session.user_id != user.id or not session.is_valid:
        raise AuthenticationError('This session has expired or been revoked.')
    request.state.user = user
    request.state.session = session
    return user


async def require_staff(user: User = Depends(get_current_user)) -> User:
    if not user.is_staff and user.role not in {'admin', 'super_admin'}:
        raise PermissionDeniedError('Administrator access is required.')
    return user


async def require_super_admin(user: User = Depends(get_current_user)) -> User:
    if user.role != 'super_admin':
        raise PermissionDeniedError('Super admin access is required.')
    return user


async def get_current_partner(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
    db: AsyncSession = Depends(get_db),
) -> Partner:
    """Resolve the authenticated partner from a partner-scoped JWT and active session."""
    if not credentials:
        raise AuthenticationError('Partner authentication is required.')
    payload = decode_token(credentials.credentials, expected_type='access', expected_scope='partner')
    partner_id = payload.get('sub')
    session_id = payload.get('sid')
    if not partner_id or not session_id:
        raise AuthenticationError('Token does not contain a valid partner session.')
    try:
        partner_key = UUID(str(partner_id))
        session_key = UUID(str(session_id))
    except ValueError as exc:
        raise AuthenticationError('Token does not contain a valid partner session.') from exc
    partner = await db.get(Partner, partner_key)
    session = await db.get(PartnerSession, session_key)
    if (
        not partner
        or not partner.is_active
        or not session
        or str(session.partner_id) != str(partner.id)
        or not session.is_valid
    ):
        raise AuthenticationError('This partner session has expired or been revoked.')
    request.state.partner = partner
    request.state.partner_session = session
    return partner
