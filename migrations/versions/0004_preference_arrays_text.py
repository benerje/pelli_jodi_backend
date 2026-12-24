"""Store partner preference lists as text[] instead of varchar[].

`varchar[]` (OID 1015) has no native asyncpg codec, so asyncpg introspects the PostgreSQL
catalog on first use. That introspection query fails on TiDB Cloud's PostgreSQL-compatible
service, aborting the transaction. `text[]` has a native codec and is portable; per-item length
limits are enforced by the Pydantic schemas.

Revision ID: 0004_preference_arrays_text
Revises: 0003_verification_lifestyle
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = '0004_preference_arrays_text'
down_revision = '0003_verification_lifestyle'
branch_labels = None
depends_on = None

COLUMNS = {
    'religions': 64,
    'communities': 80,
    'mother_tongues': 64,
    'educations': 96,
    'occupations': 96,
    'marital_statuses': 24,
    'states': 80,
    'cities': 80,
}


def upgrade() -> None:
    for column in COLUMNS:
        op.alter_column(
            'partner_preferences',
            column,
            type_=postgresql.ARRAY(sa.Text()),
            postgresql_using=f'{column}::text[]',
        )


def downgrade() -> None:
    for column, length in COLUMNS.items():
        op.alter_column(
            'partner_preferences',
            column,
            type_=postgresql.ARRAY(sa.String(length)),
            postgresql_using=f'{column}::varchar({length})[]',
        )
