import ssl
import sys
from collections.abc import AsyncGenerator

from sqlalchemy import create_engine
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import sessionmaker

from app.core.config import get_settings

settings = get_settings()

# Cloudflare Python Workers run on Pyodide/WASM (``sys.platform == 'emscripten'``).
# SQLAlchemy's asyncio extension needs greenlet, which is not available there, so the Worker
# runtime uses synchronous SQLAlchemy over pg8000 and a small AsyncSession-compatible wrapper.
# Every domain service keeps using the same ``await db.execute(...)`` API unchanged.
IS_WORKER = sys.platform == 'emscripten'


def _pg8000_url() -> str:
    url = (
        settings.database_url.replace('postgresql+asyncpg://', 'postgresql+pg8000://')
        .replace('postgresql+psycopg://', 'postgresql+pg8000://')
        .replace('postgresql://', 'postgresql+pg8000://')
    )
    # pg8000's SQLAlchemy dialect does not understand libpq-style sslmode in the URL.
    if 'sslmode=' in url:
        base, _, query = url.partition('?')
        kept = [part for part in query.split('&') if part and not part.startswith('sslmode=')]
        url = base + ('?' + '&'.join(kept) if kept else '')
    return url


def _hyperdrive_url() -> str | None:
    """Build a pg8000 URL from the Cloudflare Hyperdrive binding when one is configured.

    Hyperdrive terminates TLS to the origin database and exposes a plain TCP endpoint to the
    Worker, which is required because Pyodide sockets do not implement TLS.
    """
    try:
        from workers import env as worker_env

        hd = getattr(worker_env, 'HYPERDRIVE', None)
        if hd is None:
            return None
        connection_string = getattr(hd, 'connectionString', None)
        if not connection_string:
            return None
        # Hyperdrive exposes a libpq-style URL, often with ``?sslmode=disable``. pg8000 does
        # not accept sslmode as a keyword, and the Worker-to-Hyperdrive hop is plain TCP.
        base = str(connection_string).split('?', 1)[0]
        for prefix in ('postgresql://', 'postgres://'):
            if base.startswith(prefix):
                return 'postgresql+pg8000://' + base[len(prefix) :]
        return None
    except Exception:  # noqa: BLE001 - binding lookup is optional
        return None


if IS_WORKER:

    def _worker_database_url() -> str:
        hyperdrive_url = _hyperdrive_url()
        if hyperdrive_url:
            return hyperdrive_url
        fallback = _pg8000_url()
        from sqlalchemy.engine import make_url

        # Pyodide has no TLS sockets, so remote databases must go through Hyperdrive
        # (which terminates TLS); only local development databases may connect directly.
        if make_url(fallback).host in {'localhost', '127.0.0.1', '::1'}:
            return fallback
        raise RuntimeError(
            'Cloudflare Worker database access requires the HYPERDRIVE binding '
            '(Pyodide sockets cannot establish TLS directly).'
        )

    from sqlalchemy.pool import NullPool

    # Accessing the HYPERDRIVE binding is disallowed in global scope, so the engine is built
    # lazily on the first request/task use (inside the Worker handler's event loop).
    _worker_engine = None
    _worker_sessionmaker = None

    def _get_worker_sessionmaker():
        global _worker_engine, _worker_sessionmaker
        if _worker_sessionmaker is None:
            worker_url = _worker_database_url()
            # NullPool: Hyperdrive owns pooling; ssl_context=False because Pyodide has no TLS.
            _worker_engine = create_engine(
                worker_url,
                poolclass=NullPool,
                future=True,
                connect_args={'ssl_context': False},
            )
            _worker_sessionmaker = sessionmaker(_worker_engine, expire_on_commit=False, future=True)
        return _worker_sessionmaker

    class _WorkerSyncSessionFactory:
        def __call__(self):
            return _get_worker_sessionmaker()()

    SyncSessionLocal = _WorkerSyncSessionFactory()

    class WorkerAsyncSession:
        """AsyncSession-compatible facade over a synchronous SQLAlchemy Session."""

        def __init__(self, session) -> None:
            self.sync_session = session

        async def execute(self, statement, *args, **kwargs):
            return self.sync_session.execute(statement, *args, **kwargs)

        async def scalar(self, statement, *args, **kwargs):
            return self.sync_session.scalar(statement, *args, **kwargs)

        async def scalars(self, statement, *args, **kwargs):
            return self.sync_session.scalars(statement, *args, **kwargs)

        async def get(self, entity, ident, **kwargs):
            return self.sync_session.get(entity, ident, **kwargs)

        async def flush(self, *args, **kwargs):
            return self.sync_session.flush(*args, **kwargs)

        async def commit(self) -> None:
            self.sync_session.commit()

        async def rollback(self) -> None:
            self.sync_session.rollback()

        async def refresh(self, instance, *args, **kwargs):
            return self.sync_session.refresh(instance, *args, **kwargs)

        async def delete(self, instance) -> None:
            self.sync_session.delete(instance)

        async def merge(self, instance, **kwargs):
            return self.sync_session.merge(instance, **kwargs)

        async def close(self) -> None:
            self.sync_session.close()

        async def begin(self):
            self.sync_session.begin()
            return self

        def add(self, instance, *args, **kwargs) -> None:
            self.sync_session.add(instance, *args, **kwargs)

        def add_all(self, instances) -> None:
            self.sync_session.add_all(instances)

        def expunge(self, instance) -> None:
            self.sync_session.expunge(instance)

        async def __aenter__(self) -> 'WorkerAsyncSession':
            return self

        async def __aexit__(self, exc_type, exc, tb) -> bool:
            try:
                if exc_type is not None:
                    self.sync_session.rollback()
            finally:
                self.sync_session.close()
            return False

    class _WorkerSessionFactory:
        def __call__(self) -> WorkerAsyncSession:
            return WorkerAsyncSession(SyncSessionLocal())

    AsyncSessionLocal = _WorkerSessionFactory()
    engine = None

    async def dispose_engines() -> None:
        if _worker_engine is not None:
            _worker_engine.dispose()

else:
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

    async def dispose_engines() -> None:
        await engine.dispose()
        sync_engine.dispose()


async def get_db() -> AsyncGenerator[AsyncSession]:
    async with AsyncSessionLocal() as session:
        yield session
