"""
tests/test_textproc.py
──────────────────────
Entity-aware text pipeline: link operations, range replacement edge cases,
bold / small caps / fonts, block joining, legacy compatibility.
"""
import importlib.util

import pytest
from telethon.tl import types as T

from modules import textproc as tp

ORIG = "/tmp/x10/TELEFLOW-original/modules/forwarder.py"


def ents(text, entities):
    """Render entities as (type, covered_text) for readable assertions."""
    out = []
    for e in entities or []:
        s = tp.utf16_to_char(text, e.offset)
        t = tp.utf16_to_char(text, e.offset + e.length)
        out.append((type(e).__name__, text[s:t]))
    return out


def test_utf16_helpers_with_emoji():
    s = "a😀b"
    assert tp.utf16_len(s) == 4
    assert tp.utf16_offset(s, 2) == 3           # 'b' starts at UTF-16 unit 3
    assert tp.utf16_to_char(s, 3) == 2


def test_replace_range_entities():
    text = "0123456789"
    E = lambda o, l: T.MessageEntityBold(offset=o, length=l)
    # inside → dropped, after → shifted, spanning → shrunk
    t, e = tp.replace_range_with_entities(text, [E(3, 2), E(7, 2), E(0, 10)], 3, 5, "")
    assert t == "01256789" and [(x.offset, x.length) for x in e] == [(5, 2), (0, 8)]
    # starts before, ends inside → covers the replacement
    t, e = tp.replace_range_with_entities(text, [E(2, 3)], 3, 5, "XY")
    assert t == "012XY56789" and [(x.offset, x.length) for x in e] == [(2, 3)]   # "2XY"
    # starts inside, ends after → moves behind the replacement
    t, e = tp.replace_range_with_entities(text, [E(4, 3)], 3, 5, "XY")
    assert t == "012XY56789" and [(x.offset, x.length) for x in e] == [(5, 2)]


def test_link_ops_keep_remove_replace():
    text = "Ping @someone see https://ex.com/a and t.me/abc now"
    ents_ = [T.MessageEntityUrl(offset=18, length=16)]          # exactly "https://ex.com/a"
    t, e = tp.apply_link_ops(text, ents_, {})
    assert t == text                                            # everything off → untouched
    t, e = tp.apply_link_ops(text, ents_, {"at": "remove", "web": "replace", "web_to": "LINK", "tg": "remove"})
    assert t == "Ping see LINK and now" and e == []             # url entity dropped with its text
    t, e = tp.apply_link_ops(text, [], {"web": "remove", "at": "remove"})
    assert t == "Ping see and t.me/abc now"
    t, e = tp.apply_link_ops(text, [], {"tg": "replace", "tg_to": "https://t.me/my"})
    assert t == "Ping @someone see https://ex.com/a and https://t.me/my now"


def test_remove_links_keeps_other_entities_and_clamps():
    text = "a @user b https://x.io c"
    bold = T.MessageEntityBold(offset=0, length=13)
    t, e = tp.remove_links(text, [bold])
    assert t == "a b c" and e[0].length == 5                    # clamped to the shortened text


def test_text_url_entities_are_links_too():
    text = "click here now"
    e = [T.MessageEntityTextUrl(offset=0, length=10, url="https://t.me/x")]
    t, out = tp.apply_link_ops(text, e, {"tg": "remove"})
    assert t == "now" and out == []


def test_bold_and_caps():
    t, e = tp.apply_bold("hi", [])
    assert isinstance(e[0], T.MessageEntityBold) and e[0].length == 2
    t, e = tp.apply_caps("Hello {World} 😀 @channel", [T.MessageEntityBold(offset=0, length=11)])
    assert t == "ʜᴇʟʟᴏ ᴡᴏʀʟᴅ 😀 @channel"
    assert (e[0].offset, e[0].length) == (0, 11)               # lengths unchanged → entities aligned


def test_fonts_and_literals():
    assert tp.apply_fonts("Big (hello).bold and (x).nope") == "Big 𝐡𝐞𝐥𝐥𝐨 and (x).nope"
    assert tp.convert("abc", "flip") == "ɔqɐ"
    assert tp.convert("abc", "circle") == "ⓐⓑⓒ"
    assert tp.convert("abc", "unknown-font") is None
    assert "bold" in tp.font_names() and "sc" in tp.font_names()


@pytest.mark.parametrize("url,expected", [
    ("@chan", "https://t.me/chan"), ("t.me/abc", "https://t.me/abc"), ("mychan", "https://t.me/mychan"),
    ("https://a.b/c", "https://a.b/c"), ("javascript:alert(1)", None), ("", None),
    ("tg://user?id=1", "tg://user?id=1"), ("ftp://x", None),
])
def test_button_url_validation(url, expected):
    assert tp.button_url(url) == expected


def test_build_outgoing_text_blocks_and_styles():
    text, ents = tp.build_outgoing_text(
        "Body with @spam", [T.MessageEntityItalic(offset=0, length=4)], header="**Head**",
        footer="__Foot__", buttons_text="\n\n[Join](https://t.me/j)",
        links_cfg={"at": "remove"}, style_cfg={"bold": True})
    assert text == "Head\n\nBody with\n\nJoin\n\nFoot"
    kinds = sorted({type(e).__name__ for e in ents})
    assert "MessageEntityBold" in kinds and "MessageEntityItalic" in kinds and "MessageEntityTextUrl" in kinds
    assert any(isinstance(e, T.MessageEntityItalic) and e.offset == 6 for e in ents)   # shifted by header
    assert any(isinstance(e, T.MessageEntityBold) and e.offset == 0 and e.length == len(text.encode('utf-16-le')) // 2
               for e in ents)                                                            # whole message bold


def test_build_outgoing_text_stored_entities_and_md_links():
    he = tp.serialize_entities([T.MessageEntityCustomEmoji(offset=0, length=2, document_id=5)])
    text, ents = tp.build_outgoing_text("x", [], header="👍 Tag [site](https://s.io)", header_entities_json=he)
    assert text.startswith("👍 Tag site") and any(isinstance(e, T.MessageEntityTextUrl) for e in ents)
    assert any(isinstance(e, T.MessageEntityCustomEmoji) and e.offset == 0 for e in ents)


def test_notext_drops_body_but_keeps_header_footer():
    text, ents = tp.build_outgoing_text("secret", [], header="H", footer="F", style_cfg={"notext": True})
    assert text == "H\n\nF"


@pytest.mark.skipif(not __import__("os").path.exists(ORIG), reason="original archive not extracted")
def test_legacy_wrapper_matches_original_engine():
    """apply_text_transformations must behave like the original for inputs the
    original handled correctly (a stored-entity header keeps its separator)."""
    spec = importlib.util.spec_from_file_location("orig_forwarder", ORIG)
    import sys
    sys.path.insert(0, "/tmp/x10/TELEFLOW-original")
    orig = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(orig)
    sys.path.insert(0, ".")
    he = tp.serialize_entities([T.MessageEntityBold(offset=0, length=1)])
    cases = [
        ("Hello", [], [], None, None, None, None, ""),
        ("Hello", [T.MessageEntityBold(offset=0, length=5)], [("Hello", "Hi")], "H", None, he, None, ""),
        ("x", [], [("x", "y")], None, None, None, None, ""),
    ]
    for text, entities, reps, h, f, hej, fej, btns in cases:
        a = orig.apply_text_transformations(text, entities, reps, False, False, [], h, f, btns, 1, 2, hej, fej)
        b = tp.apply_text_transformations(text, entities, reps, False, False, [], h, f, btns, 1, 2, hej, fej)
        assert a == b, (text, a, b)


def test_block_separator_bug_is_fixed():
    # original output was "HeadHello worldFoot"; blocks are now separated
    text, _ = tp.build_outgoing_text("Hello world", [], header="**Head**", footer="**Foot**")
    assert text == "Head\n\nHello world\n\nFoot"


def test_serialize_deserialize_round_trip():
    e = [T.MessageEntityTextUrl(offset=1, length=2, url="https://x"), T.MessageEntityPre(offset=3, length=1, language="py")]
    assert tp.deserialize_entities(tp.serialize_entities(e)) == e
    assert tp.deserialize_entities("not json") == []
    assert tp.serialize_entities(None) is None


def test_format_inline_buttons_both_schemas():
    from tests.fakes import url_keyboard, old_url_keyboard
    assert tp.format_inline_buttons(url_keyboard([("Join", "https://t.me/x")], callback="Dead")) == \
        "\n\n[Join](https://t.me/x) | [Dead]"
    assert tp.source_url_buttons(old_url_keyboard([("Old", "https://o.io")])) == [("Old", "https://o.io")]
    assert tp.format_inline_buttons(None) == ""


# ─── Issue 3: web and Telegram link replacement are independent ─────────────

TG_FORMS = ["https://t.me/mychannel", "t.me/mychannel", "telegram.me/mychannel",
            "https://telegram.dog/mychannel", "tg://user?id=12345", "https://t.me/joinchat/AbCdEf"]
WEB_FORMS = ["https://example.com/page", "http://example.org", "www.example.net/x", "https://telegra.ph/Title-01-01"]


@pytest.mark.parametrize("tg", TG_FORMS)
def test_web_replacement_never_touches_telegram_links(tg):
    text = f"Join {tg} or https://example.com/page"
    # Telegram tags https://t.me/... as a plain URL entity — the case that was mis-classified
    url_entities = [T.MessageEntityUrl(offset=text.find(tg), length=len(tg)),
                    T.MessageEntityUrl(offset=text.find("https://example.com"), length=23)]
    for ents in ([], url_entities):
        out, _ = tp.apply_link_ops(text, ents, {"web": "replace", "web_to": "WEB"})
        assert tg in out and "WEB" in out, (tg, ents)
    # "remove web" keeps the Telegram link, "remove tg" removes only it
    out, _ = tp.apply_link_ops(text, url_entities, {"web": "remove"})
    assert tg in out and "example.com" not in out
    out, _ = tp.apply_link_ops(text, url_entities, {"tg": "remove"})
    assert tg not in out and "https://example.com/page" in out


@pytest.mark.parametrize("web", WEB_FORMS)
def test_telegram_replacement_never_touches_web_links(web):
    text = f"Join {web} and https://t.me/mychannel"
    ents = [T.MessageEntityUrl(offset=text.find(web), length=len(web)),
            T.MessageEntityUrl(offset=text.find("https://t.me"), length=20)]
    out, _ = tp.apply_link_ops(text, ents, {"tg": "replace", "tg_to": "TG"})
    assert web in out and "TG" in out


def test_link_replacement_independence_matrix():
    text = "a https://t.me/x b https://w.io/y c"
    ents = [T.MessageEntityUrl(offset=text.find("https://t.me/x"), length=len("https://t.me/x")),
            T.MessageEntityUrl(offset=text.find("https://w.io/y"), length=len("https://w.io/y"))]
    assert tp.link_class("https://t.me/x") == "tg" and tp.link_class("https://w.io/y") == "web"
    out, _ = tp.apply_link_ops(text, ents, {"web": "replace", "web_to": "W", "tg": "off"})
    assert out == "a https://t.me/x b W c"
    out, _ = tp.apply_link_ops(text, ents, {"tg": "replace", "tg_to": "T", "web": "off"})
    assert out == "a T b https://w.io/y c"
    out, _ = tp.apply_link_ops(text, ents, {"web": "replace", "web_to": "W", "tg": "replace", "tg_to": "T"})
    assert out == "a T b W c"
    out, _ = tp.apply_link_ops(text, ents, {})
    assert out == text                                          # nothing configured → untouched
    # text links are classified by where they point, mentions stay a separate class
    e = [T.MessageEntityTextUrl(offset=0, length=4, url="https://t.me/x"),
         T.MessageEntityTextUrl(offset=5, length=4, url="https://w.io"),
         T.MessageEntityMention(offset=10, length=5)]
    assert [(c) for _, _, c in tp.iter_link_spans("link link @abcd", e)] == ["tg", "web", "at"]
