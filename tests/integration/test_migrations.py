"""Integration test: Alembic migrations build a schema that matches the models.

Runs against a throwaway database on the configured PostgreSQL server (the same one used by the
API tests), mirroring the migration job in CI.
"""
import os
import subprocess
import sys
import uuid
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from app.core.config import get_settings

BACKEND_ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture()
def scratch_database():
    settings = get_settings()
    sync_url = make_url(settings.database_url.replace('+asyncpg', '+psycopg'))
    name = f'pellijodi_migtest_{uuid.uuid4().hex[:10]}'
    admin = create_engine(sync_url, isolation_level='AUTOCOMMIT')
    try:
        with admin.connect() as connection:
            connection.execute(text(f'CREATE DATABASE "{name}"'))
    except Exception as exc:
        admin.dispose()
        pytest.skip(f'cannot create scratch database: {type(exc).__name__}')
    try:
        yield name, str(sync_url.set(database=name))
    finally:
        with admin.connect() as connection:
            connection.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        admin.dispose()


def run_alembic(sync_database_url: str, *args: str) -> subprocess.CompletedProcess:
    env = {
        **os.environ,
        'DATABASE_URL': sync_database_url.replace('+psycopg', '+asyncpg'),
        'ENVIRONMENT': 'test',
    }
    return subprocess.run(  # noqa: S603 - fixed argv, no user input
        [sys.executable, '-m', 'alembic', *args],
        cwd=BACKEND_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
    )


def test_upgrade_check_and_downgrade_cycle(scratch_database):
    _, database_url = scratch_database
    upgrade = run_alembic(database_url, 'upgrade', 'head')
    assert upgrade.returncode == 0, upgrade.stderr
    check = run_alembic(database_url, 'check')
    assert check.returncode == 0, check.stdout + check.stderr
    assert 'No new upgrade operations detected' in check.stdout + check.stderr

    downgrade = run_alembic(database_url, 'downgrade', 'base')
    assert downgrade.returncode == 0, downgrade.stderr
    engine = create_engine(database_url)
    try:
        with engine.connect() as connection:
            remaining = set(
                connection.execute(
                    text("select table_name from information_schema.tables where table_schema='public'")
                ).scalars()
            )
    finally:
        engine.dispose()
    # Alembic keeps its own bookkeeping table; every application table must be gone.
    assert remaining <= {'alembic_version'}
