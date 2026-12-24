from sqlalchemy import delete, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import DomainError
from app.infrastructure.cache.redis import cache
from app.infrastructure.database.models import (
    AuditLog,
    Block,
    Conversation,
    Favorite,
    ModerationAction,
    Profile,
    Report,
)


class BlockService:
    @staticmethod
    async def block(db: AsyncSession, blocker_id, target_id, reason: str = '') -> None:
        if blocker_id == target_id:
            return
        block = (
            await db.execute(select(Block).where(Block.blocker_id == blocker_id, Block.blocked_id == target_id))
        ).scalar_one_or_none()
        if not block:
            db.add(Block(blocker_id=blocker_id, blocked_id=target_id, reason=reason[:256]))
        target_profile_ids = select(Profile.id).where(Profile.user_id == target_id)
        blocker_profile_ids = select(Profile.id).where(Profile.user_id == blocker_id)
        await db.execute(delete(Favorite).where(Favorite.user_id == blocker_id, Favorite.profile_id.in_(target_profile_ids)))
        await db.execute(delete(Favorite).where(Favorite.user_id == target_id, Favorite.profile_id.in_(blocker_profile_ids)))
        await db.execute(
            update(Conversation)
            .where(
                ((Conversation.user_one_id == blocker_id) & (Conversation.user_two_id == target_id))
                | ((Conversation.user_one_id == target_id) & (Conversation.user_two_id == blocker_id))
            )
            .values(is_active=False)
        )
        db.add(AuditLog(actor_id=blocker_id, action='user_blocked', entity_type='user', entity_id=str(target_id)))
        for user_id in (blocker_id, target_id):
            await cache.bump_namespace(f'discovery:{user_id}')
            await cache.bump_namespace(f'matches:{user_id}')
        await db.commit()

    @staticmethod
    async def unblock(db: AsyncSession, blocker_id, target_id) -> None:
        await db.execute(delete(Block).where(Block.blocker_id == blocker_id, Block.blocked_id == target_id))
        await db.execute(
            update(Conversation)
            .where(
                ((Conversation.user_one_id == blocker_id) & (Conversation.user_two_id == target_id))
                | ((Conversation.user_one_id == target_id) & (Conversation.user_two_id == blocker_id))
            )
            .values(is_active=True)
        )
        await cache.bump_namespace(f'discovery:{blocker_id}')
        await cache.bump_namespace(f'matches:{blocker_id}')
        await db.commit()


class ModerationService:
    @staticmethod
    async def report(db: AsyncSession, reporter_id, profile: Profile, reason: str, details: str) -> Report:
        if profile.user_id == reporter_id:
            raise DomainError('profile_not_found', 'Profile not found.', 404)
        existing = (
            await db.execute(
                select(Report).where(
                    Report.reporter_id == reporter_id,
                    Report.reported_profile_id == profile.id,
                    Report.status == 'pending',
                )
            )
        ).scalar_one_or_none()
        if existing:
            raise DomainError('report_exists', 'You already have a pending report for this profile.')
        report = Report(reporter_id=reporter_id, reported_profile_id=profile.id, reason=reason, details=details)
        db.add(report)
        try:
            await db.commit()
        except IntegrityError as exc:
            await db.rollback()
            raise DomainError('report_exists', 'You already have a pending report for this profile.') from exc
        return report

    @staticmethod
    async def change_profile_status(db: AsyncSession, moderator_id, profile: Profile, status: str, reason: str) -> None:
        profile.status = status
        db.add(
            ModerationAction(
                moderator_id=moderator_id,
                profile_id=profile.id,
                action='suspend' if status == 'suspended' else 'restore',
                reason=reason[:500],
            )
        )
        db.add(AuditLog(actor_id=moderator_id, action=f'profile_{status}', entity_type='profile', entity_id=str(profile.id)))
        await db.commit()
