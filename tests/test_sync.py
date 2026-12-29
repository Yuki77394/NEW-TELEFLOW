"""tests/test_sync.py — edit / delete / pin / reaction synchronization with per-route toggles."""
import asyncio

import pytest

from telethon.tl import types as T

from database import database as db, extensions as ext
from modules import sync, forwarder, route_config, loop_guard
from tests.fakes import FakeClient, FakeMessage, photo_message, video_message, document_message, url_keyboard
from tests.fake_events import edited_event, deleted_event, chat_action_event, raw_reactions_update
from tests.test_forwarder import deliver, add_route, A, B, C

CH_A = 1234567890                            # PeerChannel(1234567890) ↔ chat id -1001234567890


def setup_sync(client):
    sync.register(client)
    forwarder.register(client)


@pytest.mark.asyncio
async def test_edit_sync_applies_transformations_and_buttons(sqlite_db, fake_client):
    add_route(sqlite_db)
    assert db.set_header_footer(A, B, "H", None)
    ext.add_custom_button(A, B, "Our", "https://o.io")
    route_config.invalidate_route()
    setup_sync(fake_client)

    src = FakeMessage(A, "hello", entities=[T.MessageEntityBold(offset=0, length=5)])
    await deliver(fake_client, src)
    target_id = db.get_mapped_message(A, src.id, B)

    src.message, src.entities = "hello world", [T.MessageEntityBold(offset=6, length=5)]
    await fake_client.trigger("MessageEdited", edited_event(src))
    e = fake_client.edited[-1]
    assert e["id"] == target_id and e["text"] == "H\n\nhello world"
    assert any(isinstance(x, T.MessageEntityBold) and x.offset == 9 for x in e["entities"])   # shifted by header
    assert e["buttons"] and e["buttons"][0][0].text == "Our"                                   # buttons rebuilt


@pytest.mark.asyncio
async def test_edit_sync_media_change_detection(sqlite_db, fake_client):
    add_route(sqlite_db)
    setup_sync(fake_client)
    src = photo_message(A, "pic")
    await deliver(fake_client, src)
    target_id = db.get_mapped_message(A, src.id, B)
    # source edited to a different photo
    src.media = T.MessageMediaPhoto(photo=T.Photo(id=999, access_hash=1, file_reference=b"r", date=None,
                                                  sizes=[], dc_id=2))
    await fake_client.trigger("MessageEdited", edited_event(src))
    assert fake_client.edited[-1]["file"] is src.media
    # same media → no file argument
    await fake_client.trigger("MessageEdited", edited_event(src))
    assert fake_client.edited[-1]["file"] is None


@pytest.mark.asyncio
async def test_edit_sync_toggle_and_missing_mapping(sqlite_db, fake_client):
    add_route(sqlite_db)
    setup_sync(fake_client)
    await fake_client.trigger("MessageEdited", edited_event(FakeMessage(A, "unmapped")))   # no mapping → no crash
    assert fake_client.edited == []
    ext.set_route_settings(A, B, {"sync": {"edit": False}})
    route_config.invalidate_route()
    src = FakeMessage(A, "x")
    route = route_config.load_route(A, B)
    await forwarder.process_route_target(fake_client, route, src, [A, B])
    await fake_client.trigger("MessageEdited", edited_event(src))
    assert fake_client.edited == []


@pytest.mark.asyncio
async def test_delete_sync_multiple_targets_and_cleanup(sqlite_db, fake_client):
    add_route(sqlite_db, A, B)
    add_route(sqlite_db, A, C)
    setup_sync(fake_client)
    src = FakeMessage(A, "bye")
    await deliver(fake_client, src)
    mapped_b, mapped_c = db.get_mapped_message(A, src.id, B), db.get_mapped_message(A, src.id, C)
    await fake_client.trigger("MessageDeleted", deleted_event(A, [src.id]))
    assert {"target": B, "ids": [mapped_b]} in fake_client.deleted
    assert {"target": C, "ids": [mapped_c]} in fake_client.deleted
    assert db.get_mapped_message(A, src.id, B) is None
    # a target failing to delete must not stop the others
    fake_client.fail_targets.add(C)
    src2 = FakeMessage(A, "bye2")
    fake_client.fail_targets.discard(C)
    await deliver(fake_client, src2)
    fake_client.fail_targets.add(C)
    await fake_client.trigger("MessageDeleted", deleted_event(A, [src2.id]))
    assert db.get_mapped_message(A, src2.id, B) is None


PIN_SRC, PIN_TGT = -1001234567890, -1009876543210        # real channel ids (PeerChannel(1234567890) ↔ -1001234567890)


def real_pin_event(pinned_msg_id):
    """A NEW pin exactly as Telethon delivers it: the 'pinned a message' service message."""
    from telethon import events
    ch = T.PeerChannel(1234567890)
    svc = T.MessageService(id=900, peer_id=ch, date=None, action=T.MessageActionPinMessage(),
                           from_id=T.PeerUser(555), reply_to=T.MessageReplyHeader(reply_to_msg_id=pinned_msg_id))
    return events.ChatAction.build(T.UpdateNewChannelMessage(message=svc, pts=1, pts_count=1),
                                   others={555: T.User(id=555, is_self=False, first_name="x")}, self_id=1)


def real_unpin_event(msg_ids):
    from telethon import events
    return events.ChatAction.build(T.UpdatePinnedChannelMessages(channel_id=1234567890, messages=list(msg_ids),
                                                                 pinned=False, pts=2, pts_count=1),
                                   others={}, self_id=1)


@pytest.mark.asyncio
async def test_pin_sync_new_pin_unpin_and_unpin_all(sqlite_db, fake_client):
    add_route(sqlite_db, PIN_SRC, PIN_TGT)                # no settings saved → defaults → pin sync ON
    setup_sync(fake_client)
    src = FakeMessage(PIN_SRC, "pinned me")
    await deliver(fake_client, src)
    mapped = db.get_mapped_message(PIN_SRC, src.id, PIN_TGT)
    assert ext.get_route_settings(PIN_SRC, PIN_TGT)["sync"]["pin"] is True

    ev = real_pin_event(src.id)
    assert ev.unpin is True                                 # Telethon's flag for a NEW pin — the trap
    await fake_client.trigger("ChatAction", ev)
    assert fake_client.pinned == [{"target": PIN_TGT, "id": mapped}] and fake_client.unpinned == []

    await fake_client.trigger("ChatAction", real_unpin_event([src.id]))
    assert fake_client.unpinned == [{"target": PIN_TGT, "id": mapped}]   # exactly this message
    assert fake_client.pinned == [{"target": PIN_TGT, "id": mapped}]    # nothing else pinned

    await fake_client.trigger("ChatAction", real_unpin_event([]))
    assert fake_client.unpinned[-1] == {"target": PIN_TGT, "id": None}  # unpin-all mirrored

    # a pin of a message that was never forwarded pins nothing
    await fake_client.trigger("ChatAction", real_pin_event(424242))
    assert len(fake_client.pinned) == 1


@pytest.mark.asyncio
async def test_pin_sync_can_be_turned_off_and_permissions_are_reported(sqlite_db, fake_client):
    add_route(sqlite_db, PIN_SRC, PIN_TGT)
    setup_sync(fake_client)
    src = FakeMessage(PIN_SRC, "x")
    await deliver(fake_client, src)
    ext.set_route_settings(PIN_SRC, PIN_TGT, {"sync": {"pin": False}})
    route_config.invalidate_route()
    await fake_client.trigger("ChatAction", real_pin_event(src.id))
    assert fake_client.pinned == []
    ext.set_route_settings(PIN_SRC, PIN_TGT, {"sync": {"pin": True}})
    route_config.invalidate_route()
    fake_client.fail_targets.add(PIN_TGT)                    # ChatWriteForbidden stands in for "no rights"
    await fake_client.trigger("ChatAction", real_pin_event(src.id))
    assert fake_client.pinned == [] and fake_client.unpinned == []   # never raised into the loop


@pytest.mark.asyncio
async def test_reaction_sync_standard_and_custom(sqlite_db, fake_client):
    add_route(sqlite_db, PIN_SRC, PIN_TGT)
    setup_sync(fake_client)
    src = FakeMessage(PIN_SRC, "r")
    await deliver(fake_client, src)
    mapped = db.get_mapped_message(PIN_SRC, src.id, PIN_TGT)
    await fake_client.trigger("Raw", raw_reactions_update(CH_A, src.id, emoticons=["👍"], custom_ids=[123]))
    r = fake_client.reactions[-1]
    assert r["peer"] == PIN_TGT and r["msg_id"] == mapped
    assert [type(x).__name__ for x in r["reaction"]] == ["ReactionEmoji", "ReactionCustomEmoji"]
    await fake_client.trigger("Raw", raw_reactions_update(CH_A, src.id))          # none left → clears
    assert fake_client.reactions[-1]["reaction"] is None
    ext.set_route_settings(PIN_SRC, PIN_TGT, {"sync": {"reaction": False}})
    route_config.invalidate_route()
    n = len(fake_client.reactions)
    await fake_client.trigger("Raw", raw_reactions_update(CH_A, src.id, emoticons=["🔥"]))
    assert len(fake_client.reactions) == n


# ─── Issue 1: deletion reliability ──────────────────────────────────────────

@pytest.mark.asyncio
async def test_delete_sync_albums_are_deleted_in_one_batch(sqlite_db, fake_client):
    add_route(sqlite_db)
    forwarder.register(fake_client)
    setup_sync(fake_client)
    gid = 99
    items = [photo_message(A, "", grouped_id=gid, msg_id=i) for i in (10, 11, 12)]
    for m in items:
        await fake_client.trigger_new(m)
    await asyncio.sleep(forwarder._GROUP_WAIT_SECONDS + 0.2)
    mapped = [db.get_mapped_message(A, m.id, B) for m in items]
    assert all(mapped)
    n = len(fake_client.deleted)
    await fake_client.trigger("MessageDeleted", deleted_event(A, [m.id for m in items]))
    assert fake_client.deleted[n:] == [{"target": B, "ids": mapped}]           # ONE request, all items
    assert all(db.get_mapped_message(A, m.id, B) is None for m in items)       # mapping cleaned


@pytest.mark.asyncio
async def test_delete_sync_cancels_queued_copy_of_deleted_source(sqlite_db, fake_client, monkeypatch):
    """Source messages deleted while their copies still wait in the delay queue."""
    from modules import scheduler as sched
    add_route(sqlite_db, delay=30)
    forwarder.register(fake_client)
    setup_sync(fake_client)
    monkeypatch.setattr(sched.scheduler, "_workers", {})
    monkeypatch.setattr(sched.scheduler, "_queues", {})
    monkeypatch.setattr(sched.scheduler, "_inflight", {})
    first, second = FakeMessage(A, "first"), FakeMessage(A, "second")
    await fake_client.trigger_new(first)                      # taken by the worker (sleeping out the delay)
    await fake_client.trigger_new(second)                     # waits in the queue behind it
    assert sched.scheduler.pending((A, B)) == 2 and not fake_client.sent_to(B)
    await fake_client.trigger("MessageDeleted", deleted_event(A, [second.id]))
    assert sched.scheduler.pending((A, B)) == 1               # the queued copy of `second` is gone
    await fake_client.trigger("MessageDeleted", deleted_event(A, [first.id]))
    # the in-flight item cannot be dequeued, so the engine refuses to post it instead
    route = route_config.load_route(A, B)
    assert await forwarder.process_route_target(fake_client, route, first, [A, B]) == "skipped"
    assert not fake_client.sent_to(B)


@pytest.mark.asyncio
async def test_delete_sync_retries_when_mapping_write_is_still_in_flight(sqlite_db, fake_client, monkeypatch):
    add_route(sqlite_db)
    setup_sync(fake_client)
    src = FakeMessage(A, "fast")
    loop_guard.is_duplicate_event(A, src.id)                       # forwarder saw it moments ago
    calls = {"n": 0}
    real = db.get_mapped_message

    def slow_get_mapped_message(chat_id, msg_id, target_id):     # sync, like the real function
        calls["n"] += 1
        if calls["n"] <= 2:                                        # mapping not written yet
            return None
        return real(chat_id, msg_id, target_id)
    db.save_message_map(A, src.id, B, 777)
    import functools
    import modules.sync as sync_mod
    monkeypatch.setattr(sync_mod, "get_mapped_message", slow_get_mapped_message)
    monkeypatch.setattr(sync_mod, "_resolve_mappings", functools.partial(sync_mod._resolve_mappings, wait=0.01))
    await fake_client.trigger("MessageDeleted", deleted_event(A, [src.id]))
    assert fake_client.deleted == [{"target": B, "ids": [777]}] and calls["n"] == 4   # 3 lookups + 1 fetch


@pytest.mark.asyncio
async def test_delete_sync_ignores_events_without_peer_and_unmapped_ids(sqlite_db, fake_client):
    add_route(sqlite_db)
    setup_sync(fake_client)
    ev = deleted_event(None, [1, 2])
    await fake_client.trigger("MessageDeleted", ev)                # chat_id None → no crash
    await fake_client.trigger("MessageDeleted", deleted_event(A, [55555]))
    assert fake_client.deleted == []
