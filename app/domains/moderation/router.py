from uuid import UUID

from datetime import UTC, datetime

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dependencies import get_current_user, require_staff, require_super_admin
from app.core.exceptions import DomainError
from app.domains.profiles.verification_service import VerificationService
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

@router.post('/admin/profiles/{profile_id}/delete/')
async def delete_profile(
    profile_id: UUID,
    payload: ModerateProfile,
    user: User = Depends(require_super_admin),
    db: AsyncSession = Depends(get_db),
):
    profile = await db.get(Profile, profile_id)
    if not profile or profile.is_deleted:
        raise DomainError('profile_not_found', 'Profile not found.', 404)
    profile.is_deleted = True
    profile.deleted_at = datetime.now(UTC)
    profile.visibility = 'hidden'
    profile.status = 'suspended'
    db.add(
        ModerationAction(
            moderator_id=user.id,
            profile_id=profile.id,
            action='delete',
            reason=payload.reason[:500],
        )
    )
    db.add(
        AuditLog(
            actor_id=user.id,
            action='profile_deleted',
            entity_type='profile',
            entity_id=str(profile.id),
        )
    )
    await db.commit()
    await db.refresh(profile)
    return ok({'profile_id': str(profile.id), 'deleted': True})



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
