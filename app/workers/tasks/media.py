import logging
from io import BytesIO

from PIL import Image

from app.core.config import IS_WORKER_RUNTIME
from app.infrastructure.database.models import ProfilePhoto
from app.infrastructure.database.session import SyncSessionLocal
from app.infrastructure.storage.service import delete_object, read_object, save_object
from app.shared.async_utils import maybe_await
from app.workers.task_compat import shared_task

logger = logging.getLogger(__name__)


async def _process_photo_variants_worker(photo_id: str) -> str:
    """Worker-runtime variant generation using fetch-backed object storage."""
    with SyncSessionLocal() as db:
        photo = db.get(ProfilePhoto, photo_id)
        if not photo:
            return 'missing'
        try:
            data = await maybe_await(read_object(photo.object_key))
            image = Image.open(BytesIO(data)).convert('RGB')
            for name, size in (('thumbnail', (320, 320)), ('medium', (1024, 1024))):
                resized = image.copy()
                resized.thumbnail(size, Image.Resampling.LANCZOS)
                buffer = BytesIO()
                resized.save(buffer, format='JPEG', quality=82, optimize=True)
                key = f'profiles/{photo.profile_id}/variants/{photo.id}-{name}.jpg'
                await maybe_await(save_object(key, buffer.getvalue(), 'image/jpeg'))
                setattr(photo, f'{name}_key', key)
            db.commit()
            return 'processed'
        except Exception as exc:  # noqa: BLE001 - background task logs storage/decoding failures
            logger.warning('Photo variant processing failed for %s: %s', photo_id, type(exc).__name__)
            return 'failed'


@shared_task(bind=True, max_retries=3, retry_backoff=15)
def process_photo_variants(self, photo_id: str) -> str:
    if IS_WORKER_RUNTIME:
        from app.infrastructure.worker_compat import run_background

        run_background(_process_photo_variants_worker(photo_id))
        return 'queued'
    with SyncSessionLocal() as db:
        photo = db.get(ProfilePhoto, photo_id)
        if not photo:
            return 'missing'
        try:
            image = Image.open(BytesIO(read_object(photo.object_key))).convert('RGB')
            for name, size in (('thumbnail', (320, 320)), ('medium', (1024, 1024))):
                resized = image.copy()
                resized.thumbnail(size, Image.Resampling.LANCZOS)
                buffer = BytesIO()
                resized.save(buffer, format='JPEG', quality=82, optimize=True)
                key = f'profiles/{photo.profile_id}/variants/{photo.id}-{name}.jpg'
                save_object(key, buffer.getvalue(), 'image/jpeg')
                setattr(photo, f'{name}_key', key)
            db.commit()
            return 'processed'
        except Exception as exc:  # retry any storage or decoding failure
            logger.warning('Photo variant processing failed for %s: %s', photo_id, type(exc).__name__)
            raise self.retry(exc=exc) from exc


async def _delete_photo_objects_worker(object_keys: list[str]) -> int:
    deleted = 0
    for key in object_keys:
        try:
            await maybe_await(delete_object(key))
            deleted += 1
        except Exception as exc:  # noqa: BLE001 - best-effort cleanup of orphaned objects
            logger.warning('Failed to delete stored object %s: %s', key, type(exc).__name__)
    return deleted


@shared_task()
def delete_photo_objects(object_keys: list[str]) -> int:
    if IS_WORKER_RUNTIME:
        from app.infrastructure.worker_compat import run_background

        run_background(_delete_photo_objects_worker(object_keys))
        return len(object_keys)
    deleted = 0
    for key in object_keys:
        try:
            delete_object(key)
            deleted += 1
        except Exception as exc:  # noqa: BLE001 - best-effort cleanup of orphaned objects
            logger.warning('Failed to delete stored object %s: %s', key, type(exc).__name__)
            continue
    return deleted
