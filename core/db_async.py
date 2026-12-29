"""
core/db_async.py
────────────────
TeleFlow's database layer is synchronous (sqlite3 / pymongo). Inside async
event handlers a blocking disk or network call stalls every other route, so
hot-path code awaits ``db_call`` instead of calling the function directly.
Each call runs in the default thread pool; SQLite connections are created per
call inside the worker and pymongo's client is thread-safe, so this needs no
extra locking.
"""
import asyncio

from core.logger import logger


async def db_call(fn, *args, **kwargs):
    """Run a synchronous database function off the event loop."""
    try:
        return await asyncio.to_thread(fn, *args, **kwargs)
    except Exception as e:  # surface, never swallow — callers decide what to do
        logger.error(f"Database call {getattr(fn, '__name__', fn)} failed: {e}", exc_info=True)
        raise
