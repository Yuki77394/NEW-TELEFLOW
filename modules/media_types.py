"""
modules/media_types.py
──────────────────────
Precise message-kind detection shared by the forwarder, the filters and the
dashboard. The original engine mapped every non-photo/video/audio document to
"photo" and had no notion of voice, round video, files, polls, contacts or
locations; this module gives each its own kind and media-filter column.
"""
from telethon.tl.types import (
    MessageMediaWebPage, MessageMediaPhoto, MessageMediaPoll, MessageMediaContact,
    MessageMediaGeo, MessageMediaGeoLive, MessageMediaVenue, MessageMediaDice,
    DocumentAttributeAnimated,
)

KINDS = ["text", "photo", "video", "gif", "document", "audio", "voice", "video_note",
         "sticker", "poll", "contact", "location", "other"]

KIND_LABELS = {
    "text": "📝 Text", "photo": "🖼️ Photo", "video": "🎬 Video", "gif": "🎞️ GIF",
    "document": "📄 Document", "audio": "🎵 Audio", "voice": "🎙️ Voice",
    "video_note": "⭕ Round video", "sticker": "🎭 Sticker", "poll": "📊 Poll",
    "contact": "👤 Contact", "location": "📍 Location", "other": "❔ Other",
    "inline_btn": "🔘 Inline Buttons",
}

# media_filters column for each kind (legacy 7 + X10 kinds)
FILTER_COLUMNS = ["text", "sticker", "photo", "audio", "video", "gif", "inline_btn",
                  "document", "voice", "video_note", "poll", "contact", "location"]

# Kinds that Telegram never shows a caption for
NO_CAPTION_KINDS = {"sticker", "video_note", "poll", "contact", "location", "other"}

# Kinds TeleFlow can re-send from the source media object without downloading
RESENDABLE_KINDS = {"photo", "video", "gif", "document", "audio", "voice",
                    "video_note", "sticker"}

# Kinds that can carry a replacement file
REPLACE_KINDS = ["photo", "video", "gif", "audio", "voice", "video_note", "sticker",
                 "document", "any"]


def kind_of(message) -> str:
    """Classify a Telethon Message into one of KINDS."""
    media = getattr(message, "media", None)
    if media is None or isinstance(media, MessageMediaWebPage):
        return "text"
    if isinstance(media, MessageMediaPhoto):
        return "photo"
    if isinstance(media, MessageMediaPoll):
        return "poll"
    if isinstance(media, MessageMediaContact):
        return "contact"
    if isinstance(media, (MessageMediaGeo, MessageMediaGeoLive, MessageMediaVenue)):
        return "location"
    if isinstance(media, MessageMediaDice):
        return "other"
    # MessageMediaDocument (and anything else Telethon exposes via properties)
    if getattr(message, "video_note", None):
        return "video_note"
    if getattr(message, "voice", None):
        return "voice"
    if getattr(message, "sticker", None):
        return "sticker"
    doc = getattr(message, "document", None)
    if doc is not None and any(isinstance(a, DocumentAttributeAnimated) for a in (doc.attributes or [])):
        return "gif"
    if getattr(message, "video", None):
        return "video"
    if getattr(message, "audio", None):
        return "audio"
    if doc is not None:
        return "document"
    return "other"


def is_real_media(message) -> bool:
    media = getattr(message, "media", None)
    return bool(media) and not isinstance(media, MessageMediaWebPage)


def supports_caption(kind: str) -> bool:
    return kind not in NO_CAPTION_KINDS


def kind_allowed(kind: str, filters: dict) -> bool:
    """Is this kind enabled in the route's media filters? (default: allowed)"""
    return bool(filters.get(kind, 1)) if kind in FILTER_COLUMNS else True
