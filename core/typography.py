"""
core/typography.py
───────────────────
Visual identity of the text TeleFlow itself sends: dashboard screens, menus,
wizards, command replies and notifications.

  * Bold small caps.  Telegram has no small-caps entity, so the style is
    Unicode small capitals plus a bold entity. ``MODE`` is installed as the
    default parse mode of both clients (``core/client.py``). Telethon first
    runs its own Markdown parser — every ``**bold**``, ``__italic__``,
    inline code, link and spoiler behaves exactly as before — and
    ``restyle`` then restyles the parsed result. Each Latin letter maps 1:1 to
    a BMP small capital (the same glyphs as the forwarder's "Small caps"
    style), so UTF-16 offsets never move.
  * Inline buttons are plain text in Telegram (bold is impossible there), so
    their labels only get the small caps: ``Button`` is a drop-in for
    ``telethon.Button`` that applies ``small_caps`` to every inline label.
  * ``fit`` widens the last line of a caption with invisible em spaces until
    the message is at least as wide as the widest row of buttons under it.
    ``AssistantClient`` (the Assistant Bot) applies it to every message it
    sends or edits with an inline keyboard, so no screen has to do it itself.

What is never touched
  * text inside ``code`` / ``pre`` entities;
  * URLs, ``@mentions``, bot commands (``/start``, ``.add``), e-mails, hashtags
    and cashtags written outside code — Telegram links them by their exact
    bytes;
  * anything wrapped in braces in a button label (``"⊘ {Word}"``) — used for
    user data whose exact spelling matters (keywords, rule names);
  * forwarded messages: the forwarder passes an explicit ``parse_mode`` and
    ``formatting_entities`` for every send, so the client default never
    applies to them;
  * incoming text: ``MODE.unparse`` is Telethon's own Markdown unparser, so
    ``message.text`` of received messages is unchanged (the forwarder and the
    wizards read it).
"""
import math
import re

from telethon import Button as _TelegramButton, TelegramClient
from telethon.extensions import markdown
from telethon.tl import types as T

# ─── small caps ─────────────────────────────────────────────────────────────

# Same glyphs as modules.textproc.SMALLCAPS so bot text and forwarded text
# share one look. "s" and "x" have no dedicated small capital that is safe to
# render everywhere, so the lowercase letter is used.
SMALLCAPS = {
    "a": "ᴀ", "b": "ʙ", "c": "ᴄ", "d": "ᴅ", "e": "ᴇ", "f": "ꜰ", "g": "ɢ", "h": "ʜ",
    "i": "ɪ", "j": "ᴊ", "k": "ᴋ", "l": "ʟ", "m": "ᴍ", "n": "ɴ", "o": "ᴏ", "p": "ᴘ",
    "q": "ǫ", "r": "ʀ", "s": "s", "t": "ᴛ", "u": "ᴜ", "v": "ᴠ", "w": "ᴡ", "x": "x",
    "y": "ʏ", "z": "ᴢ",
}
_TRANSLATE = str.maketrans({**SMALLCAPS, **{k.upper(): v for k, v in SMALLCAPS.items()}})

# Tokens Telegram turns into clickable entities by their exact bytes.
_KEEP = re.compile(
    r"(?:https?://\S+|tg://\S+|(?:www\.|telegram\.(?:me|dog)/)\S+|t\.me/\S+"   # links
    r"|[\w.+-]+@[\w-]+(?:\.[\w-]+)+)"                                        # e-mail
    r"|(?<![\w@.])@[A-Za-z0-9_]+"                                            # @mention
    r"|(?<![\w./])[./][A-Za-z_][A-Za-z0-9_]*"                                # /command .command
    r"|(?<![\w#&])#[A-Za-z]\w*"                                              # #hashtag
    r"|(?<![\w$])\$[A-Za-z]\w*"                                              # $cashtag
    r"|(?<![\w@./])[A-Za-z][A-Za-z0-9]*(?:_[A-Za-z0-9]+)+"                     # technical_value_names
    r"|\(\w+\)\.\w+"                                                       # (text).fontname syntax
)

# {literal} in a button label: shown without the braces, never converted.
_LITERAL = re.compile(r"\{([^{}\n]{1,200})\}")

# Entity types whose text must stay byte-exact, besides code/pre.
_LITERAL_TYPES = (
    T.MessageEntityUrl, T.MessageEntityMention, T.MessageEntityBotCommand,
    T.MessageEntityEmail, T.MessageEntityHashtag, T.MessageEntityCashtag,
    T.MessageEntityCustomEmoji,
)
_NO_BOLD_TYPES = (T.MessageEntityCode, T.MessageEntityPre)

# Telegram stores 100 entities per message at most; stay well clear of it.
_MAX_ENTITIES = 80


def _convert(text):
    """Small caps for one run of text, leaving clickable tokens alone."""
    out, last = [], 0
    for m in _KEEP.finditer(text):
        out.append(text[last:m.start()].translate(_TRANSLATE))
        out.append(m.group(0))
        last = m.end()
    out.append(text[last:].translate(_TRANSLATE))
    return "".join(out)


def small_caps(text):
    """Button-label form: Latin letters → small capitals; links, @mentions
    and commands stay as typed, and ``{literal}`` spans are shown without
    their braces, exactly as typed."""
    if not text or not isinstance(text, str):
        return text
    out, last = [], 0
    for m in _LITERAL.finditer(text):
        out.append(_convert(text[last:m.start()]))
        out.append(m.group(1))
        last = m.end()
    out.append(_convert(text[last:]))
    return "".join(out)


# ─── message restyling (parse mode) ─────────────────────────────────────────

def _unit_map(text):
    """UTF-16 unit index → Python index (entities use UTF-16 offsets). A
    character outside the BMP occupies two units; both map to its index."""
    pos = []
    for i, ch in enumerate(text):
        pos.extend([i] * (2 if ord(ch) > 0xFFFF else 1))
    return pos + [len(text)]


def _marked(text, entities):
    """Boolean list: True where a character must stay exactly as it is."""
    keep = [False] * len(text)
    if entities:
        pos = _unit_map(text)
        for e in entities:
            if isinstance(e, _NO_BOLD_TYPES + _LITERAL_TYPES) and e.length:
                for i in range(pos[e.offset], pos[min(e.offset + e.length, len(pos) - 1)]):
                    keep[i] = True
    for m in _KEEP.finditer(text):
        for i in range(m.start(), m.end()):
            keep[i] = True
    return keep


def restyle(text, entities=None):
    """(text, entities) in TeleFlow typography: small caps everywhere except
    literal text, plus bold over the message. Code spans stay unbolded by
    giving each run between them its own bold entity — but Telegram keeps
    only 100 entities per message and silently drops the rest, so a message
    with many code spans (the /help reference) gets one bold entity over the
    whole text instead, which never costs more than a single entity."""
    if not text:
        return text, list(entities or [])
    entities = [e for e in (entities or []) if e.length]
    keep = _marked(text, entities)
    text = "".join(ch if keep[i] else ch.translate(_TRANSLATE) for i, ch in enumerate(text))

    pos = _unit_map(text)
    total = pos[-1]
    taken = [False] * total
    for e in entities:
        if isinstance(e, _NO_BOLD_TYPES + (T.MessageEntityBold,)):
            for u in range(e.offset, min(e.offset + e.length, total)):
                taken[u] = True
    gaps, u = [], 0
    while u < total:
        if taken[u]:
            u += 1
            continue
        start = u
        while u < total and not taken[u]:
            u += 1
        gaps.append((start, u))
    if len(entities) + len(gaps) <= _MAX_ENTITIES:
        entities.extend(T.MessageEntityBold(offset=s, length=e - s) for s, e in gaps)
    elif total:
        entities.append(T.MessageEntityBold(offset=0, length=total))
    return text, entities


class _Mode:
    """Telethon parse mode: Markdown in, TeleFlow typography out."""

    @staticmethod
    def parse(text):
        if not text:
            return markdown.parse(text)
        return restyle(*markdown.parse(text))

    @staticmethod
    def unparse(text, entities):
        # Message.text of *incoming* messages goes through this: keep it the
        # Markdown it has always been.
        return markdown.unparse(text, entities)


MODE = _Mode()


class _Buttons:
    """Drop-in for ``telethon.Button``; ``inline`` labels get the small caps."""

    @staticmethod
    def inline(text, *args, **kwargs):
        return _TelegramButton.inline(small_caps(text), *args, **kwargs)

    def __getattr__(self, name):
        return getattr(_TelegramButton, name)


Button = _Buttons()


# ─── caption / button width ─────────────────────────────────────────────────

_EM_SPACE = "\u2003"        # wide, breakable space: a long padding simply wraps
_ZERO_WIDTH = "\u200B"      # stops clients from discarding the padding as trailing whitespace
_PADDED_END = re.compile("(?:\u2003)+\u200B$")
_NARROW = set(" .,;:'\"|!ijltf()[]·•")
_WIDE = set("@%mwMW+=~")
_SMALL_CAPS = set(SMALLCAPS.values())


def _em(text):
    """Rough advance width of a string in em units."""
    w = 0.0
    for ch in text:
        if ch in _NARROW:
            w += 0.3
        elif ch == _EM_SPACE:
            w += 1.0
        elif ch == _ZERO_WIDTH:
            continue
        elif ch in _SMALL_CAPS:
            w += 0.58                                   # x-height glyphs
        elif ch in _WIDE or ord(ch) > 0x2000:
            w += 0.85
        elif ch.isdigit():
            w += 0.56
        else:
            w += 0.55
    return w


def _button_rows_width(rows):
    """Widest button row in em: label widths + each button's horizontal
    padding (~2 em on every official client) + the gaps between buttons."""
    widest = 0.0
    for row in rows or []:
        labels = [getattr(b, "text", "") or "" for b in row]
        if not labels:
            continue
        widest = max(widest, sum(_em(x) for x in labels) + 2.0 * len(labels) + 0.4 * (len(labels) - 1))
    return widest


def fit(text, rows):
    """Append invisible padding to the last line of ``text`` until it is at
    least as wide as the widest button row, so the caption spans the same
    width as the keyboard under it instead of floating narrower above it.
    Nothing visible is added; ``text`` is returned unchanged when no row is
    wider than the caption already is."""
    if not text or not isinstance(text, str) or not rows:
        return text
    text = _PADDED_END.sub("", text)          # already fitted → compute again from scratch
    needed = _button_rows_width(rows) + 0.5
    last = re.sub(r"[*_`~\[\]]", "", text.rsplit("\n", 1)[-1])
    count = math.ceil(needed - _em(last))
    if count <= 0:
        return text
    return text + _EM_SPACE * min(count, 48) + _ZERO_WIDTH


class AssistantClient(TelegramClient):
    """TelegramClient for the Assistant Bot: captions of messages that carry
    inline buttons are widened to the keyboard (``fit``). Everything else —
    including the UserBot, whose forwarded messages keep their own buttons and
    exact text — behaves like a plain TelegramClient."""

    async def send_message(self, entity, message="", *, buttons=None, **kwargs):
        if buttons is not None and message and not kwargs.get("formatting_entities"):
            message = fit(message, buttons)
        return await super().send_message(entity, message, buttons=buttons, **kwargs)

    async def edit_message(self, entity, message=None, text=None, *, buttons=None, **kwargs):
        if buttons is not None and text and not kwargs.get("formatting_entities"):
            text = fit(text, buttons)
        return await super().edit_message(entity, message, text, buttons=buttons, **kwargs)
