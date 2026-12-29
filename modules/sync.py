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
from telethon import events
from telethon.errors import (
    MessageNotModifiedError, MessageIdInvalidError, MessageDeleteForbiddenError,
    ChatAdminRequiredError, FloodWaitError, ReactionInvalidError,
)
from telethon.tl.types import UpdateMessageReactions, ReactionEmoji, ReactionCustomEmoji
from telethon.tl.functions.messages import SendReactionRequest

from database.database import get_mapped_message, delete_message_map
from core.logger import logger
from core.db_async import db_call
from modules import route_config
from modules.forwarder import build_buttons, build_message_text, _parse_mode
from modules.media_types import is_real_media



def _peer_id(peer):
    """Raw update peer → TeleFlow chat id."""
    if hasattr(peer, "channel_id"):
        return int(f"-100{peer.channel_id}")
    if hasattr(peer, "chat_id"):
        return -int(peer.chat_id)
    if hasattr(peer, "user_id"):
        return int(peer.user_id)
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
        chat_id = event.chat_id
        if not chat_id:
            return
        routes = await route_config.cache.routes_for_source_async(chat_id)
        if not routes:
            return

        for deleted_id in event.deleted_ids:
            for route in routes:
                if not route.sync.get("delete", True):
                    continue
                target_id = route.target_id
                try:
                    target_msg_id = await db_call(get_mapped_message, chat_id, deleted_id, target_id)
                    if not target_msg_id:
                        continue
                    await client.delete_messages(target_id, target_msg_id)
                    logger.info(f"Deleted synced message {deleted_id} in {target_id}")
                except MessageDeleteForbiddenError:
                    logger.warning(f"Cannot delete mapped message in {target_id}: permission denied")
                except MessageIdInvalidError:
                    logger.debug(f"Mapped message for {deleted_id} already gone in {target_id}")
                except Exception as e:
                    logger.error(f"Failed to sync delete for message {deleted_id} to {target_id}: "
                                 f"{type(e).__name__}: {e}")
            # clean the mapping regardless of per-target outcomes
            await db_call(delete_message_map, chat_id, deleted_id)

    # ─── PIN SYNC ─────────────────────────────────────────────────────────────
    @client.on(events.ChatAction)
    async def pin_sync_handler(event):
        is_pin = bool(getattr(event, "new_pin", False))
        is_unpin = bool(getattr(event, "unpin", False))
        if not is_pin and not is_unpin:
            return
        chat_id = _peer_id(getattr(event, "chat_peer", None)) or getattr(event, "chat_id", None)
        if not chat_id:
            return
        routes = [r for r in await route_config.cache.routes_for_source_async(chat_id)
                  if r.sync.get("pin", False)]
        if not routes:
            return

        pin_ids = list(getattr(event, "pin_ids", None) or [])
        action_message = getattr(event, "action_message", None)
        if action_message is not None and getattr(action_message, "reply_to_msg_id", None):
            pin_ids.append(action_message.reply_to_msg_id)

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
                        continue
                    if is_pin:
                        await client.pin_message(target_id, mapped, notify=False)
                    else:
                        await client.unpin_message(target_id, mapped)
                    logger.info(f"{'Pinned' if is_pin else 'Unpinned'} mapped message {mapped} "
                                f"in {target_id}")
            except ChatAdminRequiredError:
                logger.warning(f"Pin sync skipped for {target_id}: UserBot lacks admin rights "
                               f"to pin there")
            except MessageIdInvalidError:
                logger.debug(f"Pinned message mapping missing in {target_id}")
            except Exception as e:
                logger.error(f"Pin sync failed for {target_id}: {type(e).__name__}: {e}")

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
