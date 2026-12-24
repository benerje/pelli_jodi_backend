from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dependencies import get_current_user
from app.infrastructure.database.models import User
from app.infrastructure.database.session import get_db
from app.shared.responses import ok

from .service import dashboard_payload

router = APIRouter(prefix='/dashboard', tags=['discovery'])


@router.get('/')
async def dashboard(user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    return ok(await dashboard_payload(db, user))
