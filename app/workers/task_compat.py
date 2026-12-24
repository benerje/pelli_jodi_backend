"""Task decorator that avoids importing Celery in the Cloudflare Workers runtime.

Celery is used for background jobs on a standard Python deployment, but importing Celery
(and its worker fixups) is expensive enough to exceed the Workers Free CPU budget during a
request. In the Worker runtime the same task functions execute directly (scheduling async
work through ``wait_until`` as before), while regular deployments keep using Celery.
"""

from collections.abc import Callable
from typing import Any

from app.core.config import IS_WORKER_RUNTIME

if IS_WORKER_RUNTIME:

    class _WorkerTask:
        def __init__(self, func: Callable, *, bound: bool) -> None:
            self._func = func
            self._bound = bound
            self.__name__ = getattr(func, '__name__', type(self).__name__)

        def _call(self, *args: Any, **kwargs: Any) -> Any:
            if self._bound:
                return self._func(None, *args, **kwargs)
            return self._func(*args, **kwargs)

        def __call__(self, *args: Any, **kwargs: Any) -> Any:
            return self._call(*args, **kwargs)

        def delay(self, *args: Any, **kwargs: Any) -> Any:
            return self._call(*args, **kwargs)

        def apply_async(self, args: tuple | None = None, kwargs: dict | None = None, **_options: Any) -> Any:
            return self._call(*(args or ()), **(kwargs or {}))

    def shared_task(**task_kwargs: Any) -> Callable:
        def decorator(func: Callable) -> _WorkerTask:
            return _WorkerTask(func, bound=bool(task_kwargs.get('bind')))

        return decorator

else:
    from app.workers.celery_app import celery_app

    def shared_task(**task_kwargs: Any) -> Callable:
        return celery_app.task(**task_kwargs)
