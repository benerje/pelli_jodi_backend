import logging
from io import BytesIO

from PIL import Image

from app.infrastructure.database.models import ProfilePhoto
from app.infrastructure.database.session import SyncSessionLocal
from app.infrastructure.storage.service import delete_object, read_object, save_object
from app.workers.celery_app import celery_app

logger = logging.getLogger(__name__)


@celery_app.task(bind=True, max_retries=3, retry_backoff=15)
def process_photo_variants(self, photo_id: str) -> str:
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


@celery_app.task
def delete_photo_objects(object_keys: list[str]) -> int:
    deleted = 0
    for key in object_keys:
        try:
            delete_object(key)
            deleted += 1
        except Exception as exc:  # noqa: BLE001 - best-effort cleanup of orphaned objects
            logger.warning('Failed to delete stored object %s: %s', key, type(exc).__name__)
            continue
    return deleted
