import uuid
from uuid import UUID

from fastapi import UploadFile
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from app.core.exceptions import DomainError
from app.infrastructure.database.models import AuditLog, Profile, ProfileVerification, utcnow
from app.infrastructure.storage.service import delete_object, read_object, save_object
from app.shared.async_utils import maybe_await

DOCUMENT_TYPES = {'government_id', 'passport', 'driving_license', 'aadhaar'}
VERIFICATION_STATUSES = {'pending', 'approved', 'rejected'}


def verification_payload(profile: Profile, record: ProfileVerification | None) -> dict:
    return {
        'status': profile.verification_status,
        'verified': profile.verification_status == 'verified',
        'verified_at': profile.verified_at.isoformat() if profile.verified_at else None,
        'latest_request': (
            {
                'id': str(record.id),
                'document_type': record.document_type,
                'status': record.status,
                'rejection_reason': record.rejection_reason,
                'submitted_at': record.created_at.isoformat(),
                'reviewed_at': record.reviewed_at.isoformat() if record.reviewed_at else None,
            }
            if record
            else None
        ),
    }


async def own_profile(db: AsyncSession, user_id) -> Profile:
    profile = (
        await db.execute(select(Profile).where(Profile.user_id == user_id, Profile.is_deleted.is_(False)))
    ).scalar_one_or_none()
    if not profile:
        raise DomainError('profile_not_found', 'Create your profile before requesting verification.', 400)
    return profile


async def latest_request(db: AsyncSession, profile_id) -> ProfileVerification | None:
    return (
        await db.execute(
            select(ProfileVerification)
            .where(ProfileVerification.profile_id == profile_id)
            .order_by(ProfileVerification.created_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()


class VerificationService:
    @staticmethod
    async def submit(db: AsyncSession, user_id, upload: UploadFile, document_type: str) -> dict:
        from app.domains.media.service import validate_image

        if document_type not in DOCUMENT_TYPES:
            raise DomainError('invalid_document_type', 'Choose a supported document type.')
        profile = await own_profile(db, user_id)
        if profile.verification_status == 'verified':
            raise DomainError('already_verified', 'This profile is already verified.', 409)
        if profile.verification_status == 'pending':
            raise DomainError('verification_pending', 'A verification request is already under review.', 409)

        data = await upload.read()
        extension, _, _ = validate_image(data, upload.content_type or '')
        object_key = f'private/verifications/{profile.id}/{uuid.uuid4()}.{extension}'
        await maybe_await(save_object(object_key, data, upload.content_type or 'image/jpeg'))
        record = ProfileVerification(
            profile_id=profile.id,
            document_type=document_type,
            object_key=object_key,
            mime_type=upload.content_type or 'image/jpeg',
            size_bytes=len(data),
        )
        db.add(record)
        profile.verification_status = 'pending'
        try:
            await db.commit()
        except IntegrityError as exc:
            await db.rollback()
            await maybe_await(delete_object(object_key))
            raise DomainError('verification_pending', 'A verification request is already under review.', 409) from exc
        return verification_payload(profile, record)

    @staticmethod
    async def status(db: AsyncSession, user_id) -> dict:
        profile = await own_profile(db, user_id)
        return verification_payload(profile, await latest_request(db, profile.id))

    @staticmethod
    async def list_requests(db: AsyncSession, status: str = 'pending') -> list[dict]:
        if status not in VERIFICATION_STATUSES:
            raise DomainError('invalid_status', 'Unsupported verification status.')
        records = (
            (
                await db.execute(
                    select(ProfileVerification)
                    .where(ProfileVerification.status == status)
                    .order_by(ProfileVerification.created_at)
                    .limit(100)
                )
            )
            .scalars()
            .unique()
        )
        return [
            {
                'id': str(record.id),
                'profile_id': str(record.profile_id),
                'user_id': str(record.profile.user_id),
                'full_name': record.profile.full_name,
                'document_type': record.document_type,
                'status': record.status,
                'submitted_at': record.created_at.isoformat(),
            }
            for record in records
        ]

    @staticmethod
    async def document(db: AsyncSession, verification_id: UUID, moderator_id) -> tuple[ProfileVerification, bytes]:
        record = await db.get(ProfileVerification, verification_id)
        if not record:
            raise DomainError('verification_not_found', 'Verification request not found.', 404)
        db.add(
            AuditLog(
                actor_id=moderator_id,
                action='verification_document_viewed',
                entity_type='profile_verification',
                entity_id=str(record.id),
            )
        )
        await db.commit()
        data = await run_in_threadpool(read_object, record.object_key)
        return record, data

    @staticmethod
    async def review(
        db: AsyncSession, verification_id: UUID, moderator_id, *, approve: bool, reason: str = ''
    ) -> dict:
        record = (
            await db.execute(
                select(ProfileVerification).where(ProfileVerification.id == verification_id).with_for_update()
            )
        ).scalar_one_or_none()
        if not record:
            raise DomainError('verification_not_found', 'Verification request not found.', 404)
        if record.status != 'pending':
            raise DomainError('verification_not_pending', 'This verification request has already been reviewed.', 409)
        profile = await db.get(Profile, record.profile_id)
        if not profile:
            raise DomainError('profile_not_found', 'Profile not found.', 404)
        record.status = 'approved' if approve else 'rejected'
        record.reviewed_by = moderator_id
        record.reviewed_at = utcnow()
        record.rejection_reason = '' if approve else reason[:500]
        profile.verification_status = 'verified' if approve else 'rejected'
        profile.verified_at = utcnow() if approve else None
        db.add(
            AuditLog(
                actor_id=moderator_id,
                action='profile_verified' if approve else 'profile_verification_rejected',
                entity_type='profile',
                entity_id=str(profile.id),
                event_data={'verification_id': str(record.id), 'reason': record.rejection_reason},
            )
        )
        await db.commit()
        return verification_payload(profile, record)
