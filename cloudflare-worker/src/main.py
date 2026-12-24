"""Cloudflare Python Worker entrypoint for the PelliJodi FastAPI backend."""

import os
import sys


def _bridge_worker_env() -> None:
    """Expose Worker vars/secrets through ``os.environ`` for pydantic-settings."""
    try:
        import js
        from workers import env as worker_env

        raw_env = getattr(worker_env, '_env', None)
        if raw_env is None:
            return
        for key in js.Object.keys(raw_env):
            name = str(key)
            try:
                # Read the raw JS object directly; going through _EnvWrapper for a binding
                # such as HYPERDRIVE is disallowed in the global scope.
                value = getattr(raw_env, name, None)
                if isinstance(value, str):
                    os.environ[name] = value
            except Exception:  # noqa: BLE001, S112 - skip non-string/binder bindings
                continue
    except Exception:  # noqa: BLE001, S110 - outside workerd (unit tests) there is no Worker env
        pass


_bridge_worker_env()

# The staged ``app`` package sits next to this entrypoint in the Worker bundle.
_here = os.path.dirname(__file__)
if _here and _here not in sys.path:
    sys.path.insert(0, _here)

# Install fetch-backed adapters (httpx/threadpool) before the FastAPI app imports them.
from workers import asgi  # noqa: E402

import app.infrastructure.worker_compat  # noqa: E402

# Task modules are imported lazily by services on first use; preload them during isolate
# startup so the import cost is not charged to the first request's CPU budget.
import app.workers.tasks.ai  # noqa: E402
import app.workers.tasks.media  # noqa: E402
import app.workers.tasks.notifications  # noqa: E402,F401
from app.main import app as fastapi_app  # noqa: E402

Default = asgi.entrypoint(fastapi_app)
