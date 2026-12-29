"""
modules/scheduler.py
────────────────────
Per-route delayed sending with bounded queues.

* A route with ``delay = 0`` never touches the scheduler on the normal path
  (zero overhead, identical to the original engine).
* A route with ``delay > 0`` gets ONE ``asyncio.Queue(maxsize=ROUTE_QUEUE_SIZE)``
  and ONE worker task. Items are processed FIFO; an unrelated route's worker
  is never blocked by another route's delay or FloodWait.
* FloodWait on a target re-queues that single item with a ``not_before``
  timestamp (bounded retries), so the other targets of the same message are
  processed immediately instead of waiting.
* When the queue is full the NEW item is dropped and counted — the queue can
  never grow without bound.
"""
import asyncio

from telethon.errors import FloodWaitError
from core.logger import logger

ROUTE_QUEUE_SIZE = 200
MAX_FLOOD_RETRY = 120       # seconds; longer waits are logged and dropped instead
MAX_ATTEMPTS = 3
FLOOD_PADDING = 1.0         # extra seconds added to a FloodWait before retrying


class DelayScheduler:
    def __init__(self, maxsize=ROUTE_QUEUE_SIZE):
        self.maxsize = maxsize
        self._queues = {}
        self._workers = {}
        self._inflight = {}       # key -> items taken by the worker but not finished
        self.dropped = 0          # items dropped because a queue was full

    def _loop_time(self):
        return asyncio.get_running_loop().time()

    def _ensure_worker(self, key):
        if key in self._workers and not self._workers[key].done():
            return
        self._queues[key] = asyncio.Queue(maxsize=self.maxsize)
        self._workers[key] = asyncio.create_task(self._worker(key), name=f"route-queue:{key}")

    def pending(self, key) -> int:
        """Items waiting plus the one being processed (so a new message is
        queued behind an item that is still sleeping out a FloodWait)."""
        q = self._queues.get(key)
        return (q.qsize() if q else 0) + self._inflight.get(key, 0)

    def schedule(self, key, coro_fn, delay=0, not_before=None, tag=None) -> str:
        """Queue `coro_fn` for route `key`. `tag` is ("msg", chat_id, msg_id)
        or ("album", chat_id, [ids]) so the item can be cancelled when the
        source message is deleted before it is posted. Returns 'queued' or 'dropped'."""
        try:
            self._loop_time()
        except RuntimeError:
            return "no_loop"
        self._ensure_worker(key)
        item = (coro_fn, delay, not_before or 0, 1, tag)
        try:
            self._queues[key].put_nowait(item)
            return "queued"
        except asyncio.QueueFull:
            self.dropped += 1
            logger.warning(f"Route queue for {key} is full ({self.maxsize}); dropping a message")
            return "dropped"

    def cancel_route(self, key):
        """Discard everything still waiting for a route (pause/delete)."""
        q = self._queues.get(key)
        if q:
            dropped = 0
            while True:
                try:
                    q.get_nowait()
                    dropped += 1
                except asyncio.QueueEmpty:
                    break
            if dropped:
                logger.info(f"Cancelled {dropped} queued message(s) for route {key}")

    def cancel_messages(self, key, chat_id, message_ids) -> int:
        """Drop every queued copy of the given source messages (the source was
        deleted). An item the worker is already processing is handled by the
        engine's own deleted-source check right before sending."""
        q = self._queues.get(key)
        if not q:
            return 0
        wanted = {int(i) for i in message_ids or ()}
        chat_id = int(chat_id)
        kept, dropped = [], 0
        while True:
            try:
                item = q.get_nowait()
            except asyncio.QueueEmpty:
                break
            tag = item[4]
            ids = set()
            if tag and tag[1] == chat_id:
                ids = {tag[2]} if tag[0] == "msg" else set(tag[2] or ())
            if ids & wanted:
                dropped += 1
            else:
                kept.append(item)
        for item in kept:
            q.put_nowait(item)
        if dropped:
            logger.info(f"Cancelled {dropped} queued copy/copies of deleted source message(s) in {key}")
        return dropped

    async def shutdown(self):
        for task in self._workers.values():
            task.cancel()
        for task in self._workers.values():
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
        self._workers.clear()
        self._queues.clear()

    async def _worker(self, key):
        q = self._queues[key]
        while True:
            item = await q.get()
            if item is None:
                return
            coro_fn, delay, not_before, attempts, _tag = item
            self._inflight[key] = self._inflight.get(key, 0) + 1
            try:
                wait = max(float(delay or 0), float(not_before) - self._loop_time(), 0.0)
                if wait > 0:
                    await asyncio.sleep(wait)
                await coro_fn()
            except FloodWaitError as fw:
                if fw.seconds <= MAX_FLOOD_RETRY and attempts < MAX_ATTEMPTS:
                    logger.warning(f"FloodWait {fw.seconds}s on route {key}; re-queued "
                                   f"(attempt {attempts}/{MAX_ATTEMPTS})")
                    q.put_nowait((coro_fn, delay, self._loop_time() + fw.seconds + FLOOD_PADDING, attempts + 1, _tag))
                else:
                    logger.error(f"FloodWait {fw.seconds}s on route {key} exceeds the retry "
                                 f"limit; message dropped")
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.error(f"Queued send for route {key} failed: {e}", exc_info=True)
            finally:
                self._inflight[key] = max(0, self._inflight.get(key, 0) - 1)


# Module singleton
scheduler = DelayScheduler()
