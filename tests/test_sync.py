"""tests/test_sync.py — edit / delete / pin / reaction synchronization with per-route toggles."""
import pytest

from telethon.tl import types as T

from database import database as db, extensions as ext
from modules import sync, forwarder, route_config
from tests.fakes import FakeClient, FakeMessage, photo_message, video_message, document_message, url_keyboard
from tests.fake_events import edited_event, deleted_event, chat_action_event, raw_reactions_update
from tests.test_forwarder import deliver, add_route, A, B, C

CH_A = 1                                     # PeerChannel(1) ↔ chat id -1001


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


@pytest.mark.asyncio
async def test_pin_sync_with_toggle_and_unpin_all(sqlite_db, fake_client):
    add_route(sqlite_db)
    setup_sync(fake_client)
    src = FakeMessage(A, "pinned me")
    await deliver(fake_client, src)
    mapped = db.get_mapped_message(A, src.id, B)
    await fake_client.trigger("ChatAction", chat_action_event(A, pin_ids=[src.id]))
    assert fake_client.pinned == []                                           # pin sync off by default
    ext.set_route_settings(A, B, {"sync": {"pin": True}})
    route_config.invalidate_route()
    await fake_client.trigger("ChatAction", chat_action_event(A, pin_ids=[src.id]))
    assert fake_client.pinned == [{"target": B, "id": mapped}]
    await fake_client.trigger("ChatAction", chat_action_event(A, pin_ids=[src.id], unpin=True))
    assert fake_client.unpinned == [{"target": B, "id": mapped}]
    await fake_client.trigger("ChatAction", chat_action_event(A, pin_ids=[], unpin=True))
    assert fake_client.unpinned[-1] == {"target": B, "id": None}               # unpin-all mirrored


@pytest.mark.asyncio
async def test_reaction_sync_standard_and_custom(sqlite_db, fake_client):
    add_route(sqlite_db)
    setup_sync(fake_client)
    src = FakeMessage(A, "r")
    await deliver(fake_client, src)
    mapped = db.get_mapped_message(A, src.id, B)
    await fake_client.trigger("Raw", raw_reactions_update(CH_A, src.id, emoticons=["👍"], custom_ids=[123]))
    r = fake_client.reactions[-1]
    assert r["peer"] == B and r["msg_id"] == mapped
    assert [type(x).__name__ for x in r["reaction"]] == ["ReactionEmoji", "ReactionCustomEmoji"]
    await fake_client.trigger("Raw", raw_reactions_update(CH_A, src.id))          # none left → clears
    assert fake_client.reactions[-1]["reaction"] is None
    ext.set_route_settings(A, B, {"sync": {"reaction": False}})
    route_config.invalidate_route()
    n = len(fake_client.reactions)
    await fake_client.trigger("Raw", raw_reactions_update(CH_A, src.id, emoticons=["🔥"]))
    assert len(fake_client.reactions) == n
