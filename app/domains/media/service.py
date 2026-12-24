import uuid
from io import BytesIO
from uuid import UUID

from fastapi import UploadFile
from PIL import Image, UnidentifiedImageError
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.config import get_settings
from app.core.exceptions import DomainError
from app.domains.profiles.service import ProfileService, get_own_profile, invalidate_profile
from app.infrastructure.database.models import ProfilePhoto
from app.infrastructure.database.transactions import after_commit
from app.infrastructure.storage.service import save_object
from app.shared.async_utils import maybe_await

EXTENSIONS = {'JPEG': 'jpg', 'PNG': 'png', 'WEBP': 'webp'}


def validate_image(data: bytes, content_type: str) -> tuple[str, int, int]:
    settings = get_settings()
    if len(data) > settings.max_photo_upload_bytes:
        raise DomainError('photo_too_large', 'Photo exceeds the maximum allowed size.')
    if content_type not in {'image/jpeg', 'image/png', 'image/webp'}:
        raise DomainError('invalid_photo_type', 'Only JPEG, PNG and WebP photos are allowed.')
    try:
        image = Image.open(BytesIO(data))
        image.verify()
        image = Image.open(BytesIO(data))
        image.load()
    except (UnidentifiedImageError, OSError) as exc:
        raise DomainError('invalid_image', 'The uploaded file is not a valid image.') from exc
    extension = EXTENSIONS.get(image.format or '')
    if not extension:
        raise DomainError('invalid_photo_type', 'Unsupported image format.')
    return extension, image.width, image.height


class PhotoService:
    @staticmethod
    async def upload(db: AsyncSession, user_id, upload: UploadFile, is_private: bool = False) -> ProfilePhoto:
        profile = await get_own_profile(db, user_id)
        if not profile:
            raise DomainError('profile_not_found', 'Create your profile before adding photos.', 400)
        data = await upload.read()
        extension, width, height = validate_image(data, upload.content_type or '')
        object_key = f'profiles/{profile.id}/{uuid.uuid4()}.{extension}'
        await maybe_await(save_object(object_key, data, upload.content_type or 'image/jpeg'))
        is_first = not profile.photos
        next_order = (await db.scalar(select(func.max(ProfilePhoto.sort_order)).where(ProfilePhoto.profile_id == profile.id)) or 0) + 1
        photo = ProfilePhoto(
            profile_id=profile.id,
            object_key=object_key,
            mime_type=upload.content_type or 'image/jpeg',
            size_bytes=len(data),
            width=width,
            height=height,
            sort_order=next_order,
            is_private=is_private,
            is_primary=is_first,
            moderation_status='approved' if get_settings().photo_auto_approve else 'pending',
        )
        db.add(photo)
        await db.flush()
        profile.photos.append(photo)
        from app.workers.tasks.media import process_photo_variants

        after_commit(db, lambda: process_photo_variants.delay(str(photo.id)))
        await ProfileService.recalculate(db, profile)
        await db.commit()
        await invalidate_profile(profile)
        return photo

    @staticmethod
    async def update(db: AsyncSession, user_id, photo_id: UUID | str, *, is_primary: bool | None = None, is_private: bool | None = None) -> ProfilePhoto:
        photo = (
            await db.execute(select(ProfilePhoto).where(ProfilePhoto.id == photo_id, ProfilePhoto.profile.has(user_id=user_id)).options(selectinload(ProfilePhoto.profile)))
        ).scalar_one_or_none()
        if not photo:
            raise DomainError('photo_not_found', 'Photo not found.', 404)
        if is_primary:
            await db.execute(
                update(ProfilePhoto)
                .where(ProfilePhoto.profile_id == photo.profile_id, ProfilePhoto.id != photo.id)
                .values(is_primary=False)
            )
            photo.is_primary = True
        if is_private is not None:
            photo.is_private = is_private
        await db.commit()
        await invalidate_profile(photo.profile)
        return photo

    @staticmethod
    async def delete(db: AsyncSession, user_id, photo_id: UUID | str) -> None:
        profile = await get_own_profile(db, user_id)
        if not profile:
            return
        photo = next((item for item in profile.photos if str(item.id) == str(photo_id)), None)
        if not photo:
            return
        keys = [photo.object_key, photo.thumbnail_key, photo.medium_key]
        was_primary = photo.is_primary
        remaining = [item for item in profile.photos if item is not photo]
        if photo in profile.photos:
            profile.photos.remove(photo)
        await db.delete(photo)
        await db.flush()
        if was_primary and remaining:
            replacement = min(remaining, key=lambda item: item.sort_order)
            replacement.is_primary = True
        await ProfileService.recalculate(db, profile)
        await db.commit()
        await invalidate_profile(profile)
        from app.workers.tasks.media import delete_photo_objects

        after_commit(db, lambda: delete_photo_objects.delay([key for key in keys if key]))
