from logging.config import fileConfig

from alembic import context
from sqlalchemy import create_engine, pool

from app.core.config import get_settings
from app.infrastructure.database.models import Base

config = context.config
if config.config_file_name:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def include_object(object_, name, type_, reflected, compare_to):
    """Keep autogenerate from proposing drops of the untouched legacy Django tables.

    The legacy schema shares the database with the FastAPI schema during migration. Only objects
    represented in `Base.metadata` are managed by Alembic.
    """
    if reflected and compare_to is None and type_ in {'table', 'index', 'unique_constraint', 'foreign_key_constraint'}:
        return False
    return True


def database_url() -> str:
    # Alembic uses its own synchronous connection; API traffic uses asyncpg separately.
    return get_settings().database_url.replace('+asyncpg', '+psycopg')


def run_migrations_offline() -> None:
    context.configure(
        url=database_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        compare_type=True,
        include_object=include_object,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connectable = create_engine(database_url(), poolclass=pool.NullPool)
    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            compare_type=True,
            include_object=include_object,
        )
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
