import uuid
from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, UploadFile
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.dependencies import get_current_user
from app.core.exceptions import DomainError
from app.domains.matching.service import photo_urls
from app.domains.profiles.service import get_own_profile
from app.infrastructure.database.models import User
from app.infrastructure.database.session import get_db
from app.infrastructure.storage.service import presigned_upload_url
from app.shared.responses import ok

from .service import PhotoService

router = APIRouter(prefix='/profiles/me/photos', tags=['profiles'])


class PhotoUpdate(BaseModel):
    is_primary: bool | None = None
    is_private: bool | None = None


class PresignRequest(BaseModel):
    content_type: str = 'image/jpeg'


@router.get('/')
async def list_photos(user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    profile = await get_own_profile(db, user.id)
    return ok([photo_urls(photo) for photo in (profile.photos if profile else [])])


@router.post('/', status_code=201)
async def upload_photo(
    photo: UploadFile = File(...),
    is_private: bool = Form(False),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    result = await PhotoService.upload(db, user.id, photo, is_private)
    return ok(photo_urls(result))


@router.post('/presign/')
async def presign(payload: PresignRequest, user: User = Depends(get_current_user)):
    settings = get_settings()
    if not settings.s3_bucket:
        raise DomainError('storage_not_configured', 'S3-compatible storage is not configured.', 503)
    object_key = f'profiles/{user.id}/{uuid.uuid4()}.{payload.content_type.rsplit("/", 1)[-1].replace("jpeg", "jpg")}'
    return ok({'object_key': object_key, 'upload_url': presigned_upload_url(object_key, payload.content_type)})


@router.patch('/{photo_id}/')
async def update_photo(photo_id: UUID, payload: PhotoUpdate, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    updates = payload.model_dump(exclude_unset=True, exclude_none=True)
    if 'is_primary' in updates and not updates['is_primary']:
        updates.pop('is_primary')
    photo = await PhotoService.update(db, user.id, photo_id, **updates)
    return ok(photo_urls(photo))


@router.delete('/{photo_id}/')
async def delete_photo(photo_id: UUID, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    await PhotoService.delete(db, user.id, photo_id)
    return ok({'deleted': True})
