"""
modules/media_replace.py
────────────────────────
Replace an incoming photo / video / file / audio / sticker… with a file the
owner chose, per route (ported from BASE's Saved-Messages technique).

The replacement file is stored ONCE in the UserBot's Saved Messages. At
forward time the media object is fetched from there (fresh Telegram file
reference), cached for ~45 minutes and reused, so forwarding performs no
download or upload. If the reference has expired the message is re-fetched
and the send retried once; if that fails too the ORIGINAL media is sent, so
a replacement can never break ordinary forwarding.
"""
import time

from telethon.errors import FileReferenceExpiredError, FileReferenceInvalidError
from core.logger import logger

MEDIA_TTL = 45 * 60          # seconds a resolved media object is reused
_cache = {}                  # saved_msg_id -> (media, fetched_at)
MAX_REPLACE_FILE = 20 * 1024 * 1024   # bot download limit


def pick_replacement(route, incoming_kind: str):
    """The enabled replacement dict for this kind (or the 'any' one), or None."""
    for rep in route.media_replacements or []:
        if rep.get("media_kind") == incoming_kind:
            return rep
    for rep in route.media_replacements or []:
        if rep.get("media_kind") == "any":
            return rep
    return None


async def resolve_media(client, saved_msg_id: int):
    """Fresh-enough MessageMedia for a Saved-Messages entry, or None."""
    now = time.monotonic()
    hit = _cache.get(saved_msg_id)
    if hit and now - hit[1] < MEDIA_TTL and hit[0] is not None:
        return hit[0]
    try:
        msgs = await client.get_messages("me", ids=int(saved_msg_id))
        msg = msgs[0] if isinstance(msgs, list) else msgs
        media = getattr(msg, "media", None) if msg else None
    except Exception as e:
        logger.warning(f"Could not fetch replacement media (saved msg {saved_msg_id}): {e}")
        return None
    if media is None:
        logger.warning(f"Replacement media (saved msg {saved_msg_id}) has no media; ignoring")
        return None
    _cache[saved_msg_id] = (media, now)
    return media


def invalidate(saved_msg_id=None):
    if saved_msg_id is None:
        _cache.clear()
    else:
        _cache.pop(saved_msg_id, None)


def outgoing_kind(rep: dict) -> str:
    """Telegram kind of the replacement file (from the stored ftype)."""
    return (rep or {}).get("ftype") or "document"


REF_ERRORS = (FileReferenceExpiredError, FileReferenceInvalidError)


async def save_replacement_file(userbot_client, file_bytes: bytes, file_name: str, ftype: str) -> int:
    """Store a replacement file in the UserBot's Saved Messages once.
    Returns the saved message id (used later to obtain fresh file references)."""
    kwargs = {}
    name = file_name or f"replacement.{ftype}"
    if ftype == "voice":
        kwargs["voice_note"] = True
    elif ftype == "video_note":
        kwargs["video_note"] = True
    elif ftype == "document":
        kwargs["force_document"] = True
    elif ftype == "video":
        kwargs["supports_streaming"] = True
    sent = await userbot_client.send_file("me", file_bytes, file=name, **kwargs)
    return sent.id if not isinstance(sent, list) else sent[0].id


def describe_file(message):
    """(ftype, file_name, size) for a media message the owner sent, or None."""
    media = getattr(message, "media", None)
    if media is None:
        return None
    if getattr(message, "photo", None):
        return "photo", "photo.jpg", (message.photo.size if hasattr(message.photo, "size") else 0)
    doc = getattr(message, "document", None)
    if doc is None:
        return None
    size = getattr(doc, "size", 0) or 0
    name = None
    for attr in getattr(doc, "attributes", []) or []:
        if getattr(attr, "file_name", None):
            name = attr.file_name
            break
    if getattr(message, "video_note", None):
        return "video_note", name or "round.mp4", size
    if getattr(message, "voice", None):
        return "voice", name or "voice.ogg", size
    if getattr(message, "sticker", None):
        return "sticker", name or "sticker.webp", size
    if getattr(message, "video", None):
        return "video", name or "video.mp4", size
    if getattr(message, "audio", None):
        return "audio", name or "audio.mp3", size
    from modules.media_types import kind_of
    kind = kind_of(message)
    if kind == "gif":
        return "gif", name or "animation.mp4", size
    return "document", name or "file", size
