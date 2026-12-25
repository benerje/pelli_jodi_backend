"""Partner portal, partner-owned profiles, business discovery and partner plans.

Revision ID: 0007_partner_portal
Revises: 0006_password_reset_tokens
"""

import sqlalchemy as sa
from alembic import op

revision = '0007_partner_portal'
down_revision = '0006_password_reset_tokens'
branch_labels = None
depends_on = None


PARTNER_PLANS = (
    # code, name, description, price_paise, duration_days, max_profiles, max_active_profiles,
    # monthly_profile_views, monthly_contact_requests, features, sort_order
    (
        'free',
        'Free',
        'Get started with a small collection of partner-managed profiles.',
        0,
        None,
        3,
        2,
        100,
        10,
        '["Up to 3 profiles", "2 active profiles", "100 profile views / month", "10 contact requests / month", "Business listing in discovery", "Basic profile support"]',
        0,
    ),
    (
        'basic',
        'Basic',
        'For growing bureaus that need more active profiles and enquiries.',
        99900,
        30,
        25,
        15,
        2000,
        100,
        '["Up to 25 profiles", "15 active profiles", "2,000 profile views / month", "100 contact requests / month", "Verified business badge eligibility", "Priority listing support"]',
        1,
    ),
    (
        'premium',
        'Premium',
        'For established matchmaking agencies with high enquiry volume.',
        249900,
        30,
        100,
        60,
        -1,
        500,
        '["Up to 100 profiles", "60 active profiles", "Unlimited profile views", "500 contact requests / month", "Featured business story placement", "Priority support"]',
        2,
    ),
    (
        'enterprise',
        'Enterprise',
        'Unlimited scale for large matrimony brands and brokerages.',
        499900,
        30,
        -1,
        -1,
        -1,
        -1,
        '["Unlimited profiles", "Unlimited active profiles", "Unlimited profile views", "Unlimited contact requests", "Featured business placement", "Dedicated account manager"]',
        3,
    ),
)


def _tables():
    return set(sa.inspect(op.get_bind()).get_table_names())


def _columns(table: str) -> set[str]:
    return {column['name'] for column in sa.inspect(op.get_bind()).get_columns(table)}


def _indexes(table: str) -> set[str]:
    return {index['name'] for index in sa.inspect(op.get_bind()).get_indexes(table)}


def upgrade() -> None:
    tables = _tables()

    if 'partners' not in tables:
        op.create_table(
            'partners',
            sa.Column('id', sa.Uuid(), primary_key=True),
            sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
            sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
            sa.Column('business_name', sa.String(160), nullable=False),
            sa.Column('owner_name', sa.String(120), nullable=False, server_default=''),
            sa.Column('email', sa.String(254), nullable=False, unique=True),
            sa.Column('mobile', sa.String(10), nullable=False, unique=True),
            sa.Column('password_hash', sa.String(255), nullable=False, server_default=''),
            sa.Column('business_type', sa.String(40), nullable=False, server_default='marriage_bureau'),
            sa.Column('business_location', sa.String(160), nullable=False, server_default=''),
            sa.Column('business_address', sa.String(300), nullable=False, server_default=''),
            sa.Column('business_description', sa.Text(), nullable=False, server_default=''),
            sa.Column('business_logo_key', sa.String(512), nullable=False, server_default=''),
            sa.Column('contact_email', sa.String(254), nullable=False, server_default=''),
            sa.Column('contact_phone', sa.String(20), nullable=False, server_default=''),
            sa.Column('whatsapp_number', sa.String(20), nullable=False, server_default=''),
            sa.Column('website', sa.String(300), nullable=False, server_default=''),
            sa.Column('social_links', sa.JSON(), nullable=False, server_default='[]'),
            sa.Column('verification_status', sa.String(16), nullable=False, server_default='unverified'),
            sa.Column('is_active', sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.Column('subscription_id', sa.Uuid(), nullable=True),
        )

    if 'partner_sessions' not in tables:
        op.create_table(
            'partner_sessions',
            sa.Column('id', sa.Uuid(), primary_key=True),
            sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
            sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
            sa.Column('partner_id', sa.Uuid(), sa.ForeignKey('partners.id', ondelete='CASCADE'), nullable=False),
            sa.Column('user_agent', sa.String(512), nullable=False, server_default=''),
            sa.Column('ip_address', sa.String(64), nullable=True),
            sa.Column('last_seen_at', sa.DateTime(timezone=True), nullable=False),
            sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
            sa.Column('revoked_at', sa.DateTime(timezone=True), nullable=True),
            sa.Column('is_active', sa.Boolean(), nullable=False, server_default=sa.true()),
        )
    if 'ix_partner_session_active' not in _indexes('partner_sessions'):
        op.create_index('ix_partner_session_active', 'partner_sessions', ['partner_id', 'is_active'])

    if 'partner_revoked_tokens' not in tables:
        op.create_table(
            'partner_revoked_tokens',
            sa.Column('id', sa.Uuid(), primary_key=True),
            sa.Column('jti', sa.String(64), nullable=False, unique=True),
            sa.Column('partner_id', sa.Uuid(), sa.ForeignKey('partners.id', ondelete='CASCADE'), nullable=False),
            sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
            sa.Column('revoked_at', sa.DateTime(timezone=True), nullable=False),
        )
    if 'ix_partner_revoked_expiry' not in _indexes('partner_revoked_tokens'):
        op.create_index('ix_partner_revoked_expiry', 'partner_revoked_tokens', ['expires_at'])

    if 'partner_plans' not in tables:
        op.create_table(
            'partner_plans',
            sa.Column('id', sa.Uuid(), primary_key=True),
            sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
            sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
            sa.Column('code', sa.String(32), nullable=False, unique=True),
            sa.Column('name', sa.String(80), nullable=False),
            sa.Column('description', sa.String(256), nullable=False, server_default=''),
            sa.Column('price_paise', sa.BigInteger(), nullable=False, server_default='0'),
            sa.Column('duration_days', sa.Integer(), nullable=True),
            sa.Column('max_profiles', sa.Integer(), nullable=False, server_default='3'),
            sa.Column('max_active_profiles', sa.Integer(), nullable=False, server_default='2'),
            sa.Column('monthly_profile_views', sa.Integer(), nullable=False, server_default='100'),
            sa.Column('monthly_contact_requests', sa.Integer(), nullable=False, server_default='5'),
            sa.Column('features', sa.JSON(), nullable=False, server_default='[]'),
            sa.Column('is_active', sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.Column('sort_order', sa.Integer(), nullable=False, server_default='0'),
        )
    for code, name, description, price, duration, max_profiles, max_active, views, contacts, features, sort in PARTNER_PLANS:
        duration_sql = 'NULL' if duration is None else str(duration)
        op.execute(
            f"""
            INSERT INTO partner_plans
                (id, code, name, description, price_paise, duration_days, max_profiles, max_active_profiles,
                 monthly_profile_views, monthly_contact_requests, features, is_active, sort_order, created_at, updated_at)
            VALUES
                (gen_random_uuid(), '{code}', '{name}', '{description}', {price}, {duration_sql}, {max_profiles}, {max_active},
                 {views}, {contacts}, '{features}'::json, true, {sort}, now(), now())
            ON CONFLICT (code) DO NOTHING
            """
        )

    if 'partner_subscriptions' not in tables:
        op.create_table(
            'partner_subscriptions',
            sa.Column('id', sa.Uuid(), primary_key=True),
            sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
            sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
            sa.Column('partner_id', sa.Uuid(), sa.ForeignKey('partners.id', ondelete='CASCADE'), nullable=False),
            sa.Column('plan_id', sa.Uuid(), sa.ForeignKey('partner_plans.id', ondelete='RESTRICT'), nullable=False),
            sa.Column('status', sa.String(16), nullable=False, server_default='active'),
            sa.Column('started_at', sa.DateTime(timezone=True), nullable=False),
            sa.Column('expires_at', sa.DateTime(timezone=True), nullable=True),
            sa.Column('auto_renew', sa.Boolean(), nullable=False, server_default=sa.false()),
        )
    op.execute(
        'CREATE UNIQUE INDEX IF NOT EXISTS uq_active_partner_subscription ON partner_subscriptions (partner_id) '
        "WHERE status = 'active'"
    )
    op.execute(
        'CREATE INDEX IF NOT EXISTS ix_partner_subscription_expiry ON partner_subscriptions (status, expires_at)'
    )

    if 'partner_activities' not in tables:
        op.create_table(
            'partner_activities',
            sa.Column('id', sa.Uuid(), primary_key=True),
            sa.Column('partner_id', sa.Uuid(), sa.ForeignKey('partners.id', ondelete='CASCADE'), nullable=False),
            sa.Column('action', sa.String(64), nullable=False),
            sa.Column('description', sa.String(255), nullable=False, server_default=''),
            sa.Column('entity_type', sa.String(32), nullable=False, server_default='profile'),
            sa.Column('entity_id', sa.String(64), nullable=False, server_default=''),
            sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        )
    op.execute(
        'CREATE INDEX IF NOT EXISTS ix_partner_activity_recent ON partner_activities (partner_id, created_at)'
    )

    profile_columns = _columns('profiles')
    if 'owner_type' not in profile_columns:
        op.add_column('profiles', sa.Column('owner_type', sa.String(16), nullable=False, server_default='user'))
    if 'partner_id' not in profile_columns:
        op.add_column('profiles', sa.Column('partner_id', sa.Uuid(), nullable=True))
        op.create_foreign_key('fk_profiles_partner_id', 'profiles', 'partners', ['partner_id'], ['id'], ondelete='CASCADE')
    if 'is_locked' not in profile_columns:
        op.add_column('profiles', sa.Column('is_locked', sa.Boolean(), nullable=False, server_default=sa.false()))
    if 'contact_number' not in profile_columns:
        op.add_column('profiles', sa.Column('contact_number', sa.String(20), nullable=False, server_default=''))
    if 'whatsapp_number' not in profile_columns:
        op.add_column('profiles', sa.Column('whatsapp_number', sa.String(20), nullable=False, server_default=''))
    if 'hide_contact' not in profile_columns:
        op.add_column('profiles', sa.Column('hide_contact', sa.Boolean(), nullable=False, server_default=sa.false()))
    if 'family_location' not in profile_columns:
        op.add_column('profiles', sa.Column('family_location', sa.String(160), nullable=False, server_default=''))
    if 'horoscope_notes' not in profile_columns:
        op.add_column('profiles', sa.Column('horoscope_notes', sa.Text(), nullable=False, server_default=''))
    op.execute(
        'CREATE INDEX IF NOT EXISTS ix_profiles_partner_status ON profiles (partner_id, status, visibility)'
    )

    if 'raasi' not in _columns('profile_religions'):
        op.add_column('profile_religions', sa.Column('raasi', sa.String(64), nullable=False, server_default=''))

    tables = _tables()
    if 'audit_logs' in tables:
        audit_columns = _columns('audit_logs')
        if 'partner_id' not in audit_columns:
            op.add_column('audit_logs', sa.Column('partner_id', sa.Uuid(), nullable=True))
            op.create_foreign_key(
                'fk_audit_logs_partner_id', 'audit_logs', 'partners', ['partner_id'], ['id'], ondelete='SET NULL'
            )
        op.execute(
            'CREATE INDEX IF NOT EXISTS ix_audit_partner_created ON audit_logs (partner_id, created_at)'
        )


def downgrade() -> None:
    op.execute('DROP INDEX IF EXISTS ix_audit_partner_created')
    op.execute('ALTER TABLE audit_logs DROP COLUMN IF EXISTS partner_id')
    op.execute('DROP INDEX IF EXISTS ix_profiles_partner_status')
    op.execute('ALTER TABLE profiles DROP COLUMN IF EXISTS horoscope_notes')
    op.execute('ALTER TABLE profiles DROP COLUMN IF EXISTS family_location')
    op.execute('ALTER TABLE profiles DROP COLUMN IF EXISTS hide_contact')
    op.execute('ALTER TABLE profiles DROP COLUMN IF EXISTS whatsapp_number')
    op.execute('ALTER TABLE profiles DROP COLUMN IF EXISTS contact_number')
    op.execute('ALTER TABLE profiles DROP COLUMN IF EXISTS is_locked')
    op.execute('ALTER TABLE profiles DROP COLUMN IF EXISTS partner_id')
    op.execute('ALTER TABLE profiles DROP COLUMN IF EXISTS owner_type')
    op.execute('ALTER TABLE profile_religions DROP COLUMN IF EXISTS raasi')
    op.execute('DROP TABLE IF EXISTS partner_activities')
    op.execute('DROP TABLE IF EXISTS partner_subscriptions')
    op.execute('DROP TABLE IF EXISTS partner_plans')
    op.execute('DROP TABLE IF EXISTS partner_revoked_tokens')
    op.execute('DROP TABLE IF EXISTS partner_sessions')
    op.execute('DROP TABLE IF EXISTS partners')
