"""
modules/sync.py
───────────────
Synchronization of source activity onto the forwarded copies:

  * edits      – text / caption edits with the route's transformations and
                 buttons re-applied, media replacement detected;
  * deletions  – delete the mapped copies (per target), clean the mapping;
  * pins       – pin / unpin / unpin-all mirrored (opt-in, needs rights);
  * reactions  – mirror the source reaction set (emoji + custom emoji).

Every action respects the route's ``sync`` toggles and never raises into the
event loop. A message without a mapping is skipped silently.
"""
import asyncio

from telethon import events
from telethon.errors import (
    MessageNotModifiedError, MessageIdInvalidError, MessageDeleteForbiddenError,
    ChatAdminRequiredError, FloodWaitError, ReactionInvalidError,
)
from telethon.tl.types import UpdateMessageReactions, ReactionEmoji
try:                      # added in newer TL layers; absent in very old Telethon releases
    from telethon.tl.types import ReactionCustomEmoji
except ImportError:       # pragma: no cover
    ReactionCustomEmoji = None
from telethon.tl import types
from telethon.tl.functions.messages import SendReactionRequest

from database.database import get_mapped_message, delete_message_map
from core.logger import logger
from core.db_async import db_call
from database import extensions as _ext
from modules import route_config, loop_guard
from modules.scheduler import scheduler
from modules.forwarder import build_buttons, build_message_text, _parse_mode
from modules.media_types import is_real_media



def _peer_id(peer):
    """Raw update peer → Telethon chat id (same form as event.chat_id)."""
    from telethon import utils
    try:
        return int(utils.get_peer_id(peer)) if peer is not None else None
    except Exception:
        return None


def register(client):
    # ─── EDIT SYNC ────────────────────────────────────────────────────────────
    @client.on(events.MessageEdited)
    async def edit_sync_handler(event):
        chat_id = event.chat_id
        if not chat_id:
            return
        routes = await route_config.cache.routes_for_source_async(chat_id)
        if not routes:
            return

        msg = event.message
        for route in routes:
            if not route.sync.get("edit", True):
                continue
            target_id = route.target_id
            try:
                target_msg_id = await db_call(get_mapped_message, chat_id, event.id, target_id)
                if not target_msg_id:
                    logger.debug(f"No mapping for edited message {event.id} → {target_id}")
                    continue

                kind = "text" if not is_real_media(msg) else "media"
                buttons_rows, buttons_text = build_buttons(route, msg)
                text, ents = await build_message_text(route, msg, buttons_text)

                # Media change detection: Telegram lets an edited message swap
                # its media (e.g. a new photo). Compare with the current copy.
                file_arg = None
                if is_real_media(msg):
                    try:
                        current = await client.get_messages(target_id, ids=target_msg_id)
                        cur_media = getattr(current, "media", None)
                        if _media_id(cur_media) != _media_id(msg.media):
                            file_arg = msg.media
                    except Exception as e:
                        logger.debug(f"Could not compare media for edit sync: {e}")

                await client.edit_message(
                    target_id, target_msg_id, text,
                    formatting_entities=ents, parse_mode=_parse_mode(ents),
                    buttons=buttons_rows, **({"file": file_arg} if file_arg is not None else {}),
                )
                logger.info(f"Synced edit of message {event.id} to {target_id}")
            except MessageNotModifiedError:
                logger.debug(f"Skipped no-op edit sync for message {event.id}")
            except MessageIdInvalidError:
                logger.warning(f"Mapped message {target_msg_id} in {target_id} no longer exists; "
                               f"dropping mapping")
                await db_call(delete_message_map, chat_id, event.id)
            except Exception as e:
                logger.error(f"Failed to sync edit for message {event.id} to {target_id}: "
                             f"{type(e).__name__}: {e}")

    # ─── DELETE SYNC ──────────────────────────────────────────────────────────
    @client.on(events.MessageDeleted)
    async def delete_sync_handler(event):
        chat_id = event.chat_id                 # None when Telegram gives no peer
        deleted_ids = list(getattr(event, "deleted_ids", None) or [])
        if not chat_id or not deleted_ids:
            return

        # 1. Remember the deletion: a copy that is still waiting in a delay /
        #    FloodWait queue or is being sent right now must never be posted.
        loop_guard.mark_deleted(chat_id, deleted_ids)

        routes = await route_config.cache.routes_for_source_async(chat_id)
        if not routes:
            return

        resolved_any = set()
        for route in routes:
            if not route.sync.get("delete", True):
                continue
            target_id = route.target_id
            key = (route.source_id, target_id)
            scheduler.cancel_messages(key, chat_id, deleted_ids)
            try:
                mapped, found = await _resolve_mappings(chat_id, deleted_ids, target_id)
                if not mapped:
                    logger.debug(f"No mapped copy of {deleted_ids} in {target_id}; nothing to delete")
                    continue
                # one request per target, albums included (up to 100 ids per call)
                for i in range(0, len(mapped), 100):
                    await client.delete_messages(target_id, mapped[i:i + 100])
                resolved_any |= found
                logger.info(f"Deleted synced message(s) {sorted(found)} in target {target_id}")
            except MessageDeleteForbiddenError:
                _warn_once(target_id, "cannot delete its own posts there (no delete permission)")
            except ChatAdminRequiredError:
                _warn_once(target_id, "UserBot is not an admin there, so the copy could not be deleted")
            except MessageIdInvalidError:
                logger.debug(f"Mapped copy of {deleted_ids} already gone in {target_id}")
                resolved_any |= found
            except FloodWaitError as fw:
                logger.warning(f"FloodWait {fw.seconds}s while deleting in {target_id}; copy left in place")
            except Exception as e:
                logger.error(f"Failed to sync delete for message {deleted_ids} to {target_id}: "
                             f"{type(e).__name__}: {e}")

        # 2. Drop the mappings of copies that were actually handled
        for mid in resolved_any:
            await db_call(delete_message_map, chat_id, mid)

    # ─────────────────────────────────────────────────────────────────────────

    # ─── PIN SYNC ─────────────────────────────────────────────────────────────
    @client.on(events.ChatAction)
    async def pin_sync_handler(event):
        # Telethon produces exactly two kinds of pin events:
        #   * a NEW pin → the "pinned a message" service message (action_message set);
        #     its `unpin` flag is True as well (`unpin = not pin`), so it must not be used;
        #   * an UNPIN → a raw UpdatePinned*Messages(pinned=False) with no action message.
        action_message = getattr(event, "action_message", None)
        action = getattr(action_message, "action", None)
        is_pin = isinstance(action, types.MessageActionPinMessage)
        if not is_pin and (action_message is not None or not getattr(event, "unpin", False)):
            return                                   # join / title / photo / other chat action
        is_unpin = not is_pin
        chat_id = getattr(event, "chat_id", None)
        if not chat_id:
            return
        routes = [r for r in await route_config.cache.routes_for_source_async(chat_id)
                  if r.sync.get("pin", _ext.ROUTE_DEFAULTS["sync"]["pin"])]
        if not routes:
            return

        # Telethon 1.x keeps the ids private (`_pin_ids`); `pin_ids` is used when present.
        pin_ids = list(getattr(event, "_pin_ids", None) or getattr(event, "pin_ids", None) or [])
        if is_pin and action_message is not None:
            pinned = getattr(action_message, "reply_to_msg_id", None)
            if pinned and pinned not in pin_ids:
                pin_ids.append(pinned)

        for route in routes:
            target_id = route.target_id
            try:
                if is_unpin and not pin_ids:
                    # "unpin all" in the source → unpin everything downstream
                    await client.unpin_message(target_id)
                    logger.info(f"Unpinned all in {target_id} (source unpin-all)")
                    continue
                for pid in pin_ids:
                    mapped = await db_call(get_mapped_message, chat_id, pid, target_id)
                    if not mapped:
                        logger.debug(f"Pinned message {pid} has no copy in {target_id}; skipped")
                        continue
                    if is_pin:
                        await client.pin_message(target_id, mapped, notify=False)
                    else:
                        await client.unpin_message(target_id, mapped)
                    logger.info(f"{'Pinned' if is_pin else 'Unpinned'} the copy ({mapped}) of "
                                f"message {pid} in {target_id}")
            except ChatAdminRequiredError:
                _warn_once(target_id, "is not an admin with pin rights there; pin not mirrored")
            except MessageIdInvalidError:
                logger.debug(f"Pinned message mapping missing in {target_id}")
            except Exception as e:
                logger.error(f"Pin sync failed for {target_id}: {type(e).__name__}: {e}")

    # ─────────────────────────────────────────────────────────────────────────

    # ─── REACTION SYNC (via raw updates) ──────────────────────────────────────
    @client.on(events.Raw(types=UpdateMessageReactions))
    async def reaction_sync_handler(update):
        try:
            chat_id = _peer_id(update.peer)
            if chat_id is None:
                return
            source_msg_id = update.msg_id
        except Exception as e:
            logger.error(f"Failed to parse reaction update: {e}")
            return

        routes = [r for r in await route_config.cache.routes_for_source_async(chat_id)
                  if r.sync.get("reaction", True)]
        if not routes:
            return

        reactions = []
        try:
            for rc in (update.reactions.results or []):
                r = rc.reaction
                if isinstance(r, ReactionEmoji):
                    reactions.append(ReactionEmoji(emoticon=r.emoticon))
                elif isinstance(r, ReactionCustomEmoji):
                    reactions.append(ReactionCustomEmoji(document_id=r.document_id))
        except Exception as e:
            logger.error(f"Failed to parse reaction list for msg {source_msg_id}: {e}")
            return

        for route in routes:
            target_id = route.target_id
            try:
                target_msg_id = await db_call(get_mapped_message, chat_id, source_msg_id, target_id)
                if not target_msg_id:
                    continue
                # Mirror the source set as the UserBot's own reactions. An empty
                # set clears them, exactly as the source shows none.
                await client(SendReactionRequest(
                    peer=target_id, msg_id=target_msg_id,
                    reaction=reactions[:3] if reactions else None))
                logger.debug(f"Synced reactions for msg {source_msg_id} → {target_id}")
            except ReactionInvalidError:
                logger.debug(f"Reaction not available in {target_id}; skipped")
            except FloodWaitError as fw:
                logger.warning(f"FloodWait {fw.seconds}s while syncing reactions to {target_id}; skipped")
            except Exception as e:
                logger.error(f"Failed to sync reaction for msg {source_msg_id} to {target_id}: "
                             f"{type(e).__name__}: {e}")


_warned = {}                   # target_id -> monotonic time of the last permission warning


def _warn_once(target_id, reason):
    """Permission problems repeat on every message; log them once an hour per target."""
    import time
    now = time.monotonic()
    if now - _warned.get(target_id, 0) < 3600:
        return
    _warned[target_id] = now
    logger.warning(f"Delete/pin sync to {target_id} skipped: {reason}.")


async def _resolve_mappings(chat_id, deleted_ids, target_id, attempts=3, wait=0.5):
    """(mapped_target_ids, source_ids_found). If none of the deleted messages is
    mapped yet but the forwarder handled one of them moments ago, the mapping
    write may still be in flight (it runs off the event loop) — retry briefly."""
    for attempt in range(attempts):
        found = [i for i in deleted_ids if await db_call(get_mapped_message, chat_id, i, target_id)]
        if found:
            mapped = [await db_call(get_mapped_message, chat_id, i, target_id) for i in found]
            return mapped, set(found)
        if attempt + 1 < attempts and any(loop_guard.was_recently_seen(chat_id, i) for i in deleted_ids):
            await asyncio.sleep(wait)
        else:
            break
    return [], set()


def _media_id(media):
    """Stable identity of a media object for change detection."""
    if media is None:
        return None
    doc = getattr(media, "document", None)
    if doc is not None:
        return ("doc", getattr(doc, "id", None))
    photo = getattr(media, "photo", None)
    if photo is not None:
        return ("photo", getattr(photo, "id", None))
    return type(media).__name__
