import uuid
from datetime import UTC, date, datetime
from decimal import Decimal

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def utcnow() -> datetime:
    return datetime.now(UTC)


class Base(DeclarativeBase):
    pass


class UUIDModel(Base):
    __abstract__ = True
    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)


class TimeStampedModel(UUIDModel):
    __abstract__ = True
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class PasswordResetToken(TimeStampedModel):
    __tablename__ = 'password_reset_tokens'
    __table_args__ = (Index('ix_password_reset_identifier_expires', 'identifier', 'expires_at'),)

    identifier: Mapped[str] = mapped_column(String(254))
    code_hash: Mapped[str] = mapped_column(String(64))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)


class User(TimeStampedModel):
    __tablename__ = 'users'
    __table_args__ = (
        CheckConstraint('mobile_number IS NOT NULL OR email IS NOT NULL', name='ck_user_identifier'),
    )

    mobile_number: Mapped[str | None] = mapped_column(String(10), unique=True, nullable=True)
    email: Mapped[str | None] = mapped_column(String(254), unique=True, nullable=True)
    password_hash: Mapped[str] = mapped_column(String(255), default='')
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    is_staff: Mapped[bool] = mapped_column(Boolean, default=False)
    role: Mapped[str] = mapped_column(String(16), default='member')
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    profile: Mapped['Profile | None'] = relationship(back_populates='user', uselist=False, lazy='selectin')
    sessions: Mapped[list['UserSession']] = relationship(back_populates='user')
    devices: Mapped[list['Device']] = relationship(back_populates='user')


class Device(TimeStampedModel):
    __tablename__ = 'devices'
    __table_args__ = (UniqueConstraint('user_id', 'installation_id', name='uq_device_user_installation'),)

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey('users.id', ondelete='CASCADE'))
    installation_id: Mapped[str] = mapped_column(String(128))
    platform: Mapped[str] = mapped_column(String(16), default='android')
    name: Mapped[str] = mapped_column(String(128), default='')
    push_token: Mapped[str] = mapped_column(String(512), default='')
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    user: Mapped[User] = relationship(back_populates='devices')


class UserSession(TimeStampedModel):
    __tablename__ = 'user_sessions'
    __table_args__ = (Index('ix_session_user_active', 'user_id', 'is_active'),)

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey('users.id', ondelete='CASCADE'))
    device_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey('devices.id', ondelete='SET NULL'), nullable=True)
    user_agent: Mapped[str] = mapped_column(String(512), default='')
    ip_address: Mapped[str | None] = mapped_column(String(64), nullable=True)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)

    user: Mapped[User] = relationship(back_populates='sessions')
    device: Mapped[Device | None] = relationship(lazy='selectin')

    @property
    def is_valid(self) -> bool:
        return self.is_active and self.revoked_at is None and self.expires_at > utcnow()


class LoginHistory(UUIDModel):
    __tablename__ = 'login_history'
    __table_args__ = (
        Index('ix_loginhist_user_created', 'user_id', 'created_at'),
        Index('ix_loginhist_identifier_created', 'identifier', 'created_at'),
    )

    user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey('users.id', ondelete='SET NULL'), nullable=True)
    identifier: Mapped[str] = mapped_column(String(254))
    ip_address: Mapped[str | None] = mapped_column(String(64), nullable=True)
    user_agent: Mapped[str] = mapped_column(String(512), default='')
    success: Mapped[bool] = mapped_column(Boolean)
    failure_reason: Mapped[str] = mapped_column(String(64), default='')
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Profile(TimeStampedModel):
    __tablename__ = 'profiles'
    __table_args__ = (
        Index('ix_profiles_disc_dob', 'status', 'gender', 'date_of_birth'),
        Index('ix_profiles_disc_height', 'status', 'gender', 'height_cm'),
        Index('ix_profiles_recent', 'status', 'created_at'),
        Index('ix_profiles_visibility', 'status', 'visibility'),
        Index('ix_profiles_verification', 'verification_status'),
        Index('ix_profiles_partner_status', 'partner_id', 'status', 'visibility'),
        CheckConstraint('completion_percentage >= 0 AND completion_percentage <= 100', name='ck_profile_completion'),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey('users.id', ondelete='CASCADE'), unique=True)
    full_name: Mapped[str] = mapped_column(String(120), default='')
    profile_for: Mapped[str] = mapped_column(String(16), default='self')
    gender: Mapped[str] = mapped_column(String(8), default='')
    date_of_birth: Mapped[date | None] = mapped_column(Date, nullable=True)
    height_cm: Mapped[int | None] = mapped_column(Integer, nullable=True)
    marital_status: Mapped[str] = mapped_column(String(24), default='')
    mother_tongue: Mapped[str] = mapped_column(String(64), default='')
    about: Mapped[str] = mapped_column(Text, default='')
    status: Mapped[str] = mapped_column(String(16), default='draft', index=True)
    visibility: Mapped[str] = mapped_column(String(16), default='public')
    photos_private: Mapped[bool] = mapped_column(Boolean, default=True)
    show_income: Mapped[bool] = mapped_column(Boolean, default=False)
    completion_percentage: Mapped[int] = mapped_column(Integer, default=0)
    verification_status: Mapped[str] = mapped_column(String(16), default='unverified')
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    is_deleted: Mapped[bool] = mapped_column(Boolean, default=False)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Partner-owned profiles keep a private service User row per profile so existing interests,
    # discovery, and matching keep working; public ownership is expressed via partner_id/owner_type.
    partner_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey('partners.id', ondelete='CASCADE'), nullable=True)
    owner_type: Mapped[str] = mapped_column(String(16), default='user')
    is_locked: Mapped[bool] = mapped_column(Boolean, default=False)
    contact_number: Mapped[str] = mapped_column(String(20), default='')
    whatsapp_number: Mapped[str] = mapped_column(String(20), default='')
    hide_contact: Mapped[bool] = mapped_column(Boolean, default=False)
    family_location: Mapped[str] = mapped_column(String(160), default='')
    horoscope_notes: Mapped[str] = mapped_column(Text, default='')

    user: Mapped[User] = relationship(back_populates='profile')
    partner: Mapped['Partner | None'] = relationship(back_populates='profiles')
    location: Mapped['ProfileLocation | None'] = relationship(back_populates='profile', uselist=False)
    religion: Mapped['ProfileReligion | None'] = relationship(back_populates='profile', uselist=False)
    education: Mapped['EducationDetail | None'] = relationship(back_populates='profile', uselist=False)
    career: Mapped['CareerDetail | None'] = relationship(back_populates='profile', uselist=False)
    family: Mapped['FamilyDetail | None'] = relationship(back_populates='profile', uselist=False)
    lifestyle: Mapped['LifestyleDetail | None'] = relationship(back_populates='profile', uselist=False)
    preferences: Mapped['PartnerPreference | None'] = relationship(back_populates='profile', uselist=False)
    photos: Mapped[list['ProfilePhoto']] = relationship(back_populates='profile', order_by='ProfilePhoto.sort_order')

    @property
    def age(self) -> int | None:
        if not self.date_of_birth:
            return None
        today = date.today()
        return today.year - self.date_of_birth.year - (
            (today.month, today.day) < (self.date_of_birth.month, self.date_of_birth.day)
        )

    @property
    def is_discoverable(self) -> bool:
        return (
            self.status == 'active'
            and self.visibility == 'public'
            and not self.is_deleted
            and not self.is_locked
        )


class ProfileLocation(TimeStampedModel):
    __tablename__ = 'profile_locations'
    __table_args__ = (Index('ix_location_state_city', 'state', 'city'),)

    profile_id: Mapped[uuid.UUID] = mapped_column(ForeignKey('profiles.id', ondelete='CASCADE'), unique=True)
    country: Mapped[str] = mapped_column(String(64), default='India')
    state: Mapped[str] = mapped_column(String(80), default='')
    city: Mapped[str] = mapped_column(String(80), default='')

    profile: Mapped[Profile] = relationship(back_populates='location')


class ProfileReligion(TimeStampedModel):
    __tablename__ = 'profile_religions'
    __table_args__ = (Index('ix_religion_community', 'religion', 'community'),)

    profile_id: Mapped[uuid.UUID] = mapped_column(ForeignKey('profiles.id', ondelete='CASCADE'), unique=True)
    religion: Mapped[str] = mapped_column(String(64), default='')
    community: Mapped[str] = mapped_column(String(80), default='')
    sub_community: Mapped[str] = mapped_column(String(80), default='')
    gothram: Mapped[str] = mapped_column(String(80), default='')
    raasi: Mapped[str] = mapped_column(String(64), default='')
    star: Mapped[str] = mapped_column(String(64), default='')
    manglik_status: Mapped[str] = mapped_column(String(32), default='')

    profile: Mapped[Profile] = relationship(back_populates='religion')


class EducationDetail(TimeStampedModel):
    __tablename__ = 'education_details'
    __table_args__ = (Index('ix_education_level', 'highest_education'),)

    profile_id: Mapped[uuid.UUID] = mapped_column(ForeignKey('profiles.id', ondelete='CASCADE'), unique=True)
    highest_education: Mapped[str] = mapped_column(String(96), default='')
    field_of_study: Mapped[str] = mapped_column(String(96), default='')
    institution: Mapped[str] = mapped_column(String(160), default='')

    profile: Mapped[Profile] = relationship(back_populates='education')


class CareerDetail(TimeStampedModel):
    __tablename__ = 'career_details'
    __table_args__ = (
        Index('ix_career_occupation', 'occupation'),
        Index('ix_career_income_max', 'annual_income_max'),
        CheckConstraint(
            'annual_income_min IS NULL OR annual_income_max IS NULL OR annual_income_min <= annual_income_max',
            name='ck_income_range',
        ),
    )

    profile_id: Mapped[uuid.UUID] = mapped_column(ForeignKey('profiles.id', ondelete='CASCADE'), unique=True)
    occupation: Mapped[str] = mapped_column(String(96), default='')
    employer: Mapped[str] = mapped_column(String(128), default='')
    employment_type: Mapped[str] = mapped_column(String(48), default='')
    annual_income_min: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    annual_income_max: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    currency: Mapped[str] = mapped_column(String(3), default='INR')

    profile: Mapped[Profile] = relationship(back_populates='career')


class FamilyDetail(TimeStampedModel):
    __tablename__ = 'family_details'

    profile_id: Mapped[uuid.UUID] = mapped_column(ForeignKey('profiles.id', ondelete='CASCADE'), unique=True)
    family_type: Mapped[str] = mapped_column(String(48), default='')
    family_status: Mapped[str] = mapped_column(String(48), default='')
    father_occupation: Mapped[str] = mapped_column(String(96), default='')
    mother_occupation: Mapped[str] = mapped_column(String(96), default='')
    brothers: Mapped[int] = mapped_column(Integer, default=0)
    sisters: Mapped[int] = mapped_column(Integer, default=0)

    profile: Mapped[Profile] = relationship(back_populates='family')


class LifestyleDetail(TimeStampedModel):
    __tablename__ = 'lifestyle_details'

    profile_id: Mapped[uuid.UUID] = mapped_column(ForeignKey('profiles.id', ondelete='CASCADE'), unique=True)
    diet: Mapped[str] = mapped_column(String(24), default='')
    smoking: Mapped[str] = mapped_column(String(24), default='')
    drinking: Mapped[str] = mapped_column(String(24), default='')
    exercise: Mapped[str] = mapped_column(String(24), default='')

    profile: Mapped[Profile] = relationship(back_populates='lifestyle')


class PartnerPreference(TimeStampedModel):
    __tablename__ = 'partner_preferences'
    __table_args__ = (CheckConstraint('min_age <= max_age', name='ck_preference_age_range'),)

    profile_id: Mapped[uuid.UUID] = mapped_column(ForeignKey('profiles.id', ondelete='CASCADE'), unique=True)
    min_age: Mapped[int] = mapped_column(Integer, default=21)
    max_age: Mapped[int] = mapped_column(Integer, default=40)
    min_height_cm: Mapped[int | None] = mapped_column(Integer, nullable=True)
    max_height_cm: Mapped[int | None] = mapped_column(Integer, nullable=True)
    min_income: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    max_income: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    religions: Mapped[list[str]] = mapped_column(ARRAY(Text), default=list)
    communities: Mapped[list[str]] = mapped_column(ARRAY(Text), default=list)
    mother_tongues: Mapped[list[str]] = mapped_column(ARRAY(Text), default=list)
    educations: Mapped[list[str]] = mapped_column(ARRAY(Text), default=list)
    occupations: Mapped[list[str]] = mapped_column(ARRAY(Text), default=list)
    marital_statuses: Mapped[list[str]] = mapped_column(ARRAY(Text), default=list)
    states: Mapped[list[str]] = mapped_column(ARRAY(Text), default=list)
    cities: Mapped[list[str]] = mapped_column(ARRAY(Text), default=list)

    profile: Mapped[Profile] = relationship(back_populates='preferences')


class ProfilePhoto(TimeStampedModel):
    __tablename__ = 'profile_photos'
    __table_args__ = (
        Index('ix_photo_profile_order', 'profile_id', 'sort_order'),
        Index('uq_primary_photo_profile', 'profile_id', unique=True, postgresql_where='is_primary'),
    )

    profile_id: Mapped[uuid.UUID] = mapped_column(ForeignKey('profiles.id', ondelete='CASCADE'))
    object_key: Mapped[str] = mapped_column(String(512))
    thumbnail_key: Mapped[str] = mapped_column(String(512), default='')
    medium_key: Mapped[str] = mapped_column(String(512), default='')
    mime_type: Mapped[str] = mapped_column(String(32))
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    width: Mapped[int] = mapped_column(Integer, default=0)
    height: Mapped[int] = mapped_column(Integer, default=0)
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    is_private: Mapped[bool] = mapped_column(Boolean, default=False)
    is_primary: Mapped[bool] = mapped_column(Boolean, default=False)
    moderation_status: Mapped[str] = mapped_column(String(16), default='pending')

    profile: Mapped[Profile] = relationship(back_populates='photos')


class ProfileVerification(TimeStampedModel):
    __tablename__ = 'profile_verifications'
    __table_args__ = (
        Index('ix_verification_profile_created', 'profile_id', 'created_at'),
        Index('ix_verification_status_created', 'status', 'created_at'),
        Index('uq_pending_verification_profile', 'profile_id', unique=True, postgresql_where="status = 'pending'"),
    )

    profile_id: Mapped[uuid.UUID] = mapped_column(ForeignKey('profiles.id', ondelete='CASCADE'))
    document_type: Mapped[str] = mapped_column(String(32))
    object_key: Mapped[str] = mapped_column(String(512))
    mime_type: Mapped[str] = mapped_column(String(64))
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    status: Mapped[str] = mapped_column(String(16), default='pending')
    reviewed_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey('users.id', ondelete='SET NULL'), nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    rejection_reason: Mapped[str] = mapped_column(String(500), default='')

    profile: Mapped[Profile] = relationship(lazy='selectin')


class Interest(TimeStampedModel):
    __tablename__ = 'interests'
    __table_args__ = (
        UniqueConstraint('sender_id', 'receiver_id', name='uq_interest_pair'),
        CheckConstraint('sender_id <> receiver_id', name='ck_interest_not_self'),
        Index('ix_interest_received', 'receiver_id', 'status', 'created_at'),
        Index('ix_interest_sent', 'sender_id', 'status', 'created_at'),
    )

    sender_id: Mapped[uuid.UUID] = mapped_column(ForeignKey('users.id', ondelete='CASCADE'))
    receiver_id: Mapped[uuid.UUID] = mapped_column(ForeignKey('users.id', ondelete='CASCADE'))
    message: Mapped[str] = mapped_column(String(500), default='')
    status: Mapped[str] = mapped_column(String(16), default='pending', index=True)
    responded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class InterestResponse(UUIDModel):
    __tablename__ = 'interest_responses'

    interest_id: Mapped[uuid.UUID] = mapped_column(ForeignKey('interests.id', ondelete='CASCADE'))
    actor_id: Mapped[uuid.UUID] = mapped_column(ForeignKey('users.id', ondelete='CASCADE'))
    action: Mapped[str] = mapped_column(String(16))
    note: Mapped[str] = mapped_column(String(500), default='')
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Favorite(TimeStampedModel):
    __tablename__ = 'favorites'
    __table_args__ = (
        UniqueConstraint('user_id', 'profile_id', name='uq_favorite_profile'),
        Index('ix_favorite_user_created', 'user_id', 'created_at'),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey('users.id', ondelete='CASCADE'))
    profile_id: Mapped[uuid.UUID] = mapped_column(ForeignKey('profiles.id', ondelete='CASCADE'))


class Block(TimeStampedModel):
    __tablename__ = 'blocks'
    __table_args__ = (
        UniqueConstraint('blocker_id', 'blocked_id', name='uq_blocked_user'),
        CheckConstraint('blocker_id <> blocked_id', name='ck_block_not_self'),
        Index('ix_block_reverse', 'blocked_id', 'blocker_id'),
    )

    blocker_id: Mapped[uuid.UUID] = mapped_column(ForeignKey('users.id', ondelete='CASCADE'))
    blocked_id: Mapped[uuid.UUID] = mapped_column(ForeignKey('users.id', ondelete='CASCADE'))
    reason: Mapped[str] = mapped_column(String(256), default='')


class Report(TimeStampedModel):
    __tablename__ = 'reports'
    __table_args__ = (
        Index('uq_pending_report', 'reporter_id', 'reported_profile_id', unique=True, postgresql_where="status = 'pending'"),
        Index('ix_report_status_created', 'status', 'created_at'),
    )

    reporter_id: Mapped[uuid.UUID] = mapped_column(ForeignKey('users.id', ondelete='CASCADE'))
    reported_profile_id: Mapped[uuid.UUID] = mapped_column(ForeignKey('profiles.id', ondelete='CASCADE'))
    reason: Mapped[str] = mapped_column(String(32))
    details: Mapped[str] = mapped_column(Text, default='')
    status: Mapped[str] = mapped_column(String(16), default='pending')


class ModerationAction(TimeStampedModel):
    __tablename__ = 'moderation_actions'

    moderator_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey('users.id', ondelete='SET NULL'), nullable=True)
    profile_id: Mapped[uuid.UUID] = mapped_column(ForeignKey('profiles.id', ondelete='CASCADE'))
    action: Mapped[str] = mapped_column(String(24))
    reason: Mapped[str] = mapped_column(String(500))


class ProfileView(UUIDModel):
    __tablename__ = 'profile_views'
    __table_args__ = (
        UniqueConstraint('viewer_id', 'profile_id', name='uq_profile_view'),
        Index('ix_profileview_recent', 'viewer_id', 'last_viewed_at'),
    )

    viewer_id: Mapped[uuid.UUID] = mapped_column(ForeignKey('users.id', ondelete='CASCADE'))
    profile_id: Mapped[uuid.UUID] = mapped_column(ForeignKey('profiles.id', ondelete='CASCADE'))
    view_count: Mapped[int] = mapped_column(Integer, default=1)
    first_viewed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_viewed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class MatchRecommendation(UUIDModel):
    __tablename__ = 'match_recommendations'
    __table_args__ = (
        UniqueConstraint('user_id', 'profile_id', name='uq_match_recommendation'),
        Index('ix_match_user_score', 'user_id', 'score'),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey('users.id', ondelete='CASCADE'))
    profile_id: Mapped[uuid.UUID] = mapped_column(ForeignKey('profiles.id', ondelete='CASCADE'))
    score: Mapped[float] = mapped_column(Float)
    reasons: Mapped[list] = mapped_column(JSON, default=list)
    computed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class Conversation(TimeStampedModel):
    __tablename__ = 'conversations'
    __table_args__ = (
        UniqueConstraint('user_one_id', 'user_two_id', name='uq_conversation_pair'),
        CheckConstraint('user_one_id <> user_two_id', name='ck_conversation_not_self'),
        Index('ix_conversation_user_one', 'user_one_id', 'last_message_at'),
        Index('ix_conversation_user_two', 'user_two_id', 'last_message_at'),
    )

    user_one_id: Mapped[uuid.UUID] = mapped_column(ForeignKey('users.id', ondelete='CASCADE'))
    user_two_id: Mapped[uuid.UUID] = mapped_column(ForeignKey('users.id', ondelete='CASCADE'))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    last_message_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    user_one: Mapped[User] = relationship(foreign_keys=[user_one_id])
    user_two: Mapped[User] = relationship(foreign_keys=[user_two_id])

    def includes(self, user_id: uuid.UUID) -> bool:
        return user_id in (self.user_one_id, self.user_two_id)

    def other_user_id(self, user_id: uuid.UUID) -> uuid.UUID:
        return self.user_two_id if self.user_one_id == user_id else self.user_one_id


class Message(TimeStampedModel):
    __tablename__ = 'messages'
    __table_args__ = (Index('ix_message_conversation_created', 'conversation_id', 'created_at'),)

    conversation_id: Mapped[uuid.UUID] = mapped_column(ForeignKey('conversations.id', ondelete='CASCADE'))
    sender_id: Mapped[uuid.UUID] = mapped_column(ForeignKey('users.id', ondelete='CASCADE'))
    body: Mapped[str] = mapped_column(Text, default='')
    kind: Mapped[str] = mapped_column(String(16), default='text')
    is_read: Mapped[bool] = mapped_column(Boolean, default=False)
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    delivery_status: Mapped[str] = mapped_column(String(16), default='sent')


class MessageAttachment(TimeStampedModel):
    __tablename__ = 'message_attachments'

    message_id: Mapped[uuid.UUID] = mapped_column(ForeignKey('messages.id', ondelete='CASCADE'))
    object_key: Mapped[str] = mapped_column(String(512))
    mime_type: Mapped[str] = mapped_column(String(64))
    size_bytes: Mapped[int] = mapped_column(BigInteger)


class NotificationPreference(TimeStampedModel):
    __tablename__ = 'notification_preferences'

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey('users.id', ondelete='CASCADE'), unique=True)
    push_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    email_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    sms_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    interest_notifications: Mapped[bool] = mapped_column(Boolean, default=True)
    message_notifications: Mapped[bool] = mapped_column(Boolean, default=True)
    recommendation_notifications: Mapped[bool] = mapped_column(Boolean, default=True)


class Notification(TimeStampedModel):
    __tablename__ = 'notifications'
    __table_args__ = (Index('ix_notification_user_read', 'user_id', 'is_read', 'created_at'),)

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey('users.id', ondelete='CASCADE'))
    category: Mapped[str] = mapped_column(String(32))
    title: Mapped[str] = mapped_column(String(160))
    body: Mapped[str] = mapped_column(String(500), default='')
    data: Mapped[dict] = mapped_column(JSON, default=dict)
    is_read: Mapped[bool] = mapped_column(Boolean, default=False)
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    delivery_status: Mapped[str] = mapped_column(String(16), default='queued')


class SubscriptionPlan(TimeStampedModel):
    __tablename__ = 'subscription_plans'

    code: Mapped[str] = mapped_column(String(32), unique=True)
    name: Mapped[str] = mapped_column(String(80))
    description: Mapped[str] = mapped_column(String(256), default='')
    price_paise: Mapped[int] = mapped_column(BigInteger, default=0)
    duration_days: Mapped[int] = mapped_column(Integer, default=30)
    features: Mapped[list] = mapped_column(JSON, default=list)
    contact_unlocks: Mapped[int] = mapped_column(Integer, default=0)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    sort_order: Mapped[int] = mapped_column(Integer, default=0)


class Subscription(TimeStampedModel):
    __tablename__ = 'subscriptions'
    __table_args__ = (
        Index('uq_active_subscription_user', 'user_id', unique=True, postgresql_where="status = 'active'"),
        Index('ix_subscription_expiry', 'status', 'expires_at'),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey('users.id', ondelete='CASCADE'))
    plan_id: Mapped[uuid.UUID] = mapped_column(ForeignKey('subscription_plans.id', ondelete='RESTRICT'))
    status: Mapped[str] = mapped_column(String(16), default='active')
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    auto_renew: Mapped[bool] = mapped_column(Boolean, default=False)


class Payment(TimeStampedModel):
    __tablename__ = 'payments'
    __table_args__ = (
        UniqueConstraint('user_id', 'idempotency_key', name='uq_payment_idempotency'),
        Index('ix_payment_user_created', 'user_id', 'created_at'),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey('users.id', ondelete='CASCADE'))
    plan_id: Mapped[uuid.UUID] = mapped_column(ForeignKey('subscription_plans.id', ondelete='RESTRICT'))
    amount_paise: Mapped[int] = mapped_column(BigInteger)
    currency: Mapped[str] = mapped_column(String(3), default='INR')
    provider: Mapped[str] = mapped_column(String(32))
    provider_order_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    provider_payment_id: Mapped[str | None] = mapped_column(String(128), unique=True, nullable=True)
    provider_signature: Mapped[str | None] = mapped_column(String(512), nullable=True)
    idempotency_key: Mapped[str] = mapped_column(String(128))
    status: Mapped[str] = mapped_column(String(16), default='pending')
    provider_response: Mapped[dict] = mapped_column(JSON, default=dict)


class PaymentWebhookEvent(UUIDModel):
    __tablename__ = 'payment_webhook_events'

    provider: Mapped[str] = mapped_column(String(32))
    event_id: Mapped[str] = mapped_column(String(128), unique=True)
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    signature_valid: Mapped[bool] = mapped_column(Boolean, default=False)
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    error: Mapped[str] = mapped_column(String(256), default='')
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AIRecommendation(UUIDModel):
    __tablename__ = 'ai_recommendations'
    __table_args__ = (Index('ix_ai_rec_user_score', 'user_id', 'score'),)

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey('users.id', ondelete='CASCADE'))
    profile_id: Mapped[uuid.UUID] = mapped_column(ForeignKey('profiles.id', ondelete='CASCADE'))
    score: Mapped[float] = mapped_column(Float)
    reason: Mapped[str] = mapped_column(Text, default='')
    embedding_model: Mapped[str] = mapped_column(String(96), default='')
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ProfileEmbedding(UUIDModel):
    __tablename__ = 'profile_embeddings'

    profile_id: Mapped[uuid.UUID] = mapped_column(ForeignKey('profiles.id', ondelete='CASCADE'), unique=True)
    model: Mapped[str] = mapped_column(String(96))
    embedding: Mapped[list[float]] = mapped_column(Vector(1536))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class AICostRecord(UUIDModel):
    __tablename__ = 'ai_cost_records'
    __table_args__ = (Index('ix_ai_cost_created', 'created_at'),)

    user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey('users.id', ondelete='SET NULL'), nullable=True)
    operation: Mapped[str] = mapped_column(String(64))
    provider: Mapped[str] = mapped_column(String(32))
    model: Mapped[str] = mapped_column(String(96))
    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    estimated_cost_usd: Mapped[Decimal] = mapped_column(Numeric(12, 8), default=Decimal('0'))
    status: Mapped[str] = mapped_column(String(16), default='success')
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class RevokedToken(UUIDModel):
    __tablename__ = 'revoked_tokens'
    __table_args__ = (Index('ix_revoked_token_expiry', 'expires_at'),)

    jti: Mapped[str] = mapped_column(String(64), unique=True)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey('users.id', ondelete='CASCADE'))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AuditLog(UUIDModel):
    __tablename__ = 'audit_logs'
    __table_args__ = (
        Index('ix_audit_actor_created', 'actor_id', 'created_at'),
        Index('ix_audit_partner_created', 'partner_id', 'created_at'),
    )

    actor_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey('users.id', ondelete='SET NULL'), nullable=True)
    partner_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey('partners.id', ondelete='SET NULL'), nullable=True)
    action: Mapped[str] = mapped_column(String(64))
    entity_type: Mapped[str] = mapped_column(String(64))
    entity_id: Mapped[str] = mapped_column(String(64), default='')
    ip_address: Mapped[str | None] = mapped_column(String(64), nullable=True)
    event_data: Mapped[dict] = mapped_column('metadata', JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Partner(TimeStampedModel):
    __tablename__ = 'partners'

    business_name: Mapped[str] = mapped_column(String(160))
    owner_name: Mapped[str] = mapped_column(String(120), default='')
    email: Mapped[str] = mapped_column(String(254), unique=True)
    mobile: Mapped[str] = mapped_column(String(10), unique=True)
    password_hash: Mapped[str] = mapped_column(String(255), default='')
    business_type: Mapped[str] = mapped_column(String(40), default='marriage_bureau')
    business_location: Mapped[str] = mapped_column(String(160), default='')
    business_address: Mapped[str] = mapped_column(String(300), default='')
    business_description: Mapped[str] = mapped_column(Text, default='')
    business_logo_key: Mapped[str] = mapped_column(String(512), default='')
    contact_email: Mapped[str] = mapped_column(String(254), default='')
    contact_phone: Mapped[str] = mapped_column(String(20), default='')
    whatsapp_number: Mapped[str] = mapped_column(String(20), default='')
    website: Mapped[str] = mapped_column(String(300), default='')
    social_links: Mapped[list] = mapped_column(JSON, default=list)
    verification_status: Mapped[str] = mapped_column(String(16), default='unverified')
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    # References the partner's active partner_subscriptions.id (kept in sync by the service layer).
    subscription_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)

    profiles: Mapped[list['Profile']] = relationship(back_populates='partner')
    sessions: Mapped[list['PartnerSession']] = relationship(back_populates='partner')


class PartnerSession(TimeStampedModel):
    __tablename__ = 'partner_sessions'
    __table_args__ = (Index('ix_partner_session_active', 'partner_id', 'is_active'),)

    partner_id: Mapped[uuid.UUID] = mapped_column(ForeignKey('partners.id', ondelete='CASCADE'))
    user_agent: Mapped[str] = mapped_column(String(512), default='')
    ip_address: Mapped[str | None] = mapped_column(String(64), nullable=True)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)

    partner: Mapped[Partner] = relationship(back_populates='sessions')

    @property
    def is_valid(self) -> bool:
        return self.is_active and self.revoked_at is None and self.expires_at > utcnow()


class PartnerRevokedToken(UUIDModel):
    __tablename__ = 'partner_revoked_tokens'
    __table_args__ = (Index('ix_partner_revoked_expiry', 'expires_at'),)

    jti: Mapped[str] = mapped_column(String(64), unique=True)
    partner_id: Mapped[uuid.UUID] = mapped_column(ForeignKey('partners.id', ondelete='CASCADE'))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class PartnerPlan(TimeStampedModel):
    __tablename__ = 'partner_plans'

    code: Mapped[str] = mapped_column(String(32), unique=True)
    name: Mapped[str] = mapped_column(String(80))
    description: Mapped[str] = mapped_column(String(256), default='')
    price_paise: Mapped[int] = mapped_column(BigInteger, default=0)
    duration_days: Mapped[int | None] = mapped_column(Integer, nullable=True)
    max_profiles: Mapped[int] = mapped_column(Integer, default=3)
    max_active_profiles: Mapped[int] = mapped_column(Integer, default=2)
    monthly_profile_views: Mapped[int] = mapped_column(Integer, default=100)
    monthly_contact_requests: Mapped[int] = mapped_column(Integer, default=5)
    features: Mapped[list] = mapped_column(JSON, default=list)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    sort_order: Mapped[int] = mapped_column(Integer, default=0)


class PartnerSubscription(TimeStampedModel):
    __tablename__ = 'partner_subscriptions'
    __table_args__ = (
        Index('uq_active_partner_subscription', 'partner_id', unique=True, postgresql_where="status = 'active'"),
        Index('ix_partner_subscription_expiry', 'status', 'expires_at'),
    )

    partner_id: Mapped[uuid.UUID] = mapped_column(ForeignKey('partners.id', ondelete='CASCADE'))
    plan_id: Mapped[uuid.UUID] = mapped_column(ForeignKey('partner_plans.id', ondelete='RESTRICT'))
    status: Mapped[str] = mapped_column(String(16), default='active')
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    auto_renew: Mapped[bool] = mapped_column(Boolean, default=False)


class PartnerActivity(UUIDModel):
    __tablename__ = 'partner_activities'
    __table_args__ = (Index('ix_partner_activity_recent', 'partner_id', 'created_at'),)

    partner_id: Mapped[uuid.UUID] = mapped_column(ForeignKey('partners.id', ondelete='CASCADE'))
    action: Mapped[str] = mapped_column(String(64))
    description: Mapped[str] = mapped_column(String(255), default='')
    entity_type: Mapped[str] = mapped_column(String(32), default='profile')
    entity_id: Mapped[str] = mapped_column(String(64), default='')
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
