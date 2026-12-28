from uuid import UUID

from datetime import UTC, datetime

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, Field
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dependencies import get_current_user, require_staff, require_super_admin
from app.core.exceptions import DomainError
from app.domains.profiles.verification_service import VerificationService
from app.infrastructure.cache.redis import cache
from app.infrastructure.database.models import AuditLog, Block, ModerationAction, Profile, Report, User
from app.infrastructure.database.session import get_db
from app.shared.responses import ok

from .service import BlockService, ModerationService

router = APIRouter(tags=['moderation'])


class ReportCreate(BaseModel):
    profile_id: UUID
    reason: str = Field(pattern='^(fake_profile|inappropriate_content|harassment|spam|other)$')
    details: str = Field(default='', max_length=2000)


class BlockCreate(BaseModel):
    user_id: UUID
    reason: str = Field(default='', max_length=256)


@router.post('/moderation/reports/', status_code=201)
async def create_report(payload: ReportCreate, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    profile = await db.get(Profile, payload.profile_id)
    if not profile or profile.is_deleted or profile.user_id == user.id:
        raise DomainError('profile_not_found', 'Profile not found.', 404)
    report = await ModerationService.report(db, user.id, profile, payload.reason, payload.details)
    return ok({'id': str(report.id), 'status': report.status})


@router.get('/moderation/blocks/')
async def list_blocks(user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    blocks = (
        await db.execute(select(Block).where(Block.blocker_id == user.id).order_by(Block.created_at.desc()).limit(100))
    ).scalars().all()
    blocked_ids = [block.blocked_id for block in blocks]
    names = {}
    if blocked_ids:
        rows = await db.execute(
            select(User.id, Profile.full_name)
            .outerjoin(Profile, Profile.user_id == User.id)
            .where(User.id.in_(blocked_ids))
        )
        names = {user_id: full_name or '' for user_id, full_name in rows}
    return ok(
        [
            {
                'user_id': str(block.blocked_id),
                'full_name': names.get(block.blocked_id, ''),
                'reason': block.reason,
                'created_at': block.created_at.isoformat(),
            }
            for block in blocks
        ]
    )


@router.post('/moderation/blocks/', status_code=201)
async def create_block(payload: BlockCreate, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    target = await db.get(User, payload.user_id)
    if not target or not target.is_active or target.id == user.id:
        raise DomainError('user_not_found', 'User not found.', 404)
    await BlockService.block(db, user.id, target.id, payload.reason)
    return ok({'blocked': True, 'user_id': str(target.id)})


@router.delete('/moderation/blocks/{user_id}/')
async def delete_block(user_id: UUID, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    await BlockService.unblock(db, user.id, user_id)
    return ok({'blocked': False})


@router.get('/admin/reports/')
async def admin_reports(status: str = 'pending', user: User = Depends(require_staff), db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(Report).where(Report.status == status).order_by(Report.created_at.desc()).limit(100))
    return ok(
        [
            {
                'id': str(report.id),
                'reported_profile_id': str(report.reported_profile_id),
                'reporter_id': str(report.reporter_id),
                'reason': report.reason,
                'details': report.details,
                'status': report.status,
                'created_at': report.created_at.isoformat(),
            }
            for report in result.scalars()
        ]
    )


class ModerateProfile(BaseModel):
    reason: str = Field(min_length=3, max_length=500)


class BulkDeleteProfiles(BaseModel):
    profile_ids: list[UUID] = Field(min_length=1, max_length=200)
    reason: str = Field(min_length=3, max_length=500)


@router.post('/admin/profiles/{profile_id}/suspend/')
async def suspend_profile(profile_id: UUID, payload: ModerateProfile, user: User = Depends(require_staff), db: AsyncSession = Depends(get_db)):
    profile = await db.get(Profile, profile_id)
    if not profile:
        raise DomainError('profile_not_found', 'Profile not found.', 404)
    await ModerationService.change_profile_status(db, user.id, profile, 'suspended', payload.reason)
    return ok({'profile_id': str(profile.id), 'status': profile.status})


@router.post('/admin/profiles/{profile_id}/restore/')
async def restore_profile(profile_id: UUID, payload: ModerateProfile, user: User = Depends(require_staff), db: AsyncSession = Depends(get_db)):
    profile = await db.get(Profile, profile_id)
    if not profile:
        raise DomainError('profile_not_found', 'Profile not found.', 404)
    await ModerationService.change_profile_status(db, user.id, profile, 'active', payload.reason)
    return ok({'profile_id': str(profile.id), 'status': profile.status})


@router.post('/admin/profiles/delete-bulk/')
async def bulk_delete_profiles(
    payload: BulkDeleteProfiles,
    user: User = Depends(require_super_admin),
    db: AsyncSession = Depends(get_db),
):
    # Deduplicate while preserving intent.
    ids = list(dict.fromkeys(payload.profile_ids))
    if not ids:
        raise DomainError('profile_not_found', 'No profiles selected.', 400)

    rows = (
        await db.execute(
            select(Profile.id, Profile.user_id, Profile.owner_type).where(Profile.id.in_(ids))
        )
    ).all()
    found_ids = [row.id for row in rows]
    found_set = {str(pid) for pid in found_ids}

    if not found_ids:
        raise DomainError('profile_not_found', 'Profiles not found.', 404)

    # Hard delete profiles in one SQL statement; DB cascades profile details.
    await db.execute(delete(Profile).where(Profile.id.in_(found_ids)))
    for row in rows:
        db.add(
            AuditLog(
                actor_id=user.id,
                action='profile_deleted',
                entity_type='profile',
                entity_id=str(row.id),
                event_data={'reason': payload.reason[:500], 'owner_type': row.owner_type, 'bulk': True},
            )
        )
    await db.commit()
    await cache.bump_namespace('discovery:global')
    await cache.bump_namespace('matches:global')

    # Best-effort cleanup of partner-managed service users.
    deleted_user_ids: list[str] = []
    for row in rows:
        if row.owner_type == 'partner' and row.user_id:
            try:
                owner = (
                    await db.execute(select(User).where(User.id == row.user_id, User.role == 'member'))
                ).scalar_one_or_none()
                if owner:
                    await db.delete(owner)
                    await db.commit()
                    deleted_user_ids.append(str(row.user_id))
            except Exception:
                await db.rollback()

    missing_ids = [str(pid) for pid in ids if str(pid) not in found_set]
    return ok(
        {
            'deleted_ids': [str(pid) for pid in found_ids],
            'missing_ids': missing_ids,
            'deleted_count': len(found_ids),
        }
    )
@router.post('/admin/profiles/{profile_id}/delete/')
async def delete_profile(
    profile_id: UUID,
    payload: ModerateProfile,
    user: User = Depends(require_super_admin),
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(
        select(Profile.id, Profile.user_id, Profile.owner_type).where(Profile.id == profile_id)
    )
    row = result.first()
    if not row:
        raise DomainError('profile_not_found', 'Profile not found.', 404)

    profile_id_str = str(row.id)
    owner_user_id = row.user_id
    owner_type = row.owner_type

    # Hard delete via SQL so DB ON DELETE CASCADE handles profile details.
    await db.execute(delete(Profile).where(Profile.id == profile_id))
    db.add(
        AuditLog(
            actor_id=user.id,
            action='profile_deleted',
            entity_type='profile',
            entity_id=profile_id_str,
            event_data={'reason': payload.reason[:500], 'owner_type': owner_type},
        )
    )
    await db.commit()
    await cache.bump_namespace('discovery:global')
    await cache.bump_namespace('matches:global')

    # Partner-managed profiles have a dedicated service user; remove it too (best effort).
    if owner_type == 'partner' and owner_user_id:
        try:
            owner = (
                await db.execute(select(User).where(User.id == owner_user_id, User.role == 'member'))
            ).scalar_one_or_none()
            if owner:
                await db.delete(owner)
                await db.commit()
        except Exception:
            await db.rollback()

    return ok({'profile_id': profile_id_str, 'deleted': True})




@router.get('/admin/verifications/')
async def admin_verifications(
    status: str = 'pending', user: User = Depends(require_staff), db: AsyncSession = Depends(get_db)
):
    return ok(await VerificationService.list_requests(db, status))


@router.get('/admin/verifications/{verification_id}/document/')
async def admin_verification_document(
    verification_id: UUID, user: User = Depends(require_staff), db: AsyncSession = Depends(get_db)
):
    record, data = await VerificationService.document(db, verification_id, user.id)
    return Response(
        content=data,
        media_type=record.mime_type,
        headers={'Content-Disposition': f'attachment; filename="{record.id}"', 'Cache-Control': 'no-store'},
    )


class VerificationDecision(BaseModel):
    reason: str = Field(default='', max_length=500)


@router.post('/admin/verifications/{verification_id}/approve/')
async def approve_verification(
    verification_id: UUID, user: User = Depends(require_staff), db: AsyncSession = Depends(get_db)
):
    return ok(await VerificationService.review(db, verification_id, user.id, approve=True))


@router.post('/admin/verifications/{verification_id}/reject/')
async def reject_verification(
    verification_id: UUID,
    payload: VerificationDecision,
    user: User = Depends(require_staff),
    db: AsyncSession = Depends(get_db),
):
    if len(payload.reason.strip()) < 3:
        raise DomainError('reason_required', 'Provide a rejection reason.')
    return ok(await VerificationService.review(db, verification_id, user.id, approve=False, reason=payload.reason))
