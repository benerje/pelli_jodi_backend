from math import ceil
from typing import Any


def ok(data: Any, meta: dict | None = None, status_code: int = 200) -> dict:
    payload: dict[str, Any] = {'data': data}
    if meta is not None:
        payload['meta'] = meta
    return payload


def page_meta(page: int, page_size: int, total: int) -> dict:
    return {
        'page': page,
        'page_size': page_size,
        'total': total,
        'total_pages': ceil(total / page_size) if page_size else 0,
    }
