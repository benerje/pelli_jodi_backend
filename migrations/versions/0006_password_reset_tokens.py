"""Persist password reset codes for multi-isolate runtimes.

Cloudflare Workers do not share the in-process cache between isolates, so reset codes stored
only in cache can be missing when /reset-password/ lands on a different isolate. This table is
the durable source of truth for active reset codes.

Revision ID: 0006_password_reset_tokens
Revises: 0005_email_password_auth
"""
import sqlalchemy as sa
from alembic import op

revision = '0006_password_reset_tokens'
down_revision = '0005_email_password_auth'
branch_labels = None
depends_on = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    tables = set(inspector.get_table_names())
    if 'password_reset_tokens' not in tables:
        op.create_table(
            'password_reset_tokens',
            sa.Column('id', sa.Uuid(), nullable=False),
            sa.Column('identifier', sa.String(length=254), nullable=False),
            sa.Column('code_hash', sa.String(length=64), nullable=False),
            sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
            sa.Column('consumed_at', sa.DateTime(timezone=True), nullable=True),
            sa.Column('attempts', sa.Integer(), nullable=False, server_default='0'),
            sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
            sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
            sa.PrimaryKeyConstraint('id'),
        )
        op.create_index(
            'ix_password_reset_identifier_expires',
            'password_reset_tokens',
            ['identifier', 'expires_at'],
        )
    else:
        indexes = {index['name'] for index in inspector.get_indexes('password_reset_tokens')}
        if 'ix_password_reset_identifier_expires' not in indexes:
            op.create_index(
                'ix_password_reset_identifier_expires',
                'password_reset_tokens',
                ['identifier', 'expires_at'],
            )


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if 'password_reset_tokens' in set(inspector.get_table_names()):
        op.drop_index('ix_password_reset_identifier_expires', table_name='password_reset_tokens')
        op.drop_table('password_reset_tokens')
