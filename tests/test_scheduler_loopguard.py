"""tests/test_scheduler_loopguard.py — delayed queues, backpressure, origin-chain loop guard."""
import asyncio

import pytest
from telethon.errors import FloodWaitError
from telethon.tl import types as T

from modules import scheduler as sched_mod
from modules.scheduler import DelayScheduler
from modules import loop_guard
from tests.fakes import FakeMessage

A, B, C = -1001, -1002, -1003


@pytest.mark.asyncio
async def test_scheduler_fifo_delay_and_isolation():
    s = DelayScheduler(maxsize=10)
    done = []

    async def job(n):
        done.append(n)

    s.schedule((A, B), lambda: job(1), delay=0.05)
    s.schedule((A, B), lambda: job(2), delay=0.05)
    s.schedule((A, C), lambda: job("c"), delay=0)
    assert s.pending((A, B)) == 2
    await asyncio.sleep(0.12)
    assert done == ["c", 1, 2]                     # other route not blocked; FIFO within a route
    await s.shutdown()


@pytest.mark.asyncio
async def test_scheduler_full_queue_drops_new_item():
    s = DelayScheduler(maxsize=1)
    s.schedule((A, B), lambda: asyncio.sleep(0.2), delay=0.2)
    await asyncio.sleep(0.02)                                       # worker takes it (in flight)
    assert s.pending((A, B)) == 1
    assert s.schedule((A, B), lambda: asyncio.sleep(0), delay=0) == "queued"
    assert s.schedule((A, B), lambda: asyncio.sleep(0), delay=0) == "dropped" and s.dropped == 1
    await s.shutdown()


@pytest.mark.asyncio
async def test_scheduler_cancel_route_and_not_before():
    s = DelayScheduler(maxsize=10)
    calls = []
    s.schedule((A, B), lambda: calls.append(1), delay=5)
    s.cancel_route((A, B))
    await asyncio.sleep(0.05)
    assert calls == [] and s.pending((A, B)) == 0
    loop = asyncio.get_running_loop()
    s.schedule((A, B), lambda: calls.append(2), delay=0, not_before=loop.time() + 0.1)
    await asyncio.sleep(0.03)
    assert calls == []
    await asyncio.sleep(0.15)
    assert calls == [2]
    await s.shutdown()


@pytest.mark.asyncio
async def test_scheduler_retries_floodwait_with_cap(monkeypatch):
    monkeypatch.setattr(sched_mod, "FLOOD_PADDING", 0.0)
    s = DelayScheduler(maxsize=10)
    tries = []

    async def flaky():
        tries.append(1)
        if len(tries) < 3:
            raise FloodWaitError(None, 0)

    s.schedule((A, B), flaky)
    await asyncio.sleep(0.3)
    assert len(tries) == 3                                  # 2 retries then success
    tries.clear()

    async def forever():
        tries.append(1)
        raise FloodWaitError(None, 0)

    s.schedule((A, B), forever)
    await asyncio.sleep(0.8)
    assert len(tries) == 3                                  # bounded by MAX_ATTEMPTS
    await s.shutdown()


@pytest.mark.asyncio
async def test_scheduler_without_running_loop_is_noop():
    s = DelayScheduler()
    # schedule() outside a loop returns no_loop instead of raising
    loop = asyncio.get_running_loop()
    res = await asyncio.to_thread(s.schedule, (A, B), lambda: None)
    assert res == "no_loop"


def test_loop_guard_fresh_chain_loop():
    loop_guard.clear()
    A, B, C = -1000000000001, -1000000000002, -1000000000003      # Telethon channel id form
    m = FakeMessage(A, "x")
    assert loop_guard.classify(A, m) == ("fresh", [A])

    loop_guard.mark_generated(B, 500, [A, B], A, m.id)
    kind, chain = loop_guard.classify(B, FakeMessage(B, "x", msg_id=500))
    assert (kind, chain) == ("chain", [A, B])
    assert loop_guard.would_loop(chain, A) and not loop_guard.would_loop(chain, C)

    # a native forward of our generated message carries the chain on
    fwd = FakeMessage(C, "x", fwd_from=T.MessageFwdHeader(date=None, from_id=T.PeerChannel(2), channel_post=500))
    assert loop_guard.classify(C, fwd) == ("chain", [A, B, C])

    # an original message of a chat forwarded back into the same chat → loop
    same = FakeMessage(A, "z", fwd_from=T.MessageFwdHeader(date=None, from_id=T.PeerChannel(1), channel_post=9))
    assert loop_guard.classify(A, same) == ("loop", None)

    # an ordinary forward from an unrelated chat is a fresh message
    other = FakeMessage(A, "q", fwd_from=T.MessageFwdHeader(date=None, from_id=T.PeerChannel(77), channel_post=1))
    assert loop_guard.classify(A, other) == ("fresh", [A])
    loop_guard.clear()


def test_loop_guard_ttl_prune():
    loop_guard.clear()
    loop_guard.mark_generated(B, 1, [A, B])
    assert loop_guard.classify(B, FakeMessage(B, msg_id=1))[0] == "chain"
    # force expiry
    loop_guard._entries[(B, 1)]["expiry"] = 0
    loop_guard._last_prune = 0
    assert loop_guard.classify(B, FakeMessage(B, msg_id=1)) == ("fresh", [B])


@pytest.mark.asyncio
async def test_scheduler_cancel_messages_keeps_other_items_in_order():
    s = DelayScheduler(maxsize=10)
    done = []
    s.schedule((A, B), lambda: done.append("keep1"), delay=5, tag=("msg", A, 1))
    s.schedule((A, B), lambda: done.append("drop"), delay=5, tag=("msg", A, 2))
    s.schedule((A, B), lambda: done.append("album"), delay=5, tag=("album", A, [3, 4]))
    s.schedule((A, B), lambda: done.append("keep2"), delay=5, tag=("msg", A, 5))
    assert s.cancel_messages((A, B), A, [2, 4]) == 2                  # single + album member
    assert s.pending((A, B)) == 2
    q = s._queues[(A, B)]
    order = [q.get_nowait()[4][2] for _ in range(2)]
    assert order == [1, 5]                                             # order preserved
    await s.shutdown()


def test_loop_guard_deleted_and_recently_seen():
    loop_guard.clear()
    assert not loop_guard.was_recently_seen(A, 7) and not loop_guard.is_deleted(A, 7)
    loop_guard.is_duplicate_event(A, 7)
    assert loop_guard.was_recently_seen(A, 7)
    loop_guard.mark_deleted(A, [7, 8])
    assert loop_guard.is_deleted(A, 7) and loop_guard.is_deleted(A, 8) and not loop_guard.is_deleted(A, 9)
    loop_guard.clear()
    assert not loop_guard.is_deleted(A, 7)
