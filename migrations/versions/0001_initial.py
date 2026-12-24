"""Initial FastAPI schema.

Creates only FastAPI-owned objects. Existing Django tables are intentionally untouched so the
legacy-to-FastAPI data migration can copy and verify them safely.
"""
from alembic import op

from app.infrastructure.database.models import Base

revision = '0001_initial'
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute('CREATE EXTENSION IF NOT EXISTS vector')
    Base.metadata.create_all(bind=op.get_bind(), checkfirst=True)


def downgrade() -> None:
    Base.metadata.drop_all(bind=op.get_bind(), checkfirst=True)
