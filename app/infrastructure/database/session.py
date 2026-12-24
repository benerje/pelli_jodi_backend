import ssl
from collections.abc import AsyncGenerator

from sqlalchemy import create_engine
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import sessionmaker

from app.core.config import get_settings

settings = get_settings()

async_connect_args: dict = {
    'server_settings': {'statement_timeout': str(settings.db_statement_timeout_ms)},
}
if settings.db_ssl_root_cert:
    async_connect_args['ssl'] = ssl.create_default_context(cafile=settings.db_ssl_root_cert)

engine = create_async_engine(
    settings.database_url,
    pool_size=settings.db_pool_size,
    max_overflow=settings.db_max_overflow,
    pool_timeout=settings.db_pool_timeout,
    pool_recycle=settings.db_pool_recycle,
    pool_pre_ping=True,
    connect_args=async_connect_args,
)
AsyncSessionLocal = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

# Celery workers use a separate synchronous pool; no event loop is shared across processes.
sync_connect_args: dict = {}
if settings.db_ssl_root_cert:
    sync_connect_args = {'sslmode': 'verify-full', 'sslrootcert': settings.db_ssl_root_cert}
sync_engine = create_engine(
    settings.database_url.replace('+asyncpg', '+psycopg'),
    pool_size=5,
    max_overflow=5,
    pool_pre_ping=True,
    connect_args=sync_connect_args,
)
SyncSessionLocal = sessionmaker(sync_engine, expire_on_commit=False)


async def get_db() -> AsyncGenerator[AsyncSession]:
    async with AsyncSessionLocal() as session:
        yield session


async def dispose_engines() -> None:
    await engine.dispose()
    sync_engine.dispose()
