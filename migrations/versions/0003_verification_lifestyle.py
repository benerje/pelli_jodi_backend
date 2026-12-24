"""Lifestyle details, partner preference income range and profile verification.

Revision ID: 0003_verification_lifestyle
Revises: 0002_seed_plans

`0001_initial` builds its schema from the live SQLAlchemy metadata, so on a brand-new database the
objects below may already exist when this revision runs. Every operation is therefore guarded, which
also makes the migration safe to re-run against databases created before these features existed.
"""
import sqlalchemy as sa
from alembic import op

revision = '0003_verification_lifestyle'
down_revision = '0002_seed_plans'
branch_labels = None
depends_on = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    tables = set(inspector.get_table_names())
    profile_columns = {column['name'] for column in inspector.get_columns('profiles')}
    preference_columns = {column['name'] for column in inspector.get_columns('partner_preferences')}

    if 'lifestyle_details' not in tables:
        op.create_table(
            'lifestyle_details',
            sa.Column('id', sa.Uuid(), primary_key=True),
            sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
            sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
            sa.Column(
                'profile_id', sa.Uuid(), sa.ForeignKey('profiles.id', ondelete='CASCADE'), nullable=False, unique=True
            ),
            sa.Column('diet', sa.String(24), nullable=False),
            sa.Column('smoking', sa.String(24), nullable=False),
            sa.Column('drinking', sa.String(24), nullable=False),
            sa.Column('exercise', sa.String(24), nullable=False),
        )

    if 'min_income' not in preference_columns:
        op.add_column('partner_preferences', sa.Column('min_income', sa.BigInteger(), nullable=True))
    if 'max_income' not in preference_columns:
        op.add_column('partner_preferences', sa.Column('max_income', sa.BigInteger(), nullable=True))

    if 'verification_status' not in profile_columns:
        op.add_column('profiles', sa.Column('verification_status', sa.String(16), nullable=False, server_default='unverified'))
        op.alter_column('profiles', 'verification_status', server_default=None)
    if 'verified_at' not in profile_columns:
        op.add_column('profiles', sa.Column('verified_at', sa.DateTime(timezone=True), nullable=True))
    op.execute('CREATE INDEX IF NOT EXISTS ix_profiles_verification ON profiles (verification_status)')

    if 'profile_verifications' not in tables:
        op.create_table(
            'profile_verifications',
            sa.Column('id', sa.Uuid(), primary_key=True),
            sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
            sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
            sa.Column('profile_id', sa.Uuid(), sa.ForeignKey('profiles.id', ondelete='CASCADE'), nullable=False),
            sa.Column('document_type', sa.String(32), nullable=False),
            sa.Column('object_key', sa.String(512), nullable=False),
            sa.Column('mime_type', sa.String(64), nullable=False),
            sa.Column('size_bytes', sa.BigInteger(), nullable=False),
            sa.Column('status', sa.String(16), nullable=False),
            sa.Column('reviewed_by', sa.Uuid(), sa.ForeignKey('users.id', ondelete='SET NULL'), nullable=True),
            sa.Column('reviewed_at', sa.DateTime(timezone=True), nullable=True),
            sa.Column('rejection_reason', sa.String(500), nullable=False),
        )
    op.execute(
        'CREATE INDEX IF NOT EXISTS ix_verification_profile_created ON profile_verifications (profile_id, created_at)'
    )
    op.execute(
        'CREATE INDEX IF NOT EXISTS ix_verification_status_created ON profile_verifications (status, created_at)'
    )
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_pending_verification_profile ON profile_verifications (profile_id) "
        "WHERE status = 'pending'"
    )


def downgrade() -> None:
    op.execute('DROP TABLE IF EXISTS profile_verifications')
    op.execute('DROP INDEX IF EXISTS ix_profiles_verification')
    op.execute('ALTER TABLE profiles DROP COLUMN IF EXISTS verified_at')
    op.execute('ALTER TABLE profiles DROP COLUMN IF EXISTS verification_status')
    op.execute('ALTER TABLE partner_preferences DROP COLUMN IF EXISTS max_income')
    op.execute('ALTER TABLE partner_preferences DROP COLUMN IF EXISTS min_income')
    op.execute('DROP TABLE IF EXISTS lifestyle_details')
