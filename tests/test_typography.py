"""
tests/test_typography.py
────────────────────────
The visual identity of bot-generated text: small caps, bold coverage, the
tokens that must stay byte-exact, the 100-entity ceiling, caption/button
width fitting and the Assistant Bot client that applies it.
"""
import re

import pytest
import regex
from telethon.extensions import markdown
from telethon import TelegramClient, Button as TelegramButton
from telethon.tl import types as T

from core import typography as ty

IS_EMOJI = regex.compile(r"\p{Emoji}")


def covered(text, entities):
    """[(entity, covered text)] using Telegram's UTF-16 offsets."""
    raw = text.encode("utf-16-le")
    return [(e, raw[2 * e.offset:2 * (e.offset + e.length)].decode("utf-16-le")) for e in entities]


def bold_units(text, entities):
    units = set()
    for e in entities:
        if isinstance(e, T.MessageEntityBold):
            units.update(range(e.offset, e.offset + e.length))
    return units


# ─── small caps (button labels) ──────────────────────────────────────────────

def test_small_caps_letters_symbols_and_digits():
    assert ty.small_caps("◆ Manage Routes") == "◆ ᴍᴀɴᴀɢᴇ ʀᴏᴜᴛᴇs"
    assert ty.small_caps("◉ Statistics") == "◉ sᴛᴀᴛɪsᴛɪᴄs"     # s/x have no separate glyph
    assert ty.small_caps("▣ DB Dashboard") == "▣ ᴅʙ ᴅᴀsʜʙᴏᴀʀᴅ"
    assert ty.small_caps("Delay: 20s") == "ᴅᴇʟᴀʏ: 20s"                 # digits untouched
    assert ty.small_caps("Déjà Café") == "ᴅéᴊà ᴄᴀꜰé"                    # only a–z / A–Z converted
    assert ty.small_caps(None) is None and ty.small_caps("") == ""


def test_small_caps_keeps_clickable_tokens_exact():
    text = "Write to @BotFather, see https://t.me/x, t.me/y, www.z.io, a@b.co, #Tag or /start"
    out = ty.small_caps(text)
    for token in ("@BotFather", "https://t.me/x", "t.me/y", "www.z.io", "a@b.co", "#Tag", "/start"):
        assert token in out
    assert out.startswith("ᴡʀɪᴛᴇ ᴛᴏ @BotFather")
    # a slash inside ordinary words/numbers is not a command
    assert ty.small_caps("1/2 and/or e.g.") == "1/2 ᴀɴᴅ/ᴏʀ ᴇ.ɢ."


def test_small_caps_literal_braces():
    assert ty.small_caps('⊘ Remove "Sale"') == '⊘ ʀᴇᴍᴏᴠᴇ "sᴀʟᴇ"'
    assert ty.small_caps('⊘ Remove "{Sale}"') == '⊘ ʀᴇᴍᴏᴠᴇ "Sale"'      # user data shown as typed
    assert ty.small_caps("{(text).fontname} fonts") == "(text).fontname ꜰᴏɴᴛs"


# ─── restyle / parse mode ────────────────────────────────────────────────────

def test_parse_keeps_markdown_entities_and_urls():
    md = "▲ **Failed!** __retry__ `code` [Join](https://t.me/j) ~~secret~~"       # Telethon Markdown
    plain, base = markdown.parse(md)
    text, ents = ty.MODE.parse(md)
    sig = lambda es: sorted((type(e).__name__, e.offset, e.length) for e in es)
    original_bold = [e for e in base if isinstance(e, T.MessageEntityBold)]
    assert sig(base) == sig(original_bold + [e for e in ents if not isinstance(e, T.MessageEntityBold)])
    by_type = {type(e).__name__: e for e in ents}
    assert by_type["MessageEntityTextUrl"].url == "https://t.me/j"
    assert by_type["MessageEntityStrike"].offset == base[-1].offset
    assert text == "▲ ꜰᴀɪʟᴇᴅ! ʀᴇᴛʀʏ code ᴊᴏɪɴ sᴇᴄʀᴇᴛ"


def test_parse_bolds_everything_except_code():
    text, ents = ty.MODE.parse("✓ **Delay** set to `20s` for `123` → `456`.")
    bold = bold_units(text, ents)
    codes = [e for e, _ in covered(text, ents) if isinstance(e, T.MessageEntityCode)]
    for e in codes:                                       # code stays unbolded and exact
        assert not bold_units(text, [e]) & bold
    assert all(s.strip() for e, s in covered(text, ents) if isinstance(e, T.MessageEntityBold))
    # every unit that is not code is bold
    code_units = set()
    for e in codes:
        code_units.update(range(e.offset, e.offset + e.length))
    assert bold | code_units == set(range(len(text.encode("utf-16-le")) // 2))
    assert [s for e, s in covered(text, ents) if isinstance(e, T.MessageEntityCode)] == ["20s", "123", "456"]


def test_parse_never_moves_offsets_with_astral_characters():
    md = "😀 **bold** `code` 😀"
    text, ents = ty.MODE.parse(md)
    kinds = {}
    for e, s in covered(text, ents):
        kinds.setdefault(type(e).__name__, []).append(s)
    assert kinds["MessageEntityCode"] == ["code"] and "ʙᴏʟᴅ" in kinds["MessageEntityBold"]
    assert text.count("😀") == 2


def test_parse_leaves_links_mentions_commands_outside_code_alone():
    text, ents = ty.MODE.parse("Use /start, contact @BotFather, open https://t.me/x or t.me/y; mail a@b.co")
    for token in ("/start", "@BotFather", "https://t.me/x", "t.me/y", "a@b.co"):
        assert token in text
    assert text.startswith("ᴜsᴇ /start")


def test_parse_respects_telegram_entity_ceiling():
    md = "\n".join(f"• `/cmd{i}` - description number {i}" for i in range(70))
    text, ents = ty.MODE.parse(md)
    assert len(ents) <= 100
    assert any(isinstance(e, T.MessageEntityBold) and e.length == len(text.encode("utf-16-le")) // 2 for e in ents)
    assert sum(isinstance(e, T.MessageEntityCode) for e in ents) == 70


def test_unparse_is_telegram_markdown():
    text, ents = markdown.parse("**bold** `code`")
    assert ty.MODE.unparse(text, ents) == markdown.unparse(text, ents) == "**bold** `code`"


def test_parse_empty_and_plain():
    assert ty.MODE.parse("") == ("", [])
    assert ty.MODE.parse(None) == (None, [])
    text, ents = ty.MODE.parse("Plain text")
    assert text == "ᴘʟᴀɪɴ ᴛᴇxᴛ" and [(type(e).__name__, e.offset, e.length) for e in ents] == [("MessageEntityBold", 0, 10)]


# ─── Button proxy ────────────────────────────────────────────────────────────

def test_button_proxy_styles_labels_and_keeps_data():
    b = ty.Button.inline("⊗ Cancel", b"add:cancel")
    assert isinstance(b, TelegramButton.inline("x", b"y").__class__)
    assert b.text == "⊗ ᴄᴀɴᴄᴇʟ" and b.type.data == b"add:cancel"
    assert ty.Button.inline("⊘ {Sale}", b"d").text == "⊘ Sale"
    url = ty.Button.url("Join", "https://t.me/j")              # other buttons pass through
    assert getattr(url, "text", None) == "Join"


# ─── caption / button width ──────────────────────────────────────────────────

def rows(*labels):
    out, line = [], []
    for label in labels:
        line.append(ty.Button.inline(label, b"x"))
        if len(line) == 2:
            out.append(line)
            line = []
    return out


def test_fit_pads_a_narrow_caption_to_the_widest_row():
    keyboard = rows("◆ Manage Routes", "◉ Statistics", "⊕ Join Chat", "⊙ System Status")
    text = ty.fit("☞ **Choose an action:**", keyboard)
    assert text.startswith("☞ **Choose an action:**")
    pad = text[len("☞ **Choose an action:**"):]
    assert pad.endswith("\u200b") and set(pad[:-1]) == {"\u2003"} and 0 < len(pad) <= 49
    assert ty._em(text.rstrip("\u200b")) >= ty._button_rows_width(keyboard)


def test_fit_is_invisible_idempotent_and_markdown_safe():
    keyboard = rows("▣ DB Dashboard", "♛ Super Users")
    once = ty.fit("**Engine:** `SQLite`", keyboard)
    assert ty.fit(once, keyboard) == once
    plain, ents = ty.MODE.parse(once)
    assert plain.startswith("ᴇɴɢɪɴᴇ: ")
    assert [s for e, s in covered(plain, ents) if isinstance(e, T.MessageEntityCode)] == ["SQLite"]


def test_fit_leaves_wide_captions_and_buttonless_messages_alone():
    wide = "◆ **Forwarding Routes** — a caption that is already much wider than any button row below it"
    assert ty.fit(wide, rows("◄ Back")) == wide
    assert ty.fit("short", None) == "short"
    assert ty.fit("short", []) == "short"
    assert ty.fit(None, rows("◄ Back")) is None


# ─── Assistant Bot client ────────────────────────────────────────────────────

@pytest.fixture
def client(monkeypatch):
    calls = {}

    async def fake_send(self, entity, message="", *, buttons=None, **kw):
        calls["send"] = (message, buttons, kw)
    async def fake_edit(self, entity, message=None, text=None, *, buttons=None, **kw):
        calls["edit"] = (message, text, buttons, kw)
    monkeypatch.setattr(TelegramClient, "send_message", fake_send)
    monkeypatch.setattr(TelegramClient, "edit_message", fake_edit)
    return object.__new__(ty.AssistantClient), calls


@pytest.mark.asyncio
async def test_assistant_client_fits_every_message_with_buttons(client):
    bot, calls = client
    keyboard = rows("◆ Manage Routes", "◉ Statistics")
    await bot.send_message(1, "☞ **Choose an action:**", buttons=keyboard, link_preview=False)
    assert calls["send"][0].endswith("\u200b") and calls["send"][1] is keyboard and calls["send"][2] == {"link_preview": False}
    await bot.edit_message(1, 5, "short", buttons=keyboard, link_preview=False)     # event.edit(...)
    assert calls["edit"][1].endswith("\u200b") and calls["edit"][0] == 5


@pytest.mark.asyncio
async def test_assistant_client_leaves_other_messages_exact(client):
    bot, calls = client
    keyboard = rows("◄ Back")
    await bot.send_message(1, "no buttons here")
    assert calls["send"][0] == "no buttons here"
    await bot.send_message(1, "entities", buttons=keyboard, formatting_entities=[T.MessageEntityBold(0, 8)])
    assert calls["send"][0] == "entities"
    await bot.edit_message(1, 5, text=None, buttons=keyboard)                       # keyboard-only edit
    assert calls["edit"][1] is None
