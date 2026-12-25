from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import DomainError
from app.domains.matching.service import serialize_profiles
from app.domains.notifications.service import NotificationService
from app.domains.profiles.service import can_view_profile, profile_query
from app.infrastructure.cache.redis import cache
from app.infrastructure.database.models import Conversation, Interest, InterestResponse, Profile, utcnow


async def invalidate_interest_state(*user_ids) -> None:
    for user_id in set(user_ids):
        await cache.bump_namespace(f'dashboard:{user_id}')
        await cache.bump_namespace(f'discovery:{user_id}')
        await cache.bump_namespace(f'matches:{user_id}')


async def get_or_create_conversation(db: AsyncSession, first, second) -> Conversation:
    user_one, user_two = sorted([first, second], key=str)
    conversation = (
        await db.execute(
            select(Conversation).where(Conversation.user_one_id == user_one, Conversation.user_two_id == user_two)
        )
    ).scalar_one_or_none()
    if not conversation:
        conversation = Conversation(user_one_id=user_one, user_two_id=user_two)
        db.add(conversation)
        await db.flush()
    elif not conversation.is_active:
        conversation.is_active = True
    return conversation


class InterestService:
    @staticmethod
    async def send(db: AsyncSession, sender_id, profile, message: str = '') -> Interest:
        if profile.user_id == sender_id or not await can_view_profile(db, sender_id, profile):
            raise DomainError('profile_not_found', 'Profile not found.', 404)
        if profile.owner_type == 'partner' and profile.partner_id:
            from app.domains.partners.subscriptions import assert_contact_request_allowed

            await assert_contact_request_allowed(db, profile.partner_id)
        interest = (
            await db.execute(select(Interest).where(Interest.sender_id == sender_id, Interest.receiver_id == profile.user_id))
        ).scalar_one_or_none()
        if interest and interest.status in ('pending', 'accepted'):
            raise DomainError('interest_exists', 'An interest already exists for this profile.')
        if interest:
            interest.status = 'pending'
            interest.message = message[:500]
            interest.responded_at = None
            interest.created_at = utcnow()
        else:
            interest = Interest(sender_id=sender_id, receiver_id=profile.user_id, message=message[:500])
            db.add(interest)
        await db.flush()
        db.add(InterestResponse(interest_id=interest.id, actor_id=sender_id, action='sent', note=message[:500]))
        await NotificationService.notify(
            db,
            user_id=profile.user_id,
            category='interest_received',
            title='New interest received',
            body='Someone is interested in your profile.',
            data={'interest_id': str(interest.id)},
        )
        await invalidate_interest_state(sender_id, profile.user_id)
        await db.commit()
        return interest

    @staticmethod
    async def respond(db: AsyncSession, user_id, interest_id: UUID | str, action: str) -> tuple[Interest, str | None]:
        interest = (
            await db.execute(select(Interest).where(Interest.id == interest_id).with_for_update())
        ).scalar_one_or_none()
        if not interest:
            raise DomainError('interest_not_found', 'Interest not found.', 404)
        if interest.status != 'pending':
            raise DomainError('interest_already_handled', 'This interest has already been handled.')
        conversation_id = None
        if action in ('accept', 'decline'):
            if interest.receiver_id != user_id:
                raise DomainError('interest_forbidden', 'Only the recipient can respond to this interest.', 403)
            interest.status = 'accepted' if action == 'accept' else 'declined'
            interest.responded_at = utcnow()
            db.add(InterestResponse(interest_id=interest.id, actor_id=user_id, action=interest.status))
            if action == 'accept':
                conversation = await get_or_create_conversation(db, interest.sender_id, interest.receiver_id)
                conversation_id = str(conversation.id)
                await NotificationService.notify(
                    db,
                    user_id=interest.sender_id,
                    category='interest_accepted',
                    title='Interest accepted',
                    body='Your interest has been accepted. You can now start a conversation.',
                    data={'interest_id': str(interest.id), 'conversation_id': conversation_id},
                )
        elif action == 'withdraw':
            if interest.sender_id != user_id:
                raise DomainError('interest_forbidden', 'Only the sender can withdraw this interest.', 403)
            interest.status = 'withdrawn'
            interest.responded_at = utcnow()
            db.add(InterestResponse(interest_id=interest.id, actor_id=user_id, action='withdrawn'))
        else:
            raise DomainError('invalid_action', 'Unsupported interest action.')
        await invalidate_interest_state(interest.sender_id, interest.receiver_id)
        await db.commit()
        return interest, conversation_id


async def interest_page(db: AsyncSession, viewer_id, query, params: dict) -> dict:

    from app.shared.responses import page_meta

    total = await db.scalar(select(func.count()).select_from(query.subquery()))
    interests = list((await db.execute(query.offset((params['page'] - 1) * params['page_size']).limit(params['page_size']))).scalars())
    other_user_ids = [interest.sender_id if interest.receiver_id == viewer_id else interest.receiver_id for interest in interests]
    profiles_result = await db.execute(profile_query().where(Profile.user_id.in_(other_user_ids)))
    profiles_by_user = {profile.user_id: profile for profile in profiles_result.scalars()}
    profiles = [profiles_by_user[user_id] for user_id in other_user_ids if user_id in profiles_by_user]
    serialized = await serialize_profiles(db, viewer_id, profiles)
    by_user_id = {profile.user_id: data for profile, data in zip(profiles, serialized, strict=True)}
    data = []
    for interest in interests:
        other_user_id = interest.sender_id if interest.receiver_id == viewer_id else interest.receiver_id
        data.append(
            {
                'id': str(interest.id),
                'status': interest.status,
                'message': interest.message,
                'direction': 'received' if interest.receiver_id == viewer_id else 'sent',
                'created_at': interest.created_at.isoformat(),
                'responded_at': interest.responded_at.isoformat() if interest.responded_at else None,
                'profile': by_user_id.get(other_user_id),
            }
        )
    return {'data': data, 'meta': page_meta(params['page'], params['page_size'], total or 0)}
