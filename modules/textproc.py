"""
modules/textproc.py
───────────────────
Pure text work for the forwarding engine. Nothing here touches the network
or the database, which keeps it easy to unit-test.

TeleFlow keeps Telegram's original formatting *entities* (bold, links,
premium emoji, spoilers…) and shifts their UTF-16 offsets while editing, so
every operation in this module is entity-aware. From BASE we port the ideas
of link operations (keep/remove/replace per link class), small caps with
{literal} protection, inline ``(text).fontname`` fonts and URL validation —
re-implemented on entities instead of HTML.
"""
import re
import html as _html
from copy import deepcopy

from telethon.extensions import markdown
from telethon.tl import types as tl_types


# ─── UTF-16 helpers (Telegram counts offsets in UTF-16 code units) ─────────

def utf16_len(s):
    if not s:
        return 0
    return len(s.encode("utf-16-le")) // 2


def utf16_offset(s, char_offset):
    """Python character index → UTF-16 code-unit offset."""
    return utf16_len(s[:char_offset])


def utf16_to_char(s, u16_index):
    """UTF-16 code-unit offset → Python character index (clamped)."""
    if u16_index <= 0:
        return 0
    count = 0
    for i, ch in enumerate(s):
        if count >= u16_index:
            return i
        count += 2 if ord(ch) > 0xFFFF else 1
    return len(s)


def shift_entities(entities, shift):
    if not entities:
        return None
    out = []
    for e in entities:
        c = deepcopy(e)
        c.offset += shift
        out.append(c)
    return out


# ─── Entity (de)serialization ──────────────────────────────────────────────

_TYPE_MAP = {
    "MessageEntityBold": tl_types.MessageEntityBold,
    "MessageEntityItalic": tl_types.MessageEntityItalic,
    "MessageEntityCode": tl_types.MessageEntityCode,
    "MessageEntityPre": tl_types.MessageEntityPre,
    "MessageEntityUnderline": tl_types.MessageEntityUnderline,
    "MessageEntityStrike": tl_types.MessageEntityStrike,
    "MessageEntitySpoiler": tl_types.MessageEntitySpoiler,
    "MessageEntityTextUrl": tl_types.MessageEntityTextUrl,
    "MessageEntityMentionName": tl_types.MessageEntityMentionName,
    "MessageEntityCustomEmoji": tl_types.MessageEntityCustomEmoji,
    "MessageEntityHashtag": tl_types.MessageEntityHashtag,
    "MessageEntityCashtag": tl_types.MessageEntityCashtag,
    "MessageEntityPhone": tl_types.MessageEntityPhone,
    "MessageEntityMention": tl_types.MessageEntityMention,
    "MessageEntityEmail": tl_types.MessageEntityEmail,
    "MessageEntityUrl": tl_types.MessageEntityUrl,
    "MessageEntityBotCommand": tl_types.MessageEntityBotCommand,
    "MessageEntityBlockquote": tl_types.MessageEntityBlockquote,
}

_ENTITY_ATTRS = ("document_id", "url", "user_id", "language", "collapsed")


def serialize_entities(entities):
    if not entities:
        return None
    result = []
    for e in entities:
        d = {"_type": type(e).__name__, "offset": e.offset, "length": e.length}
        for attr in _ENTITY_ATTRS:
            val = getattr(e, attr, None)
            if val is not None:
                d[attr] = val
        result.append(d)
    try:
        import json
        return json.dumps(result)
    except Exception:
        return None


def deserialize_entities(entities_json):
    if not entities_json:
        return []
    try:
        import json
        data = json.loads(entities_json)
    except Exception:
        return []
    entities = []
    if not isinstance(data, list):
        return entities
    for d in data:
        if not isinstance(d, dict):
            continue
        cls = _TYPE_MAP.get(d.get("_type"))
        if cls is None:
            continue
        try:
            kwargs = {"offset": int(d["offset"]), "length": int(d["length"])}
            if "document_id" in d:
                kwargs["document_id"] = d["document_id"]
            if "url" in d:
                kwargs["url"] = d["url"]
            if "user_id" in d:
                kwargs["user_id"] = d["user_id"]
            if "language" in d:
                kwargs["language"] = d["language"]
            if "collapsed" in d:
                kwargs["collapsed"] = d["collapsed"]
            entities.append(cls(**kwargs))
        except Exception:
            continue
    return entities


# ─── Core primitives: edit text while keeping entities aligned ─────────────

def apply_replace_with_entities(text, entities, find, replace, replace_entities=None):
    """Plain find → replace on `text`, adjusting entity offsets with UTF-16
    arithmetic (ported from the original forwarder, unchanged behaviour)."""
    if not find or find not in text:
        return text, list(entities) if entities else []
    if entities is None:
        entities = []

    new_entities = [deepcopy(e) for e in entities]
    curr_char = 0
    while True:
        pos_char = text.find(find, curr_char)
        if pos_char == -1:
            break
        pos_utf16 = utf16_offset(text, pos_char)
        find_utf16_len = utf16_len(find)
        replace_utf16_len = utf16_len(replace)
        diff = replace_utf16_len - find_utf16_len

        for e in new_entities:
            entity_end = e.offset + e.length
            if e.offset >= pos_utf16 + find_utf16_len:
                e.offset += diff
            elif e.offset <= pos_utf16 and entity_end >= pos_utf16 + find_utf16_len:
                e.length += diff
            elif e.offset > pos_utf16 and entity_end < pos_utf16 + find_utf16_len:
                e.offset = pos_utf16
                e.length = min(e.length, replace_utf16_len)

        if replace_entities:
            for re_ent in replace_entities:
                cloned = deepcopy(re_ent)
                cloned.offset += pos_utf16
                new_entities.append(cloned)

        text = text[:pos_char] + replace + text[pos_char + len(find):]
        curr_char = pos_char + len(replace)

    return text, new_entities


def apply_regex_with_entities(text, entities, pattern, replacement):
    """Regex substitution with entity re-alignment (original implementation,
    right-to-left so earlier positions stay valid)."""
    if not entities:
        try:
            return re.sub(pattern, replacement, text), []
        except Exception:
            return text, []

    try:
        compiled = re.compile(pattern)
    except Exception:
        return text, list(entities)

    new_entities = [deepcopy(e) for e in entities]
    matches = list(compiled.finditer(text))
    if not matches:
        return text, list(entities)

    right_boundary_utf16 = None

    for match in reversed(matches):
        pos_chars = match.start()
        end_chars = match.end()
        pos_utf16 = utf16_offset(text, pos_chars)
        find_utf16_len = utf16_offset(text, end_chars) - pos_utf16
        try:
            replaced_str = match.expand(replacement)
        except Exception:
            replaced_str = replacement
        replace_utf16_len = utf16_len(replaced_str)
        diff = replace_utf16_len - find_utf16_len

        if diff != 0:
            for e in new_entities:
                entity_end = e.offset + e.length
                if right_boundary_utf16 is not None and e.offset >= right_boundary_utf16:
                    continue
                if e.offset >= pos_utf16 + find_utf16_len:
                    e.offset += diff
                elif e.offset <= pos_utf16 and entity_end >= pos_utf16 + find_utf16_len:
                    e.length += diff
                elif e.offset > pos_utf16 and entity_end < pos_utf16 + find_utf16_len:
                    e.offset = min(e.offset, pos_utf16 + replace_utf16_len)

        text = text[:pos_chars] + replaced_str + text[end_chars:]
        right_boundary_utf16 = pos_utf16 + replace_utf16_len

    return text, new_entities


def replace_range_with_entities(text, entities, start_u16, end_u16, replacement):
    """Replace the UTF-16 range [start_u16, end_u16) with `replacement`.

    Entities fully inside the range are dropped (their text is gone), an
    entity spanning the range grows/shrinks with it, entities after it shift.
    Used for link removal/replacement and literal-brace stripping."""
    if end_u16 <= start_u16:
        return text, list(entities or [])
    entities = list(entities or [])
    s_char = utf16_to_char(text, start_u16)
    e_char = utf16_to_char(text, end_u16)
    new_len = utf16_len(replacement)
    diff = new_len - (end_u16 - start_u16)
    kept = []
    for e in entities:
        c = deepcopy(e)
        s, t = c.offset, c.offset + c.length
        if s >= start_u16 and t <= end_u16:
            continue                          # inside the replaced range: dropped
        if s >= end_u16:
            c.offset = s + diff               # after the range: shifted
        elif s < start_u16 and t > end_u16:
            c.length += diff                  # spans the whole range: resized
        elif s < start_u16 <= t <= end_u16:
            c.length = (start_u16 - s) + new_len   # starts before, ends inside: covers replacement
        elif start_u16 <= s < end_u16 < t:
            c.offset = start_u16 + new_len          # starts inside, ends after
            c.length = t - end_u16
        if c.length < 0:
            c.length = 0
        kept.append(c)
    text = text[:s_char] + replacement + text[e_char:]
    return text, kept


# ─── URL validation (ported from BASE) ─────────────────────────────────────

def fix_url(u):
    """Normalise @username / t.me / bare username / https?:// into a URL, or None."""
    u = (u or "").strip()
    found = re.search(r"href=[\"']([^\"']+)", u)
    if found:
        u = found.group(1).strip()
    if u.startswith("@"):
        u = "https://t.me/" + u[1:]
    elif u.startswith("t.me/") or u.startswith("telegram.me/"):
        u = "https://" + u
    elif re.fullmatch(r"[A-Za-z]\w{3,31}", u):
        u = "https://t.me/" + u
    return u if re.fullmatch(r"(https?|tg)://\S+", u) else None


def button_url(u):
    """A URL Telegram accepts on an inline button (https://, t.me, tg://), or None."""
    return fix_url(u)


def link_href(u):
    """Like button_url but also accepts a bare tg://user?id=… mention link."""
    u = (u or "").strip()
    if u.startswith("@"):
        return "https://t.me/" + u[1:]
    if u.startswith("t.me/") or u.startswith("telegram.me/"):
        return "https://" + u
    if re.fullmatch(r"[A-Za-z]\w{3,31}", u):
        return "https://t.me/" + u
    return u if re.fullmatch(r"(https?|tg)://\S+", u) else None


_MD_LINK = re.compile(r"\[([^\]\n]{1,100})\]\(([^)\s]{1,400})\)")


def md_links_to_entities(text, entities=None):
    """Turn ``[label](url)`` into a MessageEntityTextUrl, adjusting any
    existing entities (used when a header/footer carries stored entities,
    where Telethon's markdown parser is deliberately not used)."""
    ents = list(entities or [])
    for m in reversed(list(_MD_LINK.finditer(text))):
        href = link_href(m.group(2))
        if not href:
            continue
        label = m.group(1)
        s = utf16_offset(text, m.start())
        e = utf16_offset(text, m.end())
        text, ents = replace_range_with_entities(text, ents, s, e, label)
        ents.append(tl_types.MessageEntityTextUrl(offset=s, length=utf16_len(label), url=href))
    ents.sort(key=lambda x: (x.offset, x.length))
    return text, ents


# ─── Link operations (entity-aware port of BASE apply_linkops) ─────────────

LINK_CLASSES = ("at", "web", "tg")
_BARE_LINK = re.compile(
    r"(https?://\S+|www\.[^\s<]+|tg://\S+|t\.me/\S+|telegram\.me/\S+|telegram\.dog/\S+|"
    r"@[A-Za-z][A-Za-z0-9_]{3,31})",
    re.IGNORECASE)
# Telegram-link hosts (t.me, telegram.me, telegram.dog, tg://). telegra.me / telesco.pe are
# Telegraph pages and deliberately NOT Telegram links.
_TG_HOST = re.compile(r"^(?:https?://(?:www\.)?)?(?:t\.me|telegram\.me|telegram\.dog)(?:/|$)|^tg://", re.IGNORECASE)


def link_class(s):
    """'at' for @usernames, 'tg' for Telegram links in any supported form, else 'web'.

    Telegram itself tags ``https://t.me/xyz`` as a plain URL entity, so the text
    (or the target URL of a text link) — never the entity type — decides."""
    s = (s or "").strip()
    if s.startswith("@"):
        return "at"
    if _TG_HOST.search(s):
        return "tg"
    return "web"


def iter_link_spans(text, entities):
    """Yield (start_u16, end_u16, class) for every link in the message:
    first the ones Telegram already tagged (URL / text-url / mention
    entities), then bare links in the remaining plain text."""
    spans, covered = [], []
    for e in entities or []:
        cls = None
        if isinstance(e, tl_types.MessageEntityTextUrl):
            cls = link_class(getattr(e, "url", ""))          # where the text link points
        elif isinstance(e, tl_types.MessageEntityUrl):
            # the entity type says "url" — the covered text says whether it is a Telegram link
            label = text[utf16_to_char(text, e.offset):utf16_to_char(text, e.offset + e.length)]
            cls = link_class(label)
        elif isinstance(e, tl_types.MessageEntityMention):
            cls = "at"
        if cls:
            spans.append((e.offset, e.offset + e.length, cls))
            covered.append((e.offset, e.offset + e.length))

    def covered_by(start, end):
        return any(s <= start and end <= e for s, e in covered)

    for m in _BARE_LINK.finditer(text):
        s = utf16_offset(text, m.start())
        en = s + utf16_len(m.group(0))
        if not covered_by(s, en):
            spans.append((s, en, link_class(m.group(0))))
    spans.sort()
    return spans


def _cleanup_ws(text):
    text = re.sub(r"[ \t]{2,}", " ", text)
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def apply_link_ops(text, entities, links_cfg):
    """Keep / remove / replace @mentions, web links and Telegram links
    independently. ``links_cfg`` holds per class <t> in {at, web, tg}:
    <t> = off|remove|replace and <t>_to = replacement text."""
    if not text:
        return text, list(entities or [])
    modes = {k: (links_cfg.get(k, "off"), links_cfg.get(k + "_to", "") or "")
             for k in LINK_CLASSES}
    if all(mode == "off" for mode, _ in modes.values()):
        return text, list(entities or [])
    spans = list(iter_link_spans(text, entities))
    if not spans:
        return text, list(entities or [])
    # tg links are classified before web so t.me is treated as a Telegram link
    ents = list(entities or [])
    for start, end, cls in reversed(spans):
        mode, to = modes[cls]
        if mode == "off":
            continue
        replacement = to if mode == "replace" else ""
        ents = [e for e in ents if not (e.offset >= start and e.offset + e.length <= end)]
        text, ents = replace_range_with_entities(text, ents, start, end, replacement)
    return _cleanup_ws(text), ents


def remove_links(text, entities):
    """Strip every link (mentions, web and Telegram links)."""
    return apply_link_ops(text, entities, {"at": "remove", "web": "remove", "tg": "remove"})


# ─── Whole-message style: bold wrapper ─────────────────────────────────────

def apply_bold(text, entities):
    if not text:
        return text, list(entities or [])
    ents = list(entities or [])
    ents.append(tl_types.MessageEntityBold(offset=0, length=utf16_len(text)))
    return text, ents


# ─── Small caps with {literal} protection (ported from BASE) ───────────────

SMALLCAPS = {
    "a": "ᴀ", "b": "ʙ", "c": "ᴄ", "d": "ᴅ", "e": "ᴇ", "f": "ꜰ", "g": "ɢ", "h": "ʜ",
    "i": "ɪ", "j": "ᴊ", "k": "ᴋ", "l": "ʟ", "m": "ᴍ", "n": "ɴ", "o": "ᴏ", "p": "ᴘ",
    "q": "ǫ", "r": "ʀ", "s": "s", "t": "ᴛ", "u": "ᴜ", "v": "ᴠ", "w": "ᴡ", "x": "x",
    "y": "ʏ", "z": "ᴢ",
}
_CAPS_PROTECT = re.compile(
    r"(:[A-Za-z][A-Za-z0-9_]*:|\{[^{}\n]{1,200}\}|https?://\S+|tg://\S+|t\.me/\S+|@\w{4,})")
_LITERAL = re.compile(r"\{([^{}\n]{1,200})\}")


def caps(s):
    out = []
    for ch in s:
        if ch.isalpha():
            lo = ch.lower()
            out.append(SMALLCAPS.get(lo) or (lo if lo.isascii() else ch))
        else:
            out.append(ch)
    return "".join(out)


def _caps_raw(s):
    return "".join(p if _CAPS_PROTECT.fullmatch(p) else caps(p) for p in _CAPS_PROTECT.split(s))


def apply_caps(text, entities):
    """Small caps over the whole text. Every glyph maps 1:1 to a BMP character,
    so UTF-16 offsets are unchanged and entities stay aligned. Links,
    @handles and ``{literal}`` spans are left as typed; the braces around a
    literal are removed (with entity adjustment)."""
    if not text:
        return text, list(entities or [])
    ents = list(entities or [])
    # strip {literal} braces right-to-left so offsets stay valid
    for m in reversed(list(_LITERAL.finditer(text))):
        inner = m.group(1)
        if inner == "id" or re.fullmatch(r"\d{5,}", inner):
            continue
        s = utf16_offset(text, m.start())
        e = utf16_offset(text, m.end())
        text, ents = replace_range_with_entities(text, ents, s, e, inner)
    return _caps_raw(text), ents


# ─── Inline fonts: (text).fontname (ported from BASE) ──────────────────────

def _band(up=None, lo=None, dg=None, overrides=None):
    m = {}
    if up is not None:
        for i in range(26):
            m[chr(65 + i)] = chr(up + i)
    if lo is not None:
        for i in range(26):
            m[chr(97 + i)] = chr(lo + i)
    if dg is not None:
        for i in range(10):
            m[chr(48 + i)] = chr(dg + i)
    if overrides:
        m.update(overrides)
    return m


MAPS = {
    "bold": _band(0x1D400, 0x1D41A, 0x1D7CE),
    "italic": _band(0x1D434, 0x1D44E, None, {"h": "ℎ"}),
    "bolditalic": _band(0x1D468, 0x1D482),
    "script": _band(0x1D49C, 0x1D4B6, None, {
        "B": "ℬ", "E": "ℰ", "F": "ℱ", "H": "ℋ", "I": "ℐ",
        "L": "ℒ", "M": "ℳ", "R": "ℛ", "e": "ℯ", "g": "ℊ", "o": "ℴ"}),
    "boldscript": _band(0x1D4D0, 0x1D4EA),
    "fraktur": _band(0x1D504, 0x1D51E, None, {
        "C": "ℭ", "H": "ℌ", "I": "ℑ", "R": "ℜ", "Z": "ℨ"}),
    "boldfraktur": _band(0x1D56C, 0x1D586),
    "double": _band(0x1D538, 0x1D552, 0x1D7D8, {
        "C": "ℂ", "H": "ℍ", "N": "ℕ", "P": "ℙ", "Q": "ℚ",
        "R": "ℝ", "Z": "ℤ"}),
    "sans": _band(0x1D5A0, 0x1D5BA, 0x1D7E2),
    "sansbold": _band(0x1D5D4, 0x1D5EE, 0x1D7EC),
    "sansitalic": _band(0x1D608, 0x1D622),
    "sansbolditalic": _band(0x1D63C, 0x1D656),
    "mono": _band(0x1D670, 0x1D68A, 0x1D7F6),
    "wide": _band(0xFF21, 0xFF41, 0xFF10),
    "circle": _band(0x24B6, 0x24D0, None, dict(
        [("0", "⓪")] + [(str(d), chr(0x2460 + d - 1)) for d in range(1, 10)])),
    "small": dict(SMALLCAPS),
}
MAPS["square"] = {}
for _i in range(26):
    _sq = chr(0x1F130 + _i)
    MAPS["square"][chr(65 + _i)] = _sq
    MAPS["square"][chr(97 + _i)] = _sq

COMBINE = {"strike": "̶", "under": "̲", "over": "̅"}

FLIP = {
    "a": "ɐ", "b": "q", "c": "ɔ", "d": "p", "e": "ǝ", "f": "ɟ",
    "g": "ƃ", "h": "ɥ", "i": "ᴉ", "j": "ɾ", "k": "ʞ",
    "l": "l", "m": "ɯ", "n": "u", "o": "o", "p": "d", "q": "b", "r": "ɹ",
    "s": "s", "t": "ʇ", "u": "n", "v": "ʌ", "w": "ʍ", "x": "x",
    "y": "ʎ", "z": "z",
    "A": "∀", "B": "B", "C": "Ɔ", "D": "D", "E": "Ǝ", "F": "Ⅎ",
    "G": "⅁", "H": "H", "I": "I", "J": "ſ", "K": "K", "L": "˥",
    "M": "W", "N": "N", "O": "O", "P": "Ԁ", "Q": "Q", "R": "R", "S": "S",
    "T": "⊥", "U": "∩", "V": "Λ", "W": "M", "X": "X", "Y": "⅄",
    "Z": "Z",
    "0": "0", "1": "Ɩ", "2": "ᄅ", "3": "Ɛ", "4": "ㄣ", "5": "ϛ",
    "6": "9", "7": "ㄥ", "8": "8", "9": "6",
    ".": "˙", ",": "'", "?": "¿", "!": "¡", "(": ")", ")": "(",
    "[": "]", "]": "[", "{": "}", "}": "{", "<": ">", ">": "<", "_": "‾",
    "&": "⅋", "'": ",", '"': "„",
}

ALIASES = {
    "b": "bold", "i": "italic", "bi": "bolditalic", "italics": "italic",
    "cursive": "script", "handwriting": "script", "gothic": "fraktur",
    "oldenglish": "fraktur", "old": "fraktur", "outline": "double",
    "doublestruck": "double", "blackboard": "double", "bubble": "circle",
    "circled": "circle", "boxed": "square", "squared": "square", "fullwidth": "wide",
    "monospace": "mono", "typewriter": "mono", "code": "mono", "smallcaps": "small",
    "sc": "small", "sans-serif": "sans", "sansserif": "sans", "sansb": "sansbold",
    "sansi": "sansitalic", "upsidedown": "flip", "flipped": "flip",
    "underline": "under", "underlined": "under", "strikethrough": "strike",
    "strikethru": "strike", "overline": "over",
}

FONT_ORDER = ["bold", "italic", "bolditalic", "sans", "sansbold", "sansitalic",
              "mono", "script", "boldscript", "fraktur", "boldfraktur", "double",
              "circle", "square", "wide", "small", "strike", "under", "flip"]

_FPROTECT = re.compile(
    r"(:[A-Za-z][A-Za-z0-9_]*:|\{[^{}\n]{1,200}\}|&[#a-zA-Z0-9]+;|"
    r"https?://\S+|tg://\S+|t\.me/\S+|@\w{4,})")


def font_names():
    return set(MAPS) | set(COMBINE) | {"flip"} | set(ALIASES)


def convert(text, font):
    font = ALIASES.get((font or "").lower(), (font or "").lower())
    if font == "flip":
        return "".join(FLIP.get(c, c) for c in reversed(text or ""))
    if font in COMBINE:
        cc = COMBINE[font]
        return "".join(c + ("" if c.isspace() else cc) for c in (text or ""))
    table = MAPS.get(font)
    if table is None:
        return None
    out = []
    for part in _FPROTECT.split(text or ""):
        if not part:
            continue
        out.append(part if _FPROTECT.fullmatch(part)
                   else "".join(table.get(c, c) for c in part))
    return "".join(out)


_FONTMARK = re.compile(r"\(([^()\n]{1,300})\)\.([A-Za-z][A-Za-z0-9]{1,20})")
_FNAMES = font_names()


def apply_fonts(text):
    """Render every ``(text).fontname`` span (unknown names are left alone).
    Meant for header/footer/replacement text BEFORE offsets are measured."""
    text = text or ""
    if ")." not in text:
        return text

    def one(m):
        name = m.group(2).lower()
        if name not in _FNAMES:
            return m.group(0)
        res = convert(m.group(1), name)
        return res if res is not None else m.group(0)
    return _FONTMARK.sub(one, text)


# ─── Buttons ───────────────────────────────────────────────────────────────

def _button_url(button):
    """URL of an inline button under either TL schema.

    Telethon ≥ 1.41 (new layer): ``KeyboardInlineButton.type.url``.
    Older releases: ``KeyboardButtonUrl.url``. Duck-typing keeps the engine
    working on both — the original code imported ``KeyboardButtonUrl`` and
    crashed on current Telethon."""
    url = getattr(button, "url", None)
    if url:
        return url
    return getattr(getattr(button, "type", None), "url", None)


def iter_url_buttons(reply_markup):
    """(label, url) for every URL button under a source message."""
    out = []
    rows = getattr(reply_markup, "rows", None) or []
    for row in rows:
        for b in getattr(row, "buttons", None) or []:
            url = _button_url(b)
            if url:
                out.append((getattr(b, "text", None) or "link", url))
    return out


def format_inline_buttons(reply_markup):
    """Source inline keyboard → markdown links appended to the text
    (original TeleFlow behaviour). Only URL buttons can become links;
    callback/webview buttons have no destination-side equivalent."""
    if not reply_markup:
        return ""
    from telethon.tl.types import ReplyInlineMarkup
    if not isinstance(reply_markup, ReplyInlineMarkup):
        return ""
    lines = []
    for row in getattr(reply_markup, "rows", None) or []:
        row_str = []
        for button in getattr(row, "buttons", None) or []:
            url = _button_url(button)
            label = getattr(button, "text", None) or "link"
            row_str.append(f"[{label}]({url})" if url else f"[{label}]")
        if row_str:
            lines.append(" | ".join(row_str))
    if lines:
        return "\n\n" + "\n".join(lines)
    return ""


def source_url_buttons(reply_markup):
    """(label, url) for every URL button under a source message."""
    return iter_url_buttons(reply_markup)


# ─── The outgoing-text pipeline ────────────────────────────────────────────

def _render_block(text, entities_json):
    """Header/footer/replacement block → (text, entities). Stored entities
    (premium emoji etc.) are kept and ``[label](url)`` becomes a hyperlink
    with offset adjustment; literal ``\\n`` becomes a newline. Without stored
    entities the block is parsed as markdown so **bold**/__italic__ and
    ``[label](url)`` render (Telethon's parser handles links natively)."""
    if not text:
        return "", []
    ents = deserialize_entities(entities_json) if entities_json else []
    if ents:
        text, ents = apply_replace_with_entities(text, ents, "\\n", "\n")
        text, ents = md_links_to_entities(text, ents)
    else:
        text = text.replace("\\n", "\n")
        text, ents = markdown.parse(text)
    return text, list(ents or [])


def build_outgoing_text(original_text, original_entities, replacements=(), regex_rules=(),
                        header=None, footer=None, header_entities_json=None,
                        footer_entities_json=None, buttons_text="", links_cfg=None,
                        style_cfg=None, apply_regex=True, regex_runner=None):
    """
    Build the text/entities TeleFlow will send for one message.

    Order (each step keeps entities aligned):
      plain replacements → regex rules → link operations → header / footer /
      button links wrapped around the body → bold → small caps.

    Returns (text, entities_or_None). ``entities_or_None`` is None when there
    is no formatting at all, which lets the caller use parse_mode='md' for
    backward compatibility with the original engine. ``regex_runner`` lets the
    engine route regex work through the guarded engine in core/safe_regex.
    """
    text = original_text or ""
    ents = list(original_entities) if original_entities else []
    links_cfg = links_cfg or {}
    style_cfg = style_cfg or {}

    # 1. plain replacements
    for rule in replacements or ():
        if len(rule) == 3:
            find, replace, rep_ent_json = rule
        else:
            find, replace = rule[0], rule[1]
            rep_ent_json = None
        replace = (replace or "").replace("\\n", "\n")
        rep_ents = deserialize_entities(rep_ent_json)
        text, ents = apply_replace_with_entities(text, ents, find, replace,
                                                 replace_entities=rep_ents or None)

    # 2. regex rules (optionally through a guarded runner supplied by the engine)
    if apply_regex and regex_rules:
        if regex_runner is not None:
            text, ents = regex_runner(text, ents, regex_rules)
        else:
            for _name, pattern, replacement in regex_rules:
                text, ents = apply_regex_with_entities(text, ents, pattern, replacement)

    # 3. link operations (@mentions / web / Telegram links)
    text, ents = apply_link_ops(text, ents, links_cfg)
    if style_cfg.get("nolinks"):
        text, ents = remove_links(text, ents)

    # 4. optional body drop
    if style_cfg.get("notext"):
        text, ents = "", []

    # 5. blocks: header / body / button links / footer, each separated by a
    #    blank line. (The original let Telethon's markdown parser eat the
    #    separator, so a markdown header ran straight into the body text.)
    fonts = style_cfg.get("fonts", True)
    blocks = []            # (text, entities_relative_to_block)

    if header:
        h_text = apply_fonts(header) if fonts else header
        h_text, h_ents = _render_block(h_text, header_entities_json)
        if h_text:
            blocks.append((h_text, h_ents))

    blocks.append((text, list(ents)))

    if buttons_text:
        clean_btn, btn_ents = markdown.parse(buttons_text.lstrip("\n"))
        if clean_btn:
            blocks.append((clean_btn, list(btn_ents or [])))

    if footer:
        f_text = apply_fonts(footer) if fonts else footer
        f_text, f_ents = _render_block(f_text, footer_entities_json)
        if f_text:
            blocks.append((f_text, f_ents))

    # 6. join with shifted offsets
    final_parts, merged = [], []
    cursor = 0
    for b_text, b_ents in blocks:
        if not b_text:
            continue
        if final_parts:
            final_parts.append("\n\n")
            cursor += 2
        final_parts.append(b_text)
        for be in b_ents:
            c = deepcopy(be)
            c.offset += cursor
            merged.append(c)
        cursor += utf16_len(b_text)
    final = "".join(final_parts)

    # 7. whole-message style
    if style_cfg.get("bold") and final:
        final, merged = apply_bold(final, merged)
    if style_cfg.get("caps") and final:
        final, merged = apply_caps(final, merged)

    # 8. clamp: no entity may point past the end of the text
    total = utf16_len(final)
    cleaned = []
    for e in merged:
        if e.offset < 0 or e.offset >= total:
            continue
        e.length = min(e.length, total - e.offset)
        if e.length > 0:
            cleaned.append(e)
    cleaned.sort(key=lambda e: (e.offset, e.length))
    return final, (cleaned or None)


def apply_text_transformations(original_text, original_entities, replacements, regex_active,
                                is_regex_enabled_flag, regex_rules, header, footer,
                                buttons_text, chat_id, msg_id,
                                header_entities_json=None, footer_entities_json=None):
    """Backward-compatible wrapper kept for the original call sites
    (modules/sync.py and any external code). Behaves exactly like the original
    implementation when no X10 options are set."""
    return build_outgoing_text(
        original_text, original_entities,
        replacements=replacements,
        regex_rules=regex_rules if (regex_active and is_regex_enabled_flag) else (),
        header=header, footer=footer,
        header_entities_json=header_entities_json,
        footer_entities_json=footer_entities_json,
        buttons_text=buttons_text,
    )


__all__ = [n for n in dir() if not n.startswith("_") and n not in ("re", "markdown", "tl_types", "_html")]
