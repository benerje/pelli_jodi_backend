"""Email/phone password authentication; remove the OTP flow.

Adds `users.email` and `users.password_hash`, makes the mobile number optional, records the
login identifier in `login_history`, and drops the OTP verification table.

Existing accounts keep working with their phone number: they can set a password through
`POST /auth/forgot-password/` + `POST /auth/reset-password/`.

`0001_initial` builds its schema from the live SQLAlchemy metadata, so on a brand-new database
these objects may already exist. Every operation is guarded to keep this revision safe on both
fresh and pre-existing databases. The downgrade intentionally does not recreate the retired
`otp_verifications` table.

Revision ID: 0005_email_password_auth
Revises: 0004_preference_arrays_text
"""
import sqlalchemy as sa
from alembic import op

revision = '0005_email_password_auth'
down_revision = '0004_preference_arrays_text'
branch_labels = None
depends_on = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    tables = set(inspector.get_table_names())
    user_columns = {column['name']: column for column in inspector.get_columns('users')}
    history_columns = {column['name'] for column in inspector.get_columns('login_history')}

    if user_columns['mobile_number']['nullable'] is False:
        op.alter_column('users', 'mobile_number', existing_type=sa.String(10), nullable=True)
    if 'email' not in user_columns:
        op.add_column('users', sa.Column('email', sa.String(254), nullable=True))
        op.execute('ALTER TABLE users ADD CONSTRAINT users_email_key UNIQUE (email)')
    if 'password_hash' not in user_columns:
        op.add_column('users', sa.Column('password_hash', sa.String(255), nullable=False, server_default=''))
        op.alter_column('users', 'password_hash', server_default=None)
    checks = {constraint['name'] for constraint in inspector.get_check_constraints('users')}
    if 'ck_user_identifier' not in checks:
        op.execute(
            "ALTER TABLE users ADD CONSTRAINT ck_user_identifier "
            "CHECK (mobile_number IS NOT NULL OR email IS NOT NULL)"
        )

    if 'mobile_number' in history_columns and 'identifier' not in history_columns:
        op.alter_column('login_history', 'mobile_number', new_column_name='identifier')
    op.alter_column('login_history', 'identifier', existing_type=sa.String(10), type_=sa.String(254), nullable=False)
    history_indexes = {index['name'] for index in sa.inspect(op.get_bind()).get_indexes('login_history')}
    if 'ix_loginhist_mobile_created' in history_indexes:
        op.drop_index('ix_loginhist_mobile_created', table_name='login_history')
    if 'ix_loginhist_identifier_created' not in history_indexes:
        op.create_index('ix_loginhist_identifier_created', 'login_history', ['identifier', 'created_at'])

    if 'otp_verifications' in tables:
        op.drop_table('otp_verifications')


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    history_indexes = {index['name'] for index in inspector.get_indexes('login_history')}
    user_columns = {column['name'] for column in inspector.get_columns('users')}
    history_columns = {column['name'] for column in inspector.get_columns('login_history')}

    if 'ix_loginhist_identifier_created' in history_indexes:
        op.drop_index('ix_loginhist_identifier_created', table_name='login_history')
    if 'identifier' in history_columns:
        op.alter_column('login_history', 'identifier', existing_type=sa.String(254), type_=sa.String(10), nullable=False)
        op.alter_column('login_history', 'identifier', new_column_name='mobile_number')
    if 'ix_loginhist_mobile_created' not in history_indexes:
        op.create_index('ix_loginhist_mobile_created', 'login_history', ['mobile_number', 'created_at'])

    op.execute('ALTER TABLE users DROP CONSTRAINT IF EXISTS ck_user_identifier')
    op.execute('ALTER TABLE users DROP CONSTRAINT IF EXISTS users_email_key')
    if 'password_hash' in user_columns:
        op.drop_column('users', 'password_hash')
    if 'email' in user_columns:
        op.drop_column('users', 'email')
    if 'mobile_number' in user_columns:
        op.alter_column('users', 'mobile_number', existing_type=sa.String(10), nullable=False)
