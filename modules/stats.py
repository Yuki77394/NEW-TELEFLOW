"""
modules/stats.py
─────────────────
Per-route counters (sent / failed / skipped) aggregated in memory and
flushed to ``route_stats`` in small batches, so statistics add no database
write to the per-message hot path beyond the existing message-map write.
"""
import asyncio

from core.logger import logger

FLUSH_INTERVAL = 30       # seconds
FLUSH_THRESHOLD = 50      # buffered events trigger an early flush

_buffer = {}              # (source, target) -> {"sent": n, "failed": n, "skipped": n}
_runtime = {}             # (source, target) -> same, since process start
_buffered = 0
_flush_task = None        # one-shot flush triggered by the threshold
_loop_task = None         # periodic flusher
_lock = asyncio.Lock()


def record(source_id, target_id, kind):
    """kind: 'sent' | 'failed' | 'skipped'. Non-blocking; buffers the event."""
    global _buffered
    key = (int(source_id), int(target_id))
    _buffer.setdefault(key, {"sent": 0, "failed": 0, "skipped": 0})[kind] += 1
    _runtime.setdefault(key, {"sent": 0, "failed": 0, "skipped": 0})[kind] += 1
    _buffered += 1
    if _buffered >= FLUSH_THRESHOLD:
        _schedule_flush()


def runtime_totals(source_id=None, target_id=None):
    """Totals since the process started (no database access)."""
    return {(s, t): dict(v) for (s, t), v in _runtime.items()
            if (source_id is None or s == int(source_id))
            and (target_id is None or t == int(target_id))}


async def flush():
    """Write every buffered counter to the database (one upsert per route)."""
    global _buffered
    async with _lock:
        if not _buffer:
            return 0
        snapshot = _buffer.copy()
        _buffer.clear()
        _buffered = 0
    from database import extensions as ext
    from core.db_async import db_call
    written = 0
    for (s, t), v in snapshot.items():
        try:
            await db_call(ext.bump_route_stats, s, t, sent=v["sent"], failed=v["failed"],
                          skipped=v["skipped"])
            written += 1
        except Exception as e:
            logger.error(f"Could not persist route stats for {s}->{t}: {e}")
    return written


def _schedule_flush():
    global _flush_task
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    if _flush_task is None or _flush_task.done():
        _flush_task = loop.create_task(flush())


async def _flush_loop():
    while True:
        await asyncio.sleep(FLUSH_INTERVAL)
        try:
            await flush()
        except Exception as e:
            logger.error(f"Stats flush loop error: {e}")


def start():
    """Start the periodic flusher (idempotent; needs a running loop)."""
    global _loop_task
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return None
    if _loop_task is None or _loop_task.done():
        _loop_task = loop.create_task(_flush_loop())
    return _loop_task
