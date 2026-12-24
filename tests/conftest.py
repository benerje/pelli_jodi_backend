import os
import tempfile
from pathlib import Path

os.environ['ENVIRONMENT'] = 'test'
os.environ['DB_SSL_ROOT_CERT'] = ''  # tests run against a local, non-TLS PostgreSQL
os.environ['DATABASE_URL'] = os.environ.get(
    'TEST_DATABASE_URL',
    f'postgresql+asyncpg://postgres@/test_pellijodi?host={Path.home()}/tools/pellijodi-pgdata',
)
os.environ['REDIS_URL'] = os.environ.get('TEST_REDIS_URL', 'redis://127.0.0.1:6379/15')
os.environ['CELERY_TASK_ALWAYS_EAGER'] = 'true'
os.environ['CELERY_BROKER_URL'] = os.environ.get('TEST_CELERY_BROKER_URL', 'redis://127.0.0.1:6379/14')
os.environ['CELERY_RESULT_BACKEND'] = os.environ.get('TEST_CELERY_RESULT_BACKEND', 'redis://127.0.0.1:6379/14')
os.environ['PASSWORD_RESET_STATIC_CODE'] = '654321'
os.environ['PHOTO_AUTO_APPROVE'] = 'true'
os.environ['MEDIA_ROOT'] = os.environ.get('TEST_MEDIA_ROOT', tempfile.mkdtemp(prefix='pellijodi-test-media-'))
# Tests use the local-disk storage backend, never the developer's real S3 bucket.
os.environ['S3_BUCKET'] = ''
os.environ['CDN_BASE_URL'] = ''
# Never send real email from tests, even when the developer's .env has a Brevo key.
os.environ['BREVO_API_KEY'] = ''

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text

from app.core.config import get_settings
from app.infrastructure.cache.redis import cache
from app.infrastructure.database.models import Base
from app.main import app

settings = get_settings()
sync_url = settings.database_url.replace('+asyncpg', '+psycopg')
engine = create_engine(sync_url)
with engine.begin() as connection:
    connection.execute(text('CREATE EXTENSION IF NOT EXISTS vector'))
    Base.metadata.create_all(connection)


@pytest.fixture(autouse=True)
def clean_state():
    import redis

    redis.Redis.from_url(os.environ['REDIS_URL']).flushdb()
    cache.fallback.values.clear()
    yield
    redis.Redis.from_url(os.environ['REDIS_URL']).flushdb()
    cache.fallback.values.clear()
    with engine.begin() as connection:
        for table in reversed(list(Base.metadata.sorted_tables)):
            connection.execute(text(f'TRUNCATE TABLE "{table.name}" CASCADE'))


@pytest.fixture
def client():
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def clear_redis():
    import redis

    redis.Redis.from_url(os.environ['REDIS_URL']).flushdb()
    yield
    redis.Redis.from_url(os.environ['REDIS_URL']).flushdb()


@pytest.fixture
def auth_tokens(client):
    def get(mobile='9876543210'):
        from tests.helpers import authenticate

        return authenticate(client, mobile)

    return get
