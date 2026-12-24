from fastapi import APIRouter, Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dependencies import get_current_user
from app.infrastructure.database.models import User
from app.infrastructure.database.session import get_db
from app.shared.responses import ok

from .service import DiscoveryService, MatchService

router = APIRouter(prefix='/discovery', tags=['discovery'])


@router.get('/')
async def discovery(request: Request, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    result = await DiscoveryService.discover(db, user, dict(request.query_params))
    return ok(result['data'], result['meta'])


@router.get('/recommended/')
async def recommended(user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    result = await MatchService.recommended(db, user)
    return ok(result['data'], result['meta'])


@router.get('/recently-joined/')
async def recently_joined(request: Request, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    params = dict(request.query_params)
    params['sort'] = 'recent'
    result = await DiscoveryService.discover(db, user, params)
    return ok(result['data'], result['meta'])


@router.get('/recently-viewed/')
async def recently_viewed(request: Request, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    result = await DiscoveryService.recently_viewed(db, user, dict(request.query_params))
    return ok(result['data'], result['meta'])
