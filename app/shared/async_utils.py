import inspect
from typing import Any


async def maybe_await(value: Any) -> Any:
    """Await ``value`` when it is awaitable; otherwise return it unchanged.

    Used by storage adapters whose local implementation is synchronous (boto3/disk) while the
    Cloudflare Workers implementation performs asynchronous ``fetch`` calls.
    """
    if inspect.isawaitable(value):
        return await value
    return value
