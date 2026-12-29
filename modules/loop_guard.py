"""
modules/loop_guard.py
──────────────────────
Runtime loop prevention with message-origin tracking.

The original engine remembered every message it generated and refused to
forward ANY of them again. That stopped A → B → A loops, but it also made
chain routing (A → B → C, where B is both a target and a source) impossible.

Now every generated message carries the *chain* of chats it has already
passed through. A route may forward a generated message unless its target is
already in that chain — so chains work and cycles are cut at the first edge
that would close them. The original native-forward heuristics are kept.
"""
import asyncio
import time


LOOP_GUARD_TTL = 600         # seconds an origin record is kept
PRUNE_INTERVAL = 60          # seconds between expiry sweeps (amortised)
SEEN_TTL = 120               # duplicate-event suppression window

_entries = {}                # (chat_id, msg_id) -> {"expiry", "chain", "origin"}
_seen = {}                   # (chat_id, msg_id) -> expiry  (source events)
_last_prune = 0.0
_lock = asyncio.Lock()


def _now():
    return time.monotonic()


def _prune(now):
    global _last_prune
    if now - _last_prune < PRUNE_INTERVAL:
        return
    _last_prune = now
    for store in (_entries, _seen, _deleted):
        for k in [k for k, v in store.items() if v["expiry"] <= now]:
            store.pop(k, None)


def mark_generated(chat_id, message_id, chain, origin_chat_id=None, origin_message_id=None):
    """Remember a message the pipeline created and the chats it came through."""
    if not chat_id or not message_id:
        return
    now = _now()
    _entries[(int(chat_id), int(message_id))] = {
        "expiry": now + LOOP_GUARD_TTL,
        "chain": [int(c) for c in chain],
        "origin": (int(origin_chat_id), int(origin_message_id)) if origin_chat_id and origin_message_id else None,
    }


async def mark_generated_async(*args, **kwargs):
    async with _lock:
        mark_generated(*args, **kwargs)


def is_duplicate_event(chat_id, message_id) -> bool:
    """True if this exact source event was handled moments already."""
    now = _now()
    _prune(now)
    key = (int(chat_id), int(message_id))
    if key in _seen:
        return True
    _seen[key] = {"expiry": now + SEEN_TTL}
    return False


def was_recently_seen(chat_id, message_id) -> bool:
    """True if the forwarder handled this source message a moment ago
    (non-destructive lookup; used to decide whether a deletion is worth
    retrying a mapping lookup for)."""
    entry = _seen.get((int(chat_id), int(message_id)))
    return entry is not None and entry["expiry"] > _now()


_deleted = {}                  # (chat_id, msg_id) -> expiry


def mark_deleted(chat_id, message_ids):
    """Remember source messages that were deleted, so a copy of them that is
    still queued (delay / FloodWait) or in flight is never posted."""
    now = _now()
    for mid in message_ids or ():
        _deleted[(int(chat_id), int(mid))] = {"expiry": now + LOOP_GUARD_TTL}


def is_deleted(chat_id, message_id) -> bool:
    entry = _deleted.get((int(chat_id), int(message_id)))
    return entry is not None and entry["expiry"] > _now()


def _fwd_origin(message):
    """(chat_id, msg_id) a native forward header points at, or (None, None)."""
    fwd = getattr(message, "fwd_from", None)
    if not fwd:
        return None, None
    msg_id = getattr(fwd, "channel_post", None) or getattr(fwd, "saved_from_msg_id", None)
    peer = getattr(fwd, "from_id", None)
    chat_id = None
    if peer is not None:
        chat_id = getattr(peer, "channel_id", None)
        if chat_id is None:
            chat_id = getattr(peer, "chat_id", None)
        if chat_id is None:
            chat_id = getattr(peer, "user_id", None)
        if chat_id is not None:
            chat_id = int(chat_id)
            if chat_id > 0:            # PeerChannel → the -100… form Telethon uses
                chat_id = -1000000000000 - chat_id
    return chat_id, msg_id


def classify(chat_id, message):
    """Returns (kind, chain):
       ("fresh", [chat_id])          – an ordinary new message
       ("chain", [c1, c2, …, chat])  – produced by the pipeline, may be chained on
       ("loop",  None)               – would re-enter a chat it already left
    """
    now = _now()
    _prune(now)
    chat_id = int(chat_id)
    key = (chat_id, int(message.id))

    entry = _entries.get(key)
    if entry is not None:
        return "chain", list(entry["chain"])

    fwd_chat, fwd_msg = _fwd_origin(message)
    if fwd_chat is not None and fwd_msg is not None:
        # our own generated message, natively forwarded into this chat
        src = _entries.get((int(fwd_chat), int(fwd_msg)))
        if src is not None:
            chain = list(src["chain"])
            if chat_id not in chain:
                chain.append(chat_id)
            return "chain", chain
        # an original message of this chat forwarded back into it → duplicate
        if fwd_chat == chat_id:
            return "loop", None
    return "fresh", [chat_id]


def would_loop(chain, target_id) -> bool:
    return int(target_id) in chain


# ─── Backward-compatible helpers (original names) ─────────────────────────

async def _mark_forwarded_message(chat_id, message_id, origin_chat_id=None, origin_message_id=None,
                                  chain=None):
    async with _lock:
        mark_generated(chat_id, message_id, chain or ([origin_chat_id] if origin_chat_id else [chat_id]),
                       origin_chat_id, origin_message_id)


async def _is_loop_message(chat_id, message) -> bool:
    kind, _ = classify(chat_id, message)
    return kind == "loop"


def clear():
    _entries.clear()
    _seen.clear()
    _deleted.clear()
