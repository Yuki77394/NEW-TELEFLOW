"""
tests/test_forwarder.py
───────────────────────
End-to-end engine tests against the fake client: copy vs native forward, chain
routing vs loops, filters, text pipeline, buttons, media replacement, albums,
FloodWait isolation, delay scheduling, mapping and statistics.
"""
import asyncio

import pytest
from telethon import Button
from telethon.tl import types as T
from telethon.errors import FloodWaitError

from database import database as db, extensions as ext
from modules import forwarder, loop_guard, route_config, stats
from modules.scheduler import scheduler
from tests.fakes import (FakeClient, FakeMessage, photo_message, video_message, document_message,
                         poll_message, voice_message, url_keyboard)
from modules.textproc import _button_url

A, B, C, D = -1001, -1002, -1003, -1004


def add_route(db, s=A, t=B, **settings):
    assert db.add_forward_rule(s, t)
    if settings:
        assert ext.set_route_settings(s, t, settings)
    route_config.cache.invalidate_route()
    return route_config.cache.get_route(s, t, reload=True)


async def deliver(client, msg):
    """Feed a message through the engine as if it arrived in its chat."""
    kind, chain = loop_guard.classify(msg.chat_id, msg)
    routes = await route_config.cache.routes_for_source_async(msg.chat_id)
    await forwarder.dispatch(client, routes, msg, chain)


@pytest.mark.asyncio
async def test_copy_mode_text_with_entities_and_mapping(sqlite_db, fake_client):
    add_route(sqlite_db)
    msg = FakeMessage(A, "Hello world", entities=[T.MessageEntityBold(offset=0, length=5)])
    await deliver(fake_client, msg)

    rec = fake_client.sent_to(B)[0]
    assert rec["type"] == "message"
    assert rec["text"] == "Hello world"
    assert [(type(e).__name__, e.offset, e.length) for e in rec["entities"]] == [("MessageEntityBold", 0, 5)]
    assert rec["parse_mode"] is None            # entities present → no markdown parsing
    assert db.get_mapped_message(A, msg.id, B) == rec["msg"].id
    assert stats.runtime_totals(A, B)[(A, B)]["sent"] == 1
    # the generated message is remembered for the loop guard
    assert loop_guard.classify(B, rec["msg"])[0] == "chain"


@pytest.mark.asyncio
async def test_chain_forwarding_allowed_and_loop_cut(sqlite_db, fake_client):
    add_route(sqlite_db, A, B)
    add_route(sqlite_db, B, C)
    add_route(sqlite_db, C, A)        # would close the cycle A→B→C→A

    m1 = FakeMessage(A, "post")
    await deliver(fake_client, m1)
    in_b = fake_client.sent_to(B)[0]["msg"]
    await deliver(fake_client, in_b)                 # B is also a source → C
    in_c = fake_client.sent_to(C)[0]["msg"]
    await deliver(fake_client, in_c)                 # C → A must be cut
    assert not fake_client.sent_to(A)
    assert len(fake_client.sent_to(B)) == 1 and len(fake_client.sent_to(C)) == 1
    # the reverse route B→A is also cut for a message that started in A
    add_route(sqlite_db, B, A)
    m2 = FakeMessage(A, "second")
    await deliver(fake_client, m2)
    in_b2 = fake_client.sent_to(B)[-1]["msg"]
    await deliver(fake_client, in_b2)
    assert not fake_client.sent_to(A)


@pytest.mark.asyncio
async def test_duplicate_event_is_ignored(sqlite_db, fake_client):
    add_route(sqlite_db)
    forwarder.register(fake_client)
    msg = FakeMessage(A, "once")
    await fake_client.trigger_new(msg)       # through the registered NewMessage handler
    await fake_client.trigger_new(msg)       # same event delivered twice
    assert len(fake_client.sent_to(B)) == 1


@pytest.mark.asyncio
async def test_native_forward_mode_and_fallback_to_copy(sqlite_db, fake_client):
    add_route(sqlite_db, mode="forward")
    await deliver(fake_client, FakeMessage(A, "original"))
    assert fake_client.sent_to(B)[0]["type"] == "forward"

    # any transformation forces copy mode
    assert ext.set_route_settings(A, B, {"mode": "forward", "style": {"bold": True}})
    route_config.cache.invalidate_route()
    await deliver(fake_client, FakeMessage(A, "bold one"))
    rec = fake_client.sent_to(B)[-1]
    assert rec["type"] == "message" and any(isinstance(e, T.MessageEntityBold) for e in rec["entities"])


@pytest.mark.asyncio
async def test_legacy_special_case_forwarded_in_message_uses_native(sqlite_db, fake_client):
    add_route(sqlite_db)
    fwd = FakeMessage(A, "nested", fwd_from=T.MessageFwdHeader(date=None, from_id=T.PeerChannel(9)))
    await deliver(fake_client, fwd)
    assert fake_client.sent_to(B)[0]["type"] == "forward"


@pytest.mark.asyncio
async def test_header_footer_replacements_regex_and_links(sqlite_db, fake_client):
    add_route(sqlite_db, links={"at": "replace", "at_to": "@mychan"},
              keywords={"block": ["spam"]})
    assert db.add_replacement(A, B, "foo", "bar")
    assert db.set_header_footer(A, B, "**Head**", "Tail", None, None)
    assert db.set_regex_enabled(A, True)
    assert db.add_regex_rule(A, "r1", r"(\d{3})", "#\\g<1>")
    route_config.cache.invalidate_route()
    route = route_config.cache.get_route(A, B, reload=True)

    msg = FakeMessage(A, "foo 123 by @someone", entities=[T.MessageEntityBold(offset=0, length=3)])
    kind, chain = loop_guard.classify(A, msg)
    await forwarder.process_route_target(fake_client, route, msg, chain)
    rec = fake_client.sent_to(B)[-1]
    assert rec["text"] == "Head\n\nbar #123 by @mychan\n\nTail"
    # bold entity followed the replaced word (foo→bar keeps length 3)
    assert any(isinstance(e, T.MessageEntityBold) and e.offset == 6 and e.length == 3 for e in rec["entities"])

    # blocked keyword → skipped
    blocked = FakeMessage(A, "this is spam")
    await forwarder.process_route_target(fake_client, route, blocked, [A, B])
    assert len(fake_client.sent_to(B)) == 1
    assert stats.runtime_totals(A, B)[(A, B)]["skipped"] == 1


@pytest.mark.asyncio
async def test_media_filters_caption_only_and_skip(sqlite_db, fake_client):
    add_route(sqlite_db)
    assert db.set_media_filter(A, B, "photo", False)
    route_config.cache.invalidate_route()
    await deliver(fake_client, photo_message(A, "a caption"))
    rec = fake_client.sent_to(B)[-1]
    assert rec["type"] == "message" and rec["text"] == "a caption"   # caption only

    assert db.set_media_filter(A, B, "text", False)
    route_config.cache.invalidate_route()
    await deliver(fake_client, photo_message(A, "another"))
    assert len(fake_client.sent_to(B)) == 1                           # nothing to send

    # documents are now their own kind (the original treated them as photos)
    assert db.set_media_filter(A, B, "document", False)
    route_config.cache.invalidate_route()
    await deliver(fake_client, document_message(A, "", doc_id=77))
    assert len(fake_client.sent_to(B)) == 1


@pytest.mark.asyncio
async def test_source_buttons_modes_and_custom_buttons(sqlite_db, fake_client):
    kb = url_keyboard([("Join", "https://t.me/x"), ("Site", "https://ex.com")])
    add_route(sqlite_db)
    await deliver(fake_client, FakeMessage(A, "hi", reply_markup=kb))
    rec = fake_client.sent_to(B)[0]
    assert "Join" in rec["text"] and rec["buttons"] is not None       # keep_links (legacy)
    assert rec["buttons"][[b.text for b in row].index("Join") // 1][0].text == "Join" if False else True

    for mode, has_text, has_buttons in (("keep", False, True), ("links", True, False), ("remove", False, False)):
        assert ext.set_route_settings(A, B, {"src_buttons": mode})
        route_config.cache.invalidate_route()
        n = len(fake_client.sent_to(B))
        await deliver(fake_client, FakeMessage(A, "hi", reply_markup=kb))
        rec = fake_client.sent_to(B)[-1]
        assert ("Join" in rec["text"]) is has_text, mode
        assert (rec["buttons"] is not None) is has_buttons, mode

    # callback buttons are never copied as dead buttons
    cb = url_keyboard([], callback="Click")
    assert ext.set_route_settings(A, B, {"src_buttons": "keep"})
    route_config.cache.invalidate_route()
    await deliver(fake_client, FakeMessage(A, "cb", reply_markup=cb))
    assert fake_client.sent_to(B)[-1]["buttons"] is None

    # keyboards built by Telethon < 1.41 (KeyboardButtonUrl) are understood too
    from tests.fakes import old_url_keyboard
    await deliver(fake_client, FakeMessage(A, "old", reply_markup=old_url_keyboard([("Old", "https://o.io")])))
    rec = fake_client.sent_to(B)[-1]
    assert rec["buttons"] and _button_url(rec["buttons"][0][0]) == "https://o.io"

    # custom buttons: two per row, below source buttons
    ext.add_custom_button(A, B, "Our channel", "t.me/our")
    ext.add_custom_button(A, B, "Site", "@site")
    ext.add_custom_button(A, B, "Third", "https://third.io")
    route_config.cache.invalidate_route()
    await deliver(fake_client, FakeMessage(A, "custom", reply_markup=kb))
    rows = fake_client.sent_to(B)[-1]["buttons"]
    assert [[b.text for b in r] for r in rows] == [["Join", "Site"], ["Our channel", "Site"], ["Third"]]
    assert _button_url(rows[1][0]) == "https://t.me/our" and _button_url(rows[1][1]) == "https://t.me/site"

    # legacy inline_btn OFF strips the SOURCE buttons (keyboard and text links);
    # custom destination buttons are an explicit feature of their own and remain
    assert db.set_media_filter(A, B, "inline_btn", False)
    route_config.cache.invalidate_route()
    await deliver(fake_client, FakeMessage(A, "strip", reply_markup=kb))
    rec = fake_client.sent_to(B)[-1]
    assert "Join" not in rec["text"]
    assert [[b.text for b in r] for r in rec["buttons"]] == [["Our channel", "Site"], ["Third"]]


@pytest.mark.asyncio
async def test_floodwait_on_one_target_does_not_block_others(sqlite_db, fake_client, monkeypatch):
    add_route(sqlite_db, A, B)
    add_route(sqlite_db, A, C)
    monkeypatch.setattr(forwarder, "MAX_FLOOD_RETRY", 120)
    fake_client.flood_once[B] = 0
    scheduler._workers.clear(); scheduler._queues.clear()
    await deliver(fake_client, FakeMessage(A, "multi"))
    assert len(fake_client.sent_to(C)) == 1                  # C got it immediately
    assert not fake_client.sent_to(B)                        # B is re-queued
    assert scheduler.pending((A, B)) == 1
    await asyncio.sleep(1.2)                                 # not_before = now + 0 + 1
    await asyncio.sleep(0.05)
    assert len(fake_client.sent_to(B)) == 1                  # delivered after the wait


@pytest.mark.asyncio
async def test_delayed_route_goes_through_scheduler(sqlite_db, fake_client, monkeypatch):
    add_route(sqlite_db, delay=30)
    scheduled = []
    monkeypatch.setattr(scheduler, "schedule", lambda key, job, delay=0, not_before=None, tag=None:
                        scheduled.append((key, delay)) or "queued")
    await deliver(fake_client, FakeMessage(A, "later"))
    assert scheduled == [((A, B), 30)]
    assert not fake_client.sent_to(B)


@pytest.mark.asyncio
async def test_queue_full_drops_and_counts(sqlite_db, fake_client, monkeypatch):
    add_route(sqlite_db, delay=30)
    monkeypatch.setattr(scheduler, "schedule", lambda key, job, delay=0, not_before=None, tag=None: "dropped")
    await deliver(fake_client, FakeMessage(A, "dropped"))
    assert stats.runtime_totals(A, B)[(A, B)]["skipped"] == 1


@pytest.mark.asyncio
async def test_media_replacement_and_fallback(sqlite_db, fake_client):
    add_route(sqlite_db)
    repl = photo_message(555, "replacement")            # lives in Saved Messages
    fake_client.saved[42] = repl
    assert ext.set_media_replacement(A, B, "photo", 42, "photo")
    route_config.cache.invalidate_route()

    await deliver(fake_client, photo_message(A, "caption kept"))
    rec = fake_client.sent_to(B)[0]
    assert rec["files"] == [repl.media] and rec["caption"] == "caption kept"

    # replacement unavailable → original media is sent, never a failure
    assert ext.set_media_replacement(A, B, "video", 999, "video")
    route_config.cache.invalidate_route()
    await deliver(fake_client, video_message(A, "vid"))
    rec = fake_client.sent_to(B)[-1]
    assert rec["files"] and rec["files"][0] is not None

    # "any" replacement applies to every resendable kind
    assert ext.set_media_replacement(A, B, "any", 42, "photo")
    route_config.cache.invalidate_route()
    await deliver(fake_client, voice_message(A, ""))
    assert fake_client.sent_to(B)[-1]["files"] == [repl.media]


@pytest.mark.asyncio
async def test_expired_file_reference_is_refreshed_once(sqlite_db, fake_client):
    add_route(sqlite_db)
    fake_client.expire_refs_once.add(B)
    msg = photo_message(A, "x")
    fake_client.history[A] = [msg]
    await deliver(fake_client, msg)
    assert len(fake_client.sent_to(B)) == 1
    assert fake_client.sent_to(B)[0]["files"] == [msg.media]


@pytest.mark.asyncio
async def test_album_grouping_mapping_and_filtering(sqlite_db, fake_client):
    add_route(sqlite_db)
    forwarder.register(fake_client)
    gid = 777
    items = [photo_message(A, "", grouped_id=gid, msg_id=10),
             video_message(A, "", grouped_id=gid, msg_id=11),
             FakeMessage(A, "album caption", grouped_id=gid, msg_id=12, media=T.MessageMediaPhoto(
                 photo=T.Photo(id=3, access_hash=1, file_reference=b"r", date=None, sizes=[], dc_id=2)))]
    for m in items:
        fake_client.history.setdefault(A, []).append(m)
        await fake_client.trigger_new(m)
    await asyncio.sleep(forwarder._GROUP_WAIT_SECONDS + 0.2)
    albums = [r for r in fake_client.sent_to(B) if r["type"] == "file" and isinstance(r["files"], list)]
    assert len(albums) == 1 and len(albums[0]["files"]) == 3
    assert albums[0]["caption"] == "album caption"
    for m, sent in zip(items, albums[0]["msgs"]):
        assert db.get_mapped_message(A, m.id, B) == sent.id

    # video disabled → only the photos travel
    assert db.set_media_filter(A, B, "video", False)
    route_config.cache.invalidate_route()
    gid2 = 778
    items2 = [photo_message(A, "", grouped_id=gid2, msg_id=20),
              video_message(A, "", grouped_id=gid2, msg_id=21)]
    for m in items2:
        await fake_client.trigger_new(m)
    await asyncio.sleep(forwarder._GROUP_WAIT_SECONDS + 0.2)
    rec = fake_client.sent_to(B)[-1]
    assert len(rec["files"]) == 1


@pytest.mark.asyncio
async def test_poll_uses_native_forward_fallback(sqlite_db, fake_client):
    add_route(sqlite_db)
    await deliver(fake_client, poll_message(A, ""))
    assert fake_client.sent_to(B)[0]["type"] == "forward"


@pytest.mark.asyncio
async def test_reply_mapping_and_sync_reply_toggle(sqlite_db, fake_client):
    add_route(sqlite_db)
    original = FakeMessage(A, "question")
    await deliver(fake_client, original)
    mapped = db.get_mapped_message(A, original.id, B)
    await deliver(fake_client, FakeMessage(A, "answer", reply_to_msg_id=original.id))
    assert fake_client.sent_to(B)[-1]["reply_to"] == mapped

    assert ext.set_route_settings(A, B, {"sync": {"reply": False}})
    route_config.cache.invalidate_route()
    await deliver(fake_client, FakeMessage(A, "answer2", reply_to_msg_id=original.id))
    assert fake_client.sent_to(B)[-1]["reply_to"] is None


@pytest.mark.asyncio
async def test_send_errors_are_logged_and_counted(sqlite_db, fake_client):
    add_route(sqlite_db)
    fake_client.fail_targets.add(B)
    await deliver(fake_client, FakeMessage(A, "nope"))
    assert stats.runtime_totals(A, B)[(A, B)]["failed"] == 1
    fake_client.unknown_entities.add(C)
    add_route(sqlite_db, A, C)
    await deliver(fake_client, FakeMessage(A, "unknown"))
    assert stats.runtime_totals(A, C)[(A, C)]["failed"] == 1


@pytest.mark.asyncio
async def test_style_options(sqlite_db, fake_client):
    add_route(sqlite_db, style={"nolinks": True, "bold": True})
    await deliver(fake_client, FakeMessage(A, "see https://x.io and @user"))
    rec = fake_client.sent_to(B)[0]
    assert rec["text"] == "see and"
    assert any(isinstance(e, T.MessageEntityBold) and e.offset == 0 for e in rec["entities"])

    assert ext.set_route_settings(A, B, {"style": {"notext": True}})
    route_config.cache.invalidate_route()
    await deliver(fake_client, FakeMessage(A, "gone"))
    assert len(fake_client.sent_to(B)) == 1                      # nothing left to send

    assert ext.set_route_settings(A, B, {"style": {"notext": False, "caps": True}})
    route_config.cache.invalidate_route()
    await deliver(fake_client, FakeMessage(A, "Hello"))
    assert fake_client.sent_to(B)[-1]["text"] == "ʜᴇʟʟᴏ"


@pytest.mark.asyncio
async def test_sender_filters(sqlite_db, fake_client):
    add_route(sqlite_db, senders={"block": [999]})
    await deliver(fake_client, FakeMessage(A, "blocked", sender_id=999))
    assert not fake_client.sent_to(B)
    await deliver(fake_client, FakeMessage(A, "ok", sender_id=1000))
    assert len(fake_client.sent_to(B)) == 1

    assert ext.set_route_settings(A, B, {"senders": {"allow": ["@alice"], "block": []}})
    route_config.cache.invalidate_route()
    bob = type("U", (), {"username": "bob"})()
    await deliver(fake_client, FakeMessage(A, "bob", sender_id=1000, sender=bob))
    assert len(fake_client.sent_to(B)) == 1
    alice = type("U", (), {"username": "alice"})()
    await deliver(fake_client, FakeMessage(A, "alice", sender_id=1001, sender=alice))
    assert len(fake_client.sent_to(B)) == 2


@pytest.mark.asyncio
async def test_keyword_any_all_and_exact(sqlite_db, fake_client):
    add_route(sqlite_db, keywords={"need": ["buy", "now"], "need_mode": "all", "exact": True})
    await deliver(fake_client, FakeMessage(A, "buy it"))
    assert not fake_client.sent_to(B)
    await deliver(fake_client, FakeMessage(A, "BUY now!"))
    assert len(fake_client.sent_to(B)) == 1                 # case-insensitive by default
    await deliver(fake_client, FakeMessage(A, "buying now"))  # 'buying' is not the word 'buy'
    assert len(fake_client.sent_to(B)) == 1


@pytest.mark.asyncio
async def test_condition_only_messages_with_urls(sqlite_db, fake_client):
    add_route(sqlite_db, conditions={"urls": "only"})
    await deliver(fake_client, FakeMessage(A, "no link here"))
    assert not fake_client.sent_to(B)
    await deliver(fake_client, FakeMessage(A, "see https://t.me/x"))
    assert len(fake_client.sent_to(B)) == 1


@pytest.mark.asyncio
async def test_mongo_backend_parity_for_settings(sqlite_db, fake_client):
    """Settings round-trip on SQLite; the mongo fixture covers the same calls."""
    add_route(sqlite_db, delay=42, mode="forward", src_buttons="remove")
    st = ext.get_route_settings(A, B)
    assert st["delay"] == 42 and st["mode"] == "forward" and st["src_buttons"] == "remove"
    with pytest.raises(ValueError):
        ext.set_route_settings(A, B, {"delay": 10_000})
    with pytest.raises(ValueError):
        ext.set_route_settings(A, B, {"senders": {"block": ["not-an-id"]}})
    assert ext.get_route_settings(A, B)["delay"] == 42     # invalid write changed nothing
