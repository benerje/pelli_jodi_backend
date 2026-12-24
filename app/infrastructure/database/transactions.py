import logging
from collections.abc import Callable

from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)


def after_commit(session: AsyncSession, callback: Callable[[], None]) -> None:
    """Run a side effect only after the current transaction successfully commits.

    A failure in a post-commit side effect (for example an unavailable broker) must never turn an
    already committed API mutation into a failed request; it is logged for monitoring instead.
    The listener is registered with ``once=True`` so it is removed automatically without mutating
    the event dispatch collection while it is being iterated.
    """

    sync_session = session.sync_session

    def listener(_session) -> None:
        try:
            callback()
        except Exception:
            logger.exception('Post-commit side effect failed')

    event.listen(sync_session, 'after_commit', listener, once=True)
